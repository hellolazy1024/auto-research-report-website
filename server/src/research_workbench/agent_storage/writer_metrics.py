"""Process-local, content-free SQLite writer acquisition telemetry."""

import math
import sqlite3
import threading
from collections import deque
from contextlib import contextmanager
from time import perf_counter_ns
from typing import TypedDict

from .optional_work import bounded_sql, checkpoint


class WriterMetricsSnapshot(TypedDict):
    count: int
    busy_count: int
    busy_rate: float
    wait_ms_p50: float
    wait_ms_p95: float
    wait_ms_max: float


_lock = threading.Lock()
_waits = deque(maxlen=4096)
_generation = 0
_count = 0
_busy_count = 0
_max_wait = 0.0


def reset_writer_metrics() -> None:
    global _generation, _count, _busy_count, _max_wait
    with _lock:
        _generation += 1
        _count = _busy_count = 0
        _max_wait = 0.0
        _waits.clear()


def get_writer_metrics_snapshot() -> WriterMetricsSnapshot:
    with _lock:
        count, busy, maximum, waits = _count, _busy_count, _max_wait, list(_waits)
    waits.sort()
    return WriterMetricsSnapshot(
        count=count,
        busy_count=busy,
        busy_rate=busy / count if count else 0.0,
        wait_ms_p50=waits[math.ceil(len(waits) * 0.5) - 1] if waits else 0.0,
        wait_ms_p95=waits[math.ceil(len(waits) * 0.95) - 1] if waits else 0.0,
        wait_ms_max=maximum,
    )


@contextmanager
def writer_attempt(db):
    """Acquire a writer and observe errors through the caller's commit/rollback.

    Savepoints must bypass this helper. No SQL or exception text is retained.
    """
    global _count, _busy_count, _max_wait
    with _lock:
        generation = _generation
    try:
        start = perf_counter_ns()
        try:
            checkpoint()
            with bounded_sql(db):
                db.execute("BEGIN IMMEDIATE")
        finally:
            wait = (perf_counter_ns() - start) / 1_000_000
            with _lock:
                if generation == _generation:
                    _count += 1
                    _waits.append(wait)
                    _max_wait = max(_max_wait, wait)
        yield
    except sqlite3.Error as exc:
        if (getattr(exc, "sqlite_errorcode", 0) or 0) & 0xFF in (5, 6):
            with _lock:
                if generation == _generation:
                    _busy_count += 1
        raise


@contextmanager
def writer_transaction(db):
    with writer_attempt(db):
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
