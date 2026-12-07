"""Task-local deadline for optional work: contention means skip, never wait."""

from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

deadline = ContextVar("optional_memory_deadline", default=None)
_active_sql = ContextVar("optional_sql_connections", default=())


def checkpoint():
    limit = deadline.get()
    if limit is not None and monotonic() >= limit:
        raise TimeoutError("optional_deadline")


@contextmanager
def bounded_work(limit):
    token = deadline.set(limit)
    try:
        checkpoint()
        yield
        checkpoint()
    finally:
        deadline.reset(token)


@contextmanager
def bounded_sql(db):
    limit = deadline.get()
    active = _active_sql.get()
    if limit is None or id(db) in active:
        yield
        return
    checkpoint()
    timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
    db.execute("PRAGMA busy_timeout=0")
    db.set_progress_handler(lambda: int(monotonic() >= limit), 1000)
    token = _active_sql.set((*active, id(db)))
    try:
        yield
    finally:
        db.set_progress_handler(None, 0)
        db.execute(f"PRAGMA busy_timeout={timeout}")
        _active_sql.reset(token)


@contextmanager
def lock_scope(lock):
    """Optional work never waits behind another ledger owner."""
    checkpoint()
    acquired = lock.acquire(blocking=deadline.get() is None)
    if not acquired:
        raise TimeoutError("optional_lock_busy")
    try:
        yield
    finally:
        lock.release()
