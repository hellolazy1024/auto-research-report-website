"""Fixed-slot refill, backoff and shutdown against threads and the real lease queue."""

import asyncio
import threading
from collections import Counter
from time import monotonic
from types import SimpleNamespace

import pytest
import test_local_files as harness

from research_workbench.archive_backup import RECOVERY_GENERATION_BLOCK
from research_workbench.local_files.parsing import segments_text
from research_workbench.local_files.worker import LocalFileWorker

env, files = harness.env, harness.files
no_network = harness.no_network


async def until(predicate, timeout=5):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


def test_free_slot_refills_while_another_job_is_blocked(monkeypatch):
    worker = LocalFileWorker(SimpleNamespace(), concurrency=2)
    release = threading.Event()
    next_started = threading.Event()
    guard = threading.Lock()
    calls = []

    def run():
        with guard:
            index = len(calls)
            calls.append(index)
        if index == 0:
            release.wait(5)
        if index == 2:
            next_started.set()
        return index < 2

    monkeypatch.setattr(worker, "run_once", run)

    async def scenario():
        task = asyncio.create_task(worker.loop())
        try:
            await until(next_started.is_set, timeout=1)
            assert not release.is_set()
        finally:
            worker.stop()
            release.set()
            await asyncio.wait_for(task, timeout=2)

    asyncio.run(scenario())


@pytest.mark.parametrize("concurrency", [1, 2, 4])
def test_slot_count_bounds_inflight_work(monkeypatch, concurrency):
    worker = LocalFileWorker(SimpleNamespace(), concurrency=concurrency)
    release = threading.Event()
    guard = threading.Lock()
    active = peak = calls = 0

    def run():
        nonlocal active, peak, calls
        with guard:
            active += 1
            calls += 1
            peak = max(peak, active)
        release.wait(5)
        with guard:
            active -= 1
        return True

    monkeypatch.setattr(worker, "run_once", run)

    async def scenario():
        task = asyncio.create_task(worker.loop())
        try:
            await until(lambda: peak == concurrency)
            await asyncio.sleep(0.03)
            assert calls == concurrency
        finally:
            worker.stop()
            release.set()
            await asyncio.wait_for(task, timeout=2)

    asyncio.run(scenario())
    assert peak == concurrency and active == 0 and calls == concurrency


@pytest.mark.parametrize("raises", [False, True])
def test_idle_or_failed_slots_back_off_and_resume(monkeypatch, raises):
    worker = LocalFileWorker(SimpleNamespace(), concurrency=2)
    guard = threading.Lock()
    starts = []

    def run():
        with guard:
            starts.append(monotonic())
        if raises:
            raise OSError("synthetic owner store failure")
        return False

    monkeypatch.setattr(worker, "run_once", run)

    async def scenario():
        task = asyncio.create_task(worker.loop())
        try:
            await until(lambda: len(starts) >= 4)
            assert len(starts) == 4
            assert min(starts[2:]) - max(starts[:2]) >= 0.9
        finally:
            worker.stop()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_one_failed_slot_does_not_delay_the_other(monkeypatch):
    worker = LocalFileWorker(SimpleNamespace(), concurrency=2)
    guard = threading.Lock()
    calls = 0
    refilled = threading.Event()

    def run():
        nonlocal calls
        with guard:
            calls += 1
            index = calls
        if index == 1:
            raise OSError("synthetic claim failure")
        if index == 3:
            refilled.set()
        return index == 2

    monkeypatch.setattr(worker, "run_once", run)

    async def scenario():
        task = asyncio.create_task(worker.loop())
        try:
            await until(refilled.is_set, timeout=0.5)
        finally:
            worker.stop()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


@pytest.mark.parametrize("cancel", [False, True])
def test_stop_drains_parser_and_requeues_claim_before_exit(files, cancel):
    response = harness.upload(files)
    assert response.status_code == 202
    identity = response.json()["file"]["fileId"]
    started, release, finished = (threading.Event() for _ in range(3))

    def parser(owner, job):
        started.set()
        release.wait(5)
        finished.set()
        return dict(ok=True, result=segments_text(harness.SAMPLE, "txt"))

    worker = LocalFileWorker(files[1], concurrency=2, parser=parser)

    async def scenario():
        task = asyncio.create_task(worker.loop())
        try:
            await until(started.is_set)
            if cancel:
                task.cancel()
            else:
                worker.stop()
            await until(worker.stopping.is_set)
            assert not task.done() and not finished.is_set()
        finally:
            worker.stop()
            release.set()
            if cancel:
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=2)
            else:
                await asyncio.wait_for(task, timeout=2)

    asyncio.run(scenario())
    assert finished.is_set()
    with files[1].kb.connection(harness.OWNER) as db:
        job = db.execute("SELECT state,lease_until,attempt FROM local_file_jobs").fetchone()
        assert tuple(job) == ("queued", 0, 1)
        assert not db.execute("SELECT 1 FROM local_file_versions").fetchone()
    replacement = LocalFileWorker(files[1])
    assert replacement.run_once()
    assert files[1].detail(harness.OWNER, identity)["file"]["state"] == "ready"


