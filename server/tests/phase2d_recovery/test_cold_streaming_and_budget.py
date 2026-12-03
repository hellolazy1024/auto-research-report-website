"""Bounded SQLite-to-gzip streaming, normalized corruption and reservation lifetimes."""

import gc
import gzip
import hashlib
import json
import sqlite3
import threading
import weakref
import zlib
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from test_agent_v4_storage_and_kb import NOW, OTHER, OWNER, cold_path, prepare_archive

from research_workbench.agent_storage import (
    ColdArchiveError,
    ColdSessionRecords,
    archive_inactive_sessions,
    iter_cold_session,
    load_cold_session,
)
from research_workbench.agent_storage import cold_retention as cold


@pytest.fixture
def archived(private):
    session = prepare_archive(private, report=False)
    assert archive_inactive_sessions(private, OWNER) == 1
    return private, session, cold_path(private, session)


def no_orphan_files(store):
    root = store.data_dir / "private-agents" / OWNER / "cold"
    assert not list(root.rglob("*.tmp"))
    assert not list((root / ".rewrite-intents").glob("*.json"))


def test_large_multirow_sessions_stream_into_gzip_before_payload_exhaustion(private, monkeypatch):
    sessions = [prepare_archive(private, report=False) for _ in range(3)]
    with private.transaction(OWNER) as db:
        for session in sessions:
            db.executemany(
                "INSERT INTO agent_messages VALUES(?,?,NULL,'user',?,'[]',?)",
                (
                    (str(uuid4()), session, f"row-{index}:" + "content" * 300, NOW - 181 * 86400)
                    for index in range(160)
                ),
            )
    original_payload, original_write = cold._payload_records, cold._ArchiveSink.write
    produced, completed, first_write = [], set(), set()

    class OnePass:
        def __init__(self, db, session):
            self.session = session["session_id"]
            self.rows = original_payload(db, session)

        def __iter__(self):
            return self

        def __next__(self):
            try:
                row = next(self.rows)
            except StopIteration:
                completed.add(self.session)
                raise
            produced.append(self.session)
            return row

        def __length_hint__(self):
            pytest.fail("payload was materialized before streaming publication")

        def close(self):
            self.rows.close()

    def writing(sink, data):
        if sink not in first_write:
            assert len(completed) == len(first_write), (
                "gzip started after a payload was materialized"
            )
            first_write.add(sink)
        return original_write(sink, data)

    monkeypatch.setattr(cold, "_payload_records", OnePass)
    monkeypatch.setattr(cold._ArchiveSink, "write", writing)
    assert archive_inactive_sessions(private, OWNER) == 3
    assert set(sessions) == completed and len(produced) > 480
    with iter_cold_session(private, OWNER, sessions[0]) as records:
        assert sum(row["table"] == "agent_messages" for row in records) == 161
    no_orphan_files(private)


def test_oversized_sqlite_cell_is_rejected_before_python_row_fetch(private):
    session = prepare_archive(private, report=False)
    with private.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_messages SET body=? WHERE session_id=?",
            ("unfetched-private-content" * 20000, session),
        )
    with private.connection(OWNER) as db:
        original_factory = db.row_factory

        def guarded(cursor, values):
            assert all(
                not isinstance(value, str) or len(value) <= cold._MAX_LINE_BYTES for value in values
            ), "oversized SQLite value reached Python"
            return sqlite3.Row(cursor, values)

        db.row_factory = guarded
        try:
            with pytest.raises(ColdArchiveError) as error:
                archive_inactive_sessions(private, OWNER)
        finally:
            db.row_factory = original_factory
        assert error.value.code == "cold_line_limit"
        assert "unfetched-private-content" not in str(error.value)
        assert (
            db.execute(
                "SELECT cold_storage_key FROM agent_sessions WHERE session_id=?", (session,)
            ).fetchone()[0]
            is None
        )
    no_orphan_files(private)
    assert not list((private.data_dir / "private-agents" / OWNER / "cold").rglob("*.jsonl.gz"))


@pytest.mark.parametrize(
    "constant,limit,code",
    [
        ("_MAX_COMPRESSED_BYTES", 10, "cold_compressed_limit"),
        ("_MAX_DECOMPRESSED_BYTES", 100, "cold_decompressed_limit"),
    ],
)
def test_write_limits_remove_every_staging_file(private, monkeypatch, constant, limit, code):
    session = prepare_archive(private, report=False)
    monkeypatch.setattr(cold, constant, limit)
    with pytest.raises(ColdArchiveError) as error:
        archive_inactive_sessions(private, OWNER)
    assert error.value.code == code
    no_orphan_files(private)
    with private.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT cold_storage_key FROM agent_sessions WHERE session_id=?", (session,)
            ).fetchone()[0]
            is None
        )
    assert not list((private.data_dir / "private-agents" / OWNER / "cold").rglob("*.jsonl.gz"))


