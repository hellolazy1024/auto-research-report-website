"""Real SQLite/FTS concurrency benchmark; JSON stdout, exit 1 on a failed gate."""

from __future__ import annotations

import argparse
import asyncio
import gc
import math
import platform
import resource
import sqlite3
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from research_workbench import agent_storage
from research_workbench.agent_storage.control_schema import ControlStoreError
from research_workbench.app import create_app
from research_workbench.archive_backup import RECOVERY_GENERATION_BLOCK
from research_workbench.auth.models import AuthConfig
from research_workbench.config import WorkbenchConfig
from research_workbench.retrieval.tree_cache import KBTreeCache

from benchmarks.phase2d.dataset import (
    DEFAULT_SEED,
    build_dataset,
    generate_eval_questions,
    identity,
    json_report,
)

MIB = 1024**2


def percentile(values, fraction):
    """Nearest-rank quantile, with an explicit empty-sample result."""
    return (
        sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)] if values else 0.0
    )


def latency_summary(values):
    return dict(
        p50=percentile(values, 0.50),
        p95=percentile(values, 0.95),
        p99=percentile(values, 0.99),
        max=max(values, default=0.0),
        mean=sum(values) / len(values) if values else 0.0,
    )


def process_sample():
    status = {}
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(("VmRSS:", "VmHWM:")):
            key, amount, unit = line.split()
            assert unit == "kB"
            status[key.rstrip(":")] = int(amount) * 1024
    # Linux ru_maxrss is KiB, not bytes. This workload has threads, no child processes.
    return dict(
        rss_bytes=status["VmRSS"],
        rss_hwm_bytes=max(
            status["VmHWM"], resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
        ),
        open_fds=len(list(Path("/proc/self/fd").iterdir())),
    )


def cache_stats(cache):
    stats = cache.stats()
    return {**stats, "entries": stats["entry_count"]}


async def query_load(data, cache, questions, concurrency, count=32):
    semaphore = asyncio.Semaphore(concurrency)
    latencies, errors = [], []
    before = cache.stats()

    async def query(i):
        async with semaphore:
            start = time.perf_counter()
            try:
                result = await data.retrieve(cache, questions[i % len(questions)])
                if not result.hits:
                    errors.append("empty_result")
            except Exception as exc:
                errors.append(type(exc).__name__)
            latencies.append((time.perf_counter() - start) * 1000)

    start = time.perf_counter()
    await asyncio.gather(*(query(i) for i in range(count)))
    elapsed = time.perf_counter() - start
    after = cache.stats()
    hits, misses = after["hits"] - before["hits"], after["misses"] - before["misses"]
    return dict(
        concurrency=concurrency,
        queries=count,
        elapsed_seconds=elapsed,
        throughput_qps=count / elapsed,
        latency_ms=latency_summary(latencies),
        cache_hit_rate=hits / (hits + misses) if hits + misses else 0,
        errors=len(errors),
        error_types=dict(Counter(errors)),
    )


