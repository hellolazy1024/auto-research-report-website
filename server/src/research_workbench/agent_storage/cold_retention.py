"""Report retention, permanent private deletion facts, and bounded cold sessions.

Filesystem publication precedes the SQLite pointer commit. Unreferenced files are
invisible; a rewrite interrupted before its hash commit fails closed on read.
Restore operators MUST replay the independent journal before enabling readers.
"""

import fcntl
import gzip
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import threading
import weakref
import zlib
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from time import monotonic
from typing import Any
from uuid import uuid4

from .note_sync import MAX_NOTE_VERSION
from .replay_scan import FIELD_KINDS, JSON_FIELDS, bounded_rows, reference_pairs, replay_projection
from .replay_scan import references as _references
from .user_kb_store import (
    MAX_RETAINED_SUMMARY_CHARS,
    SourceDeletedError,
    _derived_sources,
    _json,
    _linked_node_ids,
    _private_child,
    _readable_sql,
    _rebuild_fts,
    _regular_file,
    _report_unreadable,
    _summary_chars,
    _valid_cutoff,
    build_search_text,
    private_user_directory,
    validate_strict_user_id,
)

_COLD_KEY = re.compile(
    r"cold/sessions/[0-9]{4}-(?:0[1-9]|1[0-2])/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.jsonl\.gz"
)
_ARCHIVE_TABLES = ("agent_turns", "agent_messages", "agent_turn_events", "agent_tool_calls")
_MAX_JOURNAL_LINE = 16384


_MAX_LINE_BYTES = 256 * 1024
_MAX_DECOMPRESSED_BYTES = 64 * 1024 * 1024
_MAX_COMPRESSED_BYTES = 16 * 1024 * 1024
_IO_CHUNK = 64 * 1024
_MAX_DEPTH = 32
_MAX_SOURCE_REFS = 1024
COLD_LOAD_BUDGET_BYTES = 256 * 1024 * 1024


class ColdArchiveError(ValueError):
    def __init__(self, *args, code="cold_corrupt"):
        super().__init__(*args)
        self.code = code


@contextmanager
def _cold_errors():
    """Keep archive failures content-free without hiding recovery-gate failures."""
    try:
        yield
    except ColdArchiveError as exc:
        raise exc from None
    except FileNotFoundError:
        raise ColdArchiveError("cold session unavailable", code="cold_unavailable") from None
    except (zlib.error, gzip.BadGzipFile, EOFError, UnicodeError, RecursionError):
        raise ColdArchiveError("invalid cold archive", code="cold_corrupt") from None
    except (OSError, sqlite3.Error):
        raise ColdArchiveError("cold storage I/O failed", code="cold_io_error") from None
    except (ValueError, TypeError, OverflowError) as exc:
        # Revocation/recovery errors are a separate frozen public interface.
        from .revocation_log import RevocationError

        if isinstance(exc, RevocationError):
            raise exc from None
        raise ColdArchiveError("invalid cold archive", code="cold_corrupt") from None


class _ColdByteBudget:
    """Process-wide weighted semaphore. Never wait for capacity while holding storage locks."""

    def __init__(self, capacity=COLD_LOAD_BUDGET_BYTES):
        self.capacity = capacity
        self.used = 0
        self.condition = threading.Condition()

    def acquire(self, amount, timeout):
        deadline = monotonic() + timeout
        with self.condition:
            while self.used + amount > self.capacity:
                remaining = deadline - monotonic()
                if amount > self.capacity or remaining <= 0:
                    raise ColdArchiveError(
                        "cold load budget exhausted", code="cold_budget_exhausted"
                    )
                self.condition.wait(min(remaining, threading.TIMEOUT_MAX))
            self.used += amount
        return _BudgetLease(self, amount)

    def release(self, amount):
        with self.condition:
            self.used -= amount
            self.condition.notify_all()


class _BudgetLease:
    def __init__(self, budget, amount):
        self.budget, self.amount = budget, amount
        self.lock = threading.Lock()

    def shrink(self, amount):
        with self.lock:
            if not 0 <= amount <= self.amount:
                raise ValueError("invalid cold reservation")
            released, self.amount = self.amount - amount, amount
            self.budget.release(released)

    def release(self):
        self.shrink(0)


_COLD_BUDGET = _ColdByteBudget()
_COLD_LOCK_STATE = threading.local()


def configure_cold_load_budget(capacity: int) -> None:
    """Adjust the process-wide capacity, including for small-budget concurrency tests."""
    if type(capacity) is not int or capacity < 1:
        raise ValueError("positive cold budget required")
    with _COLD_BUDGET.condition:
        if capacity < _COLD_BUDGET.used:
            raise ValueError("cold budget is in use")
        _COLD_BUDGET.capacity = capacity
        _COLD_BUDGET.condition.notify_all()


def _limits(compressed, decompressed, line, timeout, result=None):
    for value in (compressed, decompressed, line, *(() if result is None else (result,))):
        if type(value) is not int or value < 1:
            raise ValueError("positive archive limits required")
    if type(timeout) not in (float, int) or not math.isfinite(timeout) or timeout < 0:
        raise ValueError("finite nonnegative budget timeout required")


def _scratch_bytes(max_line_bytes, max_decompressed_bytes):
    # A short JSON token can create a Python container. Cover the input line,
    # decoded objects, nested JSON fields, encoder, zlib and bounded SQLite cache.
    return 64 * min(max_line_bytes, max_decompressed_bytes) + 16 * _IO_CHUNK + 2 * 1024 * 1024