@pytest.mark.parametrize("point", ["replace", "fsync"])
def test_cold_publication_io_failure_cleans_staging_and_releases_budget(
    private, monkeypatch, point
):
    prepare_archive(private, report=False)
    before = cold._COLD_BUDGET.used

    def fail(*args, **kwargs):
        raise OSError("private-content-must-not-leak")

    with monkeypatch.context() as patch:
        patch.setattr(cold.os, point, fail)
        with pytest.raises(ColdArchiveError) as error:
            archive_inactive_sessions(private, OWNER)
    assert error.value.code == "cold_io_error" and "private-content" not in str(error.value)
    no_orphan_files(private)
    assert cold._COLD_BUDGET.used == before


def test_materialized_result_limit_releases_reservation(archived, monkeypatch):
    store, session, _ = archived
    budget = cold._ColdByteBudget()
    monkeypatch.setattr(cold, "_COLD_BUDGET", budget)
    with pytest.raises(ColdArchiveError) as error:
        load_cold_session(store, OWNER, session, max_result_bytes=10)
    assert error.value.code == "cold_result_limit" and budget.used == 0


@pytest.mark.parametrize(
    "damage,code",
    [
        ("zlib", "cold_corrupt"),
        ("bad-gzip", "cold_corrupt"),
        ("truncated", "cold_corrupt"),
        ("json", "cold_corrupt"),
        ("bomb", "cold_decompressed_limit"),
        ("hash", "cold_hash_mismatch"),
    ],
)
def test_real_gzip_corruption_and_bombs_have_frozen_content_free_errors(archived, damage, code):
    store, session, path = archived
    original = path.read_bytes()
    options = {}
    if damage == "zlib":
        raw = b"private-invalid-gzip-secret"
    elif damage == "bad-gzip":
        raw = b"\x1f\x8b\x08\x00" + b"broken-private-gzip" * 10
    elif damage == "truncated":
        raw = original[:-5]
    elif damage == "json":
        raw = gzip.compress(b"private-invalid-json-secret\n", mtime=0)
    elif damage == "bomb":
        raw = gzip.compress(b"x" * 1024 * 1024, mtime=0)
        options = {"max_decompressed_bytes": 1024, "max_line_bytes": 2048}
    else:
        raw = original + b"tamper"
    path.write_bytes(raw)
    if damage != "hash":
        with store.transaction(OWNER) as db:
            db.execute(
                "UPDATE agent_sessions SET cold_sha256=? WHERE session_id=?",
                (hashlib.sha256(raw).hexdigest(), session),
            )
    before = cold._COLD_BUDGET.used
    with pytest.raises(ColdArchiveError) as error:
        load_cold_session(store, OWNER, session, **options)
    assert error.value.code == code
    assert "private-invalid" not in str(error.value)
    assert cold._COLD_BUDGET.used == before
    no_orphan_files(store)


@pytest.mark.parametrize("exception", [zlib.error, gzip.BadGzipFile, EOFError])
def test_codec_exception_types_are_normalized_at_the_public_boundary(
    archived, monkeypatch, exception
):
    store, session, _ = archived

    def broken(*args, **kwargs):
        raise exception("private-codec-content")
        yield  # The real codec contract is an iterator.

    monkeypatch.setattr(cold, "_decompressed_lines", broken)
    before = cold._COLD_BUDGET.used
    with pytest.raises(ColdArchiveError) as error:
        with iter_cold_session(store, OWNER, session) as records:
            next(records)
    assert error.value.code == "cold_corrupt" and str(error.value) == "invalid cold archive"
    assert cold._COLD_BUDGET.used == before


@pytest.mark.parametrize(
    "damage",
    ["duplicate-header", "wrong-session", "wrong-turn", "duplicate-key", "nan", "deep-json"],
)
def test_record_schema_and_identity_corruption_are_rejected(archived, damage):
    store, session, path = archived
    rows = [json.loads(line) for line in gzip.decompress(path.read_bytes()).splitlines()]
    if damage == "duplicate-header":
        rows.append(rows[0])
    elif damage == "wrong-session":
        rows[0]["row"]["session_id"] = str(uuid4())
    elif damage == "wrong-turn":
        next(row for row in rows if row["table"] == "agent_messages")["row"]["turn_id"] = (
            "missing-turn"
        )
    encoded = b"".join(cold._encode_line(row) for row in rows)
    if damage == "duplicate-key":
        encoded = encoded.replace(b'{"row":', b'{"table":"agent_sessions","row":', 1)
    elif damage == "nan":
        encoded = encoded.replace(b'"archived_at":null', b'"archived_at":NaN', 1)
    elif damage == "deep-json":
        encoded = b"[" * 100 + b"0" + b"]" * 100 + b"\n"
    raw = gzip.compress(encoded, mtime=0)
    path.write_bytes(raw)
    with store.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_sessions SET cold_sha256=? WHERE session_id=?",
            (hashlib.sha256(raw).hexdigest(), session),
        )
    with pytest.raises(ColdArchiveError) as error:
        load_cold_session(store, OWNER, session)
    assert error.value.code == (
        "cold_identity_mismatch"
        if damage in {"duplicate-header", "wrong-session", "wrong-turn"}
        else "cold_corrupt"
    )