def mixed_writers(data, *, workers=8, iterations=24):
    """Time BEGIN IMMEDIATE on independent SQLite connections under real contention.

    Busy rate counts transactions with an exposed BUSY/LOCKED exception; SQLite's
    internal busy-handler waiting is included in acquisition latency, not observable
    as a retry. No Python writer mutex is used for these direct measurements.
    """
    # Match UserKBConnectionPool's production PRAGMA busy_timeout.
    sqlite_busy_timeout_ms = 10_000
    barrier = threading.Barrier(workers)

    def worker(worker_id):
        waits, busy_count, retry_count = [], 0, 0
        owner = data.owners[worker_id % len(data.owners)]
        session = data.sessions[owner]
        private_path = data.work_dir / "private-agents" / owner / "agent_kb.sqlite3"
        with (
            closing(
                sqlite3.connect(
                    data.control.database_path, timeout=sqlite_busy_timeout_ms / 1000
                )
            ) as control_db,
            closing(
                sqlite3.connect(private_path, timeout=sqlite_busy_timeout_ms / 1000)
            ) as private_db,
        ):
            for db in (control_db, private_db):
                db.execute("PRAGMA foreign_keys=ON")
            barrier.wait(timeout=30)
            for iteration in range(iterations):
                turn = identity(data.seed, f"load-{worker_id}-{iteration}")
                data.control.reserve_agent_turn(
                    owner,
                    session,
                    idempotency_digest=turn,
                    request_digest=turn,
                    authz_version=1,
                    reserved_tokens=8,
                    reserved_cost_nusd=336,
                    price_version="synthetic-42nusd-v1",
                    turn_id=turn,
                )
                data.kb.create_turn(owner, session, turn)
                data.kb.append_message(
                    owner,
                    session,
                    "Synthetic concurrency observation",
                    role="user",
                    turn_id=turn,
                )
                data.control.settle_agent_turn(
                    turn, actual_tokens=8, actual_cost_nusd=336
                )
                for db, statement, params in (
                    (
                        control_db,
                        "UPDATE wb_agent_usage_ledger SET actual_tokens=actual_tokens+1 WHERE turn_id=?",
                        (turn,),
                    ),
                    (
                        private_db,
                        "UPDATE agent_turns SET state='completed',completed_at=? WHERE turn_id=?",
                        (time.time(), turn),
                    ),
                ):
                    begin = time.perf_counter()
                    busy = False
                    while True:
                        try:
                            db.execute("BEGIN IMMEDIATE")
                            break
                        except sqlite3.OperationalError as exc:
                            if not any(
                                word in str(exc).lower() for word in ("busy", "locked")
                            ):
                                raise
                            busy = True
                            retry_count += 1
                            if time.perf_counter() - begin > 10:
                                raise
                            time.sleep(0.001)
                    waits.append((time.perf_counter() - begin) * 1000)
                    busy_count += int(busy)
                    try:
                        db.execute(statement, params)
                        db.commit()
                    except BaseException:
                        db.rollback()
                        raise
                # Exercise the on-disk private FTS5 index alongside writes.
                data.kb.search_kb_nodes(owner, "PagedAttention", limit=5)
        return waits, busy_count, retry_count

    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = list(executor.map(worker, range(workers)))
    waits = [wait for result in results for wait in result[0]]
    busy = sum(result[1] for result in results)
    return dict(
        count=len(waits),
        busy_count=busy,
        busy_rate=busy / len(waits),
        retry_count=sum(result[2] for result in results),
        wait_ms_p50=percentile(waits, 0.50),
        wait_ms_p95=percentile(waits, 0.95),
        wait_ms_max=max(waits),
        workers=workers,
        iterations_per_worker=iterations,
        sqlite_busy_timeout_ms=sqlite_busy_timeout_ms,
        definition="BUSY/LOCKED transactions / acquisitions; internal SQLite waits included in wait_ms",
    )


async def overload_checks(data):
    # Thin HTTP adapter exposes the production control-store admission primitive.
    app = FastAPI()
    owner = data.owners[0]

    @app.post("/admit")
    def admit():
        try:
            data.control.record_stream_attempt(owner, authz_version=1)
        except ControlStoreError as exc:
            return JSONResponse({"code": exc.code}, status_code=exc.status_code)
        return {"admitted": True}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://benchmark.invalid"
    ) as client:
        responses = await asyncio.gather(*(client.post("/admit") for _ in range(12)))
    burst = Counter(response.status_code for response in responses)
    # The real application's recovery middleware runs without starting background
    # workers: it rejects writes before routing/authentication or external I/O.
    origin = "https://benchmark.invalid"
    recovery_app = create_app(
        config=WorkbenchConfig(origin=origin, data_dir=data.work_dir),
        auth_config=AuthConfig(
            workbench_origin=origin,
            github_client_id="synthetic",
            github_client_secret="synthetic-not-a-secret",
            bootstrap_github_id=900000,
        ),
    )
    recovery_app.state.control_store = data.control
    marker = data.work_dir / RECOVERY_GENERATION_BLOCK
    marker.write_text("synthetic recovery gate probe\n")
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=recovery_app), base_url=origin
        ) as client:
            recovery = [
                await client.post(
                    "/api/agent/sessions", json={}, headers={"Origin": origin}
                )
                for _ in range(3)
            ]
    finally:
        marker.unlink()
    unavailable = Counter(response.status_code for response in recovery)
    return dict(
        overload_429_observed=burst[429],
        overload_503_observed=unavailable[503],
        admitted=burst[200],
        admission_limit=4,
        burst_requests=12,
        burst_status_counts=dict(burst),
        recovery_status_counts=dict(unavailable),
        bounded_admission=burst[200] == 4 and burst[429] == 8,
        recovery_gate="create_app recovery marker middleware; no background workers",
    )


