"""Real pinned workflow, worker, artifacts and durable budget journal; HTTP is frozen."""

import importlib.util
import io
import json
import shutil
from contextlib import contextmanager
from html import escape
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep, time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from frozen_research_http import PAPER_ID, PR_ID, FrozenResearchHTTP
from pypdf import PdfReader
from research_execution import app as application
from research_execution import producer
from research_execution.budget_recovery import PREFIX
from research_execution.protocol import GENERATION_CONFIG, request_digest
from research_execution.storage import STAGES, EngineStore
from sage_vllm_daily.topics import query as upstream_query

TOKEN = "controlled-quality-integration-token-32bytes"
HEADERS = {"Authorization": "Bearer " + TOKEN}
BASE = "/internal/v1/executions/"


def payload(text="Prefill Decode KV cache", *, config=GENERATION_CONFIG):
    body = {
        "protocolVersion": 1,
        "query": text,
        "days": 30,
        "generationConfig": config,
        "expiresAt": int(time()) + 3600,
    }
    return {**body, "requestDigest": request_digest(body)}


def finished(client, identity):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        row = client.get(BASE + identity, headers=HEADERS).json()
        if row["status"] in {"complete", "failed", "cancelled"}:
            return row
        sleep(0.01)
    pytest.fail("controlled real workflow did not finish")