@pytest.mark.parametrize("block", ["maintenance", "recovery"])
def test_maintenance_block_preserves_queue_and_resumes(files, block):
    response = harness.upload(files)
    assert response.status_code == 202
    identity = response.json()["file"]["fileId"]
    worker = LocalFileWorker(files[1], concurrency=2)
    marker = files[1].root / RECOVERY_GENERATION_BLOCK
    if block == "maintenance":
        worker.maintenance = True
    else:
        marker.write_text("synthetic recovery block")
    attempts = 0
    original_run = worker.run_once

    def counted_run():
        nonlocal attempts
        attempts += 1
        return original_run()

    worker.run_once = counted_run

    async def scenario():
        task = asyncio.create_task(worker.loop())
        try:
            await until(lambda: attempts == 2)
            with files[1].kb.connection(harness.OWNER) as db:
                row = db.execute("SELECT state,attempt FROM local_file_jobs").fetchone()
                assert tuple(row) == ("queued", 0)
            if block == "maintenance":
                worker.maintenance = False
            else:
                marker.unlink()
            await until(
                lambda: files[1].detail(harness.OWNER, identity)["file"]["state"] == "ready"
            )
        finally:
            worker.stop()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_parallel_queue_keeps_unique_claims_and_survives_parser_failure(files):
    identities = []
    for index in range(8):
        response = harness.upload(files, text=f"Unique scheduler sample {index} with evidence.")
        assert response.status_code == 202
        identities.append(response.json()["file"]["fileId"])
    seen = Counter()
    guard = threading.Lock()

    def parser(owner, job):
        with guard:
            seen[job["file_id"]] += 1
        if job["file_id"] == identities[0]:
            raise ValueError("synthetic malformed file")
        return dict(ok=True, result=segments_text("Valid scheduler sample.", "txt"))

    worker = LocalFileWorker(files[1], concurrency=4, parser=parser)

    def terminal():
        with files[1].kb.connection(harness.OWNER) as db:
            return (
                db.execute(
                    "SELECT count(*) FROM local_file_jobs WHERE state IN ('queued','running')"
                ).fetchone()[0]
                == 0
            )

    async def scenario():
        task = asyncio.create_task(worker.loop())
        try:
            await until(terminal)
        finally:
            worker.stop()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(scenario())
    assert seen == Counter(identities)
    with files[1].kb.connection(harness.OWNER) as db:
        assert db.execute("SELECT max(attempt) FROM local_file_jobs").fetchone()[0] == 1
        assert (
            db.execute("SELECT count(*) FROM local_file_jobs WHERE state='done'").fetchone()[0] == 7
        )
        assert (
            db.execute("SELECT count(*) FROM local_file_jobs WHERE state='failed'").fetchone()[0]
            == 1
        )
        assert db.execute("SELECT count(*) FROM local_file_versions").fetchone()[0] == 7


def test_cancel_kills_and_reaps_real_parser_process(files, monkeypatch):
    import subprocess
    import sys

    response = harness.upload(files)
    assert response.status_code == 202
    original_popen = subprocess.Popen

    def slow_child(args, **options):
        return original_popen([sys.executable, "-c", "import time; time.sleep(30)"], **options)

    monkeypatch.setattr(subprocess, "Popen", slow_child)
    worker = LocalFileWorker(files[1], concurrency=2)
    children = []

    async def scenario():
        task = asyncio.create_task(worker.loop())
        try:
            await until(lambda: bool(worker.processes))
            with worker.lock:
                children.extend(entry[0] for entry in worker.processes.values())
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=3)

    asyncio.run(scenario())
    assert len(children) == 1 and all(child.poll() is not None for child in children)
    assert not worker.processes
    folder = files[1].root / "private-agents" / harness.OWNER / "local-files"
    assert not list(folder.glob("parse-*"))
    with files[1].kb.connection(harness.OWNER) as db:
        assert db.execute("SELECT state FROM local_file_jobs").fetchone()[0] == "queued"