async def benchmark(
    *,
    leaf_count=10000,
    owners=4,
    sustained_rounds=3,
    work_dir=None,
    keep_workdir=False,
    seed=DEFAULT_SEED,
):
    if sustained_rounds < 1:
        raise ValueError("sustained_rounds must be positive")
    # A user-supplied directory is a parent; never erase caller-owned contents.
    if work_dir:
        Path(work_dir).mkdir(parents=True, exist_ok=True)
    temporary = (
        None
        if keep_workdir
        else tempfile.TemporaryDirectory(prefix="p2d-run-", dir=work_dir)
    )
    path = Path(
        tempfile.mkdtemp(prefix="p2d-run-", dir=work_dir)
        if keep_workdir
        else temporary.name
    )
    initial = process_sample()
    data = None
    cache = KBTreeCache(max_entries=max(owners, 1))
    churn = KBTreeCache(max_entries=max(1, min(2, owners - 1)))
    samples, stop = [], asyncio.Event()

    def sample(stage):
        value = dict(
            stage=stage,
            **process_sample(),
            tree_cache=cache_stats(cache),
            churn_cache=cache_stats(churn),
            pool=data.kb.pool.stats(),
        )
        samples.append(value)
        return value

    async def monitor():
        while not stop.is_set():
            sample("load")
            await asyncio.sleep(0.02)

    monitoring = None
    try:
        data = build_dataset(path, leaf_count=leaf_count, owners=owners, seed=seed)
        questions = generate_eval_questions(data, min(200, leaf_count))
        reset = getattr(agent_storage, "reset_writer_metrics", None)
        if reset:
            reset()
        monitoring = asyncio.create_task(monitor())
        # Fill each owner once, then measure warm reuse at each concurrency level.
        for question in questions[:owners]:
            await data.retrieve(cache, question)
        levels = [await query_load(data, cache, questions, n) for n in (1, 4, 8)]
        writer, mixed_queries = await asyncio.gather(
            asyncio.to_thread(mixed_writers, data),
            query_load(data, cache, questions, 8, 64),
        )
        snapshot = getattr(agent_storage, "get_writer_metrics_snapshot", None)
        instrumentation = snapshot() if snapshot else None
        owner = data.owners[0]
        first = questions[0]
        old_generation = data.generation(owner)
        old_misses = cache.stats()["misses"]
        with data.kb.transaction(owner) as db:
            db.execute(
                "UPDATE kb_nodes SET body=body || ' generationrefreshcanary',search_text=search_text || ' generationrefreshcanary' WHERE node_id=?",
                (first.expected_node_ids[0],),
            )
            db.execute("UPDATE agent_kb_meta SET kb_generation=kb_generation+1")
        with data.control.transaction() as db:
            db.execute(
                "UPDATE wb_agent_meta SET kb_generation=? WHERE owner_user_id=?",
                (data.generation(owner), owner),
            )
        cache.invalidate_owner(owner)
        refreshed = await data.retrieve(cache, first)
        invalidation = (
            data.generation(owner) == old_generation + 1
            and cache.stats()["misses"] > old_misses
            and any(
                "generationrefreshcanary" in hit.node.body for hit in refreshed.hits
            )
        )
        rounds = []
        for round_id in range(sustained_rounds):
            churn.clear()
            rounds.append(await query_load(data, cache, questions, 8))
            cache.clear()
            for question in questions[:owners]:
                data.kb.pool.evict(question.owner_user_id)
                await data.retrieve(churn, question)
                sample(f"churn-{round_id}")
        overload = await overload_checks(data)
        sample("before_close")
    finally:
        stop.set()
        if monitoring:
            await monitoring
        cache.close()
        churn.close()
        if data:
            data.close()
        gc.collect()
        after = process_sample()
        if temporary:
            temporary.cleanup()
    pool_after = data.kb.pool.stats()
    peak_cache = max(
        s["tree_cache"]["current_bytes"] + s["churn_cache"]["current_bytes"]
        for s in samples
    )
    peak_rss = max(s["rss_hwm_bytes"] for s in samples + [after])
    peak_fd = max(s["open_fds"] for s in samples + [initial, after])
    # 8 direct writers each open two databases; allow main/WAL/SHM descriptors,
    # plus pooled DB directory descriptors and ASGI/thread event-loop overhead.
    fd_budget = 16 + 8 * 2 * 4 + data.kb.pool.max_connections * 8
    fd_bounded = (
        peak_fd - initial["open_fds"] <= fd_budget
        and after["open_fds"] - initial["open_fds"] <= 8
    )
    pool_bounded = (
        all(
            s["pool"]["in_use_count"]
            <= s["pool"]["open_count"]
            <= s["pool"]["max_connections"]
            for s in samples
        )
        and pool_after["open_count"] == pool_after["in_use_count"] == 0
    )
    cache_bounded = (
        all(
            c["current_bytes"] <= c["max_bytes"] <= 512 * MIB
            and c["entries"] <= c["max_entries"]
            for s in samples
            for c in (s["tree_cache"], s["churn_cache"])
        )
        and cache.stats()["current_bytes"] == churn.stats()["current_bytes"] == 0
    )
    gates = dict(
        leaf_count=data.verified_leaf_count >= leaf_count,
        writer_wait_p95_ms=writer["wait_ms_p95"] < 100.0,
        busy_rate=writer["busy_rate"] < 0.005,
        tree_cache_peak_bytes=peak_cache <= 512 * MIB,
        process_rss_peak_bytes=peak_rss <= 8 * 1024**3,
        overload_429_observed=overload["overload_429_observed"] >= 1,
        overload_503_observed=overload["overload_503_observed"] >= 1,
        bounded_admission=overload["bounded_admission"],
        fd_bounded=fd_bounded,
        pool_bounded=pool_bounded,
        cache_bounded=cache_bounded,
        generation_invalidation=invalidation,
        zero_query_errors=all(
            x["errors"] == 0 for x in [*levels, mixed_queries, *rounds]
        ),
    )
    return dict(
        schema_version=1,
        benchmark="phase2d-runtime",
        seed=seed,
        environment=dict(
            python=platform.python_version(),
            sqlite=sqlite3.sqlite_version,
            platform=platform.platform(),
        ),
        dataset=dict(
            requested_leaf_count=leaf_count,
            verified_leaf_count=data.verified_leaf_count,
            owners=owners,
            build_seconds=data.build_seconds,
        ),
        writer=writer,
        writer_instrumentation=instrumentation,
        concurrency=levels,
        mixed_queries=mixed_queries,
        overload=overload,
        sustained_rounds=rounds,
        memory=dict(
            tree_cache_peak_bytes=peak_cache,
            process_rss_peak_bytes=peak_rss,
            process_rss_peak_mib=peak_rss / MIB,
            scope="self including all worker threads",
            fd_before=initial["open_fds"],
            fd_peak=peak_fd,
            fd_after=after["open_fds"],
            fd_peak_delta_budget=fd_budget,
            fd_final_delta_budget=8,
            pool_after_close=pool_after,
            cache_after_close=cache_stats(cache),
            samples=samples,
        ),
        work_dir=str(path) if keep_workdir else None,
        gates=gates,
        passed=all(gates.values()),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--leaf-count", type=int, default=10000)
    parser.add_argument("--owners", type=int, default=4)
    parser.add_argument("--sustained-rounds", type=int, default=3)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--keep-workdir", action="store_true")
    parser.add_argument("--output", type=Path)
    args = vars(parser.parse_args(argv))
    output = args.pop("output")
    report = asyncio.run(benchmark(**args))
    json_report(report, output)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