@pytest.fixture
def replay(tmp_path, monkeypatch):
    monkeypatch.setenv("RESEARCH_MODEL_BACKEND", "opencode-go")
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "controlled-never-paid")
    monkeypatch.setenv("GITHUB_TOKEN", "")
    font = next(
        (
            path
            for path in (
                Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
                Path("/usr/share/fonts/truetype/arphic/uming.ttc"),
                Path("/mnt/c/Windows/Fonts/simhei.ttf"),
            )
            if path.is_file()
        ),
        None,
    )
    assert font is not None, "Install a CJK TrueType font for full PDF text verification"
    monkeypatch.setenv("TOPIC_PDF_FONT", str(font))
    monkeypatch.setattr(upstream_query, "MINIMUM_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(upstream_query, "_last_arxiv_request", 0)

    @contextmanager
    def run(fixture, *, after_external=None, on_budget=None):
        callbacks, stages = [], []
        real_progress = EngineStore.progress

        def progress(store, identity, stage):
            real_progress(store, identity, stage)
            stages.append((stage, store.get(identity)["stage"]))

        def http(transport, request):
            if request.url.host == "127.0.0.1" and request.url.path.startswith(
                "/internal/site-budget/"
            ):
                action = request.url.path.rsplit("/", 1)[1]
                value = json.loads(request.content)
                callbacks.append((action, value))
                if on_budget:
                    on_budget(action)
                return httpx.Response(200, json={})
            # Every model send must already have both durable and website fences.
            if request.url.host == "opencode.ai":
                assert callbacks[-1][0] == "sent"
                with app.state.engine_store.connection() as db:
                    intent = json.loads(
                        db.execute(
                            "SELECT value FROM engine_meta WHERE key=?",
                            (PREFIX + callbacks[-1][1]["identity"],),
                        ).fetchone()[0]
                    )
                assert intent["phase"] == "sent_unknown"
            response = fixture.external(request)
            if after_external:
                after_external(fixture.events[-1])
            return response

        monkeypatch.setattr(EngineStore, "progress", progress)
        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", http)
        app = application.create_app(
            data_dir=tmp_path / "engine", token=TOKEN, minimum_free_bytes=0
        )
        with TestClient(app) as client:
            yield SimpleNamespace(client=client, app=app, callbacks=callbacks, stages=stages)

    return run


def assert_metered(env, report, fixture):
    count = len(fixture.model_calls)
    assert 0 < count == report["researchProcess"]["model_attempts"] <= 10
    assert [action for action, _ in env.callbacks] == ["reserve", "sent", "settle"] * count
    ids = [value["identity"] for action, value in env.callbacks if action == "reserve"]
    assert len(set(ids)) == count
    for offset in range(0, len(env.callbacks), 3):
        reserve, sent, settle = [value for _, value in env.callbacks[offset : offset + 3]]
        assert reserve["identity"] == sent["identity"] == settle["identity"]
        assert settle == {
            "identity": reserve["identity"],
            "tokens": 30,
            "cost_nusd": 10000,
            "not_sent": False,
        }
    with env.app.state.engine_store.connection() as db:
        intents = [
            json.loads(row[0])
            for row in db.execute("SELECT value FROM engine_meta WHERE key LIKE ?", (PREFIX + "%",))
        ]
    assert len(intents) == count and all(row["phase"] == "settled" for row in intents)
    assert all(stage in STAGES for _, stage in env.stages if stage is not None)


def test_reviewed_wheel_verifies_and_covers_every_stage_a_module():
    assert producer.verify_producer()["commit"] == "7463944f8cb4f845ef70efeb6ce7c78c9485128b"
    lock = json.loads(Path(producer.__file__).with_name("producer-lock.json").read_text())
    assert {
        "topics/" + name + ".py"
        for name in (
            "quality",
            "query_plan",
            "evidence_reading",
            "research_synthesis",
            "report_title",
            "model_budget",
            "query",
            "verification",
            "reports",
            "pdf",
            "api",
        )
    } <= lock["files"].keys()


@pytest.mark.parametrize("change", ["one_byte", "undeclared_module"])
def test_modified_producer_is_rejected(tmp_path, monkeypatch, change):
    root = Path(importlib.util.find_spec("sage_vllm_daily").origin).parent
    copied = tmp_path / "sage_vllm_daily"
    shutil.copytree(root, copied, ignore=shutil.ignore_patterns("__pycache__"))
    if change == "one_byte":
        path = copied / "topics/quality.py"
        data = bytearray(path.read_bytes())
        data[0] ^= 1
        path.write_bytes(data)
    else:
        (copied / "topics/unreviewed.py").write_bytes(b"")
    real_find = producer.importlib.util.find_spec
    monkeypatch.setattr(
        producer.importlib.util,
        "find_spec",
        lambda name: SimpleNamespace(origin=str(copied / "__init__.py"))
        if name == "sage_vllm_daily"
        else real_find(name),
    )
    with pytest.raises(ValueError, match="producer"):
        producer.verify_producer()


def test_zero_papers_and_indirect_pr_keeps_limited_body_after_full_engine(replay):
    fixture = FrozenResearchHTTP(no_papers=True, related_only=True)
    with replay(fixture) as env:
        identity = str(uuid4())
        assert env.client.put(BASE + identity, json=payload(), headers=HEADERS).status_code == 202
        assert finished(env.client, identity)["status"] == "complete"
        report = env.client.get(BASE + identity + "/artifacts/json", headers=HEADERS).json()
        assert report["papers"] == [] and len(report["pullRequests"]) == 1
        assert report["quality"]["status"] == "limited"
        assert report["synthesisStatus"] == "generated"
        assert report["quality"]["bodyProduced"] is True
        assert report["needsReview"]
        assert report["review"]["status"] != "approved"
        assert all(PAPER_ID not in row["sourceIds"] for row in report["sections"])
        assert report["prCoverage"]["related"] == 1 and report["prCoverage"]["direct"] == 0
        assert "no_papers" in report["quality"]["reasonCodes"]
        assert_metered(env, report, fixture)


def test_multiple_papers_direct_pr_and_three_artifacts_agree(replay):
    fixture = FrozenResearchHTTP()
    with replay(fixture) as env:
        identity = str(uuid4())
        env.client.put(BASE + identity, json=payload(), headers=HEADERS)
        row = finished(env.client, identity)
        assert row["status"] == "complete" and set(row["artifacts"]) == {"json", "html", "pdf"}
        artifacts = {
            fmt: env.client.get(BASE + identity + "/artifacts/" + fmt, headers=HEADERS)
            for fmt in row["artifacts"]
        }
        report = artifacts["json"].json()
        assert report["quality"]["status"] == "sufficient", report["quality"]
        assert report["synthesisStatus"] == "generated" and len(report["title"]) <= 32
        assert report["titleGeneration"] == {"status": "generated", "reason": "body_excerpt"}
        assert {p["track"] for p in report["papers"]} == {"recent", "background"}
        assert report["quality"]["evidence"]["papersRead"] == 2
        assert report["prCoverage"]["direct"] == 1
        pdf = "".join(
            "".join(
                page.extract_text()
                for page in PdfReader(io.BytesIO(artifacts["pdf"].content)).pages
            ).split()
        )
        expected = [report["title"], report["abstract"], *report["researchQuestions"]]
        for section in report["sections"]:
            expected.extend([section["title"], *section["paragraphs"], *section["sourceIds"]])
        for text in expected:
            assert escape(text) in artifacts["html"].text
            assert "".join(text.split()) in pdf
        assert PAPER_ID in pdf and PR_ID in pdf
        assert {
            stage: safe for stage, safe in env.stages if stage.endswith(("_evidence", "_research"))
        } == {
            "reading_evidence": "analyzing",
            "synthesizing_research": "synthesizing",
            "reviewing_research": "reviewing",
        }
        assert fixture.model_calls == [
            "pr_write",
            "pr_review",
            "read",
            "synthesis",
            "research_review",
            "title",
        ]
        assert_metered(env, report, fixture)


def test_planning_batches_and_revision_cannot_escape_ten_attempts(replay):
    fixture = FrozenResearchHTTP(many_prs=True, revise=True)
    with replay(fixture) as env:
        identity = str(uuid4())
        env.client.put(
            BASE + identity,
            json=payload("Compare Prefill Decode and KV cache mechanisms"),
            headers=HEADERS,
        )
        assert finished(env.client, identity)["status"] == "complete"
        report = env.client.get(BASE + identity + "/artifacts/json", headers=HEADERS).json()
        assert len(fixture.model_calls) == 10
        assert report["researchSynthesis"]["revisionUsed"] is True
        assert report["titleGeneration"]["status"] == "fallback"
        assert ("revising_research", "revising") in env.stages
        assert_metered(env, report, fixture)


@pytest.mark.parametrize("action", ["cancel", "stop"])
@pytest.mark.parametrize("boundary", ["arxiv", "model"])
def test_cancellation_and_stop_exit_without_any_new_external_request(replay, action, boundary):
    fixture = FrozenResearchHTTP()
    entered, release = Event(), Event()

    def block(kind):
        if kind == boundary and not entered.is_set():
            entered.set()
            assert release.wait(5)

    with replay(fixture, after_external=block) as env:
        identity, body = str(uuid4()), payload()
        env.client.put(BASE + identity, json=body, headers=HEADERS)
        worker = env.app.state.engine_worker
        stopper = None
        try:
            assert entered.wait(5)
            before = list(fixture.events)
            started = monotonic()
            if action == "cancel":
                env.client.post(
                    BASE + identity + "/cancel",
                    json={"requestDigest": body["requestDigest"]},
                    headers=HEADERS,
                )
            else:
                stopper = Thread(target=worker.stop)
                stopper.start()
                assert worker.stopping.wait(1)
            release.set()
            row = finished(env.client, identity)
            assert row["status"] == ("cancelled" if action == "cancel" else "failed")
            if stopper:
                stopper.join(3)
                assert not stopper.is_alive() and not worker.thread.is_alive()
            assert monotonic() - started < 3 < 90
            assert fixture.events == before and not row["artifacts"]
        finally:
            release.set()
            if stopper:
                stopper.join(5)


def test_cancel_during_sent_callback_never_enters_provider(replay):
    fixture = FrozenResearchHTTP()
    entered, release = Event(), Event()

    def block(action):
        if action == "sent":
            entered.set()
            assert release.wait(5)

    with replay(fixture, on_budget=block) as env:
        identity, body = str(uuid4()), payload()
        env.client.put(BASE + identity, json=body, headers=HEADERS)
        try:
            assert entered.wait(5)
            before = list(fixture.events)
            env.client.post(
                BASE + identity + "/cancel",
                json={"requestDigest": body["requestDigest"]},
                headers=HEADERS,
            )
            release.set()
            assert finished(env.client, identity)["status"] == "cancelled"
            assert fixture.events == before and not fixture.model_calls
            assert env.callbacks[-1][0] == "settle" and env.callbacks[-1][1]["not_sent"]
        finally:
            release.set()


def test_query_adapter_explicitly_overrides_old_220_second_deadline(monkeypatch):
    monkeypatch.setenv("RESEARCH_MODEL_BACKEND", "opencode-go")
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "controlled-never-paid")

    def inspect(text, *, days, model, progress, max_seconds):
        assert max_seconds == 1800
        assert model.config.timeout_seconds == 240 and model.config.max_tokens == 16384
        return {"bounded": True}

    monkeypatch.setattr(upstream_query, "run_query", inspect)
    assert application._query(
        "KV cache",
        days=30,
        progress=lambda _: None,
        journal=None,
        execution_id=str(uuid4()),
        budget_origin="http://127.0.0.1:8767",
        budget_token=TOKEN,
    ) == {"bounded": True}
