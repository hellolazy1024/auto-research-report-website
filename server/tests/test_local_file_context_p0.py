"""Offline P0 gates: real PDF ingestion/ASGI/SSE, live ACLs and event-loop probes."""

import asyncio
import gc
import json
import sqlite3
import threading
import time
from collections import Counter
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

import httpx
import pytest
import test_fulltext_paragraph_answers as full
import test_local_files as h

from research_workbench.agent_runtime import answer_llm
from research_workbench.agent_runtime.answer_context import request_messages
from research_workbench.agent_runtime.context_work import context_work
from research_workbench.agent_runtime.engine import AgentRuntimeService, SkillContext
from research_workbench.agent_runtime.sse import SAFE_ERROR_MESSAGES, AgentRuntimeError
from research_workbench.local_files.full_context import selected_context

env, files, no_network = h.env, h.files, h.no_network


class GCPauses:
    """Process-wide GC intervals, measured on the same clock as each sample."""

    def __init__(self):
        self.started, self.intervals, self.thread_intervals = {}, [], []

    def observe(self, phase, info):
        now = time.perf_counter()
        cpu, identity = time.thread_time(), threading.get_ident()
        key = (info["generation"], identity)
        if phase == "start":
            self.started[key] = (now, cpu)
        else:
            started = self.started.pop(key, None)
            if started is not None:
                wall_start, cpu_start = started
                self.intervals.append((wall_start, now))
                self.thread_intervals.append((identity, wall_start, now, cpu_start, cpu))

    def __enter__(self):
        assert gc.isenabled()
        gc.callbacks.append(self.observe)
        return self

    def __exit__(self, *_):
        gc.callbacks.remove(self.observe)
        assert gc.isenabled()


def sample_latencies(windows, gc_intervals, *, wait_ms=0):
    result = []
    for start, end in windows:
        # Clip to this exact sample, then take the union: a pause before/after
        # this window (or a duplicated interval) must never buy it extra time.
        overlap, previous = 0.0, start
        for lo, hi in sorted(gc_intervals):
            lo, hi = max(start, lo, previous), min(end, hi)
            if hi > lo:
                overlap += hi - lo
                previous = hi
        elapsed = max(0, (end - start) * 1000 - wait_ms)
        gc_ms = overlap * 1000
        result.append(dict(raw_ms=elapsed, gc_ms=gc_ms, net_ms=max(0, elapsed - gc_ms)))
    return result


def latency_summary(samples):
    values = sorted(sample["raw_ms"] for sample in samples)
    net_values = sorted(sample["net_ms"] for sample in samples)
    assert len(values) >= 2
    worst = max(samples, key=lambda sample: sample["raw_ms"])
    # Deterministic lower-rank percentiles, including for small sample sets.
    p95, p99 = int((len(values) - 1) * 0.95), int((len(values) - 1) * 0.99)
    return dict(
        max_ms=values[-1],
        p95_ms=values[p95],
        p99_ms=values[p99],
        net_p95_ms=net_values[p95],
        net_p99_ms=net_values[p99],
        samples=len(values),
        max_net_ms=max(sample["net_ms"] for sample in samples),
        max_sample_gc_ms=max(sample["gc_ms"] for sample in samples),
        worst_raw_sample=worst,
    )


def sample_thread_cpu(windows, cpu, gc_intervals):
    assert len(windows) == len(cpu)
    result = []
    for (start, end), (cpu_start, cpu_end, identity, _) in zip(windows, cpu):
        # thread_time clocks from different threads are incomparable. First
        # require the same thread and wall window, then clip exact CPU endpoints.
        intervals = [
            (lo_cpu, hi_cpu)
            for thread, lo, hi, lo_cpu, hi_cpu in gc_intervals
            if thread == identity and max(start, lo) < min(end, hi)
        ]
        result.extend(sample_latencies([(cpu_start, cpu_end)], intervals))
    return result


def assert_latency_gate(samples):
    summary = latency_summary(samples)
    if len(samples) < 20:
        assert all(sample["net_ms"] < 50 for sample in samples), summary
    assert summary["p95_ms"] < 50, summary
    assert summary["net_p95_ms"] < 50, summary
    assert summary["net_p99_ms"] < 50, summary


async def health_probes(app, stop, windows):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=h.harness.ORIGIN
    ) as http:
        while not stop.is_set():
            for path in ("/healthz", "/readyz"):
                started = time.perf_counter()
                response = await http.get(path)
                windows[path].append((started, time.perf_counter()))
                assert response.status_code == 200, response.text
            await asyncio.sleep(0.005)


async def heartbeat(stop, windows, cpu):
    previous = time.perf_counter()
    thread_cpu, process_cpu = time.thread_time(), time.process_time()
    while not stop.is_set():
        await asyncio.sleep(0.005)
        now = time.perf_counter()
        next_thread, next_process = time.thread_time(), time.process_time()
        windows["stall"].append((previous, now))
        cpu.append(
            (thread_cpu, next_thread, threading.get_ident(), (next_process - process_cpu) * 1000)
        )
        thread_cpu, process_cpu = next_thread, next_process
        previous = now


def test_gc_adjustment_uses_only_overlapping_intervals():
    intervals = [(0, 0.9), (0.98, 1.02), (1.03, 1.06), (1.04, 1.05), (1.09, 1.12), (2, 3)]
    samples = sample_latencies([(1, 1.1), (1.2, 1.21), (1.3, 1.4)], intervals)
    assert [s["gc_ms"] for s in samples] == pytest.approx([60, 0, 0])
    assert [s["net_ms"] for s in samples] == pytest.approx([40, 10, 100])
    with pytest.raises(AssertionError):
        assert_latency_gate(samples)  # Unrelated GC cannot hide the 100ms sample.
    samples = sample_latencies([(1, 1.07)] * 20, [(1.01, 1.04)])
    assert all(s["net_ms"] < 50 for s in samples)
    with pytest.raises(AssertionError):
        assert_latency_gate(samples)  # Raw p95 must still reject repeated 70ms latency.


