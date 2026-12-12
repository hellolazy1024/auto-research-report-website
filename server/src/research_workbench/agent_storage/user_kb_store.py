"""Owner-only private KB storage. No role, administrator, or cross-owner read API.

The service supplies the authenticated owner's UUID; possession of a UUID is not
HTTP authorization. All content is confined to that owner's pinned private DB.
"""

import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import threading
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep, time
from typing import Any
from uuid import UUID, uuid4

from ..runtime import open_private_directory
from .control_schema import _ControlPathGuard, _open_control, _proc_fd_available
from .history_refs import history_message
from .note_quota import QUOTA_KEY, active_note_count, install_note_quota
from .note_sync import (
    EXPIRY_MIGRATION,
    EXPORT_READ_INDEXES,
    MAX_NOTE_VERSION,
    install_expiry_tracking,
    install_export_sequence,
    install_repair_tracking,
    item_key,
    migrate_before_redaction,
)
from .note_targets import sanitize_report_target
from .research_schema import ensure_research_schema
from .session_titles import DEFAULT_TITLES, apply_initial_title, install_session_titles
from .writer_metrics import writer_attempt

Pathish = str | os.PathLike[str]

MAX_RETAINED_SUMMARY_CHARS = 1200
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_TOKENS = re.compile(
    r"[A-Za-z0-9]+(?:[-_.][A-Za-z0-9]+)*|[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U0002fa1f]+"
)


class InvalidUserIdError(ValueError):
    pass


class OwnerMismatchError(ValueError):
    pass


class ConnectionPoolExhaustedError(TimeoutError):
    pass


class SourceDeletedError(ValueError):
    code = "source_deleted"


class SourceArchivedError(ValueError):
    code = "source_archived"


MAX_ACTIVE_NOTES = 1000


class NoteLimitError(ValueError):
    code = "note_limit_reached"
    status_code = 409


class VersionConflictError(ValueError):
    code = "version_conflict"
    status_code = 409


def validate_strict_user_id(user_id: str) -> str:
    if (
        not isinstance(user_id, str)
        or not _UUID.fullmatch(user_id)
        or str(UUID(user_id)) != user_id
    ):
        raise InvalidUserIdError("canonical lowercase UUID required")
    return user_id


def _tokens(text):
    if not isinstance(text, str):
        raise ValueError("text required")
    result = []
    for match in _TOKENS.finditer(text):
        token = match.group()
        if token.isascii():
            result.append(token)
        else:
            result.extend(token[i : i + 2] for i in range(len(token) - 1))
            result.extend(token)
    return list(dict.fromkeys(result))


def build_search_text(text: str) -> str:
    return " ".join(_tokens(text))


def build_safe_fts_query(query: str) -> str:
    # Every input token is a literal phrase, including ASCII FTS reserved words.
    # AND joins CJK bigrams/unigrams: a long Chinese word must match all its pieces.
    return " AND ".join(
        '"' + token.replace('"', '""') + '"' for token in _tokens(query[:4096])[:128]
    )