@pytest.mark.parametrize("lifetime", ["close", "context", "gc"])
def test_materialized_payload_retains_capacity_until_its_lifetime_ends(
    archived, monkeypatch, lifetime
):
    store, session, _ = archived
    budget = cold._ColdByteBudget()
    monkeypatch.setattr(cold, "_COLD_BUDGET", budget)
    result = load_cold_session(store, OWNER, session)
    assert isinstance(result, ColdSessionRecords) and result and budget.used > 0
    if lifetime == "close":
        result.close()
        result.close()
        assert result == []
    elif lifetime == "context":
        with result as payload:
            assert payload is result
        assert result == []
    else:
        reference = weakref.ref(result)
        del result
        gc.collect()
        assert reference() is None
    assert budget.used == 0


@pytest.mark.parametrize("exit_kind", ["early-break", "exception", "exhausted"])
def test_stream_context_releases_all_capacity_on_every_exit(archived, monkeypatch, exit_kind):
    store, session, _ = archived
    budget = cold._ColdByteBudget()
    monkeypatch.setattr(cold, "_COLD_BUDGET", budget)
    try:
        with iter_cold_session(store, OWNER, session) as records:
            assert budget.used > 0
            if exit_kind == "early-break":
                for _ in records:
                    break
            elif exit_kind == "exception":
                raise LookupError("caller failure")
            else:
                assert list(records)
    except LookupError:
        assert exit_kind == "exception"
    assert budget.used == 0


def test_concurrent_weighted_budget_rejects_then_releases_without_leaked_permits(
    archived, monkeypatch
):
    store, session, _ = archived
    options = dict(
        max_line_bytes=4096,
        max_decompressed_bytes=128 * 1024,
        max_result_bytes=128 * 1024,
        budget_timeout=0,
    )
    request = (
        cold._scratch_bytes(options["max_line_bytes"], options["max_decompressed_bytes"])
        + options["max_result_bytes"]
    )
    budget = cold._ColdByteBudget(request)
    monkeypatch.setattr(cold, "_COLD_BUDGET", budget)
    retained = load_cold_session(store, OWNER, session, **options)
    assert retained and budget.used > 0
    barrier = threading.Barrier(3)

    def blocked():
        barrier.wait(timeout=5)
        with pytest.raises(ColdArchiveError) as error:
            load_cold_session(store, OWNER, session, **options)
        return error.value.code

    with ThreadPoolExecutor(max_workers=3) as workers:
        futures = [workers.submit(blocked) for _ in range(3)]
        assert [future.result(timeout=5) for future in futures] == ["cold_budget_exhausted"] * 3
    retained.close()
    assert budget.used == 0
    with load_cold_session(store, OWNER, session, **options) as result:
        assert result
    assert budget.used == 0


def test_concurrent_owner_streams_hold_independent_weighted_leases(private, monkeypatch):
    first = private.create_session(OWNER, now=NOW - 181 * 86400)
    second = private.create_session(OTHER, now=NOW - 181 * 86400)
    assert (
        archive_inactive_sessions(private, OWNER) == archive_inactive_sessions(private, OTHER) == 1
    )
    scratch = cold._scratch_bytes(4096, 128 * 1024)
    budget = cold._ColdByteBudget(2 * scratch)
    monkeypatch.setattr(cold, "_COLD_BUDGET", budget)
    barrier = threading.Barrier(2)

    def read(owner, session):
        with iter_cold_session(
            private,
            owner,
            session,
            max_line_bytes=4096,
            max_decompressed_bytes=128 * 1024,
            budget_timeout=0,
        ) as records:
            barrier.wait(timeout=5)
            assert budget.used == 2 * scratch
            row = next(records)
            barrier.wait(timeout=5)
            return row["row"]["session_id"]

    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(read, OWNER, first), workers.submit(read, OTHER, second)]
        assert {future.result(timeout=5) for future in futures} == {first, second}
    assert budget.used == 0