def test_latency_gate_allows_one_isolated_scheduler_spike():
    samples = [dict(raw_ms=2, gc_ms=0, net_ms=2) for _ in range(398)]
    samples.append(dict(raw_ms=85, gc_ms=0, net_ms=85))
    summary = latency_summary(samples)
    assert summary["max_ms"] == summary["max_net_ms"] == 85
    assert summary["worst_raw_sample"] == samples[-1]
    assert all(summary[key] == 2 for key in ("p95_ms", "p99_ms", "net_p95_ms", "net_p99_ms"))
    assert_latency_gate(samples)


def test_latency_gate_rejects_repeated_stalls_and_small_sample_outliers():
    samples = [dict(raw_ms=2, gc_ms=0, net_ms=2) for _ in range(391)]
    samples.extend(dict(raw_ms=60, gc_ms=0, net_ms=60) for _ in range(8))
    summary = latency_summary(samples)
    assert summary["p95_ms"] == summary["net_p95_ms"] == 2
    assert summary["net_p99_ms"] == 60
    with pytest.raises(AssertionError):
        assert_latency_gate(samples)
    for size in (2, 19):
        tiny = samples[: size - 1] + [dict(raw_ms=85, gc_ms=0, net_ms=85)]
        assert latency_summary(tiny)["net_p99_ms"] == 2
        with pytest.raises(AssertionError):
            assert_latency_gate(tiny)  # Tiny sets retain the per-sample hard limit.


def test_gc_adjusted_gate_rejects_real_60ms_event_loop_block():
    async def scenario():
        stop, windows, cpu = threading.Event(), {"stall": []}, []
        task = asyncio.create_task(heartbeat(stop, windows, cpu))
        await asyncio.sleep(0.02)
        start = time.perf_counter()
        time.sleep(0.06)  # Deliberately regress to the synchronous report-read boundary.
        end = time.perf_counter()
        await asyncio.sleep(0.01)
        stop.set()
        await task
        return windows["stall"], (start, end)

    gc.collect()
    with GCPauses() as pauses:
        windows, blocked = asyncio.run(scenario())
    assert sample_latencies([blocked], pauses.intervals)[0]["net_ms"] >= 60
    with pytest.raises(AssertionError):
        assert_latency_gate(sample_latencies(windows, pauses.intervals, wait_ms=5))


def test_gc_thread_cpu_is_local_to_the_sample_and_cannot_hide_a_60ms_busy_loop():
    async def scenario():
        windows, cpu = [], []
        for collect in (True, False):
            start, cpu_start = time.perf_counter(), time.thread_time()
            if collect:
                gc.collect(2)  # Real callbacks run on this event-loop thread.
            else:
                while time.thread_time() - cpu_start < 0.06:
                    pass
            cpu_end, end = time.thread_time(), time.perf_counter()
            windows.append((start, end))
            cpu.append((cpu_start, cpu_end, threading.get_ident(), 0))
        return windows, cpu

    with GCPauses() as pauses:
        windows, cpu = asyncio.run(scenario())
    samples = sample_thread_cpu(windows, cpu, pauses.thread_intervals)
    assert samples[0]["gc_ms"] > 0
    assert samples[0]["net_ms"] == pytest.approx(samples[0]["raw_ms"] - samples[0]["gc_ms"])
    assert samples[1]["net_ms"] >= 50
    with pytest.raises(AssertionError):
        assert max(sample["net_ms"] for sample in samples) < 50
    other_thread = [
        (thread + 1, lo, hi, c0, c1) for thread, lo, hi, c0, c1 in pauses.thread_intervals
    ]
    other_window = [
        (thread, lo + 60, hi + 60, c0, c1) for thread, lo, hi, c0, c1 in pauses.thread_intervals
    ]
    for unrelated in (other_thread, other_window):
        assert all(sample["gc_ms"] == 0 for sample in sample_thread_cpu(windows, cpu, unrelated))