def _json(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _version(value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError("positive integer version required")
    return value


def _private_child(parent_fd, name, *, create=False):
    if name in {"", ".", ".."} or "/" in name or "\\" in name:
        raise ValueError("invalid directory component")
    created = False
    if create:
        try:
            os.mkdir(name, mode=0o700, dir_fd=parent_fd)
            os.fsync(parent_fd)
            created = True
        except FileExistsError:
            pass
    fd = os.open(
        name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent_fd
    )
    try:
        if created:
            os.fchmod(fd, 0o700)
        if os.fstat(fd).st_mode & 0o077:
            raise ValueError("private directories require 0700")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _regular_file(parent_fd, name, flags, *, tighten=False):
    if not name or name in {".", ".."} or "/" in name or "\\" in name:
        raise ValueError("invalid file component")
    fd = os.open(
        name, flags | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600, dir_fd=parent_fd
    )
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("private file must be regular with a single link")
        if tighten:
            os.fchmod(fd, 0o600)
        elif info.st_mode & 0o077:
            raise ValueError("private files require 0600")
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def private_user_directory(data_dir, owner_user_id, *, create=False):
    owner = validate_strict_user_id(owner_user_id)
    path = Path(data_dir)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("absolute symlink-free data directory required")
    fd = open_private_directory(path, create=create)
    try:
        child = _private_child(fd, "private-agents", create=create)
        os.close(fd)
        fd = child
        child = _private_child(fd, owner, create=create)
        os.close(fd)
        fd = child
        yield fd
    finally:
        os.close(fd)


KB_DDL = """
CREATE TABLE agent_kb_meta (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1),owner_user_id TEXT NOT NULL UNIQUE,
 schema_version INTEGER NOT NULL CHECK(schema_version=1),
 kb_generation INTEGER NOT NULL CHECK(kb_generation>=1),change_seq INTEGER NOT NULL DEFAULT 0 CHECK(change_seq>=0)
);
CREATE TABLE agent_sessions (
 session_id TEXT PRIMARY KEY,study_id TEXT,title TEXT NOT NULL DEFAULT '',summary TEXT NOT NULL DEFAULT '',
 memory_mode TEXT NOT NULL DEFAULT 'confirm_first' CHECK(memory_mode IN ('confirm_first','auto_commit_with_undo')),
 consent_version TEXT,notepad_json TEXT NOT NULL DEFAULT '{}',created_at REAL NOT NULL,last_active_at REAL NOT NULL,
 archived_at REAL,cold_storage_key TEXT,cold_sha256 TEXT,deleted_at REAL,
 CHECK(memory_mode='confirm_first' OR length(trim(consent_version))>0 AND consent_version IS NOT NULL)
);
CREATE TABLE agent_turns (
 turn_id TEXT PRIMARY KEY,session_id TEXT NOT NULL REFERENCES agent_sessions(session_id) ON DELETE CASCADE,
 state TEXT NOT NULL CHECK(state IN ('prepared','running','completed','cancelled','failed')),created_at REAL NOT NULL,completed_at REAL
);
CREATE TABLE agent_messages (
 message_id TEXT PRIMARY KEY,session_id TEXT NOT NULL REFERENCES agent_sessions(session_id) ON DELETE CASCADE,
 turn_id TEXT REFERENCES agent_turns(turn_id) ON DELETE CASCADE,role TEXT NOT NULL CHECK(role IN ('user','assistant','tool','system')),
 body TEXT NOT NULL,source_refs_json TEXT NOT NULL DEFAULT '[]',created_at REAL NOT NULL
);
CREATE TABLE agent_turn_events (
 turn_id TEXT NOT NULL REFERENCES agent_turns(turn_id) ON DELETE CASCADE,seq INTEGER NOT NULL CHECK(seq>=1),
 event_type TEXT NOT NULL,payload_json TEXT NOT NULL CHECK(length(CAST(payload_json AS BLOB))<=60000),
 source_refs_json TEXT NOT NULL DEFAULT '[]',created_at REAL NOT NULL,PRIMARY KEY(turn_id,seq)
);
CREATE UNIQUE INDEX agent_turn_completed_once ON agent_turn_events(turn_id) WHERE event_type='turn.completed';
CREATE TABLE agent_tool_calls (
 call_id TEXT PRIMARY KEY,turn_id TEXT NOT NULL REFERENCES agent_turns(turn_id) ON DELETE CASCADE,
 tool_name TEXT NOT NULL,input_json TEXT NOT NULL DEFAULT '{}',output_json TEXT NOT NULL DEFAULT '{}',
 source_refs_json TEXT NOT NULL DEFAULT '[]',created_at REAL NOT NULL
);
CREATE TABLE agent_memories (
 memory_id TEXT PRIMARY KEY,session_id TEXT NOT NULL REFERENCES agent_sessions(session_id),body TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('proposed','committed','retracted')),version INTEGER NOT NULL DEFAULT 1 CHECK(version>=1),
 consent_version TEXT,source_refs_json TEXT NOT NULL DEFAULT '[]',created_at REAL NOT NULL,updated_at REAL NOT NULL,deleted_at REAL,
 write_policy TEXT NOT NULL DEFAULT 'legacy' CHECK(write_policy IN ('legacy','silent_auto_v2'))
);
CREATE TABLE kb_sources (
 source_key TEXT PRIMARY KEY,source_id TEXT NOT NULL,source_type TEXT NOT NULL,source_version TEXT NOT NULL DEFAULT '1' CHECK(length(source_version)>0),
 study_id TEXT,title TEXT NOT NULL DEFAULT '',state TEXT NOT NULL CHECK(state IN ('ready','blocked','summary_only','deleted')),
 readable_until REAL CHECK(readable_until IS NULL OR (typeof(readable_until) IN ('integer','real') AND readable_until > 0 AND readable_until < 9e999)),created_at REAL NOT NULL,updated_at REAL NOT NULL,UNIQUE(source_type,source_id)
);
CREATE TABLE kb_nodes (
 id INTEGER PRIMARY KEY,node_id TEXT NOT NULL UNIQUE,source_id TEXT NOT NULL REFERENCES kb_sources(source_key) ON DELETE CASCADE,
 parent_id INTEGER REFERENCES kb_nodes(id) ON DELETE CASCADE,level INTEGER NOT NULL CHECK(level BETWEEN 0 AND 3),kind TEXT NOT NULL,
 retention_class TEXT NOT NULL CHECK(retention_class IN ('metadata','source_excerpt','user_summary','user_note')),
 title TEXT NOT NULL DEFAULT '',body TEXT NOT NULL DEFAULT '',search_text TEXT NOT NULL DEFAULT '',
 study_id TEXT,session_id TEXT REFERENCES agent_sessions(session_id),memory_id TEXT REFERENCES agent_memories(memory_id),
 note_id TEXT,created_at REAL NOT NULL,updated_at REAL NOT NULL
);
CREATE INDEX kb_nodes_source ON kb_nodes(source_id,retention_class);
CREATE INDEX kb_nodes_session ON kb_nodes(session_id,level);
CREATE VIRTUAL TABLE kb_nodes_fts USING fts5(search_text,content='kb_nodes',content_rowid='id',tokenize='unicode61');
CREATE TRIGGER kb_nodes_ai AFTER INSERT ON kb_nodes BEGIN
 INSERT INTO kb_nodes_fts(rowid,search_text) VALUES(new.id,new.search_text);
END;
CREATE TRIGGER kb_nodes_ad AFTER DELETE ON kb_nodes BEGIN
 INSERT INTO kb_nodes_fts(kb_nodes_fts,rowid,search_text) VALUES('delete',old.id,old.search_text);
END;
CREATE TRIGGER kb_nodes_au AFTER UPDATE ON kb_nodes BEGIN
 INSERT INTO kb_nodes_fts(kb_nodes_fts,rowid,search_text) VALUES('delete',old.id,old.search_text);
 INSERT INTO kb_nodes_fts(rowid,search_text) VALUES(new.id,new.search_text);
END;
CREATE TABLE highlight_notes (
 note_id TEXT PRIMARY KEY,source_app TEXT NOT NULL,external_note_id TEXT NOT NULL,
 source_id TEXT NOT NULL REFERENCES kb_sources(source_key),report_id TEXT,
 highlight_text TEXT NOT NULL DEFAULT '',note_markdown TEXT NOT NULL DEFAULT '',
 visibility TEXT NOT NULL DEFAULT 'private' CHECK(visibility='private'),version INTEGER NOT NULL CHECK(version>=1),
 source_archived INTEGER NOT NULL DEFAULT 0 CHECK(source_archived IN (0,1)),
 content_digest TEXT NOT NULL,created_at REAL NOT NULL,updated_at REAL NOT NULL,deleted_at REAL,
 UNIQUE(source_app,external_note_id)
);
CREATE TABLE agent_source_refs (
 source_id TEXT NOT NULL REFERENCES kb_sources(source_key),target_type TEXT NOT NULL CHECK(target_type IN ('node','message','memory','note','session','source','notepad','turn','tool','event')),
 target_id TEXT NOT NULL,PRIMARY KEY(source_id,target_type,target_id)
);
CREATE INDEX agent_source_targets ON agent_source_refs(target_type,target_id);
CREATE TABLE kb_ingest_outbox (
 event_id TEXT PRIMARY KEY,source_id TEXT NOT NULL,source_version INTEGER NOT NULL,kb_generation INTEGER NOT NULL,
 operation TEXT NOT NULL CHECK(operation IN ('upsert','delete','expire')),
 state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','running','done','cancelled')),
 created_at REAL NOT NULL,error_code TEXT
);
CREATE TABLE kb_tombstones (
 source_type TEXT NOT NULL,source_id TEXT NOT NULL,version INTEGER NOT NULL CHECK(version>=1),
 permanently_blocked INTEGER NOT NULL DEFAULT 1 CHECK(permanently_blocked IN (0,1)),deleted_at REAL NOT NULL,
 PRIMARY KEY(source_type,source_id)
);
CREATE TABLE note_sync_cursors (source_app TEXT PRIMARY KEY,cursor TEXT NOT NULL,updated_at REAL NOT NULL);
CREATE TABLE note_write_receipts (
 receipt_key TEXT PRIMARY KEY,body_digest TEXT NOT NULL,result_code TEXT NOT NULL,
 note_id TEXT NOT NULL,version INTEGER NOT NULL,created_at REAL NOT NULL
);
"""


def _execute_schema(db):
    statement = ""
    for line in KB_DDL.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        raise ValueError("incomplete private schema")
    from ..local_files.schema import install_schema as install_local_files
    from .memory_records import install_schema

    install_schema(db)
    install_local_files(db)


def _check_owner(db, owner):
    rows = db.execute(
        "SELECT owner_user_id,schema_version FROM agent_kb_meta WHERE singleton=1"
    ).fetchall()
    if len(rows) != 1 or rows[0][0] != owner:
        raise OwnerMismatchError("private database owner mismatch")
    if rows[0][1] != 1:
        raise ValueError("unsupported private schema version")


def _stat_database_file(directory, name):
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("private database file must be regular with a single link")
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise ValueError("private database files require 0600")
    return info


def _database_identity(directory):
    name = "agent_kb.sqlite3"
    try:
        os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        try:
            fd = os.open(
                name,
                os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=directory,
            )
        except FileExistsError:
            pass  # Another initializer won. Never open its potentially locked inode.
        else:
            try:
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)  # Only the newly created file, before SQLite connects.
            os.fsync(directory)
    info = _stat_database_file(directory, name)
    return info.st_dev, info.st_ino


_SQLITE_DESCRIPTOR_LOCK = threading.RLock()
_REUSABLE_SQLITE_FDS = {}


def _descriptor_identities(*, proc_fd=True):
    if not proc_fd:
        return {}
    result = {}
    for descriptor in os.listdir("/proc/self/fd"):
        try:
            info = os.fstat(int(descriptor))
            result[int(descriptor)] = info.st_dev, info.st_ino
        except OSError:
            pass
    return result


def _check_kb_inode(directory, identity, previous_fds=None, *, connection=None, guard=None):
    if guard is not None:
        guard.check("agent_kb.sqlite3")
        guard.verify()
        pinned, current = os.fstat(guard.directory), os.fstat(directory)
        if (pinned.st_dev, pinned.st_ino) != (current.st_dev, current.st_ino):
            raise OwnerMismatchError("private database directory replaced")
        info = _stat_database_file(directory, "agent_kb.sqlite3")
        if (info.st_dev, info.st_ino) != identity:
            raise OwnerMismatchError("private database replaced during open")
        canonical = str(guard.verified_dir / "agent_kb.sqlite3")
        main = next(
            (row[2] for row in connection.execute("PRAGMA database_list") if row[1] == "main"), None
        )
        if not main or os.path.normpath(main) != canonical or os.path.realpath(main) != canonical:
            raise OwnerMismatchError("SQLite opened a different private database path")
        _sidecars(directory)
        guard.verify()
        guard.check("agent_kb.sqlite3")
        return None
    info = _stat_database_file(directory, "agent_kb.sqlite3")
    if (info.st_dev, info.st_ino) != identity:
        raise OwnerMismatchError("private database replaced during open")
    canonical = os.readlink(f"/proc/self/fd/{directory}") + "/agent_kb.sqlite3"
    found = None
    for descriptor in os.listdir("/proc/self/fd"):
        try:
            info = os.fstat(int(descriptor))
            target = os.readlink(f"/proc/self/fd/{descriptor}").removesuffix(" (deleted)")
        except OSError:
            continue
        actual = info.st_dev, info.st_ino
        if target == canonical and actual != identity:
            raise OwnerMismatchError("SQLite opened a different private database inode")
        fd = int(descriptor)
        if actual == identity and (
            previous_fds is None
            or previous_fds.get(fd) != actual
            or _REUSABLE_SQLITE_FDS.get(fd) == actual
        ):
            found = fd
    if found is None:
        raise OwnerMismatchError("SQLite private database descriptor did not match expected inode")
    if previous_fds is not None:
        _REUSABLE_SQLITE_FDS.pop(found, None)
    return found


def _sidecars(directory, *, newly_created=()):
    existing = set()
    for name in ("agent_kb.sqlite3-wal", "agent_kb.sqlite3-shm", "agent_kb.sqlite3-journal"):
        try:
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("unsafe private database sidecar")
        identity = info.st_dev, info.st_ino
        if name in newly_created and info.st_mode & 0o077:
            os.chmod(name, 0o600, dir_fd=directory)
        current = _stat_database_file(directory, name)
        if (current.st_dev, current.st_ino) != identity:
            raise ValueError("private database sidecar replaced")
        existing.add(name)
    return existing


def _rebuild_fts(db):
    # SQLite 3.42 cannot safely combine the FTS5 secure-delete option with its
    # integrity check. Rebuild with core secure_delete=ON purges obsolete segments.
    db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts) VALUES('rebuild')")


def _valid_cutoff(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    )


def _report_unreadable(source, now):
    cutoff = source["readable_until"]
    return source["state"] == "summary_only" or (
        (source["source_type"] == "report" or cutoff is not None)
        and not (_valid_cutoff(cutoff) and now < cutoff)
    )


def _readable_sql(alias):
    return f"""(({alias}.source_type!='report' AND {alias}.readable_until IS NULL) OR
        COALESCE((typeof({alias}.readable_until) IN ('integer','real')
        AND {alias}.readable_until > 0 AND {alias}.readable_until < 9e999
        AND {alias}.readable_until > ?),0))"""


# UNION (not UNION ALL) also terminates on cyclic provenance. Edges are monotonic.
_SOURCE_LINEAGE = """WITH RECURSIVE source_lineage(source_key,ancestor_key) AS (
 SELECT source_key,source_key FROM kb_sources
 UNION SELECT l.source_key,r.source_id FROM source_lineage l
 JOIN agent_source_refs r ON r.target_type='source' AND r.target_id=l.ancestor_key
)"""
_NODE_LINEAGE = (
    _SOURCE_LINEAGE
    + """, node_lineage(node_id,source_key) AS (
 SELECT n.node_id,l.ancestor_key FROM kb_nodes n JOIN source_lineage l ON l.source_key=n.source_id
 UNION SELECT r.target_id,l.ancestor_key FROM agent_source_refs r
 JOIN source_lineage l ON l.source_key=r.source_id WHERE r.target_type='node'
)"""
)