class ColdSessionRecords(list[dict[str, Any]]):
    """List-compatible payload whose storage reservation follows its lifetime."""

    def __init__(self):
        super().__init__()
        self._reservation = None
        self._finalizer = None

    def _own(self, reservation):
        self._reservation = reservation
        self._finalizer = weakref.finalize(self, reservation.release)

    def close(self) -> None:
        self.clear()
        if self._finalizer is not None:
            self._finalizer()

    def __enter__(self) -> "ColdSessionRecords":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def _decoded_size(value, depth=0):
    if depth > _MAX_DEPTH:
        raise ColdArchiveError("cold JSON nesting limit exceeded")
    size = sys.getsizeof(value)
    if isinstance(value, dict):
        for key, item in value.items():
            size += _decoded_size(key, depth + 1) + _decoded_size(item, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            size += _decoded_size(item, depth + 1)
    return size


def _check_value(value, remaining, depth=0):
    """Bound even one JSONEncoder string/sort allocation before iterencode starts."""
    if depth > _MAX_DEPTH:
        raise ColdArchiveError("cold JSON nesting limit exceeded")
    if isinstance(value, str):
        if len(value) > remaining:
            raise ColdArchiveError("archive line byte limit exceeded", code="cold_line_limit")
        remaining -= len(value.encode("utf-8")) + 2
    elif isinstance(value, dict):
        remaining -= 2
        for index, (key, item) in enumerate(value.items()):
            if not isinstance(key, str):
                raise ColdArchiveError("invalid cold JSON object")
            remaining = _check_value(key, remaining - 1 - int(index > 0), depth + 1)
            remaining = _check_value(item, remaining, depth + 1)
    elif isinstance(value, (list, tuple)):
        remaining -= 2
        for index, item in enumerate(value):
            remaining = _check_value(item, remaining - int(index > 0), depth + 1)
    elif value is None or type(value) in (bool, int, float):
        if type(value) is int and value.bit_length() > 64:
            raise ColdArchiveError("invalid cold JSON number")
        if type(value) is float and not math.isfinite(value):
            raise ColdArchiveError("invalid cold JSON number")
        remaining -= 1
    else:
        raise ColdArchiveError("invalid cold JSON value")
    if remaining < 0:
        raise ColdArchiveError("archive line byte limit exceeded", code="cold_line_limit")
    return remaining


def _encode_line(value, limit=_MAX_LINE_BYTES):
    _check_value(value, limit)
    encoder = json.JSONEncoder(
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    line = bytearray()
    for part in encoder.iterencode(value):
        # iterencode can return a whole escaped string, but _check_value bounds it.
        for start in range(0, len(part), _IO_CHUNK // 4):
            block = part[start : start + _IO_CHUNK // 4].encode("utf-8")
            if len(line) + len(block) + 1 > limit:
                raise ColdArchiveError("archive line byte limit exceeded", code="cold_line_limit")
            line.extend(block)
    line.append(10)
    return line


def _parse_json(encoded):
    # Scan nesting before json.loads so deeply nested inputs never reach its C stack.
    if isinstance(encoded, (bytes, bytearray)):
        encoded = encoded.decode("utf-8")
    depth, quoted, escaped = 0, False, False
    for char in encoded:
        if isinstance(char, int):
            char = chr(char)
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > _MAX_DEPTH:
                raise ColdArchiveError("cold JSON nesting limit exceeded")
        elif char in "]}":
            depth -= 1

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ColdArchiveError("duplicate cold JSON key")
            result[key] = value
        return result

    def constant(_):
        raise ColdArchiveError("invalid cold JSON number")

    value = json.loads(encoded, object_pairs_hook=pairs, parse_constant=constant)
    _check_value(value, _MAX_LINE_BYTES)
    return value


class _ArchiveSink:
    """Count and hash exactly the bytes handed to the staging descriptor."""

    def __init__(self, fd):
        self.fd, self.size, self.sha = fd, 0, hashlib.sha256()

    def write(self, data):
        if self.size + len(data) > _MAX_COMPRESSED_BYTES:
            raise ColdArchiveError("compressed byte limit exceeded", code="cold_compressed_limit")
        view = memoryview(data)
        while view:
            count = os.write(self.fd, view[:_IO_CHUNK])
            if count <= 0:
                raise OSError("cold archive write failed")
            self.sha.update(view[:count])
            self.size += count
            view = view[count:]
        return len(data)

    def flush(self):
        pass


class PrivateJournalError(ValueError):
    pass


def _linked_nodes(db, report_id):
    return _linked_node_ids(db, report_id)


def _tainted_sessions(db, typed_identities, refs):
    """Resolve only affected targets through indexed keys; keep working sets in SQLite."""
    if not isinstance(typed_identities, dict):
        identities = (
            {typed_identities} if isinstance(typed_identities, str) else set(typed_identities)
        )
        typed_identities = {
            "report": identities,
            "source": {
                row[0]
                for row in db.execute(
                    "SELECT source_key FROM kb_sources WHERE source_type='report' AND (source_id IN (SELECT value FROM json_each(?)) OR source_key IN (SELECT value FROM json_each(?)))",
                    (_json(sorted(identities)), _json(sorted(identities))),
                )
            },
        }
    name = "tainted_" + uuid4().hex
    db.execute(f"CREATE TEMP TABLE {name}(kind TEXT,id TEXT,PRIMARY KEY(kind,id)) WITHOUT ROWID")
    try:
        db.executemany(f"INSERT OR IGNORE INTO {name} VALUES(?,?)", refs)
        # Structured columns need bounded JSON inspection. Turns have no such
        # columns: unrelated turns never cross the Python boundary.
        for table, kind, identity in (
            ("agent_sessions", "session", "session_id"),
            ("agent_messages", "message", "message_id"),
            ("agent_memories", "memory", "memory_id"),
            ("kb_nodes", "node", "node_id"),
            ("agent_tool_calls", "tool", "call_id"),
            ("agent_turn_events", "event", "turn_id"),
        ):
            columns = replay_projection(table)
            predicates, params = [], []
            for column in columns:
                if column in JSON_FIELDS:
                    predicates.append(f"{column} NOT IN ('[]','{{}}')")
                elif column != identity and FIELD_KINDS.get(column) in typed_identities:
                    predicates.append(f"{column} IN (SELECT value FROM json_each(?))")
                    params.append(_json(sorted(typed_identities[FIELD_KINDS[column]])))
            if not predicates:
                continue
            for row in bounded_rows(
                db, table, columns, where=" OR ".join(predicates), params=params
            ):
                evidence = {k: v for k, v in row.items() if k not in {identity, "_rowid", "seq"}}
                if _references(evidence, typed_identities):
                    target = f"{row['turn_id']}:{row['seq']}" if kind == "event" else row[identity]
                    db.execute(f"INSERT OR IGNORE INTO {name} VALUES(?,?)", (kind, target))
        # Each join probes a primary key. Event targets encode turn UUID + seq;
        # join the event row before its turn rather than loading all turns.
        queries = [f"SELECT id FROM {name} WHERE kind IN ('session','notepad')"]
        for table, kind, identity in (
            ("agent_messages", "message", "message_id"),
            ("agent_memories", "memory", "memory_id"),
            ("kb_nodes", "node", "node_id"),
            ("agent_turns", "turn", "turn_id"),
        ):
            queries.append(
                f"SELECT t.session_id FROM {name} r JOIN {table} t ON t.{identity}=r.id WHERE r.kind='{kind}'"
            )
        queries.append(
            f"SELECT t.session_id FROM {name} r JOIN agent_tool_calls c ON c.call_id=r.id JOIN agent_turns t ON t.turn_id=c.turn_id WHERE r.kind='tool'"
        )
        queries.append(
            f"SELECT t.session_id FROM {name} r JOIN agent_turn_events e ON e.turn_id=substr(r.id,1,instr(r.id,':')-1) AND CAST(e.seq AS TEXT)=substr(r.id,instr(r.id,':')+1) JOIN agent_turns t ON t.turn_id=e.turn_id WHERE r.kind='event'"
        )
        return {row[0] for row in db.execute(" UNION ".join(queries)) if row[0] is not None}
    finally:
        db.execute(f"DROP TABLE {name}")


def _scrub_hot(kb_store, db, report_id, now, *, deleted):
    from ..agent_skills.material_manifest import revoke_manifests
    from ..project_judgments.revocation import revoke_sources

    revoke_manifests(db, _derived_sources(db, report_id))
    revoke_sources(kb_store, db, _derived_sources(db, report_id), now)
    # Only typed provenance and exact structured identities authorize erasure.
    sources = _derived_sources(db, report_id)
    refs = {
        (r["target_type"], r["target_id"])
        for r in bounded_rows(
            db,
            "agent_source_refs",
            ("target_type", "target_id"),
            where="source_id IN (SELECT value FROM json_each(?))",
            params=(_json(sorted(sources)),),
        )
    }
    typed_identities = {"source": set(sources)}
    for row in bounded_rows(
        db,
        "kb_sources",
        ("source_id", "source_type"),
        where="source_key IN (SELECT value FROM json_each(?))",
        params=(_json(sorted(sources)),),
    ):
        typed_identities.setdefault(row["source_type"], set()).add(row["source_id"])
    sessions = _tainted_sessions(db, typed_identities, refs)

    def tainted_turn(turn):
        row = db.execute("SELECT session_id FROM agent_turns WHERE turn_id=?", (turn,)).fetchone()
        return row is not None and row[0] in sessions

    # Keep a content-free lineage edge even after the detailed provenance is purged.
    for session in sessions:
        db.execute(
            "INSERT OR IGNORE INTO agent_source_refs VALUES(?,'session',?)", (report_id, session)
        )
        if deleted:
            db.execute(
                "UPDATE agent_sessions SET title='',summary='',notepad_json='{}' WHERE session_id=?",
                (session,),
            )
            db.execute("UPDATE kb_sources SET title='' WHERE source_key=?", ("session:" + session,))
    for row in bounded_rows(db, "agent_memories", replay_projection("agent_memories")):
        if ("memory", row["memory_id"]) in refs or _references(
            row["source_refs_json"], typed_identities, source_refs=True
        ):
            kb_store._undo_memory(db, row["memory_id"], now)
    for row in bounded_rows(db, "agent_sessions", replay_projection("agent_sessions")):
        if ("notepad", row["session_id"]) in refs or _references(
            row["notepad_json"], typed_identities
        ):
            db.execute(
                "UPDATE agent_sessions SET notepad_json='{}' WHERE session_id=?",
                (row["session_id"],),
            )
            db.execute(
                "DELETE FROM agent_source_refs WHERE target_type='notepad' AND target_id=?",
                (row["session_id"],),
            )
    for row in bounded_rows(db, "agent_messages", replay_projection("agent_messages")):
        if (
            row["session_id"] in sessions
            or ("message", row["message_id"]) in refs
            or _references(dict(row), typed_identities)
        ):
            db.execute(
                "UPDATE agent_messages SET body='',source_refs_json='[]' WHERE message_id=?",
                (row["message_id"],),
            )
            db.execute(
                "DELETE FROM agent_source_refs WHERE target_type='message' AND target_id=?",
                (row["message_id"],),
            )
    for row in bounded_rows(db, "agent_turn_events", replay_projection("agent_turn_events")):
        target = f"{row['turn_id']}:{row['seq']}"
        if (
            tainted_turn(row["turn_id"])
            or ("event", target) in refs
            or _references(dict(row), typed_identities)
        ):
            db.execute(
                "UPDATE agent_turn_events SET payload_json='{}',source_refs_json='[]' WHERE turn_id=? AND seq=?",
                (row["turn_id"], row["seq"]),
            )
            db.execute(
                "DELETE FROM agent_source_refs WHERE target_type='event' AND target_id=?", (target,)
            )
    for row in bounded_rows(db, "agent_tool_calls", replay_projection("agent_tool_calls")):
        if (
            tainted_turn(row["turn_id"])
            or ("tool", row["call_id"]) in refs
            or _references(dict(row), typed_identities)
        ):
            db.execute(
                "UPDATE agent_tool_calls SET input_json='{}',output_json='{}',source_refs_json='[]' WHERE call_id=?",
                (row["call_id"],),
            )
            db.execute(
                "DELETE FROM agent_source_refs WHERE target_type='tool' AND target_id=?",
                (row["call_id"],),
            )
    for note in bounded_rows(db, "highlight_notes", replay_projection("highlight_notes")):
        if not (
            note["source_id"] in sources
            or note["report_id"] in typed_identities.get("report", ())
            or ("note", note["note_id"]) in refs
        ):
            continue
        if deleted:
            kb_store.delete_highlight_note(
                db.execute("SELECT owner_user_id FROM agent_kb_meta").fetchone()[0],
                note["note_id"],
                version=min(note["version"] + int(note["deleted_at"] is None), MAX_NOTE_VERSION),
                retention_delete=True,
                now=now,
            )
        else:
            kb_store._redact_note_metadata(db, note["note_id"], now)
            db.execute(
                "UPDATE highlight_notes SET highlight_text='',source_archived=1,updated_at=? WHERE note_id=?",
                (now, note["note_id"]),
            )
    db.executemany(
        "UPDATE kb_ingest_outbox SET state='cancelled',error_code=? WHERE source_id=? AND (? OR operation='upsert') AND state IN ('pending','running')",
        [
            ("source_deleted" if deleted else "source_archived", identity, int(deleted))
            for identity in sources
        ],
    )
    if deleted:
        for session in sessions:
            while True:
                nodes = [
                    r[0]
                    for r in db.execute(
                        "SELECT node_id FROM kb_nodes WHERE session_id=? AND memory_id IS NULL AND note_id IS NULL ORDER BY node_id LIMIT 128",
                        (session,),
                    )
                ]
                if not nodes:
                    break
                kb_store._delete_nodes(db, nodes)


def apply_report_cold_archive(kb_store, owner_user_id, report_id, *, now=None):
    now = kb_store._now(now)
    with kb_store.transaction(owner_user_id) as db:
        source = db.execute(
            "SELECT * FROM kb_sources WHERE (source_key=? OR source_id=?) AND source_type='report'",
            (report_id, report_id),
        ).fetchone()
        if source is None:
            return False
        report_id = source["source_key"]
        if (
            source["state"] == "deleted"
            or db.execute(
                "SELECT 1 FROM kb_tombstones WHERE source_id=? AND permanently_blocked=1",
                (report_id,),
            ).fetchone()
        ):
            return False
        if not _report_unreadable(source, now):
            return False
        if source["state"] == "blocked":
            return False  # retention must never turn a denied source into a readable one
        db.execute(
            "UPDATE kb_sources SET state='summary_only',title=?,updated_at=?,readable_until=? WHERE source_key=?",
            (
                report_id,
                now,
                source["readable_until"] if _valid_cutoff(source["readable_until"]) else None,
                report_id,
            ),
        )
        remaining = MAX_RETAINED_SUMMARY_CHARS
        for node_id in _linked_nodes(db, report_id):
            node = db.execute("SELECT * FROM kb_nodes WHERE node_id=?", (node_id,)).fetchone()
            if node is None:
                continue  # A preceding parent deletion cascaded to this node.
            if node["retention_class"] == "source_excerpt":
                kb_store._delete_nodes(db, [node_id])
                continue
            body = node["body"]
            title = report_id if node["retention_class"] == "metadata" else node["title"][:256]
            if node["retention_class"] == "user_summary":
                title = title[:remaining]
                remaining -= len(title)
                body = body[:remaining]
                remaining -= len(body)
            elif node["retention_class"] == "metadata":
                body = ""
            # Never reuse the old search_text; its producer may have included excerpts.
            db.execute(
                "UPDATE kb_nodes SET title=?,body=?,search_text=?,updated_at=? WHERE node_id=?",
                (
                    title,
                    body,
                    ""
                    if node["kind"] == "notes_wire_metadata"
                    else build_search_text(title + " " + body),
                    now,
                    node_id,
                ),
            )
        _scrub_hot(kb_store, db, report_id, now, deleted=False)
        _rebuild_fts(db)
        kb_store._bump(db, generation=True)
    _rewrite_cold_sessions(kb_store, owner_user_id, report_id, now=now)
    return True


def sweep_expired_reports(kb_store, owner_user_id, *, now=None):
    now = kb_store._now(now)
    count, last = 0, ""
    with kb_store.connection(owner_user_id) as db:
        while True:
            rows = db.execute(
                f"SELECT source_key FROM kb_sources s WHERE source_type='report' AND state NOT IN ('deleted','blocked') AND (state='summary_only' OR NOT {_readable_sql('s')}) AND source_key>? ORDER BY source_key LIMIT 100",
                (now, last),
            ).fetchall()
            if not rows:
                return count
            for row in rows:
                count += apply_report_cold_archive(kb_store, owner_user_id, row[0], now=now)
            last = rows[-1][0]


@contextmanager
def _journal(kb_store, owner_user_id, *, create):
    with private_user_directory(kb_store.data_dir, owner_user_id, create=create) as directory:
        fd = _regular_file(
            directory,
            "private-deletions.jsonl",
            os.O_RDWR | os.O_APPEND | (os.O_CREAT if create else 0),
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield fd
            if create:
                os.fsync(directory)
        finally:
            os.close(fd)


def _journal_fact(owner, report_id, now):
    if not isinstance(report_id, str) or not 1 <= len(report_id) <= 200:
        raise ValueError("bounded source identifier required")
    return dict(
        ownerUserId=validate_strict_user_id(owner), kind="report", objectId=report_id, at=now
    )


def _append_private_journal(kb_store, owner, report_id, now):
    fact = _journal_fact(owner, report_id, now)
    payload = _json(fact).encode()
    frame = (
        _json(
            dict(
                privateJournalVersion=1,
                bytes=len(payload),
                sha256=hashlib.sha256(payload).hexdigest(),
                fact=fact,
            )
        )
        + "\n"
    ).encode()
    with _journal(kb_store, owner, create=True) as fd:
        # A damaged tail must not be hidden by appending another valid frame.
        if os.fstat(fd).st_size and os.pread(fd, 1, os.fstat(fd).st_size - 1) != b"\n":
            raise PrivateJournalError("truncated private deletion journal")
        pending = memoryview(frame)
        while pending:
            pending = pending[os.write(fd, pending) :]
        os.fsync(fd)


def purge_deleted_report(
    kb_store, owner_user_id, report_id, *, now=None, write_private_journal=True
):
    now = kb_store._now(now)
    # Open and verify ownership before touching the independent journal.
    with kb_store.connection(owner_user_id) as db:
        source = db.execute(
            "SELECT source_key,source_id FROM kb_sources WHERE source_type='report' AND (source_key=? OR source_id=?)",
            (report_id, report_id),
        ).fetchone()
    raw_id = source[1] if source else report_id
    report_id = source[0] if source else report_id
    if source is None:
        with kb_store.connection(owner_user_id) as db:
            if db.execute("SELECT 1 FROM kb_sources WHERE source_key=?", (report_id,)).fetchone():
                report_id = "report:" + raw_id
                while db.execute(
                    "SELECT 1 FROM kb_sources WHERE source_key=?", (report_id,)
                ).fetchone():
                    report_id = "report:" + str(uuid4())
    if write_private_journal:
        _append_private_journal(kb_store, owner_user_id, raw_id, now)
    # Commit denial separately: partial cleanup can never expose stale search results.
    with kb_store.transaction(owner_user_id) as db:
        db.execute(
            "INSERT INTO kb_tombstones VALUES('report',?,1,1,?) ON CONFLICT(source_type,source_id) DO UPDATE SET permanently_blocked=1",
            (raw_id, now),
        )
        db.execute(
            "INSERT INTO kb_sources VALUES(?,?,'report','1',NULL,'','deleted',NULL,?,?) ON CONFLICT(source_key) DO UPDATE SET state='deleted',title='',readable_until=NULL,updated_at=excluded.updated_at",
            (report_id, raw_id, now, now),
        )
        for key in _derived_sources(db, report_id):
            row = db.execute(
                "SELECT source_type,source_id FROM kb_sources WHERE source_key=?", (key,)
            ).fetchone()
            db.execute(
                "INSERT INTO kb_tombstones VALUES(?,?,1,1,?) ON CONFLICT(source_type,source_id) DO UPDATE SET permanently_blocked=1",
                (*row, now),
            )
            db.execute(
                "UPDATE kb_sources SET state='deleted',title='',readable_until=NULL,updated_at=? WHERE source_key=?",
                (now, key),
            )
        kb_store._bump(db, generation=True)
    with kb_store.transaction(owner_user_id) as db:
        _scrub_hot(kb_store, db, report_id, now, deleted=True)
        kb_store._delete_nodes(db, _linked_nodes(db, report_id))
        db.execute(
            "DELETE FROM agent_source_refs WHERE source_id=? AND target_type NOT IN ('session','source')",
            (report_id,),
        )
        _rebuild_fts(db)
        kb_store._bump(db, generation=True)
    _rewrite_cold_sessions(kb_store, owner_user_id, report_id, now=now)
    return True


def replay_private_deletion_journal(kb_store, owner_user_id):
    validate_strict_user_id(owner_user_id)
    with kb_store.connection(owner_user_id), _cold_operations_lock(kb_store, owner_user_id):
        _reconcile_rewrites(kb_store, owner_user_id)
    spool = tempfile.TemporaryFile(mode="w+b")
    count = 0
    try:
        with _journal(kb_store, owner_user_id, create=False) as fd:
            with os.fdopen(os.dup(fd), "rb") as stream:
                stream.seek(0)
                while line := stream.readline(_MAX_JOURNAL_LINE + 1):
                    try:
                        if len(line) > _MAX_JOURNAL_LINE or not line.endswith(b"\n"):
                            raise ValueError
                        frame = json.loads(line)
                        if (
                            set(frame) != {"privateJournalVersion", "bytes", "sha256", "fact"}
                            or type(frame["privateJournalVersion"]) is not int
                            or frame["privateJournalVersion"] != 1
                        ):
                            raise ValueError
                        fact = frame["fact"]
                        payload = _json(fact).encode()
                        if (
                            type(frame["bytes"]) is not int
                            or len(payload) != frame["bytes"]
                            or hashlib.sha256(payload).hexdigest() != frame["sha256"]
                        ):
                            raise ValueError
                        if (
                            set(fact) != {"ownerUserId", "kind", "objectId", "at"}
                            or fact["kind"] != "report"
                            or fact["ownerUserId"] != owner_user_id
                            or type(fact["at"]) not in (int, float)
                        ):
                            raise ValueError
                        _journal_fact(owner_user_id, fact["objectId"], fact["at"])
                        spool.write(_json(fact).encode() + b"\n")
                        count += 1
                    except (ValueError, KeyError, TypeError, UnicodeError) as exc:
                        raise PrivateJournalError("invalid private deletion journal frame") from exc
    except FileNotFoundError:
        spool.close()
        return 0
    except BaseException:
        spool.close()
        raise
    # Validate the entire journal before applying any record. Never silently skip a tail.
    try:
        spool.seek(0)
        for raw in spool:
            fact = json.loads(raw)
            purge_deleted_report(
                kb_store,
                owner_user_id,
                fact["objectId"],
                now=fact["at"],
                write_private_journal=False,
            )
        return count
    finally:
        spool.close()


@contextmanager
def _cold_directory(kb_store, owner, key, *, create=False):
    if not isinstance(key, str) or not _COLD_KEY.fullmatch(key):
        raise ColdArchiveError("invalid cold storage key")
    with private_user_directory(kb_store.data_dir, owner, create=create) as user_dir:
        fd = os.dup(user_dir)
        try:
            for component in key.split("/")[:-1]:
                child = _private_child(fd, component, create=create)
                os.close(fd)
                fd = child
            yield fd, key.rsplit("/", 1)[1]
        finally:
            os.close(fd)


@contextmanager
def _cold_operations_lock(kb_store, owner):
    """Serialize archive publication and purge across independent pools/processes."""
    identity = (str(kb_store.data_dir), owner)
    held = getattr(_COLD_LOCK_STATE, "owners", None)
    if held is None:
        held = _COLD_LOCK_STATE.owners = set()
    if identity in held:
        yield
        return
    with private_user_directory(kb_store.data_dir, owner) as directory:
        fd = _regular_file(directory, ".cold-operations.lock", os.O_RDWR | os.O_CREAT)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            held.add(identity)
            _COLD_LOCK_STATE.depth = getattr(_COLD_LOCK_STATE, "depth", 0) + 1
            try:
                yield
            finally:
                _COLD_LOCK_STATE.depth -= 1
                held.remove(identity)
        finally:
            os.close(fd)


def _remove_unreferenced_archives(kb_store, owner, db):
    """Discard crash-left staging and uncommitted snapshots under the publication lock."""
    with private_user_directory(kb_store.data_dir, owner) as directory:
        try:
            cold = _private_child(directory, "cold")
        except FileNotFoundError:
            return
        try:
            try:
                sessions = _private_child(cold, "sessions")
            except FileNotFoundError:
                return
            try:
                for month in os.listdir(sessions):
                    if not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", month):
                        continue
                    month_fd = _private_child(sessions, month)
                    try:
                        for name in os.listdir(month_fd):
                            key = f"cold/sessions/{month}/{name}"
                            staged = re.fullmatch(r"(.+\.jsonl\.gz)\.[0-9a-f]{32}\.tmp", name)
                            if staged:
                                valid = _COLD_KEY.fullmatch(f"cold/sessions/{month}/{staged[1]}")
                            else:
                                valid = _COLD_KEY.fullmatch(key) and not _one(
                                    db,
                                    "SELECT 1 FROM agent_sessions WHERE cold_storage_key=? LIMIT 1",
                                    (key,),
                                )
                            if valid:
                                fd = _regular_file(month_fd, name, os.O_RDONLY)
                                os.close(fd)
                                os.unlink(name, dir_fd=month_fd)
                        os.fsync(month_fd)
                    finally:
                        os.close(month_fd)
            finally:
                os.close(sessions)
        finally:
            os.close(cold)


@contextmanager
def _record_iterator(records):
    iterator = iter(records)
    try:
        yield iterator
    finally:
        close = getattr(iterator, "close", None)
        if close is not None:
            close()


@contextmanager
def _record_index():
    with closing(sqlite3.connect("")) as seen:
        _execute(seen, "PRAGMA cache_size=-1024")
        _execute(seen, "PRAGMA temp_store=FILE")
        _execute(
            seen,
            "CREATE TABLE seen(kind TEXT,identity TEXT,PRIMARY KEY(kind,identity)) WITHOUT ROWID",
        )
        yield seen


def _unlink_staging(directory, temporary):
    try:
        os.unlink(temporary, dir_fd=directory)
    except FileNotFoundError:
        pass


def _stage_archive(kb_store, owner, key, records):
    with (
        _cold_errors(),
        _cold_directory(kb_store, owner, key, create=True) as (directory, filename),
    ):
        temporary = filename + "." + uuid4().hex + ".tmp"
        complete = False
        try:
            fd = _regular_file(directory, temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            try:
                sink = _ArchiveSink(fd)
                with (
                    _record_iterator(records) as iterator,
                    _record_index() as seen,
                    gzip.GzipFile(filename="", mode="wb", fileobj=sink, mtime=0) as compressed,
                ):
                    total, first = 0, True
                    for record in iterator:
                        line = _encode_line(record)
                        _validate_record(
                            record, filename.removesuffix(".jsonl.gz"), seen, first=first
                        )
                        first = False
                        total += len(line)
                        if total > _MAX_DECOMPRESSED_BYTES:
                            raise ColdArchiveError(
                                "decompressed byte limit exceeded", code="cold_decompressed_limit"
                            )
                        for start in range(0, len(line), _IO_CHUNK):
                            compressed.write(memoryview(line)[start : start + _IO_CHUNK])
                    if first:
                        raise ColdArchiveError(
                            "missing cold session header", code="cold_identity_mismatch"
                        )
                os.fsync(fd)
            finally:
                os.close(fd)
            os.fsync(directory)
            complete = True
            return temporary, sink.sha.hexdigest()
        finally:
            if not complete:
                _unlink_staging(directory, temporary)


def _write_archive(kb_store, owner, key, records):
    # Pin the directory before staging so publication/open failures still have a
    # descriptor through which the temporary file can always be removed.
    with (
        _cold_errors(),
        _cold_directory(kb_store, owner, key, create=True) as (directory, filename),
    ):
        temporary = None
        try:
            temporary, sha = _stage_archive(kb_store, owner, key, records)
            os.replace(temporary, filename, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
            return sha
        finally:
            if temporary is not None:
                _unlink_staging(directory, temporary)


@contextmanager
def _intent_directory(kb_store, owner, *, create=False):
    with private_user_directory(kb_store.data_dir, owner) as user_dir:
        cold = _private_child(user_dir, "cold", create=create)
        try:
            intents = _private_child(cold, ".rewrite-intents", create=create)
            try:
                yield intents
            finally:
                os.close(intents)
        finally:
            os.close(cold)


def _write_intent(kb_store, owner, intent):
    with _intent_directory(kb_store, owner, create=True) as directory:
        temporary = uuid4().hex + ".tmp"
        fd = _regular_file(directory, temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write((_json(intent) + "\n").encode())
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(
                temporary,
                intent["session_id"] + ".json",
                src_dir_fd=directory,
                dst_dir_fd=directory,
            )
            os.fsync(directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass


def _archive_hash(directory, name):
    fd = _regular_file(directory, name, os.O_RDONLY)
    with os.fdopen(fd, "rb") as stream:
        if os.fstat(stream.fileno()).st_size > 16 * 1024 * 1024:
            raise ColdArchiveError("compressed byte limit exceeded", code="cold_compressed_limit")
        sha = hashlib.sha256()
        while block := stream.read(65536):
            sha.update(block)
        return sha.hexdigest()


def _finish_rewrite(kb_store, owner, intent, *, staged_sha=None, generation=None):
    key = intent["cold_storage_key"]
    with kb_store.transaction(owner) as writer:
        if (
            generation is not None
            and _one(writer, "SELECT change_seq FROM agent_kb_meta")[0] != generation
        ):
            # Nothing was published. Remove this stale intent before releasing its
            # staging file; recovery must not commit an obsolete read snapshot.
            with _intent_directory(kb_store, owner) as directory:
                os.unlink(intent["session_id"] + ".json", dir_fd=directory)
                os.fsync(directory)
            raise ColdArchiveError("cold session changed during rewrite", code="cold_changed")
        row = writer.execute(
            "SELECT cold_storage_key,cold_sha256 FROM agent_sessions WHERE session_id=?",
            (intent["session_id"],),
        ).fetchone()
        if (
            row is None
            or row[0] != key
            or row[1] not in {intent["old_sha256"], intent["new_sha256"]}
        ):
            raise ColdArchiveError("rewrite intent conflicts with database", code="cold_changed")
        with _cold_directory(kb_store, owner, key) as (directory, filename):
            actual = (
                intent["old_sha256"]
                if staged_sha == intent["new_sha256"]
                else _archive_hash(directory, filename)
            )
            if actual == intent["old_sha256"] and actual != intent["new_sha256"]:
                if (
                    staged_sha != intent["new_sha256"]
                    and _archive_hash(directory, intent["staged_name"]) != intent["new_sha256"]
                ):
                    raise ColdArchiveError(
                        "rewrite staging SHA-256 mismatch", code="cold_hash_mismatch"
                    )
                os.replace(
                    intent["staged_name"], filename, src_dir_fd=directory, dst_dir_fd=directory
                )
            elif actual != intent["new_sha256"]:
                raise ColdArchiveError(
                    "cold archive SHA-256 mismatch during rewrite recovery",
                    code="cold_hash_mismatch",
                )
            # Recovery may see the renamed file before the original directory fsync.
            # Make the target durable even when it already has new_sha256.
            os.fsync(directory)
        writer.execute(
            "UPDATE agent_sessions SET cold_sha256=? WHERE session_id=? AND cold_sha256=?",
            (intent["new_sha256"], intent["session_id"], intent["old_sha256"]),
        )
        kb_store._bump(writer)
    # Only remove the durable recovery fact after the SQLite pointer commit.
    with _cold_directory(kb_store, owner, key) as (directory, _):
        try:
            os.unlink(intent["staged_name"], dir_fd=directory)
            os.fsync(directory)
        except FileNotFoundError:
            pass
    with _intent_directory(kb_store, owner) as directory:
        os.unlink(intent["session_id"] + ".json", dir_fd=directory)
        os.fsync(directory)


def _reconcile_rewrites(kb_store, owner):
    # Caller holds the cross-process cold-operations lock. Do this before orphan
    # cleanup, otherwise a recoverable staging file could be discarded.
    with tempfile.TemporaryFile(mode="w+b") as intents:
        _reconcile_rewrite_spool(kb_store, owner, intents)


def _reconcile_rewrite_spool(kb_store, owner, intents):
    try:
        with _intent_directory(kb_store, owner) as directory, os.scandir(directory) as entries:
            for entry in entries:
                name = entry.name
                if not name.endswith(".json"):
                    continue
                try:
                    validate_strict_user_id(name[:-5])
                    fd = _regular_file(directory, name, os.O_RDONLY)
                    with os.fdopen(fd, "rb") as stream:
                        encoded = stream.read(16385)
                    if len(encoded) > 16384:
                        raise ValueError("oversized rewrite intent")
                    intent = _parse_json(encoded)
                    if set(intent) != {
                        "session_id",
                        "cold_storage_key",
                        "old_sha256",
                        "new_sha256",
                        "staged_name",
                    }:
                        raise ValueError("invalid rewrite intent fields")
                    if intent["session_id"] != name[:-5] or not _COLD_KEY.fullmatch(
                        intent["cold_storage_key"]
                    ):
                        raise ValueError("invalid rewrite identity")
                    filename = intent["cold_storage_key"].rsplit("/", 1)[1]
                    if filename != name[:-5] + ".jsonl.gz" or not re.fullmatch(
                        re.escape(filename) + r"\.[0-9a-f]{32}\.tmp", intent["staged_name"]
                    ):
                        raise ValueError("invalid rewrite staging name")
                    if any(
                        not re.fullmatch(r"[0-9a-f]{64}", intent[k])
                        for k in ("old_sha256", "new_sha256")
                    ):
                        raise ValueError("invalid rewrite digest")
                    intents.write(_json(intent).encode() + b"\n")
                except (ValueError, TypeError, KeyError, OSError):
                    raise ColdArchiveError("invalid cold rewrite intent") from None
    except FileNotFoundError:
        return
    intents.seek(0)
    for raw in intents:
        try:
            _finish_rewrite(kb_store, owner, _parse_json(raw))
        except OSError:
            raise ColdArchiveError(
                "cold rewrite recovery file unavailable", code="cold_io_error"
            ) from None


# Explicit wire schema: unknown fields cannot smuggle unrelated session content.
_ROW_FIELDS = {
    "agent_sessions": {
        "session_id": "s",
        "study_id": "s?",
        "title": "s",
        "summary": "s",
        "memory_mode": "s",
        "consent_version": "s?",
        "notepad_json": "s",
        "created_at": "n",
        "last_active_at": "n",
        "archived_at": "n?",
        "cold_storage_key": "s?",
        "cold_sha256": "s?",
        "deleted_at": "n?",
    },
    "agent_turns": {
        "turn_id": "s",
        "session_id": "s",
        "state": "s",
        "created_at": "n",
        "completed_at": "n?",
    },
    "agent_messages": {
        "message_id": "s",
        "session_id": "s",
        "turn_id": "s?",
        "role": "s",
        "body": "s",
        "source_refs_json": "s",
        "created_at": "n",
    },
    "agent_turn_events": {
        "turn_id": "s",
        "seq": "i",
        "event_type": "s",
        "payload_json": "s",
        "source_refs_json": "s",
        "created_at": "n",
    },
    "agent_tool_calls": {
        "call_id": "s",
        "turn_id": "s",
        "tool_name": "s",
        "input_json": "s",
        "output_json": "s",
        "source_refs_json": "s",
        "created_at": "n",
    },
}


def _one(db, sql, params=()):
    with closing(db.execute(sql, params)) as cursor:
        return cursor.fetchone()


def _execute(db, sql, params=()):
    with closing(db.execute(sql, params)):
        pass


def _validate_record(record, session_id, seen, *, first):
    if not isinstance(record, dict) or set(record) != {"table", "row"}:
        raise ColdArchiveError("invalid cold session record")
    table, row = record["table"], record["row"]
    if not isinstance(table, str) or table not in _ROW_FIELDS or not isinstance(row, dict):
        raise ColdArchiveError("invalid cold session record")
    if (table == "agent_sessions") != first:
        raise ColdArchiveError("invalid cold session header", code="cold_identity_mismatch")
    fields = _ROW_FIELDS[table]
    optional = {"source_redacted"}
    if table == "agent_sessions":
        optional.add("source_refs_json")
    if not fields.keys() <= row.keys() or row.keys() - fields.keys() - optional:
        raise ColdArchiveError("invalid cold record schema")
    for key, kind in fields.items():
        value = row[key]
        if value is None and kind.endswith("?"):
            continue
        if kind[0] == "s":
            valid = isinstance(value, str)
        elif kind[0] == "i":
            valid = type(value) is int and 1 <= value <= 2**63 - 1
        else:
            valid = type(value) in (int, float) and math.isfinite(value)
        if not valid:
            raise ColdArchiveError("invalid cold record field")
    if "source_redacted" in row and type(row["source_redacted"]) is not bool:
        raise ColdArchiveError("invalid cold redaction marker")
    if "session_id" in row and row["session_id"] != session_id:
        raise ColdArchiveError("cold session identity mismatch", code="cold_identity_mismatch")
    for key in ("turn_id", "message_id", "call_id"):
        if row.get(key) is not None and not 1 <= len(row[key]) <= 200:
            raise ColdArchiveError("invalid cold record identity")
    if table == "agent_sessions":
        if row["memory_mode"] not in {"confirm_first", "auto_commit_with_undo"}:
            raise ColdArchiveError("invalid cold session state")
        if (
            row["memory_mode"] == "auto_commit_with_undo"
            and not (row["consent_version"] or "").strip()
        ):
            raise ColdArchiveError("invalid cold session consent")
        identity = session_id
    elif table == "agent_turns":
        if row["state"] not in {"prepared", "running", "completed", "cancelled", "failed"}:
            raise ColdArchiveError("invalid cold turn state")
        identity = row["turn_id"]
    else:
        if table == "agent_messages" and row["role"] not in {"user", "assistant", "tool", "system"}:
            raise ColdArchiveError("invalid cold message role")
        turn = row.get("turn_id")
        if turn is not None and not _one(
            seen, "SELECT 1 FROM seen WHERE kind='agent_turns' AND identity=?", (turn,)
        ):
            raise ColdArchiveError("cold turn identity mismatch", code="cold_identity_mismatch")
        identity = (
            f"{turn}:{row['seq']}"
            if table == "agent_turn_events"
            else row["message_id" if table == "agent_messages" else "call_id"]
        )
    for key, value in row.items():
        if key.endswith("_json"):
            if not isinstance(value, str):
                raise ColdArchiveError("invalid cold JSON field")
            nested = _parse_json(value)
            if key == "source_refs_json" and (
                not isinstance(nested, list)
                or len(nested) > _MAX_SOURCE_REFS
                or any(
                    not isinstance(ref, str)
                    and not (isinstance(ref, dict) and any(reference_pairs(ref)))
                    for ref in nested
                )
            ):
                raise ColdArchiveError("invalid cold source references")
    if _one(seen, "SELECT 1 FROM seen WHERE kind=? AND identity=?", (table, identity)):
        raise ColdArchiveError("duplicate cold record")
    _execute(seen, "INSERT INTO seen VALUES(?,?)", (table, identity))


def _decompressed_lines(stream, max_decompressed_bytes, max_line_bytes):
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    pending, total = bytearray(), 0
    while block := stream.read(_IO_CHUNK):
        if decoder.eof:
            raise ColdArchiveError("invalid gzip archive tail")
        while block:
            # max_length also caps the allocation for a single gzip bomb expansion.
            output = decoder.decompress(block, min(_IO_CHUNK, max_decompressed_bytes - total + 1))
            total += len(output)
            if total > max_decompressed_bytes:
                raise ColdArchiveError(
                    "decompressed byte limit exceeded", code="cold_decompressed_limit"
                )
            start = 0
            while start < len(output):
                end = output.find(b"\n", start)
                stop = len(output) if end < 0 else end + 1
                if len(pending) + stop - start > max_line_bytes:
                    raise ColdArchiveError(
                        "archive line byte limit exceeded", code="cold_line_limit"
                    )
                pending.extend(memoryview(output)[start:stop])
                start = stop
                if end >= 0:
                    yield pending
                    pending = bytearray()
            if decoder.unused_data:
                raise ColdArchiveError("invalid gzip archive tail")
            block = decoder.unconsumed_tail
    if not decoder.eof or pending:
        raise ColdArchiveError("truncated gzip JSONL archive")


@contextmanager
def _iter_archive(
    kb_store,
    owner,
    key,
    expected_sha,
    *,
    max_compressed_bytes,
    max_decompressed_bytes,
    max_line_bytes,
):
    """Authenticate and validate bounded disk spools before exposing any record.

    The compressed spool pins exactly the bytes we hashed even if another process
    mutates the source. Anonymous temporary files vanish on close or process exit.
    The SQLite identity index has a bounded page cache and never becomes a Python set.
    Caller owns the codec budget for this context's entire lifetime.
    """
    with _cold_errors(), tempfile.TemporaryFile() as packed, tempfile.TemporaryFile() as decoded:
        with _cold_directory(kb_store, owner, key) as (directory, filename):
            session_id = filename.removesuffix(".jsonl.gz")
            fd = _regular_file(directory, filename, os.O_RDONLY)
            try:
                if os.fstat(fd).st_size > max_compressed_bytes:
                    raise ColdArchiveError(
                        "compressed byte limit exceeded", code="cold_compressed_limit"
                    )
                sha, total = hashlib.sha256(), 0
                while block := os.read(fd, min(_IO_CHUNK, max_compressed_bytes - total + 1)):
                    total += len(block)
                    if total > max_compressed_bytes:
                        raise ColdArchiveError(
                            "compressed byte limit exceeded", code="cold_compressed_limit"
                        )
                    sha.update(block)
                    packed.write(block)
                if sha.hexdigest() != expected_sha:
                    raise ColdArchiveError(
                        "cold archive SHA-256 mismatch", code="cold_hash_mismatch"
                    )
            finally:
                os.close(fd)
        packed.seek(0)
        with _record_index() as seen:
            first = True
            for line in _decompressed_lines(packed, max_decompressed_bytes, max_line_bytes):
                record = _parse_json(line)
                _validate_record(record, session_id, seen, first=first)
                first = False
                decoded.write(line)
            if first:
                raise ColdArchiveError("missing cold session header", code="cold_identity_mismatch")
        decoded.seek(0)

        def records():
            with _cold_errors():
                while line := decoded.readline(max_line_bytes + 1):
                    yield _parse_json(line)

        with closing(records()) as iterator:
            yield iterator


def _materialize(records, reservation, max_result_bytes):
    result = ColdSessionRecords()
    result._own(reservation)
    used = sys.getsizeof(result) + 1024  # Reservation/finalizer bookkeeping as well as the list.
    try:
        for record in records:
            # Include list capacity growth and conservatively count shared strings
            # per occurrence; user-created copies/mutations are caller-owned memory.
            used += _decoded_size(record) + 16
            if used > max_result_bytes:
                raise ColdArchiveError(
                    "decoded result byte limit exceeded", code="cold_result_limit"
                )
            result.append(record)
        if used > max_result_bytes:
            raise ColdArchiveError("decoded result byte limit exceeded", code="cold_result_limit")
        result._decoded_bytes = used
        return result
    except BaseException:
        result.close()
        raise


def _read_archive(
    kb_store,
    owner,
    key,
    expected_sha,
    *,
    max_compressed_bytes,
    max_decompressed_bytes,
    max_line_bytes,
):
    """Compatibility for runtime callers of the old private list API.

    New storage rewrites use _iter_archive directly. Legacy callers may already
    hold an owner/cold lock, so budget acquisition here must never wait.
    """
    _limits(max_compressed_bytes, max_decompressed_bytes, max_line_bytes, 0)
    scratch = _scratch_bytes(max_line_bytes, max_decompressed_bytes)
    reservation = _COLD_BUDGET.acquire(scratch + _MAX_DECOMPRESSED_BYTES, 0)
    try:
        with _iter_archive(
            kb_store,
            owner,
            key,
            expected_sha,
            max_compressed_bytes=max_compressed_bytes,
            max_decompressed_bytes=max_decompressed_bytes,
            max_line_bytes=max_line_bytes,
        ) as records:
            result = _materialize(records, reservation, _MAX_DECOMPRESSED_BYTES)
        reservation.shrink(result._decoded_bytes)
        return result
    except BaseException:
        reservation.release()
        raise


def _bounded_rows(db, table, where, params):
    # The SQL preflight fetches only an integer. Never pull an unchecked TEXT/BLOB
    # into Python, including the session header. Callers keep a read snapshot.
    columns = _ROW_FIELDS[table]
    size = "+".join(f"COALESCE(length(CAST({column} AS BLOB)),0)" for column in columns)
    if _one(
        db,
        f"SELECT 1 FROM {table} WHERE ({where}) AND ({size})>? LIMIT 1",
        (*params, _MAX_LINE_BYTES),
    ):
        raise ColdArchiveError("archive row byte limit exceeded", code="cold_line_limit")
    with closing(
        db.execute(f"SELECT {' ,'.join(columns)} FROM {table} WHERE {where} ORDER BY rowid", params)
    ) as rows:
        for row in rows:
            yield dict(row)


def _bounded_source_ids(db, query, params=()):
    count, size = _one(
        db,
        f"SELECT count(*),COALESCE(sum(length(CAST(source_id AS BLOB))),0) FROM ({query})",
        params,
    )
    if count > _MAX_SOURCE_REFS or size > _MAX_LINE_BYTES // 2:
        raise ColdArchiveError("cold source reference limit exceeded", code="cold_line_limit")
    with closing(db.execute(query, params)) as rows:
        return [row[0] for row in rows]


def _bounded_ancestors(db, sources):
    return _bounded_source_ids(
        db,
        """WITH RECURSIVE ancestors(source_id) AS (
        SELECT source_key FROM kb_sources WHERE source_key IN (SELECT value FROM json_each(?))
        UNION SELECT r.source_id FROM ancestors a CROSS JOIN agent_source_refs r
          ON r.target_type='source' AND r.target_id=a.source_id
    ) SELECT source_id FROM ancestors""",
        (_json(sources),),
    )


def _payload_records(db, session):
    session_id = session["session_id"]
    with closing(_bounded_rows(db, "agent_sessions", "session_id=?", (session_id,))) as rows:
        session_row = next(rows, None)
    if session_row is None:
        raise ColdArchiveError("cold session unavailable", code="cold_unavailable")
    query = "SELECT DISTINCT source_id FROM agent_source_refs WHERE target_type IN ('notepad','session') AND target_id=?"
    session_row["source_refs_json"] = _json(
        _bounded_source_ids(db, query + " ORDER BY source_id", (session_id,))
    )
    yield dict(table="agent_sessions", row=session_row)
    for table in _ARCHIVE_TABLES:
        where = (
            "turn_id IN (SELECT turn_id FROM agent_turns WHERE session_id=?)"
            if table in {"agent_turn_events", "agent_tool_calls"}
            else "session_id=?"
        )
        with closing(_bounded_rows(db, table, where, (session_id,))) as rows:
            for row in rows:
                yield dict(table=table, row=row)


def archive_inactive_sessions(kb_store, owner_user_id, *, now=None, inactive_seconds=180 * 86400):
    lease = _COLD_BUDGET.acquire(_scratch_bytes(_MAX_LINE_BYTES, _MAX_DECOMPRESSED_BYTES), 0)
    try:
        with (
            _cold_errors(),
            kb_store.connection(owner_user_id) as db,
            _cold_operations_lock(kb_store, owner_user_id),
        ):
            _reconcile_rewrites(kb_store, owner_user_id)
            _remove_unreferenced_archives(kb_store, owner_user_id, db)
            try:
                return _archive_inactive_sessions(
                    kb_store, owner_user_id, now=now, inactive_seconds=inactive_seconds
                )
            finally:
                _remove_unreferenced_archives(kb_store, owner_user_id, db)
    finally:
        lease.release()


def _archive_inactive_sessions(kb_store, owner_user_id, *, now, inactive_seconds):
    now = kb_store._now(now)
    if type(inactive_seconds) not in (int, float) or inactive_seconds < 0:
        raise ValueError("invalid inactivity period")
    count = 0
    with kb_store.connection(owner_user_id) as db:
        candidates = _session_ids(
            db,
            "deleted_at IS NULL AND archived_at IS NULL AND last_active_at<=? AND NOT EXISTS(SELECT 1 FROM agent_turns t WHERE t.session_id=agent_sessions.session_id AND t.state IN ('prepared','running'))",
            (now - inactive_seconds,),
        )
        for session_id in candidates:
            validate_strict_user_id(session_id)
            key = f"cold/sessions/{datetime.fromtimestamp(now, timezone.utc):%Y-%m}/{session_id}.jsonl.gz"
            # Snapshot under a read transaction; no write lock during compression/fsync.
            db.execute("BEGIN")
            try:
                session = {"session_id": session_id}
                generation = db.execute("SELECT change_seq FROM agent_kb_meta").fetchone()[0]
                sha = _write_archive(
                    kb_store,
                    owner_user_id,
                    key,
                    _redact_records(db, _payload_records(db, session), now),
                )
            finally:
                db.rollback()
            with kb_store.transaction(owner_user_id) as writer:
                with closing(
                    _bounded_rows(writer, "agent_sessions", "session_id=?", (session_id,))
                ) as rows:
                    current = next(rows, None)
                if (
                    current is None
                    or current["deleted_at"] is not None
                    or current["archived_at"] is not None
                    or now - current["last_active_at"] < inactive_seconds
                    or writer.execute("SELECT change_seq FROM agent_kb_meta").fetchone()[0]
                    != generation
                    or writer.execute(
                        "SELECT 1 FROM agent_turns WHERE session_id=? AND state IN ('prepared','running')",
                        (session_id,),
                    ).fetchone()
                ):
                    continue  # Unreferenced archive is never visible through the loader.
                writer.execute(
                    "UPDATE agent_sessions SET cold_storage_key=?,cold_sha256=?,archived_at=? WHERE session_id=?",
                    (key, sha, now, session_id),
                )
                source_id = "session:" + session_id
                session_sources = _bounded_source_ids(
                    writer,
                    "SELECT source_id FROM agent_source_refs WHERE target_type='session' AND target_id=?",
                    (session_id,),
                )
                session_sources = _bounded_ancestors(writer, session_sources)
                denied = False
                for ref in session_sources:
                    try:
                        kb_store._source(writer, ref, now)
                    except SourceDeletedError:
                        denied = True
                writer.execute(
                    "INSERT OR IGNORE INTO kb_sources VALUES(?,?,'session','1',?,?,'ready',NULL,?,?)",
                    (
                        source_id,
                        session_id,
                        current["study_id"],
                        "" if denied else current["title"][:256],
                        now,
                        now,
                    ),
                )
                if not denied:
                    node_id = source_id + ":summary"
                    kb_store._refs(writer, session_sources, "source", source_id, now)
                    remaining = MAX_RETAINED_SUMMARY_CHARS
                    for ref in _bounded_ancestors(writer, [source_id, *session_sources]):
                        ancestor, _ = kb_store._source(writer, ref, now)
                        if ancestor["source_type"] == "report":
                            remaining = min(
                                remaining,
                                max(
                                    0,
                                    MAX_RETAINED_SUMMARY_CHARS
                                    - _summary_chars(writer, ref, exclude_node=node_id),
                                ),
                            )
                    title = current["title"][: min(256, remaining)]
                    body = (current["summary"] or "Archived session")[: remaining - len(title)]
                    kb_store._node(
                        writer,
                        node_id,
                        source_id,
                        level=1,
                        kind="session_summary",
                        retention_class="user_summary" if remaining else "metadata",
                        title=title if remaining else source_id,
                        body=body if remaining else "",
                        session_id=session_id,
                        source_refs=session_sources,
                        now=now,
                    )
                while True:
                    with closing(
                        writer.execute(
                            "SELECT node_id FROM kb_nodes WHERE session_id=? AND level>=2 AND memory_id IS NULL AND note_id IS NULL ORDER BY level DESC,node_id LIMIT 128",
                            (session_id,),
                        )
                    ) as nodes:
                        detail_nodes = [row[0] for row in nodes]
                    if not detail_nodes:
                        break
                    kb_store._delete_nodes(writer, detail_nodes)
                # Keep provenance refs: they are needed to scrub cold records after deletion.
                writer.execute("DELETE FROM agent_messages WHERE session_id=?", (session_id,))
                writer.execute("DELETE FROM agent_turns WHERE session_id=?", (session_id,))
                kb_store._bump(writer)
                count += 1
    return count


def _record_tainted(db, row, targets, now, force_source):
    # The record is already bounded by the streaming decoder. Only reference
    # fields enter the JSON table; prose and arbitrary JSON strings never do.
    from .revocation_log import KINDS, revocation_selector

    pairs = []
    for typed, identity in reference_pairs(row):
        pairs.append((typed, identity))
        if typed == "source":
            source = _one(
                db, "SELECT source_type,source_id FROM kb_sources WHERE source_key=?", (identity,)
            )
            if source:
                pairs.append(tuple(source))
                if source[0] in KINDS:
                    pairs.append((source[0], revocation_selector(source[0], source[1])))
        elif typed in KINDS:
            pairs.append((typed, revocation_selector(typed, identity)))
    force_kind, force_identity = (
        force_source if isinstance(force_source, tuple) else ("source", force_source)
    )
    sql = f"""WITH RECURSIVE denied(kind,identity) AS (
        SELECT source_type,source_id FROM kb_tombstones WHERE permanently_blocked=1
        UNION SELECT 'source',source_key FROM kb_sources s
          WHERE state IN ('deleted','blocked','summary_only') OR NOT {_readable_sql("s")}
        UNION SELECT ?,? WHERE ? IS NOT NULL
        UNION SELECT 'source',r.target_id FROM denied d JOIN agent_source_refs r
          ON d.kind='source' AND r.source_id=d.identity AND r.target_type='source'
        UNION SELECT 'source',s.source_key FROM denied d JOIN kb_sources s
          ON s.source_type=d.kind AND s.source_id=d.identity
        UNION SELECT s.source_type,s.source_id FROM denied d JOIN kb_sources s
          ON d.kind='source' AND s.source_key=d.identity
    ) SELECT 1 WHERE EXISTS (
        SELECT 1 FROM agent_source_refs r JOIN denied d ON d.kind='source' AND d.identity=r.source_id
        WHERE (r.target_type=? AND r.target_id=?) OR (r.target_type=? AND r.target_id=?)
    ) OR EXISTS (
        SELECT 1 FROM json_each(?) j JOIN denied d
        ON json_extract(j.value,'$[1]')=d.identity
        AND json_extract(j.value,'$[0]')=d.kind
    )"""
    return (
        _one(
            db,
            sql,
            (
                now,
                force_kind,
                force_identity,
                force_identity,
                *targets[0],
                *targets[-1],
                _json(pairs),
            ),
        )
        is not None
    )


def _redact_records(db, records, now, *, force_source=None):
    session_blocked, first = False, True
    with _record_iterator(records) as iterator:
        for record in iterator:
            row, table = record["row"], record["table"]
            if first:
                if table != "agent_sessions":
                    raise ColdArchiveError(
                        "missing cold session header", code="cold_identity_mismatch"
                    )
                session_blocked = _record_tainted(
                    db,
                    row,
                    (("session", row["session_id"]), ("notepad", row["session_id"])),
                    now,
                    force_source,
                )
                first = False
            elif table == "agent_sessions":
                raise ColdArchiveError(
                    "duplicate cold session header", code="cold_identity_mismatch"
                )
            if table == "agent_messages":
                target = ("message", row["message_id"])
            elif table == "agent_turn_events":
                target = ("event", f"{row['turn_id']}:{row['seq']}")
            elif table == "agent_tool_calls":
                target = ("tool", row["call_id"])
            elif table == "agent_turns":
                target = ("turn", row["turn_id"])
            else:
                target = ("notepad", row["session_id"])
            if session_blocked or _record_tainted(db, row, (target,), now, force_source):
                row = dict(row)  # At most one bounded record, never a second payload list.
                if table == "agent_messages":
                    row.update(body="", source_refs_json="[]")
                elif table == "agent_turn_events":
                    row.update(payload_json="{}", source_refs_json="[]")
                elif table == "agent_tool_calls":
                    row.update(input_json="{}", output_json="{}", source_refs_json="[]")
                elif table == "agent_sessions":
                    row.update(notepad_json="{}", summary="", title="", source_refs_json="[]")
                row["source_redacted"] = True
            yield dict(table=table, row=row)


def _cold_state(kb_store, db, session_id):
    # The mandatory connection gate replays explicit session revocations into
    # deleted_at. A session-source tombstone can instead mean report-derived
    # content was denied; that archive remains readable after redaction.
    if _one(
        db,
        "SELECT 1 FROM agent_sessions WHERE session_id=? AND (length(CAST(cold_storage_key AS BLOB))>200 OR length(CAST(cold_sha256 AS BLOB))>64)",
        (session_id,),
    ):
        raise ColdArchiveError("invalid cold pointer", code="cold_identity_mismatch")
    row = _one(
        db,
        "SELECT cold_storage_key,cold_sha256,archived_at,deleted_at FROM agent_sessions WHERE session_id=?",
        (session_id,),
    )
    if row is None or row[2] is None or row[3] is not None or not row[0]:
        raise ColdArchiveError("cold session unavailable", code="cold_unavailable")
    if not _COLD_KEY.fullmatch(row[0]) or row[0].rsplit("/", 1)[-1] != session_id + ".jsonl.gz":
        raise ColdArchiveError("cold session identity mismatch", code="cold_identity_mismatch")
    if not isinstance(row[1], str) or not re.fullmatch(r"[0-9a-f]{64}", row[1]):
        raise ColdArchiveError("invalid cold digest")
    return tuple(row)


@contextmanager
def _iter_cold_session(
    kb_store,
    owner,
    session_id,
    *,
    now,
    max_compressed_bytes,
    max_decompressed_bytes,
    max_line_bytes,
):
    with _cold_errors(), kb_store.connection(owner) as db, _cold_operations_lock(kb_store, owner):
        _reconcile_rewrites(kb_store, owner)
        original = _cold_state(kb_store, db, session_id)
        with _iter_archive(
            kb_store,
            owner,
            original[0],
            original[1],
            max_compressed_bytes=max_compressed_bytes,
            max_decompressed_bytes=max_decompressed_bytes,
            max_line_bytes=max_line_bytes,
        ) as records:
            generation = _one(db, "SELECT change_seq FROM agent_kb_meta")[0]

            def checked():
                with _cold_errors():
                    # Recheck after all I/O and again between records. Retention and
                    # deletion facts always come from the current DB, never the header.
                    if _cold_state(kb_store, db, session_id) != original:
                        raise ColdArchiveError(
                            "cold session changed during load", code="cold_changed"
                        )
                    with closing(_redact_records(db, records, kb_store._now(now))) as redacted:
                        for record in redacted:
                            if (
                                _cold_state(kb_store, db, session_id) != original
                                or _one(db, "SELECT change_seq FROM agent_kb_meta")[0] != generation
                            ):
                                raise ColdArchiveError(
                                    "cold session changed during load", code="cold_changed"
                                )
                            yield record
                    if _cold_state(kb_store, db, session_id) != original:
                        raise ColdArchiveError(
                            "cold session changed during load", code="cold_changed"
                        )

            with closing(checked()) as iterator:
                yield iterator


@contextmanager
def iter_cold_session(
    kb_store,
    owner_user_id,
    session_id,
    *,
    now=None,
    max_compressed_bytes=16 * 1024 * 1024,
    max_decompressed_bytes=64 * 1024 * 1024,
    max_line_bytes=256 * 1024,
    budget_timeout: float = 10.0,
) -> Iterator[Iterator[dict[str, Any]]]:
    """Yield a bounded, authenticated stream; consume it within the with block.

    Retaining yielded records outside the iterator is caller-owned memory. Use
    load_cold_session when the storage layer should budget a materialized result.
    """
    validate_strict_user_id(owner_user_id)
    validate_strict_user_id(session_id)
    _limits(max_compressed_bytes, max_decompressed_bytes, max_line_bytes, budget_timeout)
    lease = _COLD_BUDGET.acquire(
        _scratch_bytes(max_line_bytes, max_decompressed_bytes),
        0 if getattr(_COLD_LOCK_STATE, "depth", 0) else budget_timeout,
    )
    try:
        with _iter_cold_session(
            kb_store,
            owner_user_id,
            session_id,
            now=now,
            max_compressed_bytes=max_compressed_bytes,
            max_decompressed_bytes=max_decompressed_bytes,
            max_line_bytes=max_line_bytes,
        ) as records:
            yield records
    finally:
        lease.release()


def load_cold_session(
    kb_store,
    owner_user_id,
    session_id,
    *,
    now=None,
    max_compressed_bytes=16 * 1024 * 1024,
    max_decompressed_bytes=64 * 1024 * 1024,
    max_line_bytes=256 * 1024,
    max_result_bytes=64 * 1024 * 1024,
    budget_timeout: float = 10.0,
) -> ColdSessionRecords:
    validate_strict_user_id(owner_user_id)
    validate_strict_user_id(session_id)
    _limits(
        max_compressed_bytes,
        max_decompressed_bytes,
        max_line_bytes,
        budget_timeout,
        max_result_bytes,
    )
    # Reserve the entire result allowance before entering any owner/cold lock.
    # This avoids multiple accumulating readers waiting on each other's budget.
    scratch = _scratch_bytes(max_line_bytes, max_decompressed_bytes)
    reservation = _COLD_BUDGET.acquire(
        scratch + max_result_bytes, 0 if getattr(_COLD_LOCK_STATE, "depth", 0) else budget_timeout
    )
    try:
        with _iter_cold_session(
            kb_store,
            owner_user_id,
            session_id,
            now=now,
            max_compressed_bytes=max_compressed_bytes,
            max_decompressed_bytes=max_decompressed_bytes,
            max_line_bytes=max_line_bytes,
        ) as records:
            result = _materialize(records, reservation, max_result_bytes)
        reservation.shrink(result._decoded_bytes)
        return result
    except BaseException:
        reservation.release()
        raise


def _session_ids(db, where, params=()):
    last = ""
    while True:
        # A page contains only bounded UUIDs, never session payload columns.
        with closing(
            db.execute(
                f"SELECT CASE WHEN length(CAST(session_id AS BLOB))=36 THEN session_id END FROM agent_sessions WHERE ({where}) AND session_id>? ORDER BY session_id LIMIT 128",
                (*params, last),
            )
        ) as cursor:
            page = cursor.fetchall()
        if not page:
            return
        for row in page:
            last = validate_strict_user_id(row[0])
            yield last


def _rewrite_cold_sessions(kb_store, owner, report_id, *, now):
    # Replay may already own a private connection/transaction. Fail promptly under
    # contention instead of waiting for a loader that needs that same connection.
    lease = _COLD_BUDGET.acquire(_scratch_bytes(_MAX_LINE_BYTES, _MAX_DECOMPRESSED_BYTES), 0)
    try:
        with (
            _cold_errors(),
            kb_store.connection(owner) as db,
            _cold_operations_lock(kb_store, owner),
        ):
            _reconcile_rewrites(kb_store, owner)
            _remove_unreferenced_archives(kb_store, owner, db)
            _rewrite_referenced_cold_sessions(kb_store, owner, report_id, now=now, _reserved=True)
    finally:
        lease.release()


def _staging_referenced(kb_store, owner, intent):
    try:
        with _intent_directory(kb_store, owner) as directory:
            fd = _regular_file(directory, intent["session_id"] + ".json", os.O_RDONLY)
            try:
                value = _parse_json(os.read(fd, 16385))
            finally:
                os.close(fd)
            if not isinstance(value, dict):
                raise ColdArchiveError("invalid cold rewrite intent")
            return value.get("staged_name") == intent["staged_name"]
    except FileNotFoundError:
        return False


def _rewrite_referenced_cold_sessions(kb_store, owner, report_id, *, now, _reserved=False):
    lease = (
        None
        if _reserved
        else _COLD_BUDGET.acquire(_scratch_bytes(_MAX_LINE_BYTES, _MAX_DECOMPRESSED_BYTES), 0)
    )
    try:
        with _cold_errors():
            _stream_referenced_cold_sessions(kb_store, owner, report_id, now=now)
    finally:
        if lease is not None:
            lease.release()


def _stream_referenced_cold_sessions(kb_store, owner, report_id, *, now):
    with kb_store.connection(owner) as db:
        for session_id in _session_ids(db, "cold_storage_key IS NOT NULL AND deleted_at IS NULL"):
            session = _cold_state(kb_store, db, session_id)
            with _cold_directory(kb_store, owner, session[0]) as (directory, _):
                staged, intent = None, None
                nested = db.in_transaction
                if not nested:
                    _execute(db, "BEGIN")
                try:
                    generation = _one(db, "SELECT change_seq FROM agent_kb_meta")[0]
                    try:
                        with _iter_archive(
                            kb_store,
                            owner,
                            session[0],
                            session[1],
                            max_compressed_bytes=_MAX_COMPRESSED_BYTES,
                            max_decompressed_bytes=_MAX_DECOMPRESSED_BYTES,
                            max_line_bytes=_MAX_LINE_BYTES,
                        ) as records:
                            with closing(
                                _redact_records(db, records, now, force_source=report_id)
                            ) as cleaned:
                                staged, sha = _stage_archive(kb_store, owner, session[0], cleaned)
                    finally:
                        if not nested:
                            db.rollback()
                    if sha == session[1]:
                        continue
                    intent = dict(
                        session_id=session_id,
                        cold_storage_key=session[0],
                        old_sha256=session[1],
                        new_sha256=sha,
                        staged_name=staged,
                    )
                    _write_intent(kb_store, owner, intent)
                    _finish_rewrite(kb_store, owner, intent, staged_sha=sha, generation=generation)
                finally:
                    # A durable intent owns its staging file after a simulated
                    # crash. Unowned staging is always removed on caught failures.
                    if staged is not None and (
                        intent is None or not _staging_referenced(kb_store, owner, intent)
                    ):
                        _unlink_staging(directory, staged)