def synthetic_pdf():
    import pymupdf

    doc = pymupdf.open()
    index = 0
    for page_no in range(1, 15):
        page = doc.new_page(width=1800, height=1600)
        count = 58 if page_no <= 2 else 57
        for position in range(count):
            needle = (
                "KVCacheNeedle Table 2 Section 6 optimization. "
                if page_no == 6 and position == 20
                else ""
            )
            text = (
                f"SEGMENT_{index:04d} page {page_no}. {needle}"
                + "Experiment latency 12ms throughput 32 Q=K*V; verified measurement. " * 5
            )
            page.insert_text(
                (35 + 900 * (position // 29), 35 + 45 * (position % 29)), text, fontsize=4
            )
            index += 1
    assert index == 800
    raw = doc.tobytes()
    doc.close()
    return raw


def context_for(files, env, file, *, owner=h.OWNER, session=None):
    runtime = files[3]
    if owner != h.OWNER:
        session = session or runtime.kb_store.create_session(owner)
    row = h.harness.reserve(env, owner=owner, session=session or files[-1])
    state = runtime.state(owner, row["turn_id"])
    state.allow_new_side_effects = True
    state.connected.set()
    context = SkillContext(runtime.skills, state)
    context.state.references = [
        dict(kind="local_file", fileId=file["fileId"], parseVersion=file["parseVersion"])
    ]
    return context


def mount_health_routes(files, env):
    from research_workbench.app import create_app
    from research_workbench.auth.models import AuthConfig
    from research_workbench.config import WorkbenchConfig

    # Mount the actual host health handlers, not no-op test probes. Lifespans
    # are managed by the existing real-store fixture, without network workers.
    config = WorkbenchConfig(h.harness.ORIGIN, env.kb.data_dir, minimum_free_bytes=0)
    config.artifact_root.mkdir(parents=True, exist_ok=True)
    host = create_app(
        config=config,
        auth_config=AuthConfig(h.harness.ORIGIN, "offline", "offline", bootstrap_github_id=9003),
    )
    host.state.research_worker = SimpleNamespace(ready=lambda: True)
    with env.control.transaction() as db:
        db.execute("INSERT OR REPLACE INTO wb_runtime_meta VALUES('audience','private-workbench')")
    files[0].app.router.routes.extend(
        route for route in host.routes if getattr(route, "path", "") in {"/healthz", "/readyz"}
    )


def published_selection(env):
    from test_research_skill_and_outbox import CONFIG, World, report_data

    from research_workbench.agent_skills import AgentOutboxWorker
    from research_workbench.research import publication

    # Replace this fixture's frozen research rows/DDL with the current empty
    # publication schema, retaining its seeded owners and project bindings.
    with env.control.transaction() as db:
        empty_tables = [
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if row[0].startswith("wb_research_")
            and row[0] not in {"wb_research_meta", "wb_research_studies"}
        ]
        for table in empty_tables:
            db.execute(f'DROP TABLE "{table}"')
    env.research.initialize()
    env.research.configure_execution(CONFIG, 86400)
    job = env.research.enqueue(
        h.OWNER, env.studies[h.OWNER], "Offline mixed selection", idempotency_key=str(uuid4())
    )[0]
    delivery = env.research.claim_delivery()
    prepared, _, action = env.research.prepare_delivery(job["id"], delivery["lease_token"])
    assert action == "reconcile"
    document = report_data(sections=[dict(title="Selection", body="前😀后，可信内容")])
    raw = {
        "json": json.dumps(document, ensure_ascii=False).encode(),
        "html": b"<p>Offline report</p>",
        "pdf": b"%PDF-controlled-offline",
    }
    import hashlib

    manifest = {
        kind: dict(
            sha256=hashlib.sha256(data).hexdigest(),
            bytes=len(data),
            version=1,
            contentType={
                "json": "application/json",
                "html": "text/html; charset=utf-8",
                "pdf": "application/pdf",
            }[kind],
        )
        for kind, data in raw.items()
    }
    snapshot = World.snapshot(SimpleNamespace(now=env.clock), prepared, artifacts=manifest)
    assert env.research.record_snapshot(job["id"], prepared["lease_token"], snapshot)
    assert publication.publish_result(
        env.research, job["id"], prepared["lease_token"], snapshot, raw
    )
    worker = AgentOutboxWorker(env.control, env.kb, env.research, clock=env.clock)
    assert worker.run_once()["acked"] == 1
    with env.control.connection() as db:
        version = db.execute(
            "SELECT report_version FROM wb_research_reports WHERE report_id=?", (job["id"],)
        ).fetchone()[0]
    path = "/sections/0/body"
    return dict(
        id="mixed-private-selection",
        kind="section",
        label="Report selection",
        reportId=job["id"],
        reportVersion=version,
        jsonPointer=path,
        sectionId=path,
        anchor=f"wb-sel:v1?ptr={quote(path, safe='')}&s=1&e=2",
    )


def test_mixed_pdf_and_report_selection_has_no_loop_sql_and_keeps_anchors(files, env, monkeypatch):
    from research_workbench.agent_runtime.reference_contract import ReferenceResolver
    from research_workbench.agent_storage.user_kb_store import UserKBConnectionPool

    mount_health_routes(files, env)
    loop_thread, counts = [None], Counter()
    guard = threading.Lock()
    connect = sqlite3.connect

    class CountedConnection(sqlite3.Connection):
        def execute(self, *args, **kwargs):
            if threading.get_ident() == loop_thread[0]:
                with guard:
                    counts["execute"] += 1
            return super().execute(*args, **kwargs)

    def counted_connect(*args, **kwargs):
        if threading.get_ident() == loop_thread[0]:
            with guard:
                counts["connect"] += 1
        kwargs["factory"] = CountedConnection
        return connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", counted_connect)
    env.kb.pool.close_all()
    env.kb.pool = UserKBConnectionPool(env.kb.data_dir, revocation_dir=env.kb.revocation_dir)
    full.project_with_switches(files, env, True)
    chip = published_selection(env)
    file = h.ready(files, text=synthetic_pdf(), filename="mixed-14-pages.pdf")
    document = ReferenceResolver._document
    reads = []

    def slow_document(self, report):
        if loop_thread[0] is not None:
            reads.append(threading.get_ident())
        time.sleep(0.06)  # A report read must not hold up the event loop.
        return document(self, report)

    monkeypatch.setattr(ReferenceResolver, "_document", slow_document)
    chosen_nodes, sent = [], []

    def provider(request):
        sent.append(request.content)
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        selection = data["evidence"]["selectedContent"]["items"][0]
        assert selection["target"] == {
            key: chip[key] for key in ("reportId", "reportVersion", "anchor")
        }
        assert selection["excerpt"] == "😀"
        report_sources = selection["citationSourceIds"]
        chosen_nodes.extend(report_sources)
        selected = data["evidence"]["selectedFiles"][0]
        segment = next(s for s in selected["segments"] if "KVCacheNeedle" in s[4])
        assert full.wire_position(selected, segment[1])["page"] == 6
        return full.response(
            json.dumps(
                dict(
                    paragraphs=[
                        dict(text="Report selection.", sources=report_sources),
                        dict(text="PDF page six.", sources=[segment[0]]),
                    ]
                )
            )
        )

    client = full.model(files, provider)
    stop, stall_cpu = threading.Event(), []
    windows = {"/healthz": [], "/readyz": [], "stall": []}

    async def start():
        loop_thread[0] = threading.get_ident()
        task = asyncio.gather(
            health_probes(files[0].app, stop, windows), heartbeat(stop, windows, stall_cpu)
        )
        await asyncio.sleep(0.01)
        return task

    assert files[0].get("/healthz").status_code == 200
    assert files[0].get("/readyz").status_code == 200
    gc.collect()
    with GCPauses() as pauses:
        task = files[0].portal.call(start)
        try:
            created = files[0].post(
                f"/api/agent/sessions/{files[-1]}/turns",
                json=dict(
                    message="Explain KVCacheNeedle on page 6 and the report selection.",
                    references=[
                        dict(
                            id=file["fileId"],
                            kind="local_file",
                            fileId=file["fileId"],
                            label=file["filename"],
                        ),
                        chip,
                    ],
                ),
                headers={"Idempotency-Key": str(uuid4())},
            )
            assert created.status_code == 201, created.text
            turn = created.json()
            events = files[0].get(turn["eventsUrl"])
        finally:
            stop.set()

            async def drain():
                await task

            files[0].portal.call(drain)
            loop_thread[0] = None
            files[0].portal.call(client.aclose)
    status = files[0].get("/api/agent/turns/" + turn["turnId"]).json()
    assert status["state"] == "completed", events.text
    assert len(sent) == 1 and len(sent[0]) <= 124928 and len(windows["stall"]) > 10
    history = files[0].get("/api/agent/sessions/" + files[-1]).json()["messages"]
    answer = next(m for m in history if m["turnId"] == turn["turnId"] and m["role"] == "assistant")
    question = next(m for m in history if m["turnId"] == turn["turnId"] and m["role"] == "user")
    reference = next(c for c in question["references"] if c["kind"] == "section")
    assert (
        reference["anchor"] == chip["anchor"]
        and reference["reportVersion"] == chip["reportVersion"]
    )
    report_citations = answer["paragraphs"][0]["citations"]
    with env.kb.connection(h.OWNER) as db:
        for citation in report_citations:
            row = db.execute(
                "SELECT source_id FROM kb_nodes WHERE node_id=?", (citation["resourceId"],)
            ).fetchone()
            assert row[0] == chip["reportId"]
    assert len(report_citations) == len(chosen_nodes)
    pdf = answer["paragraphs"][1]["citations"][0]
    assert pdf["fileId"] == file["fileId"] and pdf["parseVersion"] == file["parseVersion"]
    assert pdf["location"]["page"] == 6 and pdf["locationId"]
    metrics = dict(
        loop_connect=counts["connect"],
        loop_execute=counts["execute"],
        max_stall_process_cpu_ms=max(row[3] for row in stall_cpu),
        gc_max_ms=max(((hi - lo) * 1000 for lo, hi in pauses.intervals), default=0),
        gc_enabled_during_qa=gc.isenabled(),
        model_calls=0,
    )
    samples = {
        path: sample_latencies(values, pauses.intervals, wait_ms=5 if path == "stall" else 0)
        for path, values in windows.items()
    }
    metrics.update({path: latency_summary(values) for path, values in samples.items()})
    cpu_samples = sample_thread_cpu(windows["stall"], stall_cpu, pauses.thread_intervals)
    metrics["max_stall_thread_cpu_ms"] = max(sample["raw_ms"] for sample in cpu_samples)
    metrics["max_stall_net_thread_cpu_ms"] = max(sample["net_ms"] for sample in cpu_samples)
    metrics["worst_thread_cpu_sample"] = max(cpu_samples, key=lambda sample: sample["raw_ms"])
    metrics["max_stall_ms"] = metrics["stall"]["max_ms"]
    print("MIXED_METRICS=" + json.dumps(metrics, sort_keys=True))
    assert counts["connect"] == counts["execute"] == 0, metrics
    assert reads and all(thread != files[0].portal.call(threading.get_ident) for thread in reads)
    for values in samples.values():
        assert_latency_gate(values)
    assert metrics["max_stall_net_thread_cpu_ms"] < 50, metrics


@pytest.mark.parametrize(
    "change,code",
    [
        ("revoke", "stream_resume_unavailable"),
        ("delete", "stream_resume_unavailable"),
        ("version", "version_conflict"),
    ],
)
def test_mixed_selection_rechecks_report_after_preflight(files, env, change, code):
    full.project_with_switches(files, env, True)
    chip = published_selection(env)
    file = h.ready(files, text=synthetic_pdf(), filename="mixed-revocation.pdf")
    sent, preflighted = [], []
    client = full.model(
        files, lambda request: sent.append(request) or full.response("MUST_NOT_SEND")
    )
    preflight = files[3].answer_generator.preflight

    async def revoke_after_preflight(*, context, query):
        await preflight(context=context, query=query)
        preflighted.append(True)

        def change_report(worker, snapshot):
            with worker.control_store.transaction() as db:
                if change == "revoke":
                    db.execute(
                        "UPDATE wb_project_settings SET use_reports=0 WHERE study_id=?",
                        (env.studies[h.OWNER],),
                    )
                elif change == "delete":
                    db.execute(
                        "UPDATE wb_research_reports SET delete_requested_at=? WHERE report_id=?",
                        (env.clock(), chip["reportId"]),
                    )
                else:
                    db.execute(
                        "UPDATE wb_research_reports SET report_version='changed' WHERE report_id=?",
                        (chip["reportId"],),
                    )

        await context_work(files[3], context.state, change_report, content=False)

    files[3].answer_generator.preflight = revoke_after_preflight
    try:
        events, status, messages = full.ask(files, [file], extra_references=[chip], tool=None)
        assert preflighted and status["state"] == "failed", events.text
        assert status["errorCode"] == code
        assert not sent and not messages
    finally:
        files[0].portal.call(client.aclose)


def test_readyz_busy_grace_expires_and_never_covers_invalid_role(files, env, monkeypatch):
    import importlib

    app_module = importlib.import_module("research_workbench.app")
    mount_health_routes(files, env)
    assert files[0].get("/readyz").status_code == 200

    def busy(*args, **kwargs):
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", busy)
        assert files[0].get("/readyz").status_code == 200
        now = app_module.monotonic()
        patch.setattr(app_module, "monotonic", lambda: now + 2)
        assert files[0].get("/readyz").status_code == 503

    with env.control.transaction() as db:
        db.execute("UPDATE wb_runtime_meta SET value='invalid' WHERE key='audience'")
    assert files[0].get("/readyz").status_code == 503
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", busy)
        assert files[0].get("/readyz").status_code == 503


def test_800_segment_pdf_real_asgi_budget_and_liveness(files, env, monkeypatch):
    mount_health_routes(files, env)
    counts, gate_counts = Counter(), Counter()
    guard, phase = threading.Lock(), threading.local()
    loop_thread = [None]
    connect = sqlite3.connect

    class CountedConnection(sqlite3.Connection):
        def execute(self, *args, **kwargs):
            with guard:
                counts["execute"] += 1
                if threading.get_ident() == loop_thread[0]:
                    counts["loop_execute"] += 1
                if getattr(phase, "batch", False):
                    gate_counts["execute"] += 1
            return super().execute(*args, **kwargs)

    def counted_connect(*args, **kwargs):
        with guard:
            counts["connect"] += 1
            if threading.get_ident() == loop_thread[0]:
                counts["loop_connect"] += 1
            if getattr(phase, "batch", False):
                gate_counts["connect"] += 1
        kwargs["factory"] = CountedConnection
        return connect(*args, **kwargs)

    batch = AgentRuntimeService.validate_citations
    single = AgentRuntimeService.validate_citation

    def counted_batch(self, *args, **kwargs):
        with guard:
            counts["batch"] += 1
        phase.batch = True
        try:
            return batch(self, *args, **kwargs)
        finally:
            phase.batch = False

    def counted_single(self, *args, **kwargs):
        with guard:
            counts["single"] += 1
        return single(self, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", counted_connect)
    # Install counting handles BEFORE ingestion, then clear setup counters.
    # Keep the normal warmed owner pool during QA, as in the baseline; replacing
    # it after upload would introduce an artificial cold DB open on the loop.
    from research_workbench.agent_storage.user_kb_store import UserKBConnectionPool

    env.kb.pool.close_all()
    env.kb.pool = UserKBConnectionPool(env.kb.data_dir, revocation_dir=env.kb.revocation_dir)
    monkeypatch.setattr(AgentRuntimeService, "validate_citations", counted_batch)
    monkeypatch.setattr(AgentRuntimeService, "validate_citation", counted_single)
    file = h.ready(files, text=synthetic_pdf(), filename="synthetic-14-pages.pdf")
    with env.kb.connection(h.OWNER) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM local_file_locations WHERE file_id=?", (file["fileId"],)
            ).fetchone()[0]
            == 800
        )
    assert file["coverage"]["totalPages"] == 14
    sent = []

    def provider(request):
        sent.append(request.content)
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        selected = data["evidence"]["selectedFiles"][0]
        assert selected["selection"]["mode"] == "relevance"
        assert selected["selection"]["totalSegments"] == 800
        assert 0 < len(selected["segments"]) < 800
        chosen = next(row for row in selected["segments"] if "KVCacheNeedle" in row[4])
        assert full.wire_position(selected, chosen[1])["page"] == 6
        return full.response(
            json.dumps(
                dict(
                    paragraphs=[dict(text="The measured result is on page 6.", sources=[chosen[0]])]
                )
            )
        )

    client = full.model(files, provider)
    # Establish host readiness before timing concurrent question/health traffic.
    assert files[0].get("/healthz").status_code == 200
    assert files[0].get("/readyz").status_code == 200
    # Exclude upload/parser and earlier fixture GC debt from this QA benchmark.
    # Automatic collection remains enabled throughout the measured request.
    gc.collect()
    assert gc.isenabled()
    counts.clear()
    gate_counts.clear()
    windows = {"/healthz": [], "/readyz": [], "stall": []}
    stall_cpu = []
    stop = threading.Event()

    async def start_probes():
        loop_thread[0] = threading.get_ident()
        task = asyncio.gather(
            health_probes(files[0].app, stop, windows), heartbeat(stop, windows, stall_cpu)
        )
        await asyncio.sleep(0.01)
        return task

    with GCPauses() as pauses:
        task = files[0].portal.call(start_probes)
        started = time.perf_counter()
        try:
            created = files[0].post(
                f"/api/agent/sessions/{files[-1]}/turns",
                json=dict(
                    message="Explain KVCacheNeedle in Table 2 on page 6.",
                    references=[
                        dict(
                            id=file["fileId"],
                            kind="local_file",
                            fileId=file["fileId"],
                            label=file["filename"],
                        )
                    ],
                ),
                headers={"Idempotency-Key": str(uuid4())},
            )
            assert created.status_code == 201, created.text
            turn = created.json()
            events = files[0].get(turn["eventsUrl"])
            elapsed = time.perf_counter() - started
        finally:
            stop.set()

            async def drain():
                await task

            files[0].portal.call(drain)
            files[0].portal.call(client.aclose)
    # Stop liveness/counter sampling at SSE completion, before unrelated history
    # and status UI reads. The baseline report also includes those extra reads.
    measured_counts, measured_gate_counts = dict(counts), dict(gate_counts)
    status = files[0].get("/api/agent/turns/" + turn["turnId"]).json()
    messages = [
        m
        for m in files[0].get("/api/agent/sessions/" + files[-1]).json()["messages"]
        if m["turnId"] == turn["turnId"] and m["role"] == "assistant"
    ]
    assert status["state"] == "completed", events.text
    citation = messages[0]["paragraphs"][0]["citations"][0]
    assert citation["fileId"] == file["fileId"] and citation["parseVersion"] == file["parseVersion"]
    assert citation["location"]["page"] == 6 and citation["locationId"]
    assert len(sent) == 1 and len(sent[0]) <= 124928
    metrics = dict(
        measured_counts,
        batch_sqlite=measured_gate_counts,
        elapsed_seconds=elapsed,
        input_bytes=len(sent[0]),
        model_calls=0,
        gc_enabled_during_qa=gc.isenabled(),
        loop_connect=measured_counts.get("loop_connect", 0),
        loop_execute=measured_counts.get("loop_execute", 0),
    )
    selection = json.loads(json.loads(sent[0])["messages"][-1]["content"])["evidence"][
        "selectedFiles"
    ][0]["selection"]
    metrics.update(
        pdf_bytes=file["byteLength"],
        selected_segments=selection["selectedSegments"],
        total_segments=selection["totalSegments"],
        covered_pages=selection["coveredPages"],
    )
    samples = {
        path: sample_latencies(values, pauses.intervals, wait_ms=5 if path == "stall" else 0)
        for path, values in windows.items()
    }
    metrics.update({path: latency_summary(values) for path, values in samples.items()})
    cpu_samples = sample_thread_cpu(windows["stall"], stall_cpu, pauses.thread_intervals)
    metrics["max_stall_thread_cpu_ms"] = max(sample["raw_ms"] for sample in cpu_samples)
    metrics["max_stall_net_thread_cpu_ms"] = max(sample["net_ms"] for sample in cpu_samples)
    metrics["worst_thread_cpu_sample"] = max(cpu_samples, key=lambda sample: sample["raw_ms"])
    metrics["max_stall_process_cpu_ms"] = max(row[3] for row in stall_cpu)
    metrics["gc_max_ms"] = max(((hi - lo) * 1000 for lo, hi in pauses.intervals), default=0)
    print("P0_METRICS=" + json.dumps(metrics, sort_keys=True))
    assert measured_counts["single"] == 1 and measured_counts["batch"] == 2
    assert measured_counts.get("loop_connect", 0) == 0
    assert measured_counts.get("loop_execute", 0) == 0
    assert measured_gate_counts["connect"] <= 4
    # Total includes continuous readiness SQL and lease/replay gates, independent
    # of segment count; the document validation itself must use <= 4 connects.
    assert measured_counts["connect"] < 1200 and measured_counts["execute"] < 20000
    for values in samples.values():
        assert_latency_gate(values)
    assert metrics["max_stall_net_thread_cpu_ms"] < 50, metrics


@pytest.mark.parametrize(
    "change,code",
    [
        ("unbind", "file_scope_unavailable"),
        ("delete", "source_deleted"),
        ("version", "version_conflict"),
        ("revision", "version_conflict"),
    ],
)
def test_after_preflight_live_changes_block_transport(files, change, code, monkeypatch):
    file = h.ready(files)
    sent = []
    client = full.model(files, lambda request: sent.append(request) or full.response("unexpected"))
    admission = answer_llm.authorize_answer_send

    def changed(service, state, call_id):
        with service.kb_store.transaction(h.OWNER) as db:
            if change == "unbind":
                db.execute("DELETE FROM local_file_bindings WHERE file_id=?", (file["fileId"],))
            elif change == "delete":
                db.execute("UPDATE local_files SET deleted_at=1 WHERE file_id=?", (file["fileId"],))
            elif change == "version":
                db.execute(
                    "UPDATE local_files SET parse_version='new-version' WHERE file_id=?",
                    (file["fileId"],),
                )
            else:
                db.execute(
                    "UPDATE local_files SET sha256=? WHERE file_id=?", ("a" * 64, file["fileId"])
                )
        return admission(service, state, call_id)

    monkeypatch.setattr(answer_llm, "authorize_answer_send", changed)
    try:
        events, status, messages = full.ask(files, [file], tool=None)
        assert status["state"] == "failed", events.text
        assert status["errorCode"] == code
        assert not sent and not messages
    finally:
        files[0].portal.call(client.aclose)


def test_cross_owner_and_session_scope_rejected(files, env):
    file = h.ready(files)
    for owner, code in [(h.OTHER, "not_found"), (h.OWNER, "file_scope_unavailable")]:
        session = env.kb.create_session(owner)
        context = context_for(files, env, file, owner=owner, session=session)
        with pytest.raises(AgentRuntimeError) as error:
            selected_context(files[3], context.state)
        assert error.value.code == code
        assert error.value.status_code == (404 if owner == h.OTHER else 403)


def test_deletion_between_scope_check_and_context_read_is_gone(files, env, monkeypatch):
    from research_workbench.local_files import full_context

    file = h.ready(files)
    context = context_for(files, env, file)
    verify = full_context.verify_selected_versions

    def delete_after_check(db, control, state):
        verify(db, control, state)
        with env.kb.transaction(h.OWNER) as writer:
            writer.execute("UPDATE local_files SET deleted_at=1 WHERE file_id=?", (file["fileId"],))

    monkeypatch.setattr(full_context, "verify_selected_versions", delete_after_check)
    with pytest.raises(AgentRuntimeError) as error:
        full_context.selected_context(files[3], context.state)
    assert error.value.code == "source_deleted" and error.value.status_code == 410


def test_impossible_question_budget_rejected_before_citation_io(files, env, monkeypatch):
    file = h.ready(files)
    context = context_for(files, env, file)
    context.state.full_file_context = selected_context(files[3], context.state)
    calls = []
    client = full.model(files, lambda request: calls.append(request), max_request_bytes=4096)
    monkeypatch.setattr(
        AgentRuntimeService,
        "validate_citations",
        lambda *args, **kwargs: pytest.fail("budget must be checked first"),
    )
    started = time.perf_counter()
    try:
        with pytest.raises(AgentRuntimeError) as error:
            request_messages(
                client,
                context,
                "uncroppable question " * 1000,
                SimpleNamespace(data={}, citations=()),
            )
        assert (time.perf_counter() - started) * 1000 < 50
        assert error.value.code == "local_file_context_too_large" and not calls
        assert SAFE_ERROR_MESSAGES[error.value.code].startswith("所选内容超出本轮可处理范围")
    finally:
        files[0].portal.call(client.aclose)


def test_small_markdown_keeps_all_three_anchors(files):
    file = h.ready(
        files,
        filename="small.md",
        text="\n\n".join(f"Anchor {i}. " + "Local exact quotation. " * 22 for i in range(3)),
    )
    seen = []

    def provider(request):
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        chosen = data["evidence"]["selectedFiles"][0]
        assert "selection" not in chosen and len(chosen["segments"]) == 3
        seen.extend(chosen["segments"])
        return full.response(
            json.dumps(
                dict(paragraphs=[dict(text="All three anchors.", sources=[s[0] for s in seen])])
            )
        )

    client = full.model(files, provider)
    try:
        events, status, messages = full.ask(files, [file], tool=None)
        assert status["state"] == "completed", events.text
        citations = messages[0]["paragraphs"][0]["citations"]
        assert len(citations) == 3
        with files[1].kb.connection(h.OWNER) as db:
            expected = db.execute(
                "SELECT node_id,text,location_id FROM local_file_locations_read WHERE file_id=? ORDER BY ordinal",
                (file["fileId"],),
            ).fetchall()
        assert [s[4] for s in seen] == [r["text"] for r in expected]
        assert [c["locationId"] for c in citations] == [r["location_id"] for r in expected]
    finally:
        files[0].portal.call(client.aclose)


def test_impossible_question_http_rejects_before_reservation(files, env):
    file = h.ready(files)
    sent = []
    client = full.model(files, lambda request: sent.append(request), max_request_bytes=4096)
    try:
        result = files[0].post(
            f"/api/agent/sessions/{files[-1]}/turns",
            json=dict(
                message="Uncroppable question " * 1000,
                references=[
                    dict(
                        id=file["fileId"],
                        kind="local_file",
                        fileId=file["fileId"],
                        label=file["filename"],
                    )
                ],
            ),
            headers={"Idempotency-Key": str(uuid4())},
        )
        assert result.status_code == 413
        assert (
            result.json()["detail"]["message"]
            == SAFE_ERROR_MESSAGES["local_file_context_too_large"]
        )
        with env.control.connection() as db:
            assert db.execute("SELECT count(*) FROM wb_agent_calls").fetchone()[0] == 0
            assert db.execute("SELECT count(*) FROM wb_agent_usage_ledger").fetchone()[0] == 0
        assert not sent
    finally:
        files[0].portal.call(client.aclose)


def test_project_scope_revocation_rejected(files, env):
    file = h.ready(files)
    with env.kb.transaction(h.OWNER) as db:
        db.execute(
            "UPDATE agent_sessions SET study_id=? WHERE session_id=?",
            (env.studies[h.OWNER], files[-1]),
        )
        db.execute(
            "UPDATE local_file_bindings SET scope='study',target_id=? WHERE file_id=?",
            (env.studies[h.OWNER], file["fileId"]),
        )
    context = context_for(files, env, file)
    selected_context(files[3], context.state)
    with env.control.transaction() as db:
        db.execute("DELETE FROM wb_research_studies WHERE id=?", (env.studies[h.OWNER],))
    with pytest.raises(AgentRuntimeError) as error:
        files[3].validate_citations(context.state, [])
    assert error.value.code == "file_scope_unavailable" and error.value.status_code == 403


@pytest.mark.parametrize("query", ["p6 Table", "page 6 Section", "第6页", "缓存压缩方法"])
def test_lexical_page_neighbors_and_deterministic_selection(query):
    from research_workbench.local_files.context_selection import ranked_segments

    document = dict(
        segments=[
            dict(
                text=(
                    "缓存压缩方法 KV cache Table Section"
                    if page == 6 and part == 1
                    else "Background introduction"
                ),
                location=dict(page=page),
            )
            for page in range(1, 15)
            for part in range(3)
        ]
    )
    state = SimpleNamespace(thread_cancel_event=threading.Event())
    ranked, mode = ranked_segments([document], query, state)
    assert (ranked, mode) == ranked_segments([document], query, state)
    assert mode == "relevance" and ranked[0] == (0, 15 if query == "第6页" else 16)
    assert (0, 15) in ranked[:24] and (0, 17) in ranked[:24]
    assert len(set(ranked)) == 42


@pytest.mark.parametrize("query", ["总结全文", "unmatched jargon xyzzy"])
def test_representative_selection_covers_multiple_files_and_pages(query):
    from research_workbench.local_files.context_selection import excerpt_files, ranked_segments

    files = [
        dict(
            fileId=str(fi),
            segments=[
                dict(text="Abstract and background", location=dict(page=page))
                for page in range(1, 15)
            ],
        )
        for fi in range(2)
    ]
    ranked, mode = ranked_segments(
        files, query, SimpleNamespace(thread_cancel_event=threading.Event())
    )
    chosen = excerpt_files(files, ranked[:10], mode)
    assert mode == "representative" and len(chosen) == 2
    assert sum(len(file["segments"]) for file in chosen) == 10
    assert (
        len({segment["location"]["page"] for file in chosen for segment in file["segments"]}) >= 5
    )
    assert all(file["selection"]["totalSegments"] == 14 for file in chosen)


def test_read_caps_reserve_evidence_for_each_selected_file(files, env, monkeypatch):
    from research_workbench.local_files import full_context

    text = "\n\n".join(f"Part {index}. " + "Local evidence. " * 20 for index in range(4))
    first = h.ready(files, text=text, filename="first.md")
    second = h.ready(files, text=text.replace("Local", "Other"), filename="second.md")
    context = context_for(files, env, first)
    context.state.references.append(
        dict(kind="local_file", fileId=second["fileId"], parseVersion=second["parseVersion"])
    )
    monkeypatch.setattr(full_context, "MAX_CONTEXT_SEGMENTS", 4)
    monkeypatch.setattr(full_context, "MAX_CONTEXT_TEXT_BYTES", len(text.encode()))
    selected = selected_context(files[3], context.state)
    assert [file["fileId"] for file in selected] == [first["fileId"], second["fileId"]]
    assert [len(file["segments"]) for file in selected] == [2, 2]
    assert all(file["contextStats"]["totalSegments"] == 4 for file in selected)
    assert sum(
        len(segment["text"].encode()) for file in selected for segment in file["segments"]
    ) <= len(text.encode())


def test_context_thread_cancellation_closes_handles_and_releases_slot(files):
    entered, released = threading.Event(), threading.Event()
    runtime = files[3]
    state = SimpleNamespace(
        thread_cancel_event=threading.Event(),
        source_ids=set(),
        excerpt_source_ids=set(),
        retained_source_ids=set(),
    )

    def work(service, snapshot):
        try:
            with service.kb_store.connection(h.OWNER):
                entered.set()
                assert snapshot.thread_cancel_event.wait(2)
        finally:
            released.set()

    async def scenario():
        task = asyncio.create_task(context_work(runtime, state, work))
        while not entered.is_set():
            await asyncio.sleep(0.001)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert released.is_set() and runtime._context_slots._value == 2

    files[0].portal.call(scenario)


def test_context_thread_releases_service_without_waiting_for_gc(files):
    import weakref

    from research_workbench.agent_runtime.sse import TurnRuntimeState

    state = TurnRuntimeState("temporary", h.OWNER, files[-1], 0)

    async def scenario():
        reference = await context_work(
            files[3], state, lambda worker, snapshot: weakref.ref(worker)
        )
        assert reference() is None

    files[0].portal.call(scenario)


def test_cancel_during_call_preparation_keeps_call_provably_unsent(files, monkeypatch):
    from research_workbench.agent_runtime.ledger import AgentLedgerManager

    file = h.ready(files)
    entered, release = threading.Event(), threading.Event()
    prepare = AgentLedgerManager.prepare_call
    sent = []

    def paused(self, *args, **kwargs):
        call = prepare(self, *args, **kwargs)
        entered.set()
        assert release.wait(5)
        return call

    monkeypatch.setattr(AgentLedgerManager, "prepare_call", paused)
    client = full.model(files, lambda request: sent.append(request) or full.response("unexpected"))

    async def cancel_when_prepared():
        async with asyncio.timeout(10):
            while not entered.is_set():
                await asyncio.sleep(0.005)
        state = next(state for state in files[3].states.values() if not state.terminal)
        state.task.cancel()
        release.set()

    async def start():
        return asyncio.create_task(cancel_when_prepared())

    task = files[0].portal.call(start)
    try:
        events, status, messages = full.ask(files, [file], tool=None)
        assert status["state"] == "cancelled", events.text
        assert not sent and not messages
        with files[3].control_store.connection() as db:
            assert [
                row[0]
                for row in db.execute(
                    "SELECT state FROM wb_agent_calls WHERE turn_id=?", (status["turnId"],)
                )
            ] == ["not_started"]
        assert status["settlementState"] == "settled"
    finally:
        release.set()

        async def drain():
            await task

        files[0].portal.call(drain)
        files[0].portal.call(client.aclose)


def test_preflight_selection_is_reused_across_worker_snapshots(files, monkeypatch):
    from research_workbench.local_files import context_selection

    file = h.ready(
        files,
        text="\n\n".join(
            f"Position {i}. " + "Exact selected context and method details. " * 12
            for i in range(80)
        ),
    )
    ranked = context_selection.ranked_segments
    calls = []

    def counted(*args):
        calls.append(1)
        return ranked(*args)

    monkeypatch.setattr(context_selection, "ranked_segments", counted)

    def provider(request):
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        return full.response(
            json.dumps(
                dict(
                    paragraphs=[
                        dict(text="An exact selected excerpt.", sources=[full.first_source(data)])
                    ]
                )
            )
        )

    client = full.model(files, provider, max_request_bytes=12000)
    try:
        events, status, messages = full.ask(files, [file], tool=None)
        assert status["state"] == "completed", events.text
        assert calls == [1]
        assert messages[0]["paragraphs"][0]["citations"]
    finally:
        files[0].portal.call(client.aclose)


def test_large_file_selection_reserves_recent_conversation_before_validation(files):
    file = h.ready(
        files,
        text="\n\n".join(
            f"Position {i}. " + "Exact method details and measurements. " * 12 for i in range(80)
        ),
    )
    sent = []

    def provider(request):
        payload = json.loads(request.content)
        sent.append(payload)
        assert len(request.content) <= 12000
        data = json.loads(payload["messages"][-1]["content"])
        return full.response(
            json.dumps(
                dict(
                    paragraphs=[
                        dict(
                            text="A previous method explanation.", sources=[full.first_source(data)]
                        )
                    ]
                )
            )
        )

    client = full.model(files, provider, max_request_bytes=12000)
    try:
        for query in (
            "Explain the earlier method details.",
            "How do these details relate to our earlier discussion?",
        ):
            events, status, messages = full.ask(files, [file], query, tool=None)
            assert status["state"] == "completed", events.text
        assert [message["role"] for message in sent[1]["messages"]] == [
            "system",
            "user",
            "assistant",
            "user",
        ]
        assert sent[1]["messages"][1]["content"] == "Explain the earlier method details."
        first = json.loads(sent[0]["messages"][-1]["content"])["evidence"]["selectedFiles"][0]
        second = json.loads(sent[1]["messages"][-1]["content"])["evidence"]["selectedFiles"][0]
        assert len(second["segments"]) < len(first["segments"])
        with files[1].kb.connection(h.OWNER) as db:
            metadata = files[3].journal.metadata(db, status["turnId"])["answerContext"]
        assert metadata["historyReservedBytes"] == 3000 and metadata["historyMessages"] == 2
        assert messages[0]["paragraphs"][0]["citations"]
    finally:
        files[0].portal.call(client.aclose)