def _source_key(db, identity):
    if not isinstance(identity, str) or not identity:
        raise ValueError("source key required")
    rows = db.execute(
        "SELECT source_key FROM kb_sources WHERE source_key=? OR source_id=? ORDER BY source_key=? DESC",
        (identity, identity, identity),
    ).fetchall()
    if not rows:
        raise ValueError("source not found")
    if len(rows) > 1 and rows[0][0] != identity:
        raise VersionConflictError("ambiguous source identity")
    return rows[0][0]


def _source_ancestors(db, source_keys):
    result = set()
    for key in source_keys:
        # Keep the discovered frontier outermost: reordering this join can walk
        # every source edge instead of seeking (target_type, target_id).
        result.update(
            r[0]
            for r in db.execute(
                """WITH RECURSIVE ancestors(source_key) AS (
                 SELECT source_key FROM kb_sources WHERE source_key=?
                 UNION SELECT r.source_id FROM ancestors a CROSS JOIN agent_source_refs r
                 ON r.target_type='source' AND r.target_id=a.source_key
                ) SELECT source_key FROM ancestors""",
                (key,),
            )
        )
    return result


def _derived_sources(db, source_key):
    return {
        r[0]
        for r in db.execute(
            """WITH RECURSIVE derived(source_key) AS (
             SELECT source_key FROM kb_sources WHERE source_key=?
             UNION SELECT r.target_id FROM derived d JOIN agent_source_refs r
             ON r.source_id=d.source_key AND r.target_type='source'
            ) SELECT source_key FROM derived""",
            (source_key,),
        )
    }


def _linked_node_ids(db, source_key):
    return [
        r[0]
        for r in db.execute(
            _NODE_LINEAGE + " SELECT node_id FROM node_lineage WHERE source_key=? ORDER BY node_id",
            (source_key,),
        )
    ]


def _summary_chars(db, report_key, *, exclude_node=None):
    # Python length includes content after embedded NULs, unlike SQLite length(TEXT).
    return sum(
        len(r[0]) + len(r[1])
        for r in db.execute(
            _NODE_LINEAGE
            + """ SELECT n.title,n.body FROM kb_nodes n
        WHERE n.retention_class='user_summary' AND (? IS NULL OR n.node_id!=?)
        AND EXISTS(SELECT 1 FROM node_lineage l WHERE l.node_id=n.node_id AND l.source_key=?)""",
            (exclude_node, exclude_node, report_key),
        )
    )


def _source_version(value):
    if type(value) is int:
        _version(value)
        return str(value)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("non-empty source version required")
    return value


def _version_order(value):
    match = re.fullmatch(
        r"v?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?", str(value)
    )
    if match is None:
        return None
    numbers = tuple(int(n) for n in match[1].split("."))
    numbers += (0,) * max(0, 3 - len(numbers))
    prerelease = tuple((0, int(p)) if p.isdigit() else (1, p) for p in (match[2] or "").split("."))
    return numbers, match[2] is None, prerelease


@dataclass
class _Entry:
    connection: sqlite3.Connection
    directory: int
    identity: tuple[int, int]
    sqlite_fd: int | None
    in_use: int = 0
    thread_id: int | None = None
    path_guard: Any = None

    def close(self):
        try:
            with _SQLITE_DESCRIPTOR_LOCK:
                self.connection.close()
                if self.sqlite_fd is not None:
                    try:
                        info = os.fstat(self.sqlite_fd)
                    except OSError:
                        _REUSABLE_SQLITE_FDS.pop(self.sqlite_fd, None)
                    else:
                        if (info.st_dev, info.st_ino) == self.identity:
                            _REUSABLE_SQLITE_FDS[self.sqlite_fd] = self.identity
        finally:
            try:
                if self.path_guard is not None:
                    self.path_guard.close()
            finally:
                os.close(self.directory)


class UserKBConnectionPool:
    """At most 32 handles; checkout owns a connection exclusively across threads."""

    def __init__(
        self,
        data_dir,
        *,
        max_connections=32,
        acquire_timeout=10,
        revocation_dir: Pathish | None = None,
    ):
        if type(max_connections) is not int or not 1 <= max_connections <= 32:
            raise ValueError("max_connections must be 1..32")
        if acquire_timeout < 0:
            raise ValueError("invalid acquire timeout")
        self.data_dir = Path(data_dir)
        self.revocation_dir = revocation_dir
        self._opening = set()
        self.max_connections, self.acquire_timeout = max_connections, acquire_timeout
        self._entries = OrderedDict()
        self._condition = threading.Condition(threading.RLock())
        self._eviction_count = 0
        self._closing = False

    def _check_pending(self):
        from .revocation_log import require_no_pending_restore

        require_no_pending_restore(self.data_dir)

    def _open(self, owner):
        proc_fd = _proc_fd_available()
        self._check_pending()
        guard = None
        try:
            with private_user_directory(self.data_dir, owner, create=True) as directory:
                # Only the directory is pinned. SQLite alone owns DB/SHM descriptors.
                with _SQLITE_DESCRIPTOR_LOCK:
                    # Close the first-create fd before any pool can open SQLite:
                    # closing any fd for its inode drops this process's POSIX locks.
                    if not proc_fd:
                        guard = _ControlPathGuard(self.data_dir / "private-agents" / owner)
                        pinned, current = os.fstat(guard.directory), os.fstat(directory)
                        if (pinned.st_dev, pinned.st_ino) != (current.st_dev, current.st_ino):
                            raise OwnerMismatchError("private database directory replaced")
                    identity = _database_identity(directory)
                    existing_sidecars = _sidecars(directory)
                    if proc_fd:
                        previous_fds = _descriptor_identities()
                        for fd, previous in list(_REUSABLE_SQLITE_FDS.items()):
                            if previous_fds.get(fd) != previous:
                                _REUSABLE_SQLITE_FDS.pop(fd)
                        db = sqlite3.connect(
                            f"/proc/self/fd/{directory}/agent_kb.sqlite3",
                            timeout=30,
                            isolation_level=None,
                            check_same_thread=False,
                        )
                    else:
                        guard.enable_entries()
                        info = _stat_database_file(directory, "agent_kb.sqlite3")
                        if (info.st_dev, info.st_ino) != identity:
                            raise OwnerMismatchError("private database replaced during open")
                        guard.verify()
                        guard.check("agent_kb.sqlite3")
                        db = sqlite3.connect(
                            (guard.verified_dir / "agent_kb.sqlite3").as_uri() + "?mode=rw",
                            uri=True,
                            timeout=30,
                            isolation_level=None,
                            check_same_thread=False,
                        )
                    try:
                        db.execute("PRAGMA schema_version").fetchone()
                        sqlite_fd = (
                            _check_kb_inode(directory, identity, previous_fds)
                            if proc_fd
                            else _check_kb_inode(
                                directory, identity, None, connection=db, guard=guard
                            )
                        )
                    except BaseException:
                        db.close()
                        raise
                try:
                    db.row_factory = sqlite3.Row
                    db.execute("PRAGMA busy_timeout=10000")
                    db.execute("PRAGMA foreign_keys=ON")
                    db.execute("PRAGMA secure_delete=ON")
                    for attempt in range(10):
                        try:
                            db.execute("PRAGMA journal_mode=WAL")
                            break
                        except sqlite3.OperationalError as exc:
                            if "locked" not in str(exc).lower() or attempt == 9:
                                raise
                            sleep(0.01 * (attempt + 1))
                    _sidecars(
                        directory,
                        newly_created={
                            "agent_kb.sqlite3-wal",
                            "agent_kb.sqlite3-shm",
                            "agent_kb.sqlite3-journal",
                        }
                        - existing_sidecars,
                    )
                    exists = db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_kb_meta'"
                    ).fetchone()
                    migrations = (
                        "@notes-v1:migration:wire-fts-v2",
                        "@notes-v1:migration:repair-tracking-v1",
                        EXPIRY_MIGRATION,
                        QUOTA_KEY,
                    )
                    if exists:
                        _check_owner(db, owner)
                    from ..local_files.schema import schema_current as local_files_schema_current

                    initialized = (
                        exists
                        and "title_origin"
                        in {row[1] for row in db.execute("PRAGMA table_info(agent_sessions)")}
                        and db.execute(
                            "SELECT 1 FROM sqlite_master WHERE name='agent_memory_schema'"
                        ).fetchone()
                        and db.execute(
                            "SELECT 1 FROM sqlite_master WHERE name='local_file_versions'"
                        ).fetchone()
                        and local_files_schema_current(db)
                        and "retry_plan_json"
                        in {row[1] for row in db.execute("PRAGMA table_info(local_file_jobs)")}
                        and db.execute(
                            "SELECT count(*) FROM note_sync_cursors WHERE source_app IN (?,?,?,?)",
                            migrations,
                        ).fetchone()[0]
                        == len(migrations)
                        and db.execute(
                            "SELECT count(*) FROM sqlite_master WHERE type='index' AND name IN ("
                            + ",".join("?" for _ in EXPORT_READ_INDEXES)
                            + ")",
                            EXPORT_READ_INDEXES,
                        ).fetchone()[0]
                        == len(EXPORT_READ_INDEXES)
                    )
                    # Reopening an initialized owner is a read, including while
                    # another pool/process holds a reserved WAL writer lock.
                    if not initialized:
                        with writer_attempt(db):
                            try:
                                if not db.execute(
                                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_kb_meta'"
                                ).fetchone():
                                    _execute_schema(db)
                                    db.execute(
                                        "INSERT INTO agent_kb_meta(singleton,owner_user_id,schema_version,kb_generation) VALUES(1,?,1,1)",
                                        (owner,),
                                    )
                                _check_owner(db, owner)
                                # Old writers briefly indexed wire bodies before clearing
                                # search_text. Visible rows cannot reveal those FTS segments.
                                migration = migrations[0]
                                if not db.execute(
                                    "SELECT 1 FROM note_sync_cursors WHERE source_app=?",
                                    (migration,),
                                ).fetchone():
                                    db.execute(
                                        "UPDATE kb_nodes SET search_text='' WHERE kind='notes_wire_metadata'"
                                    )
                                    _rebuild_fts(db)
                                    db.execute(
                                        "INSERT INTO note_sync_cursors VALUES(?,?,?)",
                                        (migration, "true", 0),
                                    )
                                install_repair_tracking(db)
                                install_expiry_tracking(db)
                                install_export_sequence(db)
                                from .memory_records import install_schema

                                install_schema(db)
                                install_session_titles(db)
                                install_note_quota(db)
                                from ..local_files.schema import (
                                    install_schema as install_local_files,
                                )

                                install_local_files(db)
                                db.commit()
                            except BaseException:
                                db.rollback()
                                raise
                    ensure_research_schema(db)
                    _check_kb_inode(directory, identity, connection=db, guard=guard)
                    _sidecars(
                        directory,
                        newly_created={
                            "agent_kb.sqlite3-wal",
                            "agent_kb.sqlite3-shm",
                            "agent_kb.sqlite3-journal",
                        }
                        - existing_sidecars,
                    )
                    self._replay(owner, db)
                    _check_kb_inode(directory, identity, connection=db, guard=guard)
                    return _Entry(db, os.dup(directory), identity, sqlite_fd, path_guard=guard)
                except BaseException:
                    db.close()
                    raise

        except BaseException:
            if guard is not None:
                guard.close()
            raise

    def _validate(self, owner, entry):
        self._check_pending()
        with private_user_directory(self.data_dir, owner) as directory:
            _check_kb_inode(
                directory, entry.identity, connection=entry.connection, guard=entry.path_guard
            )
            _check_owner(entry.connection, owner)
            _sidecars(directory)
        self._replay(owner, entry.connection)
        with private_user_directory(self.data_dir, owner) as directory:
            _check_kb_inode(
                directory, entry.identity, connection=entry.connection, guard=entry.path_guard
            )

    def _replay(self, owner, db):
        from .revocation_log import ensure_owner_revocations_replayed

        ensure_owner_revocations_replayed(
            self.data_dir, owner, connection=db, revocation_dir=self.revocation_dir
        )

    @contextmanager
    def acquire(self, owner_user_id):
        self._check_pending()
        owner = validate_strict_user_id(owner_user_id)
        thread_id, deadline = threading.get_ident(), monotonic() + self.acquire_timeout
        opening = False
        with self._condition:
            while True:
                entry = self._entries.get(owner)
                if self._closing and not (entry and entry.thread_id == thread_id):
                    raise RuntimeError("connection pool is closed")
                if entry is not None and (entry.in_use == 0 or entry.thread_id == thread_id):
                    outer = entry.in_use == 0
                    entry.in_use += 1
                    entry.thread_id = thread_id
                    self._entries.move_to_end(owner)
                    break
                if entry is None and owner not in self._opening:
                    if len(self._entries) + len(self._opening) >= self.max_connections:
                        idle = next(
                            (key for key, value in self._entries.items() if value.in_use == 0), None
                        )
                        if idle is not None:
                            self._entries.pop(idle).close()
                            self._eviction_count += 1
                    if len(self._entries) + len(self._opening) < self.max_connections:
                        self._opening.add(owner)
                        opening = outer = True
                        break
                remaining = deadline - monotonic()
                from .optional_work import deadline as optional_deadline

                if optional_deadline.get() is not None:
                    remaining = 0
                if remaining <= 0:
                    raise ConnectionPoolExhaustedError("all private connections are busy")
                self._condition.wait(remaining)
        if opening:
            try:
                entry = self._open(owner)
                entry.in_use, entry.thread_id = 1, thread_id
                with self._condition:
                    self._entries[owner] = entry
            finally:
                with self._condition:
                    self._opening.discard(owner)
                    self._condition.notify_all()
        invalid = False
        try:
            if outer and not opening:
                try:
                    self._validate(owner, entry)
                except BaseException:
                    invalid = True
                    raise
            from .optional_work import bounded_sql

            with bounded_sql(entry.connection):
                yield entry.connection
        finally:
            with self._condition:
                entry.in_use -= 1
                try:
                    if entry.in_use == 0:
                        entry.thread_id = None
                        if invalid:
                            self._entries.pop(owner).close()
                        else:
                            try:
                                if entry.connection.in_transaction:
                                    entry.connection.rollback()
                                _sidecars(entry.directory)
                            except BaseException:
                                self._entries.pop(owner).close()
                                raise
                finally:
                    self._condition.notify_all()

    connection = acquire

    def evict(self, owner_user_id):
        validate_strict_user_id(owner_user_id)
        with self._condition:
            entry = self._entries.get(owner_user_id)
            if entry is None or entry.in_use:
                return False
            self._entries.pop(owner_user_id).close()
            self._eviction_count += 1
            self._condition.notify_all()
            return True

    def close_all(self):
        with self._condition:
            if any(
                e.thread_id == threading.get_ident() for e in self._entries.values() if e.in_use
            ):
                raise RuntimeError("cannot close pool from inside a checkout")
            self._closing = True
            self._condition.notify_all()
            while self._opening or any(e.in_use for e in self._entries.values()):
                self._condition.wait()
            entries = list(self._entries.values())
            self._entries.clear()
            error = None
            for entry in entries:
                try:
                    entry.close()
                except BaseException as exc:
                    if error is None:
                        error = exc
            if error is not None:
                raise error

    def stats(self):
        with self._condition:
            return dict(
                open_count=len(self._entries),
                in_use_count=sum(e.in_use > 0 for e in self._entries.values()),
                eviction_count=self._eviction_count,
                max_connections=self.max_connections,
            )


class UserKBStore:
    def __init__(
        self,
        data_dir,
        *,
        pool=None,
        max_connections=32,
        acquire_timeout=10,
        clock=time,
        revocation_dir: Pathish | None = None,
    ):
        self.data_dir, self.clock = Path(data_dir), clock
        self.revocation_dir = (
            revocation_dir if revocation_dir is not None else getattr(pool, "revocation_dir", None)
        )
        self.pool = pool or UserKBConnectionPool(
            data_dir,
            max_connections=max_connections,
            acquire_timeout=acquire_timeout,
            revocation_dir=revocation_dir,
        )
        if revocation_dir is not None and self.pool.revocation_dir != revocation_dir:
            raise ValueError("pool revocation directory mismatch")
        if self.pool.data_dir != self.data_dir:
            raise ValueError("pool directory mismatch")

    def connection(self, owner_user_id):
        return self.pool.acquire(owner_user_id)

    @contextmanager
    def existing_readonly_connection(self, owner_user_id):
        """Maintenance reads never create a private DB, migrate it or replay writes."""
        owner = validate_strict_user_id(owner_user_id)
        path = self.data_dir / "private-agents" / owner / "agent_kb.sqlite3"
        with _open_control(path, readonly=True) as db:
            db.execute("PRAGMA query_only=ON")
            _check_owner(db, owner)
            yield db

    @contextmanager
    def transaction(self, owner_user_id):
        with self.connection(owner_user_id) as db:
            nested = db.in_transaction
            savepoint = "kb_" + uuid4().hex
            with nullcontext() if nested else writer_attempt(db):
                if nested:
                    db.execute(f"SAVEPOINT {savepoint}")
                try:
                    yield db
                    db.execute(f"RELEASE {savepoint}" if nested else "COMMIT")
                except BaseException:
                    if nested:
                        db.execute(f"ROLLBACK TO {savepoint}")
                        db.execute(f"RELEASE {savepoint}")
                    else:
                        db.rollback()
                    raise

    def _record_revocation(self, owner, kind, target, **kwargs):
        if not getattr(self, "_replaying", False):
            from .revocation_log import record_revocation

            record_revocation(
                self.data_dir,
                kind=kind,
                owner_user_id=owner,
                target_id=target,
                revocation_dir=self.revocation_dir,
                **kwargs,
            )

    @staticmethod
    def _deny_revoked(db, kind, identity):
        from .revocation_log import private_identity_denied

        if private_identity_denied(db, kind, identity):
            raise SourceDeletedError("source permanently deleted")

    def _now(self, now):
        return self.clock() if now is None else now

    @staticmethod
    def _bump(db, *, generation=False):
        db.execute(
            "UPDATE agent_kb_meta SET change_seq=change_seq+1,kb_generation=kb_generation+?",
            (int(generation),),
        )

    @staticmethod
    def _live_source(db, source_key, *, source_type=None, source_id=None):
        source = db.execute("SELECT * FROM kb_sources WHERE source_key=?", (source_key,)).fetchone()
        if source is not None and source_type is None:
            source_type, source_id = source["source_type"], source["source_id"]
        elif source_type is None:
            kind, separator, identity = source_key.partition(":")
            if separator and kind in {
                "report",
                "note",
                "memory",
                "session",
                "kb_node",
                "local_file",
            }:
                source_type, source_id = kind, identity
        if db.execute(
            """SELECT 1 FROM kb_tombstones WHERE permanently_blocked=1
            AND (source_type='account' OR (source_type=?
              AND source_id IN (?,?,?||':'||?)))""",
            (source_type, source_id, source_key, source_type, source_id),
        ).fetchone():
            raise SourceDeletedError("source permanently deleted")
        if source is not None and source["state"] in {"deleted", "blocked"}:
            raise SourceDeletedError("source unavailable")
        if source_key.startswith("history:") or source_type == "history":
            try:
                history_message(db, source_key, session_check=UserKBStore._session)
            except (ValueError, TypeError, KeyError):
                raise SourceDeletedError("history identity unavailable") from None
        memory_id = source_id if source_type == "memory" else None
        if (
            memory_id is not None
            and db.execute(
                "SELECT 1 FROM agent_memories WHERE memory_id=? AND (state='retracted' OR deleted_at IS NOT NULL)",
                (memory_id,),
            ).fetchone()
        ):
            raise SourceDeletedError("memory permanently retracted")
        return source

    @staticmethod
    def _generation(db, expected):
        if (
            expected is not None
            and db.execute("SELECT kb_generation FROM agent_kb_meta WHERE singleton=1").fetchone()[
                0
            ]
            != expected
        ):
            raise VersionConflictError("stale KB generation")

    @staticmethod
    def _source(db, source_id, now, *, excerpt=False):
        source = UserKBStore._live_source(db, source_id)
        if source is None:
            raise ValueError("source not found")
        archived = _report_unreadable(source, now)
        for key in _source_ancestors(db, [source_id]):
            ancestor = UserKBStore._live_source(db, key)
            if ancestor is None:
                raise SourceDeletedError("source lineage unavailable")
            archived |= _report_unreadable(ancestor, now)
        if excerpt and archived:
            raise SourceArchivedError("report excerpt expired")
        return source, archived

    @staticmethod
    def _refs(db, source_ids, target_type, target_id, now, *, excerpt=False):
        for source_id in {_source_key(db, ref) for ref in source_ids}:
            UserKBStore._source(db, source_id, now, excerpt=excerpt)
            db.execute(
                "INSERT OR IGNORE INTO agent_source_refs VALUES(?,?,?)",
                (source_id, target_type, target_id),
            )

    @staticmethod
    def _session(db, session_id, *, writable=True):
        if writable:
            UserKBStore._deny_revoked(db, "session", session_id)
        row = db.execute(
            "SELECT * FROM agent_sessions WHERE session_id=? AND deleted_at IS NULL", (session_id,)
        ).fetchone()
        if row is None or (writable and row["archived_at"] is not None):
            raise ValueError("session unavailable")
        return row

    def upsert_kb_source(
        self,
        owner_user_id,
        source_id=None,
        *,
        source_key=None,
        source_type="report",
        source_version=1,
        study_id=None,
        title="",
        state="ready",
        readable_until=None,
        source_refs=(),
        expected_kb_generation: int | None = None,
        expected_source_version: str | None = None,
        now=None,
    ):
        source_version = _source_version(source_version)
        key = source_key or source_id
        if not isinstance(key, str) or not key:
            raise ValueError("source key required")
        source_id = source_id or key
        if source_key is None and source_type == "memory":
            source_id = source_id.removeprefix("memory:")
        if state not in {"ready", "blocked", "summary_only"}:
            raise ValueError("use deletion cascade to delete sources")
        if source_type == "report" and (
            type(readable_until) not in (int, float)
            or not math.isfinite(readable_until)
            or readable_until <= 0
        ):
            raise ValueError("report sources require a finite readable_until cutoff")
        if readable_until is not None and not _valid_cutoff(readable_until):
            raise ValueError("finite positive readable_until required")
        now = self._now(now)
        with self.transaction(owner_user_id) as db:
            self._generation(db, expected_kb_generation)
            if source_type in {"report", "note", "memory", "session", "kb_node", "local_file"}:
                self._deny_revoked(db, source_type, source_id)
            old = self._live_source(db, key, source_type=source_type, source_id=source_id)
            if (
                old is None
                and db.execute(
                    "SELECT 1 FROM kb_sources WHERE source_type=? AND source_id=?",
                    (source_type, source_id),
                ).fetchone()
            ):
                raise VersionConflictError("source identity already has a key")
            source_refs = {_source_key(db, ref) for ref in source_refs} | {
                r[0]
                for r in db.execute(
                    "SELECT source_id FROM agent_source_refs WHERE target_type='source' AND target_id=?",
                    (key,),
                )
            }
            for ref in source_refs:
                self._source(db, ref, now)
            if expected_source_version is not None and (
                old is None or old["source_version"] != _source_version(expected_source_version)
            ):
                raise VersionConflictError("stale source version")
            if old:
                if old["source_type"] != source_type or old["source_id"] != source_id:
                    raise VersionConflictError("source identity conflict")
                previous, incoming = (
                    _version_order(old["source_version"]),
                    _version_order(source_version),
                )
                if previous is not None and incoming is not None and incoming < previous:
                    raise VersionConflictError("source version cannot decrease")
                if (
                    old["source_version"] != source_version
                    and (previous is None or incoming is None)
                    and expected_source_version is None
                ):
                    raise VersionConflictError(
                        "opaque source version changes require compare-and-swap"
                    )
                # Expiry cannot be extended or cleared by a late ingest.
                if _report_unreadable(old, now):
                    state = "summary_only" if state != "blocked" else state
                    if not _valid_cutoff(old["readable_until"]):
                        readable_until = None
                if _valid_cutoff(old["readable_until"]):
                    readable_until = (
                        min(old["readable_until"], readable_until)
                        if readable_until is not None
                        else old["readable_until"]
                    )
                if old["state"] in {"blocked", "summary_only"}:
                    state = old["state"]
            if (
                readable_until is not None
                and not (_valid_cutoff(readable_until) and now < readable_until)
                and state != "blocked"
            ):
                state = "summary_only"
            db.execute(
                "INSERT INTO kb_sources VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(source_key) DO UPDATE SET source_version=excluded.source_version,study_id=excluded.study_id,title=excluded.title,state=excluded.state,readable_until=excluded.readable_until,updated_at=excluded.updated_at",
                (
                    key,
                    source_id,
                    source_type,
                    source_version,
                    study_id,
                    title,
                    state,
                    readable_until,
                    now,
                    now,
                ),
            )
            self._refs(db, source_refs, "source", key, now)
            for ref in _source_ancestors(db, [key]):
                ancestor = db.execute(
                    "SELECT * FROM kb_sources WHERE source_key=?", (ref,)
                ).fetchone()
                if (
                    ancestor["source_type"] == "report"
                    and _summary_chars(db, ref) > MAX_RETAINED_SUMMARY_CHARS
                ):
                    raise ValueError("report summary budget exceeded")
            self._bump(db)
            return "updated" if old else "created"

    def _node(
        self,
        db,
        node_id,
        source_id,
        *,
        level,
        kind,
        retention_class,
        title,
        body,
        study_id=None,
        session_id=None,
        memory_id=None,
        note_id=None,
        parent_node_id=None,
        source_refs=(),
        now,
    ):
        # Provenance is monotonic: omitting an older edge on an update must not
        # evade its lifecycle fence or its share of a report's summary budget.
        source_refs = {_source_key(db, ref) for ref in source_refs} | {
            r[0]
            for r in db.execute(
                "SELECT source_id FROM agent_source_refs WHERE target_type='node' AND target_id=?",
                (node_id,),
            )
        }
        source, archived = self._source(
            db, source_id, now, excerpt=retention_class == "source_excerpt"
        )
        self._check_node_identity(db, node_id, kind, memory_id=memory_id, note_id=note_id)
        report_keys = set()
        for ref in _source_ancestors(db, {source_id, *source_refs}):
            referenced, _ = self._source(db, ref, now, excerpt=retention_class == "source_excerpt")
            if referenced["source_type"] == "report":
                report_keys.add(ref)
        if retention_class == "user_summary":
            for report in report_keys:
                retained = _summary_chars(db, report, exclude_node=node_id)
                if retained + len(body) + len(title[:256]) > MAX_RETAINED_SUMMARY_CHARS:
                    raise ValueError("report summary budget exceeded")
        if retention_class == "metadata":
            # Metadata must not become a second copy of the report body.
            body = ""
            title = source_id
        title = title[:256]
        old = db.execute(
            "SELECT source_id,memory_id,note_id FROM kb_nodes WHERE node_id=?", (node_id,)
        ).fetchone()
        if old and tuple(old) != (source_id, memory_id, note_id):
            raise VersionConflictError("node identity conflict")
        parent_id = None
        if parent_node_id is not None:
            parent = db.execute(
                "SELECT id FROM kb_nodes WHERE node_id=?", (parent_node_id,)
            ).fetchone()
            if parent is None:
                raise ValueError("parent node not found")
            parent_id = parent[0]
            if db.execute(
                "WITH RECURSIVE ancestors(id,node_id,parent_id) AS (SELECT id,node_id,parent_id FROM kb_nodes WHERE id=? UNION SELECT n.id,n.node_id,n.parent_id FROM kb_nodes n JOIN ancestors a ON n.id=a.parent_id) SELECT 1 FROM ancestors WHERE node_id=?",
                (parent_id, node_id),
            ).fetchone():
                raise ValueError("KB tree cycle")
        db.execute(
            "INSERT INTO kb_nodes(node_id,source_id,parent_id,level,kind,retention_class,title,body,search_text,study_id,session_id,memory_id,note_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(node_id) DO UPDATE SET parent_id=excluded.parent_id,level=excluded.level,kind=excluded.kind,retention_class=excluded.retention_class,title=excluded.title,body=excluded.body,search_text=excluded.search_text,study_id=excluded.study_id,session_id=excluded.session_id,updated_at=excluded.updated_at",
            (
                node_id,
                source_id,
                parent_id,
                level,
                kind,
                retention_class,
                title,
                body,
                "" if kind == "notes_wire_metadata" else build_search_text(title + " " + body),
                study_id if study_id is not None else source["study_id"],
                session_id,
                memory_id,
                note_id,
                now,
                now,
            ),
        )
        self._refs(db, {source_id, *source_refs}, "node", node_id, now)
        if session_id is not None:
            self._refs(db, {source_id, *source_refs}, "session", session_id, now)

    @staticmethod
    def _check_node_identity(db, node_id, kind, *, memory_id=None, note_id=None):
        UserKBStore._deny_revoked(db, "kb_node", node_id)
        memories = {memory_id} if memory_id else set()
        if node_id.startswith("memory:"):
            memories.add(node_id.removeprefix("memory:"))
        elif kind == "memory_atom":
            memories.add(node_id)
        for identity in memories:
            UserKBStore._live_source(
                db, "memory:" + identity, source_type="memory", source_id=identity
            )
        notes = {note_id} if note_id else set()
        if node_id.startswith("note:"):
            notes.add(node_id.split(":", 2)[1])
        for identity in notes:
            if (
                db.execute(
                    "SELECT 1 FROM kb_tombstones WHERE source_type='note' AND source_id IN (?,?) AND permanently_blocked=1",
                    (identity, "note:" + identity),
                ).fetchone()
                or db.execute(
                    "SELECT 1 FROM highlight_notes WHERE note_id=? AND deleted_at IS NOT NULL",
                    (identity,),
                ).fetchone()
            ):
                raise SourceDeletedError("note permanently deleted")

    def upsert_kb_node(
        self,
        owner_user_id,
        node_id,
        source_id=None,
        *,
        source_key=None,
        source_version=None,
        source_refs=(),
        expected_kb_generation: int | None = None,
        expected_source_version: str | None = None,
        level=2,
        kind="chunk",
        retention_class="source_excerpt",
        title="",
        body="",
        study_id=None,
        session_id=None,
        parent_node_id=None,
        now=None,
    ):
        with self.transaction(owner_user_id) as db:
            source_id = source_key or source_id
            self._generation(db, expected_kb_generation)
            self._check_node_identity(db, node_id, kind)
            current, _ = self._source(db, source_id, self._now(now))
            if source_version is None:
                raise VersionConflictError("source writes require source_version")
            for version in (source_version, expected_source_version):
                if version is not None and _source_version(version) != current["source_version"]:
                    raise VersionConflictError("stale source version")
            self._node(
                db,
                node_id,
                source_id,
                level=level,
                kind=kind,
                retention_class=retention_class,
                title=title,
                body=body,
                study_id=study_id,
                session_id=session_id,
                parent_node_id=parent_node_id,
                source_refs=source_refs,
                now=self._now(now),
            )
            self._bump(db)

    @staticmethod
    def _delete_nodes(db, node_ids):
        for node_id in node_ids:
            db.execute(
                "WITH RECURSIVE subtree(id,node_id) AS (SELECT id,node_id FROM kb_nodes WHERE node_id=? UNION SELECT n.id,n.node_id FROM kb_nodes n JOIN subtree s ON n.parent_id=s.id) DELETE FROM agent_source_refs WHERE target_type='node' AND target_id IN (SELECT node_id FROM subtree)",
                (node_id,),
            )
            db.execute("DELETE FROM kb_nodes WHERE node_id=?", (node_id,))
        _rebuild_fts(db)

    def delete_kb_node(self, owner_user_id, node_id):
        with self.transaction(owner_user_id) as db:
            from .revocation_log import _tombstone, revocation_selector

            nodes = [
                r[0]
                for r in db.execute(
                    "WITH RECURSIVE subtree(id,node_id) AS (SELECT id,node_id FROM kb_nodes WHERE node_id=? UNION SELECT n.id,n.node_id FROM kb_nodes n JOIN subtree s ON n.parent_id=s.id) SELECT node_id FROM subtree",
                    (node_id,),
                )
            ]
            for identity in nodes:
                self._record_revocation(owner_user_id, "kb_node", identity)
                _tombstone(db, "kb_node", identity, self.clock())
                _tombstone(db, "kb_node", revocation_selector("kb_node", identity), self.clock())
            self._delete_nodes(db, [node_id])
            self._bump(db)

    def search_kb_nodes(self, owner_user_id, query, *, now=None, study_id=None, limit=20):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be 1..100")
        safe, now = build_safe_fts_query(query), self._now(now)
        with self.connection(owner_user_id) as db:
            if not safe:
                return []
            rows = db.execute(
                _NODE_LINEAGE
                + f""", source_status AS (
                  SELECT s.*, (s.state='summary_only' OR NOT {_readable_sql("s")}) archived,
                  (s.state IN ('deleted','blocked') OR EXISTS(
                    SELECT 1 FROM kb_tombstones t WHERE t.permanently_blocked=1
                    AND (t.source_type='account' OR (t.source_type=s.source_type
                      AND t.source_id IN (s.source_key,s.source_id,s.source_type||':'||s.source_id))))) denied
                  FROM kb_sources s
                )
                SELECT n.*,(SELECT node_id FROM kb_nodes p WHERE p.id=n.parent_id) parent_node_id,
                  s.state source_state,s.readable_until,
                  EXISTS(SELECT 1 FROM node_lineage l JOIN source_status x ON x.source_key=l.source_key
                    WHERE l.node_id=n.node_id AND x.archived) source_archived
                FROM kb_nodes_fts f JOIN kb_nodes n ON n.id=f.rowid JOIN kb_sources s ON s.source_key=n.source_id
                WHERE kb_nodes_fts MATCH ?
                AND NOT EXISTS(SELECT 1 FROM node_lineage l JOIN source_status x ON x.source_key=l.source_key
                  WHERE l.node_id=n.node_id AND (x.denied OR (n.retention_class='source_excerpt' AND x.archived)))
                AND NOT EXISTS(SELECT 1 FROM agent_memories m WHERE
                  (n.memory_id=m.memory_id OR n.node_id='memory:'||m.memory_id OR s.source_key='memory:'||m.memory_id)
                  AND (m.state='retracted' OR m.deleted_at IS NOT NULL))
                AND (? IS NULL OR n.study_id=?) ORDER BY rank,n.node_id LIMIT ?""",
                (now, safe, study_id, study_id, limit),
            ).fetchall()
            return [dict(row) | {"source_archived": bool(row["source_archived"])} for row in rows]

    def verify_fts_integrity(self, owner_user_id):
        with self.transaction(owner_user_id) as db:
            db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts) VALUES('integrity-check')")
            db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts,rank) VALUES('integrity-check',1)")
        return True

    def create_session(
        self,
        owner_user_id,
        session_id=None,
        *,
        study_id=None,
        title="",
        summary="",
        source_ids=(),
        now=None,
    ):
        session_id, now = session_id or str(uuid4()), self._now(now)
        validate_strict_user_id(session_id)
        with self.transaction(owner_user_id) as db:
            self._deny_revoked(db, "session", session_id)
            db.execute(
                "INSERT INTO agent_sessions(session_id,study_id,title,summary,created_at,last_active_at,title_origin) VALUES(?,?,?,?,?,?,?)",
                (
                    session_id,
                    study_id,
                    title,
                    summary[:MAX_RETAINED_SUMMARY_CHARS],
                    now,
                    now,
                    "pending" if title in DEFAULT_TITLES else "manual",
                ),
            )
            self._refs(db, source_ids, "session", session_id, now)
            self._bump(db)
        return session_id

    def set_session_memory_mode(
        self, owner_user_id, session_id, memory_mode, *, consent_version=None, now=None
    ):
        if memory_mode not in {"confirm_first", "auto_commit_with_undo"} or (
            memory_mode == "auto_commit_with_undo"
            and (not isinstance(consent_version, str) or not consent_version.strip())
        ):
            raise ValueError("explicit versioned consent required")
        with self.transaction(owner_user_id) as db:
            self._session(db, session_id)
            db.execute(
                "UPDATE agent_sessions SET memory_mode=?,consent_version=?,last_active_at=? WHERE session_id=?",
                (
                    memory_mode,
                    consent_version if memory_mode == "auto_commit_with_undo" else None,
                    self._now(now),
                    session_id,
                ),
            )
            self._bump(db)

    def create_turn(self, owner_user_id, session_id, turn_id=None, *, state="prepared", now=None):
        turn_id, now = turn_id or str(uuid4()), self._now(now)
        with self.transaction(owner_user_id) as db:
            self._session(db, session_id)
            db.execute(
                "INSERT INTO agent_turns(turn_id,session_id,state,created_at) VALUES(?,?,?,?)",
                (turn_id, session_id, state, now),
            )
            db.execute(
                "UPDATE agent_sessions SET last_active_at=? WHERE session_id=?", (now, session_id)
            )
            self._bump(db)
        return turn_id

    def append_message(
        self,
        owner_user_id,
        session_id,
        body,
        *,
        role="assistant",
        turn_id=None,
        message_id=None,
        source_ids=(),
        now=None,
    ):
        message_id, now = message_id or str(uuid4()), self._now(now)
        with self.transaction(owner_user_id) as db:
            self._session(db, session_id)
            if (
                turn_id
                and not db.execute(
                    "SELECT 1 FROM agent_turns WHERE turn_id=? AND session_id=?",
                    (turn_id, session_id),
                ).fetchone()
            ):
                raise ValueError("turn does not belong to session")
            self._refs(db, source_ids, "message", message_id, now, excerpt=True)
            self._refs(db, source_ids, "session", session_id, now)
            db.execute(
                "INSERT INTO agent_messages VALUES(?,?,?,?,?,?,?)",
                (message_id, session_id, turn_id, role, body, _json(sorted(set(source_ids))), now),
            )
            if role == "user" and body.strip():
                first = db.execute(
                    "SELECT body FROM agent_messages WHERE session_id=? AND role='user' AND trim(body)<>'' ORDER BY created_at,message_id LIMIT 1",
                    (session_id,),
                ).fetchone()
                apply_initial_title(db, session_id, first[0], now)
            db.execute(
                "UPDATE agent_sessions SET last_active_at=? WHERE session_id=?", (now, session_id)
            )
            self._bump(db)
        return message_id

    def append_turn_event(
        self, owner_user_id, turn_id, event_type, payload, *, source_ids=(), now=None
    ):
        encoded, now = _json(payload), self._now(now)
        if len(encoded.encode("utf-8")) > 60000:
            raise ValueError("event exceeds 60000 bytes")
        with self.transaction(owner_user_id) as db:
            turn = db.execute("SELECT * FROM agent_turns WHERE turn_id=?", (turn_id,)).fetchone()
            if turn is None:
                raise ValueError("turn not found")
            self._session(db, turn["session_id"])
            if db.execute(
                "SELECT 1 FROM agent_turn_events WHERE turn_id=? AND event_type='turn.completed'",
                (turn_id,),
            ).fetchone():
                raise ValueError("no events after turn.completed")
            seq = db.execute(
                "SELECT COALESCE(MAX(seq),0)+1 FROM agent_turn_events WHERE turn_id=?", (turn_id,)
            ).fetchone()[0]
            self._refs(db, source_ids, "event", f"{turn_id}:{seq}", now, excerpt=True)
            self._refs(db, source_ids, "session", turn["session_id"], now)
            db.execute(
                "INSERT INTO agent_turn_events VALUES(?,?,?,?,?,?)",
                (turn_id, seq, event_type, encoded, _json(sorted(set(source_ids))), now),
            )
            if event_type == "turn.completed":
                state = payload.get("status", "completed")
                if state not in {"completed", "cancelled", "failed"}:
                    raise ValueError("invalid terminal state")
                db.execute(
                    "UPDATE agent_turns SET state=?,completed_at=? WHERE turn_id=?",
                    (state, now, turn_id),
                )
            db.execute(
                "UPDATE agent_sessions SET last_active_at=? WHERE session_id=?",
                (now, turn["session_id"]),
            )
            self._bump(db)
        return seq

    def update_session_notepad(
        self, owner_user_id, session_id, notepad, *, source_ids=(), now=None
    ):
        now = self._now(now)
        with self.transaction(owner_user_id) as db:
            self._session(db, session_id)
            db.execute(
                "DELETE FROM agent_source_refs WHERE target_type='notepad' AND target_id=?",
                (session_id,),
            )
            self._refs(db, source_ids, "notepad", session_id, now, excerpt=True)
            self._refs(db, source_ids, "session", session_id, now)
            db.execute(
                "UPDATE agent_sessions SET notepad_json=?,last_active_at=? WHERE session_id=?",
                (_json(notepad), now, session_id),
            )
            self._bump(db)

    def propose_memory(
        self, owner_user_id, session_id, body, *, memory_id=None, source_ids=(), now=None
    ):
        if not body.strip():
            raise ValueError("memory body required")
        memory_id, now = memory_id or str(uuid4()), self._now(now)
        with self.transaction(owner_user_id) as db:
            if db.execute(
                "SELECT 1 FROM agent_memories WHERE memory_id=?", (memory_id,)
            ).fetchone():
                raise sqlite3.IntegrityError("memory identity already exists")
            self._deny_revoked(db, "memory", memory_id)
            self._session(db, session_id)
            self._refs(db, source_ids, "memory", memory_id, now, excerpt=True)
            self._refs(db, source_ids, "session", session_id, now)
            db.execute(
                "INSERT INTO agent_memories(memory_id,session_id,body,state,source_refs_json,created_at,updated_at) VALUES(?,?,?,'proposed',?,?,?)",
                (memory_id, session_id, body, _json(sorted(set(source_ids))), now, now),
            )
            self._bump(db)
        return memory_id

    def _commit_memory(self, db, memory, now, consent_version):
        self._deny_revoked(db, "memory", memory["memory_id"])
        sources = json.loads(memory["source_refs_json"])
        for source_id in sources:
            self._source(db, source_id, now, excerpt=True)
        source_id = sources[0] if sources else "memory:" + memory["memory_id"]
        if not sources:
            db.execute(
                "INSERT INTO kb_sources VALUES(?,?,'memory','1',NULL,'','ready',NULL,?,?)",
                (source_id, memory["memory_id"], now, now),
            )
        db.execute(
            "UPDATE agent_memories SET state='committed',consent_version=?,updated_at=? WHERE memory_id=?",
            (consent_version, now, memory["memory_id"]),
        )
        node_id = "memory:" + memory["memory_id"]
        self._node(
            db,
            node_id,
            source_id,
            level=2,
            kind="memory",
            retention_class="source_excerpt" if sources else "user_note",
            title="",
            body=memory["body"],
            session_id=memory["session_id"],
            memory_id=memory["memory_id"],
            now=now,
        )
        self._refs(db, sources or [source_id], "memory", memory["memory_id"], now)
        self._refs(db, sources, "node", node_id, now)
        self._bump(db)

    def confirm_memory(self, owner_user_id, memory_id, *, now=None):
        with self.transaction(owner_user_id) as db:
            memory = db.execute(
                "SELECT * FROM agent_memories WHERE memory_id=?", (memory_id,)
            ).fetchone()
            if memory is None or memory["state"] != "proposed":
                raise ValueError("proposed memory required")
            self._session(db, memory["session_id"])
            self._commit_memory(db, memory, self._now(now), None)
        return memory_id

    def auto_commit_memory(
        self, owner_user_id, session_id, body, *, memory_id=None, source_ids=(), now=None
    ):
        with self.transaction(owner_user_id) as db:
            session = self._session(db, session_id)
            if session["memory_mode"] != "auto_commit_with_undo" or not session["consent_version"]:
                raise ValueError("explicit auto-commit consent required")
            memory_id = self.propose_memory(
                owner_user_id, session_id, body, memory_id=memory_id, source_ids=source_ids, now=now
            )
            memory = db.execute(
                "SELECT * FROM agent_memories WHERE memory_id=?", (memory_id,)
            ).fetchone()
            self._commit_memory(db, memory, self._now(now), session["consent_version"])
        return memory_id

    def _undo_memory(self, db, memory_id, now):
        db.execute(
            "DELETE FROM note_sync_cursors WHERE source_app=?", (f"@memory-v1:meta:{memory_id}",)
        )
        self._delete_nodes(
            db,
            [
                r[0]
                for r in db.execute("SELECT node_id FROM kb_nodes WHERE memory_id=?", (memory_id,))
            ],
        )
        db.execute(
            "UPDATE agent_memories SET body='',source_refs_json='[]',state='retracted',deleted_at=COALESCE(deleted_at,?),updated_at=?,version=version+1 WHERE memory_id=? AND state!='retracted'",
            (now, now, memory_id),
        )
        db.execute(
            "DELETE FROM agent_source_refs WHERE target_type='memory' AND target_id=?", (memory_id,)
        )
        row = db.execute(
            "SELECT version FROM agent_memories WHERE memory_id=?", (memory_id,)
        ).fetchone()
        version = row[0] if row else 1
        db.execute(
            "INSERT INTO kb_tombstones VALUES('memory',?,?,1,?) ON CONFLICT(source_type,source_id) DO UPDATE SET version=max(version,excluded.version),permanently_blocked=1",
            (memory_id, version, now),
        )
        db.execute(
            "INSERT INTO kb_sources VALUES(?,?,'memory',?,NULL,'','deleted',NULL,?,?) ON CONFLICT(source_key) DO UPDATE SET source_version=excluded.source_version,state='deleted',title='',updated_at=excluded.updated_at",
            ("memory:" + memory_id, memory_id, str(version), now, now),
        )
        self._delete_nodes(
            db,
            [
                r[0]
                for r in db.execute(
                    "SELECT node_id FROM kb_nodes WHERE source_id=?", ("memory:" + memory_id,)
                )
            ],
        )
        _rebuild_fts(db)

    def undo_memory(self, owner_user_id, memory_id, *, now=None):
        with self.transaction(owner_user_id) as db:
            if not db.execute(
                "SELECT 1 FROM agent_memories WHERE memory_id=?", (memory_id,)
            ).fetchone():
                raise ValueError("memory not found")
            self._record_revocation(owner_user_id, "memory", memory_id)
            self._undo_memory(db, memory_id, self._now(now))
            self._bump(db, generation=True)

    @staticmethod
    def _redact_note_metadata(db, note_id, now, *, report_id=None):
        """Migrate original semantics before erasure; synchronize the repair target."""
        from .replay_scan import bounded_rows

        note = next(
            bounded_rows(
                db,
                "highlight_notes",
                (
                    "source_app",
                    "external_note_id",
                    "source_id",
                    "report_id",
                    "source_archived",
                    "version",
                    "highlight_text",
                    "note_markdown",
                ),
                where="note_id=?",
                params=(note_id,),
            ),
            None,
        )
        if note is None:
            return False
        identity = item_key(note["source_app"], note["external_note_id"])
        saved = next(
            bounded_rows(
                db, "note_sync_cursors", ("cursor",), where="source_app=?", params=(identity,)
            ),
            None,
        )
        record = json.loads(saved["cursor"]) if saved else None
        reports = {note["report_id"]} - {None}
        for key in _source_ancestors(db, [note["source_id"]]):
            source = db.execute(
                "SELECT source_id FROM kb_sources WHERE source_key=? AND source_type='report'",
                (key,),
            ).fetchone()
            if source:
                reports.add(source[0])
        preferred = record.get("reportId") if record else None
        canonical = (
            preferred
            if preferred in reports
            else report_id
            if report_id in reports
            else next(iter(sorted(reports)), None)
        )
        content_changed = bool(reports and note["highlight_text"])
        physical_changed = False
        for row in bounded_rows(
            db,
            "kb_nodes",
            ("node_id", "body", "search_text"),
            where="note_id=? AND kind='notes_wire_metadata'",
            params=(note_id,),
        ):
            wire = json.loads(row["body"])
            migrate_before_redaction(db, note, wire, record)
            before = dict(wire)
            if "target" in wire:
                wire["target"] = sanitize_report_target(wire["target"], report_id=canonical)
                if canonical is not None:
                    wire["target"]["reportId"] = canonical
            wire.pop("highlightText", None)
            content_changed |= before != wire
            body = _json(wire)
            if body != row["body"] or row["search_text"]:
                db.execute(
                    "UPDATE kb_nodes SET body=?,search_text='',updated_at=? WHERE node_id=?",
                    (body, now, row["node_id"]),
                )
                physical_changed = True
        if physical_changed:
            _rebuild_fts(db)
        if record:
            if canonical is not None and record.get("reportId") != canonical:
                record["reportId"] = canonical
                content_changed = True
            if content_changed:
                # The service will publish this mandatory erasure at a fresh
                # checkpoint, even if retention ran before the first retry.
                record["archivalRedactionPending"] = True
            body = _json(record)
            if body != saved["cursor"]:
                db.execute(
                    "UPDATE note_sync_cursors SET cursor=? WHERE source_app=?", (body, identity)
                )
        return content_changed

    @staticmethod
    def _note_tombstone_id(source_app, external_note_id):
        return "note:" + hashlib.sha256(_json([source_app, external_note_id]).encode()).hexdigest()

    @staticmethod
    def _receipt(db, key, digest):
        if key is None:
            return None
        row = db.execute("SELECT * FROM note_write_receipts WHERE receipt_key=?", (key,)).fetchone()
        if row and row["body_digest"] != digest:
            raise VersionConflictError("idempotency conflict")
        return dict(row) if row else None

    @staticmethod
    def _note_result(db, key, digest, code, note_id, version, now):
        if key is not None:
            db.execute(
                "INSERT INTO note_write_receipts VALUES(?,?,?,?,?,?)",
                (key, digest, code, note_id, version, now),
            )
        return dict(result_code=code, note_id=note_id, version=version)

    def upsert_highlight_note(
        self,
        owner_user_id,
        *,
        source_app,
        external_note_id,
        source_id,
        version,
        highlight_text="",
        note_markdown="",
        visibility="private",
        note_id=None,
        idempotency_key=None,
        now=None,
    ):
        _version(version)
        if (
            visibility != "private"
            or not (highlight_text.strip() or note_markdown.strip())
            or not source_app
            or not external_note_id
        ):
            raise ValueError("private non-empty note required")
        now = self._now(now)
        digest = hashlib.sha256(
            _json(
                [
                    source_app,
                    external_note_id,
                    source_id,
                    version,
                    highlight_text,
                    note_markdown,
                    visibility,
                ]
            ).encode()
        ).hexdigest()
        with self.transaction(owner_user_id) as db:
            source, archived = self._source(db, source_id, now, excerpt=bool(highlight_text))
            tombstone_id = self._note_tombstone_id(source_app, external_note_id)
            if note_id:
                self._deny_revoked(db, "note", note_id)
            if (
                note_id
                and db.execute(
                    "SELECT 1 FROM kb_tombstones WHERE source_type='note' AND source_id=? AND permanently_blocked=1",
                    (note_id,),
                ).fetchone()
            ):
                raise SourceDeletedError("note permanently deleted")
            tomb = db.execute(
                "SELECT version,permanently_blocked FROM kb_tombstones WHERE source_type='note' AND source_id=?",
                (tombstone_id,),
            ).fetchone()
            if tomb:
                if version < tomb[0]:
                    return dict(result_code="ignored_stale", note_id=note_id, version=tomb[0])
                raise SourceDeletedError("note permanently deleted")
            receipt = self._receipt(db, idempotency_key, digest)
            if receipt:
                return {k: receipt[k] for k in ("result_code", "note_id", "version")}
            old = db.execute(
                "SELECT * FROM highlight_notes WHERE source_app=? AND external_note_id=?",
                (source_app, external_note_id),
            ).fetchone()
            if (
                note_id
                and not old
                and db.execute(
                    "SELECT 1 FROM highlight_notes WHERE note_id=?", (note_id,)
                ).fetchone()
            ):
                raise VersionConflictError("note identity conflict")
            if old:
                if old["deleted_at"] is not None:
                    raise SourceDeletedError("note permanently deleted")
                if old["source_id"] != source_id or (note_id and note_id != old["note_id"]):
                    raise VersionConflictError("note identity conflict")
                note_id = old["note_id"]
                if version < old["version"]:
                    return self._note_result(
                        db, idempotency_key, digest, "ignored_stale", note_id, old["version"], now
                    )
                if version == old["version"]:
                    if old["content_digest"] != digest:
                        raise VersionConflictError("same version has different content")
                    return self._note_result(
                        db, idempotency_key, digest, "duplicate", note_id, version, now
                    )
            # The owner-local writer transaction serializes create/import/sync.
            # Existing notes and idempotent retries never consume another slot.
            if not old and active_note_count(db) >= MAX_ACTIVE_NOTES:
                raise NoteLimitError("Active note limit reached")
            note_id = note_id or str(uuid4())
            db.execute(
                "INSERT INTO highlight_notes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,NULL) ON CONFLICT(note_id) DO UPDATE SET highlight_text=excluded.highlight_text,note_markdown=excluded.note_markdown,version=excluded.version,source_archived=excluded.source_archived,content_digest=excluded.content_digest,updated_at=excluded.updated_at",
                (
                    note_id,
                    source_app,
                    external_note_id,
                    source_id,
                    source_id if source["source_type"] == "report" else None,
                    highlight_text,
                    note_markdown,
                    visibility,
                    version,
                    int(archived),
                    digest,
                    old["created_at"] if old else now,
                    now,
                ),
            )
            self._delete_nodes(
                db,
                [
                    r[0]
                    for r in db.execute("SELECT node_id FROM kb_nodes WHERE note_id=?", (note_id,))
                ],
            )
            for suffix, body, retention in (
                ("highlight", highlight_text, "source_excerpt"),
                ("note", note_markdown, "user_note"),
            ):
                if body:
                    self._node(
                        db,
                        f"note:{note_id}:{suffix}",
                        source_id,
                        level=2,
                        kind="highlight_note",
                        retention_class=retention,
                        title="",
                        body=body,
                        note_id=note_id,
                        now=now,
                    )
            self._refs(db, [source_id], "note", note_id, now)
            self._bump(db)
            return self._note_result(
                db, idempotency_key, digest, "updated" if old else "created", note_id, version, now
            )

    def delete_highlight_note(
        self,
        owner_user_id,
        note_id=None,
        *,
        source_app=None,
        external_note_id=None,
        version,
        idempotency_key=None,
        now=None,
        retention_delete=False,
    ):
        _version(version)
        if (source_app is None) != (external_note_id is None):
            raise ValueError("both external note identifiers are required")
        now = self._now(now)
        with self.transaction(owner_user_id) as db:
            external = db.execute(
                "SELECT * FROM highlight_notes WHERE source_app=? AND external_note_id=?",
                (source_app, external_note_id),
            ).fetchone()
            if note_id and external and external["note_id"] != note_id:
                raise VersionConflictError("note identity conflict")
            if note_id:
                old = db.execute(
                    "SELECT * FROM highlight_notes WHERE note_id=?", (note_id,)
                ).fetchone()
                if old:
                    if source_app is not None and (source_app, external_note_id) != (
                        old["source_app"],
                        old["external_note_id"],
                    ):
                        raise VersionConflictError("note identity conflict")
                    source_app, external_note_id = old["source_app"], old["external_note_id"]
            else:
                old = db.execute(
                    "SELECT * FROM highlight_notes WHERE source_app=? AND external_note_id=?",
                    (source_app, external_note_id),
                ).fetchone()
            if not source_app or not external_note_id:
                if not note_id:
                    raise ValueError("stable note identity required")
                source_app, external_note_id = "workbench", note_id
            note_id = (
                old["note_id"]
                if old
                else note_id or self._note_tombstone_id(source_app, external_note_id)
            )
            digest = hashlib.sha256(
                _json(["delete", source_app, external_note_id, version]).encode()
            ).hexdigest()
            receipt = self._receipt(db, idempotency_key, digest)
            if receipt:
                return {k: receipt[k] for k in ("result_code", "note_id", "version")}
            tombstone_id = self._note_tombstone_id(source_app, external_note_id)
            tomb = db.execute(
                "SELECT version FROM kb_tombstones WHERE source_type='note' AND source_id=?",
                (tombstone_id,),
            ).fetchone()
            current_version = max(old["version"] if old else 0, tomb[0] if tomb else 0)
            if version < current_version:
                return self._note_result(
                    db, idempotency_key, digest, "ignored_stale", note_id, current_version, now
                )
            if version == current_version:
                if tomb or (old and old["deleted_at"] is not None):
                    return self._note_result(
                        db, idempotency_key, digest, "duplicate", note_id, version, now
                    )
                if not (retention_delete and version == MAX_NOTE_VERSION):
                    raise VersionConflictError("delete must advance version")
            self._record_revocation(
                owner_user_id,
                "note",
                note_id,
                min_version=version,
                identity_aliases=(tombstone_id,),
            )
            db.execute(
                "INSERT INTO kb_tombstones VALUES('note',?,?,1,?) ON CONFLICT(source_type,source_id) DO UPDATE SET version=max(version,excluded.version),permanently_blocked=1",
                (tombstone_id, version, now),
            )
            # Also block a caller attempting to reuse a known internal note UUID.
            db.execute(
                "INSERT INTO kb_tombstones VALUES('note',?,?,1,?) ON CONFLICT(source_type,source_id) DO UPDATE SET version=max(version,excluded.version),permanently_blocked=1",
                (note_id, version, now),
            )
            db.execute(
                "UPDATE highlight_notes SET highlight_text='',note_markdown='',deleted_at=COALESCE(deleted_at,?),updated_at=?,version=?,content_digest=? WHERE note_id=?",
                (now, now, version, digest, note_id),
            )
            self._delete_nodes(
                db,
                [
                    r[0]
                    for r in db.execute("SELECT node_id FROM kb_nodes WHERE note_id=?", (note_id,))
                ],
            )
            db.execute(
                "DELETE FROM agent_source_refs WHERE target_type='note' AND target_id=?", (note_id,)
            )
            self._bump(db, generation=True)
            return self._note_result(db, idempotency_key, digest, "deleted", note_id, version, now)
