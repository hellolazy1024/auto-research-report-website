"""Offline Control-Plane v4 migration and content-free transactional primitives.

This module is deliberately not wired into the v3 application bootstrap. Callers
must authenticate HTTP actors; these primitives never open a private knowledge DB.
"""

import ctypes
import errno
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import stat
import struct
import threading
import weakref
from collections.abc import Callable, Mapping
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from time import sleep, time
from typing import TypedDict
from uuid import uuid4

from .. import archive_contract
from ..archive_contract import (
    ARCHIVE_SCHEMA_VERSION,
    EXPECTED_WEBSITE_TABLES,
    OPTIONAL_PRE_LOCAL_AUTH_TABLES,
)
from ..auth.store import AUTH_SCHEMA_VERSION
from ..research import schema as research_schema
from ..research.schema import CATALOG_SCHEMA, DELIVERY_SCHEMA, SCHEMA
from .writer_metrics import writer_attempt, writer_transaction

Pathish = str | os.PathLike[str]

WORKSPACE_TABLES = getattr(archive_contract, "WORKSPACE_TABLES", frozenset())
LEGACY_WEBSITE_TABLES = getattr(archive_contract, "LEGACY_WEBSITE_TABLES", EXPECTED_WEBSITE_TABLES)
WORKSPACE_SCHEMA = getattr(research_schema, "WORKSPACE_SCHEMA", "")

WORKBENCH_SCHEMA_VERSION = 4
AGENT_CALL_WRITE_OFF_PREFIX = "agent_call_writeoff:v1:"
UNVERIFIABLE_WRITE_OFF_ERROR = "cancelled_usage_unverifiable"
# Preserve the original CHECK-constrained call state and its unknown usage.
# A separate administrative receipt closes accounting without claiming completion.
UNRECONCILED_AGENT_CALL = (
    "(c.state='prepared' OR (c.state='sent_unknown' AND NOT EXISTS "
    "(SELECT 1 FROM wb_runtime_meta w WHERE w.key='"
    + AGENT_CALL_WRITE_OFF_PREFIX
    + "'||c.call_id)))"
)
NUSD_PER_USD = 1_000_000_000
VALID_MEMBER_ROLES = frozenset({"viewer", "researcher", "maintainer", "admin"})
ALL_RBAC_ROLES = frozenset({"anonymous"}) | VALID_MEMBER_ROLES
CONTROL_PLANE_V4_TABLES = frozenset(
    {
        "wb_agent_meta",
        "wb_project_settings",
        "wb_agent_usage_ledger",
        "wb_agent_calls",
        "wb_agent_stream_leases",
        "wb_agent_stream_attempts",
        "wb_agent_outbox",
        "wb_external_integrations",
        "wb_integration_bindings",
        "wb_notes_tokens",
        "wb_integration_nonces",
        "wb_integration_receipts",
    }
)
EXPECTED_WEBSITE_V4_TABLES = EXPECTED_WEBSITE_TABLES | CONTROL_PLANE_V4_TABLES


class ControlSchemaError(ValueError):
    code = "control_integrity_failed"


class ControlPathError(ControlSchemaError):
    code = "control_path_unsafe"


class ControlPathResourceError(ControlSchemaError):
    """Content-free classification of inotify instance exhaustion."""

    def __init__(self, code):
        self.code = code if code in {"inotify_emfile", "inotify_enfile"} else "path_watch_failed"
        super().__init__(self.code)


class ControlStoreError(ValueError):
    def __init__(self, code, status_code=400):
        self.code, self.status_code = code, status_code
        super().__init__(code)


class IdempotencyConflictError(ControlStoreError):
    def __init__(self):
        super().__init__("idempotency_conflict", 409)


class ReplayDetectedError(ControlStoreError):
    def __init__(self):
        super().__init__("replay_detected", 409)


@dataclass(frozen=True)
class ControlPlaneV4Status:
    tables: frozenset[str]
    workbench_schema_version: int = WORKBENCH_SCHEMA_VERSION
    archive_schema_version: int = ARCHIVE_SCHEMA_VERSION
    auth_schema_version: int = AUTH_SCHEMA_VERSION


@dataclass(frozen=True)
class ControlPlaneMigrationResult:
    upgraded: bool
    status: ControlPlaneV4Status
    baseline_table_count: int = 0
    sessions_total: int = 0
    sessions_invalidated: int = 0
    session_epochs_reset: int = 0


CONTROL_DDL = """
CREATE TABLE wb_agent_meta (
 owner_user_id TEXT PRIMARY KEY, kb_generation INTEGER NOT NULL DEFAULT 1 CHECK(kb_generation>=1),
 kb_schema_version INTEGER NOT NULL DEFAULT 1 CHECK(kb_schema_version>=1),
 daily_turn_limit INTEGER NOT NULL CHECK(daily_turn_limit>=0),
 daily_token_limit INTEGER NOT NULL CHECK(daily_token_limit>=0),
 daily_cost_nusd_limit INTEGER NOT NULL CHECK(typeof(daily_cost_nusd_limit)='integer' AND daily_cost_nusd_limit>=0),
 execution_limit INTEGER NOT NULL CHECK(execution_limit>=1), stream_limit INTEGER NOT NULL CHECK(stream_limit>=1),
 burst_60s_limit INTEGER NOT NULL CHECK(burst_60s_limit>=1),
 state TEXT NOT NULL CHECK(state IN ('ready','blocked','deleting')), updated_at REAL NOT NULL
);
CREATE TABLE wb_project_settings (
 study_id TEXT PRIMARY KEY, owner_user_id TEXT NOT NULL,
 use_reports INTEGER NOT NULL DEFAULT 1 CHECK(use_reports IN (0,1)),
 use_notes INTEGER NOT NULL DEFAULT 1 CHECK(use_notes IN (0,1)),
 use_global_memory INTEGER NOT NULL DEFAULT 1 CHECK(use_global_memory IN (0,1)),
 use_public_daily INTEGER NOT NULL DEFAULT 1 CHECK(use_public_daily IN (0,1)), updated_at REAL NOT NULL,
 FOREIGN KEY(study_id,owner_user_id) REFERENCES wb_research_studies(id,owner_user_id) ON DELETE CASCADE
);
CREATE TABLE wb_agent_usage_ledger (
 turn_id TEXT PRIMARY KEY, owner_user_id TEXT NOT NULL, session_id TEXT NOT NULL,
 idempotency_digest TEXT NOT NULL, request_digest TEXT NOT NULL, authz_version INTEGER NOT NULL CHECK(authz_version>=1),
 utc_day TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('reserved','running','settled','released')),
 started INTEGER NOT NULL DEFAULT 0 CHECK(started IN (0,1)), charged_turn INTEGER NOT NULL DEFAULT 1 CHECK(charged_turn IN (0,1)),
 reserved_tokens INTEGER NOT NULL CHECK(reserved_tokens>=0),
 reserved_cost_nusd INTEGER NOT NULL CHECK(typeof(reserved_cost_nusd)='integer' AND reserved_cost_nusd>=0),
 actual_tokens INTEGER NOT NULL DEFAULT 0 CHECK(actual_tokens>=0),
 actual_cost_nusd INTEGER NOT NULL DEFAULT 0 CHECK(typeof(actual_cost_nusd)='integer' AND actual_cost_nusd>=0),
 currency TEXT NOT NULL DEFAULT 'USD' CHECK(currency='USD'), price_version TEXT NOT NULL,
 created_at REAL NOT NULL, settled_at REAL, error_code TEXT, UNIQUE(owner_user_id,idempotency_digest)
);
CREATE INDEX wb_agent_usage_day ON wb_agent_usage_ledger(owner_user_id,utc_day,state);
CREATE TABLE wb_agent_calls (
 call_id TEXT PRIMARY KEY, turn_id TEXT NOT NULL REFERENCES wb_agent_usage_ledger(turn_id),
 provider TEXT NOT NULL, model_id TEXT NOT NULL, canonical_id TEXT NOT NULL, usage_identity TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('prepared','sent_unknown','completed','not_started')),
 input_tokens INTEGER NOT NULL CHECK(input_tokens>=0), output_tokens INTEGER NOT NULL CHECK(output_tokens>=0),
 cached_tokens INTEGER NOT NULL CHECK(cached_tokens>=0),
 cost_nusd INTEGER NOT NULL CHECK(typeof(cost_nusd)='integer' AND cost_nusd>=0),
 price_version TEXT NOT NULL CHECK(length(price_version)>0),
 created_at REAL NOT NULL, updated_at REAL NOT NULL, UNIQUE(provider,usage_identity)
);
CREATE TABLE wb_agent_stream_leases (
 turn_id TEXT PRIMARY KEY REFERENCES wb_agent_usage_ledger(turn_id), owner_user_id TEXT NOT NULL,
 auth_session_hash TEXT NOT NULL, connection_id TEXT NOT NULL UNIQUE, authz_version INTEGER NOT NULL,
 fence INTEGER NOT NULL, lease_until REAL NOT NULL
);
CREATE INDEX wb_agent_stream_owner ON wb_agent_stream_leases(owner_user_id,lease_until);
CREATE TABLE wb_agent_stream_attempts (attempt_id TEXT PRIMARY KEY,owner_user_id TEXT NOT NULL,at REAL NOT NULL);
CREATE INDEX wb_agent_stream_burst ON wb_agent_stream_attempts(owner_user_id,at);
CREATE TABLE wb_agent_outbox (
 event_id TEXT PRIMARY KEY, event_key TEXT NOT NULL UNIQUE, owner_user_id TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('report_ready','source_deleted','source_expired','account_deleted')),
 source_type TEXT NOT NULL, source_id TEXT NOT NULL, source_version INTEGER NOT NULL, kb_generation INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('pending','running','done')), lease_token TEXT, lease_until REAL,
 attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL, created_at REAL NOT NULL, error_code TEXT
);
CREATE INDEX wb_agent_outbox_due ON wb_agent_outbox(state,next_at,lease_until);
CREATE TABLE wb_external_integrations (
 integration_id TEXT PRIMARY KEY,source_app TEXT NOT NULL,secret_ref TEXT NOT NULL,
 enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),created_at REAL NOT NULL
);
CREATE TABLE wb_integration_bindings (
 binding_id TEXT PRIMARY KEY,integration_id TEXT NOT NULL REFERENCES wb_external_integrations(integration_id),
 owner_user_id TEXT NOT NULL,external_user_id TEXT NOT NULL,enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
 verified_at REAL NOT NULL,UNIQUE(integration_id,external_user_id),UNIQUE(integration_id,owner_user_id)
);
CREATE TABLE wb_notes_tokens (
 token_id TEXT PRIMARY KEY,prefix TEXT NOT NULL UNIQUE,secret_hash TEXT NOT NULL,owner_user_id TEXT NOT NULL,
 scopes TEXT NOT NULL,authz_version INTEGER NOT NULL,created_at REAL NOT NULL,expires_at REAL NOT NULL,revoked_at REAL
);
CREATE TABLE wb_integration_nonces (
 integration_id TEXT NOT NULL REFERENCES wb_external_integrations(integration_id),nonce_digest TEXT NOT NULL,
 expires_at REAL NOT NULL,PRIMARY KEY(integration_id,nonce_digest)
);
CREATE TABLE wb_integration_receipts (
 integration_id TEXT NOT NULL REFERENCES wb_external_integrations(integration_id),idempotency_digest TEXT NOT NULL,
 body_digest TEXT NOT NULL,owner_user_id TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN ('received','applied')),
 result_codes_json TEXT NOT NULL,created_at REAL NOT NULL,PRIMARY KEY(integration_id,idempotency_digest)
);
"""

_AUTH_MEMBERS = """CREATE TABLE wb_auth_members_v4_upgrade (
 user_id TEXT PRIMARY KEY,
 auth_provider TEXT NOT NULL DEFAULT 'github' CHECK(auth_provider IN ('github','local')),
 github_id INTEGER CHECK(github_id IS NULL OR github_id>0),github_login TEXT NOT NULL DEFAULT '',
 username TEXT NOT NULL DEFAULT '',display_name TEXT NOT NULL DEFAULT '',
 is_admin INTEGER NOT NULL CHECK(is_admin IN (0,1)),status TEXT NOT NULL CHECK(status IN ('active','disabled')),
 daily_generation_limit INTEGER NOT NULL CHECK(daily_generation_limit BETWEEN 0 AND 100000),
 active_job_limit INTEGER NOT NULL CHECK(active_job_limit BETWEEN 1 AND 100),created_at REAL NOT NULL,last_login_at REAL,
 CHECK((auth_provider='github' AND github_id IS NOT NULL AND github_id>0) OR (auth_provider='local' AND github_id IS NULL))
)"""
_AUTH_CREDENTIALS = """CREATE TABLE wb_auth_local_credentials (
 user_id TEXT PRIMARY KEY REFERENCES wb_auth_members(user_id) ON DELETE CASCADE,username TEXT NOT NULL,
 username_norm TEXT NOT NULL UNIQUE,password_hash TEXT NOT NULL,created_at REAL NOT NULL,updated_at REAL NOT NULL,
 password_rotated_at REAL NOT NULL,disabled_at REAL,
 failed_attempts INTEGER NOT NULL DEFAULT 0 CHECK(failed_attempts>=0),locked_until REAL
)"""

_AUTH_BASE_DDL = """
CREATE TABLE wb_runtime_meta(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE wb_auth_schema(version INTEGER PRIMARY KEY);
CREATE TABLE wb_auth_sessions(token_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES wb_auth_members(user_id),
 created_at REAL NOT NULL,last_seen_at REAL NOT NULL,expires_at REAL NOT NULL,revoked_at REAL,revoke_reason TEXT);
CREATE INDEX wb_auth_session_user ON wb_auth_sessions(user_id);
CREATE TABLE wb_auth_oauth(state_hash TEXT PRIMARY KEY,binding_hash TEXT NOT NULL,verifier TEXT NOT NULL,return_to TEXT NOT NULL,expires_at REAL NOT NULL);
CREATE TABLE wb_auth_invitations(token_hash TEXT PRIMARY KEY,actor_user_id TEXT NOT NULL REFERENCES wb_auth_members(user_id),github_id INTEGER NOT NULL,github_login TEXT NOT NULL,expires_at REAL NOT NULL);
CREATE TABLE wb_auth_notices(token_hash TEXT PRIMARY KEY,code TEXT NOT NULL,github_login TEXT,expires_at REAL NOT NULL);
CREATE TABLE wb_auth_audit(event_id TEXT PRIMARY KEY,actor_user_id TEXT,action TEXT NOT NULL,target_user_id TEXT,created_at REAL NOT NULL,result TEXT NOT NULL);
"""
_AUTH_INDEX_DDL = """
CREATE UNIQUE INDEX IF NOT EXISTS wb_auth_members_github_id_unique ON wb_auth_members(github_id) WHERE github_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS wb_auth_members_created_user ON wb_auth_members(created_at,user_id);
CREATE INDEX IF NOT EXISTS wb_auth_members_login_nocase ON wb_auth_members(github_login COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS wb_auth_members_username_nocase ON wb_auth_members(username COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS wb_auth_audit_created_event ON wb_auth_audit(created_at DESC,event_id);
CREATE INDEX IF NOT EXISTS wb_auth_audit_action_created ON wb_auth_audit(action,created_at DESC,event_id);
"""

_LEGACY_MEMBERS = """CREATE TABLE wb_auth_members (
 user_id TEXT PRIMARY KEY,github_id INTEGER {github_constraints},github_login TEXT NOT NULL,
 is_admin INTEGER NOT NULL CHECK(is_admin IN (0,1)),status TEXT NOT NULL CHECK(status IN ('active','disabled')),
 daily_generation_limit INTEGER NOT NULL CHECK(daily_generation_limit BETWEEN 0 AND 100000),
 active_job_limit INTEGER NOT NULL CHECK(active_job_limit BETWEEN 1 AND 100),created_at REAL NOT NULL,last_login_at REAL{auth_kind})"""


def _sql_tokens(sql):
    # Tokenize before comparing: whitespace/case outside literals is immaterial,
    # while comments and strings containing "CHECK(...)" cannot fake constraints.
    pattern = r"--[^\n]*|/\*.*?\*/|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`[^`]*`|\[[^\]]*\]|[A-Za-z_][A-Za-z_0-9]*|\d+|[^\s]"
    return tuple(
        t if t.startswith("'") else t.lower()
        for t in re.findall(pattern, sql, re.S)
        if not t.startswith(("--", "/*"))
    )


def _checks(sql):
    tokens = _sql_tokens(sql)
    result = set()
    for i, token in enumerate(tokens[:-1]):
        if token != "check" or tokens[i + 1] != "(":
            continue
        depth = 1
        for j in range(i + 2, len(tokens)):
            depth += (tokens[j] == "(") - (tokens[j] == ")")
            if depth == 0:
                result.add(tokens[i + 2 : j])
                break
    return result


def _column_definitions(db, table):
    return {r[1]: tuple(r[1:]) for r in db.execute(f'PRAGMA table_info("{table}")')}


def _indexes(db, table):
    result = {}
    for row in db.execute(f'PRAGMA index_list("{table}")'):
        name = row[1]
        # xinfo also verifies collation and sort direction, not just column names.
        columns = tuple(
            (r[2], r[3], r[4]) for r in db.execute(f'PRAGMA index_xinfo("{name}")') if r[5]
        )
        sql = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (name,)
        ).fetchone()
        tokens = _sql_tokens(sql[0]) if sql and sql[0] else ()
        predicate = tokens[tokens.index("where") + 1 :] if "where" in tokens else ()
        result[name] = (row[2], row[4], columns, predicate)
    return result


def _foreign_keys(db, table):
    groups = {}
    for row in db.execute(f'PRAGMA foreign_key_list("{table}")'):
        groups.setdefault(row[0], []).append(tuple(row[1:]))
    return {tuple(sorted(rows)) for rows in groups.values()}


def _execute_schema(db, ddl):
    # These trusted schema constants have no semicolons inside SQL literals.
    # executescript would implicitly commit the caller's migration transaction.
    for statement in ddl.split(";"):
        if _sql_tokens(statement):
            db.execute(statement)


@lru_cache(maxsize=16)
def _schema_contract(auth_version, v4, workspace=False):
    with closing(sqlite3.connect(":memory:")) as reference:
        if auth_version == 3:
            members = _AUTH_MEMBERS.replace("wb_auth_members_v4_upgrade", "wb_auth_members")
        else:
            members = _LEGACY_MEMBERS.format(
                github_constraints="NOT NULL UNIQUE CHECK(github_id>0)"
                if auth_version == 1
                else "UNIQUE CHECK(github_id IS NULL OR github_id>0)",
                auth_kind=""
                if auth_version == 1
                else ",auth_kind TEXT NOT NULL DEFAULT 'github' CHECK(auth_kind IN ('github','local')),CHECK((auth_kind='github' AND github_id IS NOT NULL AND github_id>0) OR (auth_kind='local' AND github_id IS NULL))",
            )
        ddl = _AUTH_BASE_DDL + members + ";" + SCHEMA + DELIVERY_SCHEMA + CATALOG_SCHEMA
        if workspace and WORKSPACE_SCHEMA:
            ddl += WORKSPACE_SCHEMA
        if auth_version >= 2:
            credentials = _AUTH_CREDENTIALS
            if auth_version == 2:
                credentials = credentials[: credentials.index(",\n failed_attempts")] + ")"
            ddl += credentials + ";"
        if auth_version == 3:
            ddl += _AUTH_INDEX_DDL
        if v4:
            ddl += (
                """
ALTER TABLE wb_auth_members ADD COLUMN role TEXT NOT NULL DEFAULT 'researcher' CHECK(role IN ('viewer','researcher','maintainer','admin'));
ALTER TABLE wb_auth_members ADD COLUMN authz_version INTEGER NOT NULL DEFAULT 1 CHECK(authz_version>=1);
ALTER TABLE wb_auth_sessions ADD COLUMN authz_version INTEGER NOT NULL DEFAULT 0 CHECK(authz_version>=0);
"""
                + CONTROL_DDL
            )
        _execute_schema(reference, ddl)
        return {
            table: (
                _column_definitions(reference, table),
                _checks(sql),
                _indexes(reference, table),
                _foreign_keys(reference, table),
            )
            for table, sql in reference.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='table'"
            )
        }


def _verify_definitions(db, auth_version, *, v4, workspace=False):
    contract = _schema_contract(auth_version, v4, workspace)
    for table, (columns, checks, indexes, fks) in contract.items():
        actual = _column_definitions(db, table)
        if table == "wb_project_settings" and "use_global_memory" in actual:
            # The only accepted legacy difference is the old default. The
            # versioned runtime migration rebuilds it before accepting writes.
            old = actual["use_global_memory"]
            expected = columns["use_global_memory"]
            if old[3] == "0" and old[:3] + old[4:] == expected[:3] + expected[4:]:
                actual["use_global_memory"] = expected
        required = columns
        if table not in CONTROL_PLANE_V4_TABLES | WORKSPACE_TABLES:
            required = {
                k: v for k, v in columns.items() if k not in _LEGACY_OPTIONAL_COLUMNS.get(table, ())
            }
        if not required.keys() <= actual.keys() or any(actual[k] != v for k, v in required.items()):
            raise ControlSchemaError(f"invalid column definitions: {table}")
        if table in CONTROL_PLANE_V4_TABLES and actual != columns:
            raise ControlSchemaError(f"unexpected v4 columns: {table}")
        if table in WORKSPACE_TABLES and actual != columns:
            raise ControlSchemaError(f"unexpected workspace columns: {table}")
        # Validate optional legacy columns whenever present, too.
        if any(actual[k] != columns[k] for k in actual.keys() & columns.keys()):
            raise ControlSchemaError(f"invalid optional column definitions: {table}")
        sql = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()[0]
        if not checks <= _checks(sql):
            raise ControlSchemaError(f"missing CHECK constraint: {table}")
        actual_indexes = _indexes(db, table)
        legacy = not v4
        for name, signature in indexes.items():
            if name.startswith("sqlite_autoindex_"):
                if signature not in actual_indexes.values():
                    if (
                        legacy
                        and table == "wb_research_studies"
                        and signature[2] == (("id", 0, "BINARY"), ("owner_user_id", 0, "BINARY"))
                    ):
                        for existing in actual_indexes.values():
                            if existing[0] and {column[0] for column in existing[2]} == {
                                "id",
                                "owner_user_id",
                            }:
                                raise ControlSchemaError(
                                    "malformed study ownership UNIQUE constraint"
                                )
                        continue
                    raise ControlSchemaError(f"missing UNIQUE constraint: {table}")
            elif actual_indexes.get(name) != signature:
                if (
                    legacy
                    and table not in WORKSPACE_TABLES
                    and name in _LEGACY_ADDITIVE_INDEXES
                    and name not in actual_indexes
                ):
                    continue
                raise ControlSchemaError(f"missing or malformed index: {name}")
        actual_fks = _foreign_keys(db, table)
        missing_fks = fks - actual_fks
        if legacy and table == "wb_research_jobs":
            repairable = {fk for fk in fks if len(fk) == 2}
            # A malformed constraint on these columns is not an absent constraint.
            for fk in actual_fks - fks:
                if len(fk) == 2:
                    raise ControlSchemaError("malformed job ownership foreign key")
            missing_fks -= repairable
        if missing_fks:
            raise ControlSchemaError(f"missing foreign key: {table}")


# archive_v2.sql has the single-column study FK and five early research indexes.
# The frozen v1/v2 fixtures add CATALOG_SCHEMA, but do not run SCHEMA again.
_LEGACY_ADDITIVE_INDEXES = frozenset(
    {
        "wb_research_job_study_status",
        "wb_research_study_expiry",
        "wb_research_usage_day_owner",
        "wb_research_audit_time",
        "wb_research_audit_action_time",
        "wb_research_delivery_finalized",
    }
)


def _upgrade_research_constraints(db):
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS wb_project_study_owner_identity ON wb_research_studies(id,owner_user_id)"
    )
    required = _schema_contract(3, True)["wb_research_jobs"][3]
    if not required <= _foreign_keys(db, "wb_research_jobs"):
        # Preserve the exact legacy column order and data while adding the
        # composite ownership FK. foreign_keys is OFF for this offline migration.
        sql = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='wb_research_jobs'"
        ).fetchone()[0]
        indexes = [
            r[0]
            for r in db.execute(
                "SELECT sql FROM sqlite_master WHERE tbl_name='wb_research_jobs' AND type IN ('index','trigger') AND sql IS NOT NULL"
            )
        ]
        sql = (
            sql[: sql.rfind(")")]
            + ", FOREIGN KEY(study_id,owner_user_id) REFERENCES wb_research_studies(id,owner_user_id) ON DELETE CASCADE)"
        )
        sql = sql.replace("wb_research_jobs", "wb_research_jobs_v4_upgrade", 1)
        db.execute(sql)
        db.execute("INSERT INTO wb_research_jobs_v4_upgrade SELECT * FROM wb_research_jobs")
        db.execute("DROP TABLE wb_research_jobs")
        db.execute("ALTER TABLE wb_research_jobs_v4_upgrade RENAME TO wb_research_jobs")
        for statement in indexes:
            db.execute(statement)
    for statement in (SCHEMA + DELIVERY_SCHEMA + CATALOG_SCHEMA).split(";"):
        if statement.strip().startswith("CREATE INDEX"):
            db.execute(statement)


# Older genuine archive baselines lack these additive fields. All other baseline
# columns, including every type, nullability, default and primary key, are required.
_LEGACY_OPTIONAL_COLUMNS = {
    "wb_research_jobs": {"study_name_snapshot", "report_id", "report_json", "html", "pdf"},
    "wb_research_audit": {"actor_kind", "target_user_id", "artifact_format"},
}


def _workbench_marker(db):
    if "wb_runtime_meta" not in _tables(db):
        raise ControlSchemaError("runtime metadata required")
    rows = db.execute(
        "SELECT value FROM wb_runtime_meta WHERE key='workbench_schema_version'"
    ).fetchall()
    if not rows:
        return None
    if rows != [("4",)]:
        raise ControlSchemaError("unsupported workbench_schema_version")
    return "4"


def _verify_baseline(db):
    tables = _tables(db)
    has_workspace = bool(WORKSPACE_TABLES & tables)
    expected = (
        LEGACY_WEBSITE_TABLES if WORKSPACE_TABLES and not has_workspace else EXPECTED_WEBSITE_TABLES
    )
    if tables not in (expected, expected - OPTIONAL_PRE_LOCAL_AUTH_TABLES):
        raise ControlSchemaError("unexpected baseline table set")
    if db.execute("SELECT version FROM wb_research_meta").fetchall() != [(3,)]:
        raise ControlSchemaError("Archive v3 required")
    versions = db.execute("SELECT version FROM wb_auth_schema").fetchall()
    if versions not in ([(1,)], [(2,)], [(3,)]):
        raise ControlSchemaError("unsupported auth version")
    if has_workspace and list(db.execute("SELECT version FROM wb_workspace_meta")) != [(1,)]:
        raise ControlSchemaError("Workspace v1 required")
    _verify_definitions(db, versions[0][0], v4=False, workspace=has_workspace)
    if db.execute(
        "SELECT 1 FROM wb_research_jobs j WHERE NOT EXISTS (SELECT 1 FROM wb_research_studies s WHERE s.id=j.study_id AND s.owner_user_id=j.owner_user_id) LIMIT 1"
    ).fetchone():
        raise ControlSchemaError("job ownership mismatch")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ControlSchemaError("integrity check failed")
    if db.execute("PRAGMA foreign_key_check").fetchall():
        raise ControlSchemaError("foreign key check failed")


def _tables(db):
    return frozenset(
        r[0]
        for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        if not r[0].startswith("sqlite_")
    )


def _columns(db, table):
    return {r[1] for r in db.execute(f'PRAGMA table_info("{table}")')}


def _path(database_path):
    path = Path(database_path)
    if not path.is_absolute() or path == Path(path.anchor) or ".." in path.parts:
        raise ControlPathError("explicit absolute database path required")
    return path


def _safe_file(info):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_mode & 0o7133
        or not info.st_mode & stat.S_IRUSR
    ):
        raise ControlPathError("unsafe Control-Plane file type, links, or permissions")


def _proc_fd_available():
    try:
        info = os.stat("/proc/self/fd")
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return False
        raise
    if not stat.S_ISDIR(info.st_mode):
        raise ControlPathError("/proc/self/fd must be a directory")
    return True


def _check_sidecars(directory, basename):
    for suffix in ("-wal", "-shm", "-journal"):
        for attempt in range(3):
            try:
                info = os.stat(basename + suffix, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                break
            # SQLite's last WAL connection can unlink a sidecar between path
            # lookup and stat's inode snapshot. Recheck the name, never accept
            # the unlinked inode or open an auxiliary fd (which drops locks).
            # Any replacement still has to pass every type/link/mode check.
            if info.st_nlink == 0 and attempt < 2:
                # Yield to the unlinking thread; immediate restats can observe
                # the same in-progress unlink repeatedly.
                sleep(0.001)
                continue
            _safe_file(info)
            break


_CONTROL_DESCRIPTOR_LOCK = threading.RLock()
_SHARED_WATCH_LIFECYCLE_LOCK = threading.Lock()
_SHARED_CONTROL_WATCHES = weakref.WeakSet()


@lru_cache(maxsize=1)
def _inotify_functions():
    # Like /proc/self/fd below, this is a Linux interface. Use libc's public ABI,
    # never CPython/SQLite object layouts or an auxiliary DB/sidecar descriptor.
    libc = ctypes.CDLL(None, use_errno=True)
    initialize, add, remove = libc.inotify_init1, libc.inotify_add_watch, libc.inotify_rm_watch
    initialize.argtypes, initialize.restype = [ctypes.c_int], ctypes.c_int
    add.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    add.restype = ctypes.c_int
    remove.argtypes, remove.restype = [ctypes.c_int, ctypes.c_int], ctypes.c_int
    return initialize, add, remove


@lru_cache(maxsize=1)
def _control_path_watch(pid):
    # Calls are serialized by _CONTROL_DESCRIPTOR_LOCK. Key by PID so a forked
    # child never consumes the parent's notifications. Finalization closes the
    # anonymous inotify fd on cache eviction/process exit, never a SQLite fd.
    return _ControlPathWatch(shared=True)


def _before_control_watch_fork():
    _SHARED_WATCH_LIFECYCLE_LOCK.acquire()


def _after_control_watch_fork_parent():
    _SHARED_WATCH_LIFECYCLE_LOCK.release()


def _reset_control_watch_after_fork():
    # A sibling thread may have held the inherited mutex at fork. Its owner
    # does not exist in the child, and the parent's queue must never be drained.
    global _CONTROL_DESCRIPTOR_LOCK, _SHARED_WATCH_LIFECYCLE_LOCK
    _SHARED_WATCH_LIFECYCLE_LOCK = threading.Lock()
    _CONTROL_DESCRIPTOR_LOCK = threading.RLock()
    # Cache eviction does not close an object still referenced by an active
    # opener. Close child copies explicitly, without removing kernel watches
    # (the parent's descriptor still refers to the same inotify group).
    for watch in list(_SHARED_CONTROL_WATCHES):
        watch._invalidate_after_fork()
    _SHARED_CONTROL_WATCHES.clear()
    _control_path_watch.cache_clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(
        before=_before_control_watch_fork,
        after_in_parent=_after_control_watch_fork_parent,
        after_in_child=_reset_control_watch_after_fork,
    )


class _ControlPathWatch:
    """Keep evidence of rename-away/restore races until SQLite is verified."""

    def __init__(self, *, shared=False):
        self._shared = shared
        self._invalidated = False
        self._watches = set()
        self._entry_names: dict[int, set[bytes]] = {}
        self._entries = set()
        self._initialize()

    def _require_valid(self):
        if self._invalidated:
            raise ControlPathError("Control-Plane path watch invalidated after fork")

    def _invalidate_after_fork(self):
        self._invalidated = True
        self._finalize()
        self.fd = -1
        self._watches.clear()
        self._entry_names.clear()
        self._entries.clear()

    def _initialize(self):
        self._require_valid()
        initialize, self._add, self._remove = _inotify_functions()
        # Leaf lock: no descriptor mutex, SQL, business callbacks or fork here.
        # Publish the FD, its finalizer and registry entry as one fork boundary.
        with _SHARED_WATCH_LIFECYCLE_LOCK if self._shared else nullcontext():
            self._require_valid()
            self.fd = initialize(os.O_NONBLOCK | os.O_CLOEXEC)
            if self.fd < 0:
                error = ctypes.get_errno()
                if error in (errno.EMFILE, errno.ENFILE):
                    raise ControlPathResourceError(
                        "inotify_emfile" if error == errno.EMFILE else "inotify_enfile"
                    )
                raise OSError(error, "cannot watch Control-Plane path")
            try:
                self._finalize = weakref.finalize(self, os.close, self.fd)
                if self._shared:
                    _SHARED_CONTROL_WATCHES.add(self)
            except BaseException:
                finalizer = getattr(self, "_finalize", None)
                if finalizer is not None:
                    finalizer.detach()
                os.close(self.fd)
                self.fd = -1
                raise

    def __enter__(self):
        self._require_valid()
        if not self._finalize.alive:
            self._initialize()
        return self

    def __exit__(self, *_):
        self._require_valid()
        # Keep the anonymous queue, but no watches/events, between opens. Closing
        # an inotify group each time waits for kernel teardown and serializes
        # otherwise independent requests for several milliseconds per open.
        try:
            for watch in self._watches:
                # An already deleted watch also queues IN_IGNORED, drained below.
                if self._remove(self.fd, watch) < 0 and ctypes.get_errno() != errno.EINVAL:
                    raise OSError(ctypes.get_errno(), "cannot reset Control-Plane watch")
            while True:
                try:
                    if not os.read(self.fd, 65536):
                        raise OSError("Control-Plane path watch lost")
                except BlockingIOError:
                    break
        except BaseException:
            self.close()
            raise
        finally:
            self._watches.clear()
            self._entry_names.clear()
            self._entries.clear()

    def close(self):
        self._require_valid()
        with _SHARED_WATCH_LIFECYCLE_LOCK if self._shared else nullcontext():
            self._require_valid()
            self._finalize()
        self._watches.clear()
        self._entry_names.clear()
        self._entries.clear()

    def add(self, directory, *, entries=False, entry_name=None, verified_path=None):
        self._require_valid()
        # IN_DELETE_SELF | IN_MOVE_SELF | IN_ONLYDIR. Watch the pinned directory
        # inode, so moving any ancestor leaves evidence even after restoration.
        mask = 0x400 | 0x800 | 0x01000000
        if entries:
            # IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE | IN_DELETE. Ignore sibling
            # names when reading: concurrent WAL/SHM/journal churn is harmless.
            # IN_MASK_ADD preserves any existing inode and entry watches.
            mask |= 0x20000000 | 0x40 | 0x80 | 0x100 | 0x200
        target = f"/proc/self/fd/{directory}"
        if verified_path is not None:
            mask |= 0x02000000  # IN_DONT_FOLLOW: never watch a substituted symlink.
            target = str(verified_path)
        watch = self._add(self.fd, os.fsencode(target), mask)
        if watch < 0:
            raise OSError(ctypes.get_errno(), "cannot watch Control-Plane directory")
        self._watches.add(watch)
        if verified_path is not None:
            _verify_directory_chain(((directory, verified_path),))
        if entry_name is not None:
            self._entry_names.setdefault(watch, set()).add(os.fsencode(entry_name))
        elif entries:
            self._entries.add(watch)
        return watch

    def check(self, basename):
        self._require_valid()
        while True:
            try:
                events = os.read(self.fd, 65536)
            except BlockingIOError:
                return
            if not events:
                raise ControlPathError("Control-Plane path watch lost")
            offset = 0
            while offset < len(events):
                wd, mask, _, size = struct.unpack_from("iIII", events, offset)
                offset += 16
                name = events[offset : offset + size].rstrip(b"\0")
                offset += size
                # IN_DELETE_SELF | IN_MOVE_SELF | IN_UNMOUNT | IN_Q_OVERFLOW |
                # IN_IGNORED: lost watches/events must always fail closed.
                if (
                    mask & (0x400 | 0x800 | 0x2000 | 0x4000 | 0x8000)
                    or name in self._entry_names.get(wd, ())
                    or (wd in self._entries and name == os.fsencode(basename))
                ):
                    raise ControlPathError("Control-Plane database path changed during open")


def _is_root_immutable_dir(info):
    # The group write bit includes the POSIX ACL mask: no non-root ACL entry
    # can write or chmod a root-owned directory when group/other write are absent.
    return info.st_uid == 0 and not (info.st_mode & 0o022)


def _is_unwritable_dir(info):
    return _is_root_immutable_dir(info) or not (info.st_mode & 0o222)


def _verify_directory_chain(chain):
    for descriptor, verified_path in chain:
        pinned = os.fstat(descriptor)
        current = os.stat(verified_path, follow_symlinks=False)
        if (
            not stat.S_ISDIR(pinned.st_mode)
            or not stat.S_ISDIR(current.st_mode)
            or (pinned.st_dev, pinned.st_ino) != (current.st_dev, current.st_ino)
        ):
            raise ControlPathError("Control-Plane database path changed during open")


class _ControlPathGuard:
    """Pin the full path, using an owned queue or a serialized borrowed queue.

    A borrowed queue belongs to the caller's watch context. It must remain
    exclusively held through all checks; closing this guard never resets it.
    Long-lived private-KB guards retain their own queue and lifecycle.
    """

    def __init__(self, verified_dir, *, entries=False, watch=None):
        self.verified_dir = Path(verified_dir)
        if not self.verified_dir.is_absolute() or ".." in self.verified_dir.parts:
            raise ControlPathError("explicit absolute directory path required")
        self.chain = []
        self._owns_watch = watch is None
        self.watch = _ControlPathWatch() if watch is None else watch
        try:
            ancestor_flags = (
                getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            )
            leaf_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            verified_path = Path(self.verified_dir.anchor)
            anchor_is_leaf = self.verified_dir == verified_path
            directory = os.open(verified_path, leaf_flags if anchor_is_leaf else ancestor_flags)
            self.chain.append((directory, verified_path))
            parent_wd = self.watch.add(
                directory, entries=anchor_is_leaf and entries, verified_path=verified_path
            )
            for index, component in enumerate(self.verified_dir.parts[1:]):
                parent_info = os.fstat(directory)
                if parent_info.st_mode & 0o022 and not (
                    parent_info.st_mode & stat.S_ISVTX and parent_info.st_uid == 0
                ):
                    raise ControlPathError("unsafe writable ancestor directory")
                leaf = index == len(self.verified_dir.parts) - 2
                child = os.open(component, leaf_flags if leaf else ancestor_flags, dir_fd=directory)
                child_path = verified_path / component
                self.chain.append((child, child_path))
                try:
                    child_wd = self.watch.add(
                        child, entries=leaf and entries, verified_path=child_path
                    )
                except OSError as exc:
                    if leaf or exc.errno != errno.EACCES or not _is_unwritable_dir(os.fstat(child)):
                        raise
                    if parent_wd is not None:
                        self.watch.add(
                            directory,
                            entries=True,
                            entry_name=component,
                            verified_path=verified_path,
                        )
                    elif not _is_root_immutable_dir(parent_info):
                        raise
                    child_wd = None
                directory, verified_path, parent_wd = child, child_path, child_wd
            if os.fstat(directory).st_mode & 0o022:
                raise ControlPathError("unsafe writable database parent")
            self.directory = directory
            self.verify()
        except BaseException:
            self.close()
            raise

    def enable_entries(self):
        self.watch.add(self.directory, entries=True, verified_path=self.verified_dir)

    def verify(self):
        _verify_directory_chain(self.chain)

    def check(self, basename):
        self.watch.check(basename)

    def close(self):
        try:
            if self._owns_watch:
                self.watch.close()
        finally:
            while self.chain:
                descriptor, _ = self.chain.pop()
                os.close(descriptor)


def _check_sqlite_inode(path, directory, identity, *, connection, verified_dir=None, chain=None):
    current = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
    _safe_file(current)
    if (current.st_dev, current.st_ino) != identity:
        raise ControlPathError("Control-Plane database replaced during open")
    canonical = (
        os.readlink(f"/proc/self/fd/{directory}") + "/" + path.name
        if verified_dir is None
        else str(Path(verified_dir) / path.name)
    )
    main = next(
        (row[2] for row in connection.execute("PRAGMA database_list") if row[1] == "main"), None
    )
    if (
        not main
        or os.path.realpath(main) != canonical
        or (verified_dir is not None and os.path.normpath(main) != canonical)
    ):
        raise ControlPathError("SQLite opened a different database path")
    if verified_dir is not None:
        if not chain:
            raise ControlPathError("verified database directory chain required")
        _verify_directory_chain(chain)
        return
    # The caller watches every ancestor and the DB entry from BEFORE stat/open
    # through AFTER this check. That proves this filename stayed bound to the
    # pinned inode while SQLite resolved/opened it, including pUnused fd reuse.
    # Filename/ctime checks or process-wide fd snapshots alone cannot prove that.
    # Inspect existing descriptors only: closing an auxiliary fd for this inode
    # would release every POSIX record lock held by this process.
    for descriptor in os.listdir("/proc/self/fd"):
        try:
            info = os.fstat(int(descriptor))
        except OSError:
            continue
        if (info.st_dev, info.st_ino) == identity:
            _safe_file(info)
            return
    raise ControlPathError("SQLite database descriptor did not match expected inode")


@contextmanager
def _open_control(database_path, *, readonly=False):
    path = _path(database_path)
    directory = db = None
    guard = None
    try:
        proc_fd = _proc_fd_available()
        if not proc_fd:
            # Only the anonymous instance is cached. Rebuild the complete watch
            # set for this path under the mutex, then remove watches and drain
            # events before releasing it. No directory trust crosses requests.
            with _CONTROL_DESCRIPTOR_LOCK, _control_path_watch(os.getpid()) as watch:
                guard = _ControlPathGuard(path.parent, entries=True, watch=watch)
                directory = guard.directory
                info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
                _safe_file(info)
                identity = info.st_dev, info.st_ino
                _check_sidecars(directory, path.name)
                guard.verify()
                guard.check(path.name)
                uri = (guard.verified_dir / path.name).as_uri() + (
                    "?mode=ro" if readonly else "?mode=rw"
                )
                db = sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)
                guard.check(path.name)
                db.execute("PRAGMA schema_version").fetchone()
                _check_sqlite_inode(
                    path,
                    directory,
                    identity,
                    connection=db,
                    verified_dir=guard.verified_dir,
                    chain=guard.chain,
                )
                _check_sidecars(directory, path.name)
                guard.check(path.name)
            yield db
            return
        # Bound the number of inotify instances even during a request burst.
        # This mutex is held only through opening/verification, never user SQL.
        with _CONTROL_DESCRIPTOR_LOCK, _control_path_watch(os.getpid()) as watch:
            ancestor_flags = (
                getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            )
            leaf_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            anchor_is_leaf = len(path.parts) <= 2
            directory = os.open(path.anchor, leaf_flags if anchor_is_leaf else ancestor_flags)
            parent_wd = watch.add(directory, entries=anchor_is_leaf)
            for index, component in enumerate(path.parts[1:-1]):
                mode = os.fstat(directory).st_mode
                if mode & 0o022 and not (mode & stat.S_ISVTX and os.fstat(directory).st_uid == 0):
                    raise ControlPathError("unsafe writable ancestor directory")
                leaf = index == len(path.parts) - 3
                child = os.open(component, leaf_flags if leaf else ancestor_flags, dir_fd=directory)
                try:
                    try:
                        child_wd = watch.add(child, entries=leaf)
                    except OSError as exc:
                        if leaf or exc.errno != errno.EACCES:
                            raise
                        child_info, parent_info = os.fstat(child), os.fstat(directory)
                        if not _is_unwritable_dir(child_info):
                            raise
                        if parent_wd is not None:
                            watch.add(directory, entries=True, entry_name=component)
                        elif not _is_root_immutable_dir(parent_info):
                            raise
                        child_wd = None
                except BaseException:
                    os.close(child)
                    raise
                os.close(directory)
                directory = child
                parent_wd = child_wd
            if os.fstat(directory).st_mode & 0o022:
                raise ControlPathError("unsafe writable database parent")
            info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            _safe_file(info)
            _check_sidecars(directory, path.name)
            identity = info.st_dev, info.st_ino
            uri = Path(f"/proc/self/fd/{directory}/{path.name}").as_uri() + (
                "?mode=ro" if readonly else "?mode=rw"
            )
            db = sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)
            watch.check(path.name)
            db.execute("PRAGMA schema_version").fetchone()
            _check_sqlite_inode(path, directory, identity, connection=db)
            _check_sidecars(directory, path.name)
            watch.check(path.name)
        yield db
    except OSError as exc:
        raise ControlPathError("unsafe Control-Plane database path") from exc
    finally:
        try:
            if db is not None:
                # Release SQL locks before waiting on the descriptor mutex;
                # close would otherwise roll back this transaction implicitly.
                if db.in_transaction:
                    db.rollback()
                # Last-connection close can unlink WAL/SHM. Serialize it with
                # path verification so another opener cannot inspect a sidecar
                # halfway through our own unlink; all inode checks stay intact.
                with _CONTROL_DESCRIPTOR_LOCK:
                    db.close()
        finally:
            if guard is not None:
                guard.close()
            elif directory is not None:
                os.close(directory)


def _verify(db):
    tables = _tables(db)
    if tables != EXPECTED_WEBSITE_V4_TABLES:
        raise ControlSchemaError("unexpected Control-Plane table set")
    _verify_definitions(db, 3, v4=True, workspace=bool(WORKSPACE_TABLES))
    if "wb_workspace_meta" in EXPECTED_WEBSITE_TABLES:
        if list(db.execute("SELECT version FROM wb_workspace_meta")) != [(1,)]:
            raise ControlSchemaError("Workspace v1 required")
    if list(db.execute("SELECT version FROM wb_research_meta")) != [(ARCHIVE_SCHEMA_VERSION,)]:
        raise ControlSchemaError("Archive v3 required")
    if list(db.execute("SELECT version FROM wb_auth_schema")) != [(AUTH_SCHEMA_VERSION,)]:
        raise ControlSchemaError("Auth v3 required")
    if db.execute(
        "SELECT value FROM wb_runtime_meta WHERE key='workbench_schema_version'"
    ).fetchone() != ("4",):
        raise ControlSchemaError("Control-Plane v4 marker required")
    if not {"role", "authz_version"} <= _columns(
        db, "wb_auth_members"
    ) or "authz_version" not in _columns(db, "wb_auth_sessions"):
        raise ControlSchemaError("v4 authorization columns required")
    if db.execute(
        "SELECT 1 FROM wb_auth_members WHERE role NOT IN ('viewer','researcher','maintainer','admin') OR role IS NULL OR authz_version<1 OR authz_version IS NULL OR is_admin!=(role='admin')"
    ).fetchone():
        raise ControlSchemaError("invalid member authorization")
    if db.execute("PRAGMA foreign_key_check").fetchall():
        raise ControlSchemaError("foreign key check failed")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ControlSchemaError("integrity check failed")
    return ControlPlaneV4Status(tables)


def verify_control_plane_v4(database_path):
    path = _path(database_path)
    try:
        with _open_control(path, readonly=True) as db:
            return _verify(db)
    except sqlite3.Error as exc:
        raise ControlSchemaError("invalid Control-Plane schema") from exc


def migrate_control_plane_to_v4(database_path, *, clock: Callable[[], float] = time):
    path = _path(database_path)
    try:
        # No writable connection, PRAGMA journal_mode, or transaction on the no-op path.
        with _open_control(path, readonly=True) as db:
            marker = _workbench_marker(db)
            if marker == "4":
                return ControlPlaneMigrationResult(
                    False,
                    _verify(db),
                    len(_tables(db)),
                    db.execute("SELECT count(*) FROM wb_auth_sessions").fetchone()[0],
                )
            _verify_baseline(db)
        with _open_control(path) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            with writer_attempt(db):
                try:
                    tables = _tables(db)
                    marker = _workbench_marker(db)
                    if marker == "4":
                        status = _verify(db)
                        db.rollback()
                        return ControlPlaneMigrationResult(
                            False,
                            status,
                            len(tables),
                            db.execute("SELECT count(*) FROM wb_auth_sessions").fetchone()[0],
                        )
                    _verify_baseline(db)
                    if WORKSPACE_TABLES and WORKSPACE_SCHEMA and not WORKSPACE_TABLES <= tables:
                        _execute_schema(db, WORKSPACE_SCHEMA)
                    if list(db.execute("SELECT version FROM wb_research_meta")) != [
                        (ARCHIVE_SCHEMA_VERSION,)
                    ]:
                        raise ControlSchemaError("Archive v3 required")
                    versions = list(db.execute("SELECT version FROM wb_auth_schema"))
                    if versions not in ([(1,)], [(2,)], [(3,)]):
                        raise ControlSchemaError("unsupported auth version")
                    if versions != [(3,)]:
                        db.execute(_AUTH_MEMBERS)
                        if versions == [(1,)]:
                            projection = (
                                "user_id,'github',github_id,github_login,github_login,github_login"
                            )
                        else:
                            name = "CASE WHEN auth_kind='local' THEN COALESCE((SELECT c.username FROM wb_auth_local_credentials c WHERE c.user_id=m.user_id),m.github_login) ELSE github_login END"
                            projection = f"user_id,auth_kind,CASE WHEN auth_kind='local' THEN NULL ELSE github_id END,CASE WHEN auth_kind='local' THEN '' ELSE github_login END,{name},{name}"
                        db.execute(
                            "INSERT INTO wb_auth_members_v4_upgrade SELECT "
                            + projection
                            + ",is_admin,status,daily_generation_limit,active_job_limit,created_at,last_login_at FROM wb_auth_members m"
                        )
                        db.execute("DROP TABLE wb_auth_members")
                        db.execute(
                            "ALTER TABLE wb_auth_members_v4_upgrade RENAME TO wb_auth_members"
                        )
                    if "wb_auth_local_credentials" not in tables:
                        db.execute(_AUTH_CREDENTIALS)
                    else:
                        cols = _columns(db, "wb_auth_local_credentials")
                        if "failed_attempts" not in cols:
                            db.execute(
                                "ALTER TABLE wb_auth_local_credentials ADD COLUMN failed_attempts INTEGER NOT NULL DEFAULT 0 CHECK(failed_attempts>=0)"
                            )
                        if "locked_until" not in cols:
                            db.execute(
                                "ALTER TABLE wb_auth_local_credentials ADD COLUMN locked_until REAL"
                            )
                    for ddl in _AUTH_INDEX_DDL.split(";"):
                        if ddl.strip():
                            db.execute(ddl)
                    if "role" not in _columns(db, "wb_auth_members"):
                        db.execute(
                            "ALTER TABLE wb_auth_members ADD COLUMN role TEXT NOT NULL DEFAULT 'researcher' CHECK(role IN ('viewer','researcher','maintainer','admin'))"
                        )
                        db.execute(
                            "UPDATE wb_auth_members SET role=CASE WHEN is_admin=1 THEN 'admin' ELSE 'researcher' END"
                        )
                    if "authz_version" not in _columns(db, "wb_auth_members"):
                        db.execute(
                            "ALTER TABLE wb_auth_members ADD COLUMN authz_version INTEGER NOT NULL DEFAULT 1 CHECK(authz_version>=1)"
                        )
                    if "authz_version" not in _columns(db, "wb_auth_sessions"):
                        db.execute(
                            "ALTER TABLE wb_auth_sessions ADD COLUMN authz_version INTEGER NOT NULL DEFAULT 0 CHECK(authz_version>=0)"
                        )
                    sessions_total = db.execute("SELECT count(*) FROM wb_auth_sessions").fetchone()[
                        0
                    ]
                    sessions_invalidated = db.execute(
                        "SELECT count(*) FROM wb_auth_sessions WHERE revoked_at IS NULL"
                    ).fetchone()[0]
                    session_epochs_reset = db.execute(
                        "SELECT count(*) FROM wb_auth_sessions WHERE authz_version!=0"
                    ).fetchone()[0]
                    db.execute("UPDATE wb_auth_sessions SET authz_version=0")
                    db.execute(
                        "UPDATE wb_auth_sessions SET revoked_at=?,revoke_reason='migration_v4' WHERE revoked_at IS NULL",
                        (clock(),),
                    )
                    _upgrade_research_constraints(db)
                    for ddl in CONTROL_DDL.split(";"):
                        if ddl.strip():
                            db.execute(ddl)
                    db.execute("UPDATE wb_auth_schema SET version=?", (AUTH_SCHEMA_VERSION,))
                    db.execute(
                        "INSERT INTO wb_runtime_meta(key,value) VALUES('workbench_schema_version','4') ON CONFLICT(key) DO UPDATE SET value=excluded.value"
                    )
                    status = _verify(db)
                    db.commit()
                    return ControlPlaneMigrationResult(
                        True,
                        status,
                        len(tables),
                        sessions_total,
                        sessions_invalidated,
                        session_epochs_reset,
                    )
                except BaseException:
                    db.rollback()
                    raise
                finally:
                    db.execute("PRAGMA foreign_keys=ON")
    except sqlite3.Error as exc:
        raise ControlSchemaError("Control-Plane migration failed; transaction rolled back") from exc


def _integer(value, minimum=0):
    if type(value) is not int or not minimum <= value <= 2**63 - 1:
        raise ValueError("bounded integer required")
    return value


def usd_to_nusd(amount: Decimal | str | int) -> int:
    if isinstance(amount, (float, bool)) or not isinstance(amount, (Decimal, str, int)):
        raise ValueError("USD must be Decimal, str or int")
    try:
        value = Decimal(amount)
        if not value.is_finite() or value < 0 or value > Decimal("9223372036.854775807"):
            raise ValueError("bounded finite USD required")
        if value != 0 and value < Decimal("0.000000001"):
            raise ValueError("USD is not an exact nano-USD amount")
        # as_integer_ratio avoids decimal context rounding large or very precise inputs.
        numerator, denominator = value.as_integer_ratio()
        result, remainder = divmod(numerator * NUSD_PER_USD, denominator)
        if remainder:
            raise ValueError("USD is not an exact nano-USD amount")
        return _integer(result)
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError("finite USD required") from exc


def nusd_to_usd_str(nusd: int) -> str:
    whole, fraction = divmod(_integer(nusd), NUSD_PER_USD)
    return f"{whole}.{fraction:09d}"


def utc_day_for_timestamp(ts: float) -> str:
    if isinstance(ts, bool) or not math.isfinite(ts):
        raise ValueError("finite timestamp required")
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _hash_pat_secret(secret):
    salt = secrets.token_bytes(16)
    digest = hmac.new(salt, secret.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"hmac-sha256-v1${salt.hex()}${digest}"


def _verify_pat_secret(secret, encoded):
    match = (
        re.fullmatch(r"hmac-sha256-v1\$([0-9a-f]{32})\$([0-9a-f]{64})", encoded)
        if isinstance(encoded, str)
        else None
    )
    salt = bytes.fromhex(match[1]) if match else bytes(16)
    digest = hmac.new(salt, secret.encode("utf-8"), hashlib.sha256).hexdigest()
    valid = hmac.compare_digest(digest, match[2] if match else "0" * 64)
    return bool(match) and valid


SAFE_RESULT_CODES = frozenset(
    {
        "applied",
        "created",
        "updated",
        "deleted",
        "duplicate",
        "ignored_stale",
        "note_limit_reached",
        "version_conflict",
        "source_deleted",
        "source_archived",
        "invalid_request",
        "forbidden",
        "not_found",
    }
)
SAFE_ERROR_CODES = frozenset(
    {
        None,
        UNVERIFIABLE_WRITE_OFF_ERROR,
        "cancelled",
        "provider_unavailable",
        "local_file_context_too_large",
        "tool_failed",
        "internal_error",
        "authz_stale",
        "source_deleted",
        "source_archived",
        "site_budget_exhausted",
        "quota_exceeded",
    }
)


class ControlPlaneStore:
    usd_to_nusd = staticmethod(usd_to_nusd)
    nusd_to_usd_str = staticmethod(nusd_to_usd_str)
    utc_day_for_timestamp = staticmethod(utc_day_for_timestamp)

    def __init__(self, database_path, *, clock=time, revocation_dir: Pathish | None = None):
        verify_control_plane_v4(database_path)
        self.database_path, self.clock = _path(database_path), clock
        self.revocation_dir = revocation_dir
        self.migrate_memory_defaults()
        self.migrate_local_file_member_limits()

    def migrate_memory_defaults(self):
        """Owner-approved one-time reset; later explicit choices are never reset."""
        with _open_control(self.database_path) as existing:
            if existing.execute(
                "SELECT 1 FROM wb_runtime_meta WHERE key='memory_defaults:v2'"
            ).fetchone():
                return
        with _open_control(self.database_path) as db, writer_transaction(db):
            if not db.execute(
                "SELECT 1 FROM wb_runtime_meta WHERE key='memory_defaults:v2'"
            ).fetchone():
                db.execute("UPDATE wb_project_settings SET use_global_memory=1")
                sql = db.execute(
                    "SELECT sql FROM sqlite_master WHERE name='wb_project_settings'"
                ).fetchone()[0]
                default = next(
                    row[4]
                    for row in db.execute("PRAGMA table_info(wb_project_settings)")
                    if row[1] == "use_global_memory"
                )
                if default == "0":
                    db.execute(
                        "ALTER TABLE wb_project_settings RENAME TO wb_project_settings_memory_v1"
                    )
                    db.execute(
                        re.sub(
                            r"(use_global_memory\s+INTEGER\s+NOT\s+NULL\s+DEFAULT\s+)0",
                            r"\g<1>1",
                            sql,
                            flags=re.IGNORECASE,
                        )
                    )
                    db.execute(
                        "INSERT INTO wb_project_settings(study_id,owner_user_id,use_reports,use_notes,use_global_memory,use_public_daily,updated_at) SELECT study_id,owner_user_id,use_reports,use_notes,use_global_memory,use_public_daily,updated_at FROM wb_project_settings_memory_v1"
                    )
                    db.execute("DROP TABLE wb_project_settings_memory_v1")
                db.execute(
                    "INSERT INTO wb_runtime_meta(key,value) VALUES('memory_defaults:v2','1')"
                )

    def migrate_local_file_member_limits(self):
        """Freeze existing effective quotas and snapshot defaults for every new member."""
        from ..local_files.service import DEFAULT_LIMITS, checked_limits

        fields = ("local_file_bytes_limit", "local_file_count_limit")
        marker = "@local-files:member-limits:v2"
        triggers = {"wb_auth_member_file_limits_insert", "wb_auth_member_file_limits_update"}
        with _open_control(self.database_path) as db:
            if db.execute("SELECT 1 FROM wb_runtime_meta WHERE key=?", (marker,)).fetchone():
                installed = {
                    row[0]
                    for row in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
                }
                if not set(fields) <= _columns(db, "wb_auth_members") or not triggers <= installed:
                    raise ControlSchemaError("incomplete member upload limits")
                return
        with _open_control(self.database_path) as db, writer_transaction(db):
            columns = _columns(db, "wb_auth_members")
            for name in fields:
                if name not in columns:
                    db.execute(
                        f"ALTER TABLE wb_auth_members ADD COLUMN {name} INTEGER "
                        f"CHECK({name} IS NULL OR (typeof({name})='integer' AND {name}>0))"
                    )
            db.execute(
                "INSERT OR IGNORE INTO wb_runtime_meta(key,value) VALUES('@local-files:limits:v1',?)",
                (json.dumps(DEFAULT_LIMITS),),
            )
            limits = checked_limits(
                json.loads(
                    db.execute(
                        "SELECT value FROM wb_runtime_meta WHERE key='@local-files:limits:v1'"
                    ).fetchone()[0]
                )
            )
            # Fill only former inheritance values, preserving each explicit component,
            # including disabled members and invitees who have never logged in.
            db.execute(
                "UPDATE wb_auth_members SET local_file_bytes_limit=COALESCE(local_file_bytes_limit,?),"
                "local_file_count_limit=COALESCE(local_file_count_limit,?) "
                "WHERE local_file_bytes_limit IS NULL OR local_file_count_limit IS NULL",
                (limits["accountBytes"], limits["accountFiles"]),
            )
            # The shared database insertion boundary covers registration, invitations,
            # bootstrap and both offline administrator CLIs in their original transaction.
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS wb_auth_member_file_limits_insert
                AFTER INSERT ON wb_auth_members
                WHEN NEW.local_file_bytes_limit IS NULL OR NEW.local_file_count_limit IS NULL
                BEGIN
                    UPDATE wb_auth_members SET
                        local_file_bytes_limit=COALESCE(NEW.local_file_bytes_limit,
                            (SELECT json_extract(value,'$.accountBytes') FROM wb_runtime_meta WHERE key='@local-files:limits:v1'),
                            {DEFAULT_LIMITS["accountBytes"]}),
                        local_file_count_limit=COALESCE(NEW.local_file_count_limit,
                            (SELECT json_extract(value,'$.accountFiles') FROM wb_runtime_meta WHERE key='@local-files:limits:v1'),
                            {DEFAULT_LIMITS["accountFiles"]})
                    WHERE user_id=NEW.user_id;
                END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS wb_auth_member_file_limits_update
                BEFORE UPDATE OF local_file_bytes_limit,local_file_count_limit ON wb_auth_members
                WHEN NEW.local_file_bytes_limit IS NULL OR NEW.local_file_count_limit IS NULL
                BEGIN
                    SELECT RAISE(ABORT,'member upload limits must be positive integers');
                END""")
            for version in ("@local-files:member-limits:v1", marker):
                db.execute(
                    "INSERT OR IGNORE INTO wb_runtime_meta(key,value) VALUES(?,'1')", (version,)
                )

    @contextmanager
    def connection(self):
        with _open_control(self.database_path) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            from .revocation_log import ensure_control_revocations_replayed

            ensure_control_revocations_replayed(
                self.database_path.parent, connection=db, revocation_dir=self.revocation_dir
            )
            from .optional_work import bounded_sql

            with bounded_sql(db):
                yield db

    @contextmanager
    def transaction(self):
        with self.connection() as db, writer_transaction(db):
            yield db

    def _member(self, db, owner, epoch=None, *, write=False):
        row = db.execute(
            "SELECT user_id,role,status,authz_version FROM wb_auth_members WHERE user_id=?",
            (owner,),
        ).fetchone()
        if row is None or row["status"] != "active":
            raise ControlStoreError("forbidden", 403)
        if epoch is not None and (_integer(epoch) == 0 or epoch != row["authz_version"]):
            raise ControlStoreError("authz_stale", 401)
        if write and row["role"] == "viewer":
            raise ControlStoreError("forbidden", 403)
        return dict(row)

    def get_member_authz(self, owner_user_id):
        with self.connection() as db:
            row = db.execute(
                "SELECT user_id,role,status,authz_version FROM wb_auth_members WHERE user_id=?",
                (owner_user_id,),
            ).fetchone()
            return dict(row) if row else None

    def _audit(self, db, owner, action, actor):
        if actor is not None and self._member(db, actor)["role"] != "admin":
            raise ControlStoreError("forbidden", 403)
        db.execute(
            "INSERT INTO wb_auth_audit(event_id,actor_user_id,action,target_user_id,created_at,result) VALUES(?,?,?,?,?,'success')",
            (str(uuid4()), actor, action, owner, self.clock()),
        )

    def _change_authz(self, owner, action, assignments, values, actor):
        with self.transaction() as db:
            cursor = db.execute(
                f"UPDATE wb_auth_members SET {assignments} authz_version=authz_version+1 WHERE user_id=?",
                (*values, owner),
            )
            if not cursor.rowcount:
                raise ControlStoreError("not_found", 404)
            self._audit(db, owner, action, actor)
            self._record_authz(db, owner)
            return db.execute(
                "SELECT authz_version FROM wb_auth_members WHERE user_id=?", (owner,)
            ).fetchone()[0]

    def set_member_role(self, owner_user_id, role, *, actor_user_id=None):
        if role not in VALID_MEMBER_ROLES:
            raise ValueError("invalid member role")
        # Authorize the actor before changing a possibly identical target.
        with self.transaction() as db:
            self._audit(db, owner_user_id, "member.role", actor_user_id)
            if role != "admin":
                self._protect_last_admin(db, owner_user_id)
            row = db.execute(
                "UPDATE wb_auth_members SET role=?,is_admin=?,authz_version=authz_version+1 WHERE user_id=? RETURNING authz_version",
                (role, int(role == "admin"), owner_user_id),
            ).fetchone()
            if row is None:
                raise ControlStoreError("not_found", 404)
            self._record_authz(db, owner_user_id)
            return row[0]

    def set_member_status(self, owner_user_id, status, *, actor_user_id=None):
        if status not in {"active", "disabled"}:
            raise ValueError("invalid member status")
        with self.transaction() as db:
            self._audit(db, owner_user_id, "member.status", actor_user_id)
            if status == "disabled":
                self._protect_last_admin(db, owner_user_id)
            row = db.execute(
                "UPDATE wb_auth_members SET status=?,authz_version=authz_version+1 WHERE user_id=? RETURNING authz_version",
                (status, owner_user_id),
            ).fetchone()
            if row is None:
                raise ControlStoreError("not_found", 404)
            self._record_authz(db, owner_user_id)
            return row[0]

    def _record_authz(self, db, owner):
        from .revocation_log import record_member_authz

        record_member_authz(
            db, self.database_path.parent, owner, revocation_dir=self.revocation_dir
        )
        from ..agent_skills.run_revocation import revoke_private_scope

        epoch = db.execute(
            "SELECT authz_version FROM wb_auth_members WHERE user_id=?", (owner,)
        ).fetchone()[0]
        revoke_private_scope(
            self.database_path.parent,
            owner,
            revocation_dir=self.revocation_dir,
            reason="authorization_revoked",
            epoch=epoch,
            now=self.clock(),
        )

    @staticmethod
    def _protect_last_admin(db, owner):
        if (
            db.execute(
                "SELECT 1 FROM wb_auth_members WHERE user_id=? AND status='active' AND (role='admin' OR is_admin=1)",
                (owner,),
            ).fetchone()
            and db.execute(
                "SELECT COUNT(*) FROM wb_auth_members WHERE status='active' AND (role='admin' OR is_admin=1) AND user_id!=?",
                (owner,),
            ).fetchone()[0]
            == 0
        ):
            raise ControlStoreError("last_admin_protected", 409)

    def bump_authz_version(self, owner_user_id, *, actor_user_id=None):
        return self._change_authz(owner_user_id, "member.revoke_all", "", (), actor_user_id)

    def reconcile_authz_version_floor(self, owner_user_id, floor):
        _integer(floor, 1)
        with self.transaction() as db:
            row = db.execute(
                "UPDATE wb_auth_members SET authz_version=max(authz_version,?) WHERE user_id=? RETURNING authz_version",
                (floor, owner_user_id),
            ).fetchone()
            if row is None:
                raise ControlStoreError("not_found", 404)
            self._audit(db, owner_user_id, "member.epoch_reconcile", None)
            self._record_authz(db, owner_user_id)
            return row[0]

    def create_v4_session(self, owner_user_id, absolute_seconds=86400):
        _integer(absolute_seconds, 1)
        token, now = secrets.token_urlsafe(32), self.clock()
        with self.transaction() as db:
            member = self._member(db, owner_user_id)
            db.execute(
                "INSERT INTO wb_auth_sessions(token_hash,user_id,created_at,last_seen_at,expires_at,authz_version) VALUES(?,?,?,?,?,?)",
                (
                    _digest(token),
                    owner_user_id,
                    now,
                    now,
                    now + absolute_seconds,
                    member["authz_version"],
                ),
            )
        return token

    def _session(self, db, token_hash):
        session = db.execute(
            "SELECT * FROM wb_auth_sessions WHERE token_hash=?", (token_hash,)
        ).fetchone()
        if (
            session is None
            or session["revoked_at"] is not None
            or session["expires_at"] <= self.clock()
        ):
            raise ControlStoreError("unauthenticated", 401)
        return self._member(db, session["user_id"], session["authz_version"])

    def verify_session_authz(self, token):
        with self.connection() as db:
            return self._session(db, _digest(token))

    def configure_agent_meta(
        self,
        owner_user_id,
        *,
        daily_turn_limit,
        daily_token_limit,
        daily_cost_nusd_limit,
        execution_limit,
        stream_limit,
        burst_60s_limit,
        state="ready",
    ):
        values = (
            daily_turn_limit,
            daily_token_limit,
            daily_cost_nusd_limit,
            execution_limit,
            stream_limit,
            burst_60s_limit,
        )
        for i, value in enumerate(values):
            _integer(value, int(i >= 3))
        if state not in {"ready", "blocked", "deleting"}:
            raise ValueError("invalid agent state")
        with self.transaction() as db:
            if not db.execute(
                "SELECT 1 FROM wb_auth_members WHERE user_id=?", (owner_user_id,)
            ).fetchone():
                raise ControlStoreError("not_found", 404)
            db.execute(
                "INSERT INTO wb_agent_meta(owner_user_id,daily_turn_limit,daily_token_limit,daily_cost_nusd_limit,execution_limit,stream_limit,burst_60s_limit,state,updated_at) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(owner_user_id) DO UPDATE SET daily_turn_limit=excluded.daily_turn_limit,daily_token_limit=excluded.daily_token_limit,daily_cost_nusd_limit=excluded.daily_cost_nusd_limit,execution_limit=excluded.execution_limit,stream_limit=excluded.stream_limit,burst_60s_limit=excluded.burst_60s_limit,state=excluded.state,updated_at=excluded.updated_at",
                (owner_user_id, *values, state, self.clock()),
            )

    def _meta(self, db, owner):
        row = db.execute("SELECT * FROM wb_agent_meta WHERE owner_user_id=?", (owner,)).fetchone()
        if row is None or row["state"] != "ready":
            raise ControlStoreError("agent_unavailable", 403)
        return row

    def _usage(self, db, owner, day):
        row = db.execute(
            """SELECT COALESCE(SUM(charged_turn),0) turns,
            COALESCE(SUM(CASE WHEN state IN ('reserved','running') THEN
              MAX(reserved_tokens,COALESCE((SELECT SUM(c.input_tokens+c.output_tokens) FROM wb_agent_calls c WHERE c.turn_id=l.turn_id),0)) ELSE actual_tokens END),0) tokens,
            COALESCE(SUM(CASE WHEN state IN ('reserved','running') THEN
              MAX(reserved_cost_nusd,COALESCE((SELECT SUM(c.cost_nusd) FROM wb_agent_calls c WHERE c.turn_id=l.turn_id),0)) ELSE actual_cost_nusd END),0) cost_nusd
            FROM wb_agent_usage_ledger l WHERE owner_user_id=? AND utc_day=? AND state!='released'""",
            (owner, day),
        ).fetchone()
        return dict(row)

    def get_daily_usage_summary(self, owner_user_id, *, utc_day=None):
        with self.connection() as db:
            return self._usage(db, owner_user_id, utc_day or utc_day_for_timestamp(self.clock()))

    def reserve_agent_turn(
        self,
        owner_user_id,
        session_id,
        *,
        idempotency_digest,
        request_digest,
        authz_version,
        reserved_tokens,
        reserved_cost_nusd,
        price_version,
        turn_id=None,
    ):
        _integer(reserved_tokens)
        _integer(reserved_cost_nusd)
        if not all((idempotency_digest, request_digest, price_version)):
            raise ValueError("reservation identities required")
        now, turn_id = self.clock(), turn_id or str(uuid4())
        with self.transaction() as db:
            self._member(db, owner_user_id, authz_version, write=True)
            meta = self._meta(db, owner_user_id)
            old = db.execute(
                "SELECT * FROM wb_agent_usage_ledger WHERE owner_user_id=? AND idempotency_digest=?",
                (owner_user_id, idempotency_digest),
            ).fetchone()
            if old:
                if old["request_digest"] != request_digest or old["session_id"] != session_id:
                    raise IdempotencyConflictError()
                return dict(old)
            day = utc_day_for_timestamp(now)
            wallet = getattr(self, "site_budget", None)
            if wallet is not None:
                from ..site_budget import SiteBudgetError

                try:
                    wallet.ensure_available(db)
                except SiteBudgetError as exc:
                    raise ControlStoreError(exc.code, 429) from None
            usage = self._usage(db, owner_user_id, day)
            active = db.execute(
                "SELECT count(*) FROM wb_agent_usage_ledger WHERE owner_user_id=? AND state IN ('reserved','running') AND NOT EXISTS (SELECT 1 FROM wb_runtime_meta x WHERE x.key='agent_execution_finished:'||wb_agent_usage_ledger.turn_id)",
                (owner_user_id,),
            ).fetchone()[0]
            if (
                usage["turns"] + 1 > meta["daily_turn_limit"]
                or usage["tokens"] + reserved_tokens > meta["daily_token_limit"]
                or usage["cost_nusd"] + reserved_cost_nusd > meta["daily_cost_nusd_limit"]
                or active >= meta["execution_limit"]
            ):
                raise ControlStoreError("quota_exceeded", 429)
            db.execute(
                "INSERT INTO wb_agent_usage_ledger(turn_id,owner_user_id,session_id,idempotency_digest,request_digest,authz_version,utc_day,state,reserved_tokens,reserved_cost_nusd,price_version,created_at) VALUES(?,?,?,?,?,?,?,'reserved',?,?,?,?)",
                (
                    turn_id,
                    owner_user_id,
                    session_id,
                    idempotency_digest,
                    request_digest,
                    authz_version,
                    day,
                    reserved_tokens,
                    reserved_cost_nusd,
                    price_version,
                    now,
                ),
            )
            return dict(
                db.execute(
                    "SELECT * FROM wb_agent_usage_ledger WHERE turn_id=?", (turn_id,)
                ).fetchone()
            )

    def extend_turn_reservation(
        self, turn_id, *, additional_tokens=0, additional_cost_nusd=0, db=None
    ):
        _integer(additional_tokens)
        _integer(additional_cost_nusd)
        with self.transaction() if db is None else nullcontext(db) as db:
            turn = db.execute(
                "SELECT * FROM wb_agent_usage_ledger WHERE turn_id=?", (turn_id,)
            ).fetchone()
            if turn is None or turn["state"] not in {"reserved", "running"}:
                raise ControlStoreError("turn_state_conflict", 409)
            self._member(db, turn["owner_user_id"], turn["authz_version"], write=True)
            meta = self._meta(db, turn["owner_user_id"])
            tokens = _integer(turn["reserved_tokens"] + additional_tokens)
            cost = _integer(turn["reserved_cost_nusd"] + additional_cost_nusd)
            db.execute(
                "UPDATE wb_agent_usage_ledger SET reserved_tokens=?,reserved_cost_nusd=? WHERE turn_id=?",
                (tokens, cost, turn_id),
            )
            # Recalculate after the provisional update: MAX(reserved,calls) means
            # extending a reservation already exceeded by calls may add no usage.
            usage = self._usage(db, turn["owner_user_id"], turn["utc_day"])
            if (
                usage["tokens"] > meta["daily_token_limit"]
                or usage["cost_nusd"] > meta["daily_cost_nusd_limit"]
            ):
                raise ControlStoreError("quota_exceeded", 429)
            return dict(
                db.execute(
                    "SELECT * FROM wb_agent_usage_ledger WHERE turn_id=?", (turn_id,)
                ).fetchone()
            )

    def mark_turn_running(self, turn_id, *, db=None):
        with self.transaction() if db is None else nullcontext(db) as db:
            row = db.execute(
                "SELECT * FROM wb_agent_usage_ledger WHERE turn_id=?", (turn_id,)
            ).fetchone()
            if row is None or row["state"] not in {"reserved", "running"}:
                raise ControlStoreError("turn_state_conflict", 409)
            self._member(db, row["owner_user_id"], row["authz_version"], write=True)
            if db.execute(
                "SELECT 1 FROM wb_runtime_meta WHERE key=?",
                ("agent_execution_finished:" + turn_id,),
            ).fetchone():
                raise ControlStoreError("turn_state_conflict", 409)
            db.execute(
                "UPDATE wb_agent_usage_ledger SET state='running',started=1 WHERE turn_id=?",
                (turn_id,),
            )

    def record_agent_call(
        self,
        turn_id,
        *,
        call_id,
        provider,
        model_id,
        canonical_id,
        usage_identity,
        state,
        input_tokens=0,
        output_tokens=0,
        cached_tokens=0,
        cost_nusd=0,
        price_version: str | None = None,
        db=None,
    ):
        for value in (input_tokens, output_tokens, cached_tokens, cost_nusd):
            _integer(value)
        if state not in {"prepared", "sent_unknown", "completed", "not_started"}:
            raise ValueError("invalid call state")
        if state != "completed" and any((input_tokens, output_tokens, cached_tokens, cost_nusd)):
            raise ValueError("only completed calls carry definitive usage")
        with self.transaction() if db is None else nullcontext(db) as db:
            turn = db.execute(
                "SELECT * FROM wb_agent_usage_ledger WHERE turn_id=?", (turn_id,)
            ).fetchone()
            if turn is None:
                raise ControlStoreError("turn_state_conflict", 409)
            price_version = turn["price_version"] if price_version is None else price_version
            if not isinstance(price_version, str) or not price_version.strip():
                raise ValueError("non-empty price_version required")
            values = (
                turn_id,
                provider,
                model_id,
                canonical_id,
                usage_identity,
                price_version,
                state,
                input_tokens,
                output_tokens,
                cached_tokens,
                cost_nusd,
            )
            old = db.execute(
                "SELECT * FROM wb_agent_calls WHERE provider=? AND usage_identity=?",
                (provider, usage_identity),
            ).fetchone()
            by_id = db.execute(
                "SELECT * FROM wb_agent_calls WHERE call_id=?", (call_id,)
            ).fetchone()
            if db.execute(
                "SELECT 1 FROM wb_runtime_meta WHERE key=?",
                (AGENT_CALL_WRITE_OFF_PREFIX + call_id,),
            ).fetchone():
                raise IdempotencyConflictError()
            if by_id is not None and (old is None or old["call_id"] != call_id):
                raise IdempotencyConflictError()
            if old:
                fields = (
                    "turn_id",
                    "provider",
                    "model_id",
                    "canonical_id",
                    "usage_identity",
                    "price_version",
                    "state",
                    "input_tokens",
                    "output_tokens",
                    "cached_tokens",
                    "cost_nusd",
                )
                if tuple(old[f] for f in fields) == values:
                    return dict(old)
                if (
                    tuple(old[f] for f in fields[:6]) != values[:6]
                    or old["state"] in {"completed", "not_started"}
                    or (old["state"] == "sent_unknown" and state != "completed")
                ):
                    raise IdempotencyConflictError()
            turn = db.execute(
                "SELECT * FROM wb_agent_usage_ledger WHERE turn_id=?", (turn_id,)
            ).fetchone()
            if turn is None or turn["state"] not in {"reserved", "running"}:
                raise ControlStoreError("turn_state_conflict", 409)
            if state in {"prepared", "sent_unknown"}:
                self._member(db, turn["owner_user_id"], turn["authz_version"], write=True)
            if old:
                db.execute(
                    "UPDATE wb_agent_calls SET state=?,input_tokens=?,output_tokens=?,cached_tokens=?,cost_nusd=?,updated_at=? WHERE call_id=?",
                    (*values[6:], self.clock(), old["call_id"]),
                )
                call_id = old["call_id"]
            else:
                db.execute(
                    "INSERT INTO wb_agent_calls(call_id,turn_id,provider,model_id,canonical_id,usage_identity,price_version,state,input_tokens,output_tokens,cached_tokens,cost_nusd,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (call_id, *values, self.clock(), self.clock()),
                )
            if state in {"sent_unknown", "completed"}:
                db.execute(
                    "UPDATE wb_agent_usage_ledger SET started=1,state='running' WHERE turn_id=?",
                    (turn_id,),
                )
            return dict(
                db.execute("SELECT * FROM wb_agent_calls WHERE call_id=?", (call_id,)).fetchone()
            )

    def settle_agent_turn(
        self, turn_id, *, actual_tokens, actual_cost_nusd, error_code=None, db=None
    ):
        _integer(actual_tokens)
        _integer(actual_cost_nusd)
        if error_code not in SAFE_ERROR_CODES:
            raise ValueError("unsafe error code")
        with self.transaction() if db is None else nullcontext(db) as db:
            if db.execute(
                "SELECT 1 FROM wb_agent_calls c JOIN wb_runtime_meta w ON w.key=?||c.call_id WHERE c.turn_id=?",
                (AGENT_CALL_WRITE_OFF_PREFIX, turn_id),
            ).fetchone():
                error_code = UNVERIFIABLE_WRITE_OFF_ERROR
            row = db.execute(
                "SELECT * FROM wb_agent_usage_ledger WHERE turn_id=?", (turn_id,)
            ).fetchone()
            if row is None or row["state"] == "released":
                raise ControlStoreError("turn_state_conflict", 409)
            if row["state"] == "settled":
                if (row["actual_tokens"], row["actual_cost_nusd"], row["error_code"]) != (
                    actual_tokens,
                    actual_cost_nusd,
                    error_code,
                ):
                    raise IdempotencyConflictError()
                return dict(row)
            if db.execute(
                "SELECT 1 FROM wb_agent_calls c WHERE c.turn_id=? AND " + UNRECONCILED_AGENT_CALL,
                (turn_id,),
            ).fetchone():
                raise ControlStoreError("usage_unreconciled", 409)
            totals = db.execute(
                "SELECT COALESCE(SUM(input_tokens+output_tokens),0),COALESCE(SUM(cost_nusd),0) FROM wb_agent_calls WHERE turn_id=?",
                (turn_id,),
            ).fetchone()
            if actual_tokens < totals[0] or actual_cost_nusd < totals[1]:
                raise ControlStoreError("usage_unreconciled", 409)
            db.execute(
                "UPDATE wb_agent_usage_ledger SET state='settled',actual_tokens=?,actual_cost_nusd=?,settled_at=?,error_code=? WHERE turn_id=?",
                (actual_tokens, actual_cost_nusd, self.clock(), error_code, turn_id),
            )
            return dict(
                db.execute(
                    "SELECT * FROM wb_agent_usage_ledger WHERE turn_id=?", (turn_id,)
                ).fetchone()
            )

    def release_unstarted_turn(self, turn_id):
        with self.transaction() as db:
            row = db.execute(
                "SELECT state,started FROM wb_agent_usage_ledger WHERE turn_id=?", (turn_id,)
            ).fetchone()
            if row and row[0] == "released":
                return False
            if (
                row is None
                or row[0] != "reserved"
                or row[1]
                or db.execute(
                    "SELECT 1 FROM wb_agent_calls WHERE turn_id=? AND state IN ('sent_unknown','completed')",
                    (turn_id,),
                ).fetchone()
            ):
                raise ControlStoreError("turn_already_started", 409)
            db.execute(
                "UPDATE wb_agent_usage_ledger SET state='released',charged_turn=0,settled_at=? WHERE turn_id=?",
                (self.clock(), turn_id),
            )
            return True

    def get_admin_agent_metrics(self):
        with self.connection() as db:
            row = db.execute(
                "SELECT count(*) turn_count,COALESCE(SUM(actual_tokens),0) actual_tokens,COALESCE(SUM(actual_cost_nusd),0) actual_cost_nusd,COALESCE(SUM(state IN ('reserved','running') AND NOT EXISTS (SELECT 1 FROM wb_runtime_meta x WHERE x.key='agent_execution_finished:'||wb_agent_usage_ledger.turn_id)),0) active_executions,COALESCE(SUM(error_code IS NOT NULL),0) error_count FROM wb_agent_usage_ledger"
            ).fetchone()
            return dict(row) | {
                "active_streams": db.execute(
                    "SELECT count(*) FROM wb_agent_stream_leases WHERE lease_until>?",
                    (self.clock(),),
                ).fetchone()[0]
            }

    def upsert_project_settings(
        self,
        owner_user_id,
        study_id,
        *,
        use_reports=True,
        use_notes=True,
        use_global_memory=None,
        use_public_daily=True,
    ):
        explicit = use_global_memory is not None
        flags = (
            use_reports,
            use_notes,
            True if use_global_memory is None else use_global_memory,
            use_public_daily,
        )
        if any(type(v) not in (bool, int) or v not in (0, 1) for v in flags):
            raise ValueError("boolean settings required")
        with self.transaction() as db:
            self._member(db, owner_user_id, write=True)
            if not explicit:
                old = db.execute(
                    "SELECT use_global_memory FROM wb_project_settings WHERE study_id=? AND owner_user_id=?",
                    (study_id, owner_user_id),
                ).fetchone()
                flags = (use_reports, use_notes, bool(old[0]) if old else True, use_public_daily)
            if not db.execute(
                "SELECT 1 FROM wb_research_studies WHERE id=? AND owner_user_id=?",
                (study_id, owner_user_id),
            ).fetchone():
                raise ControlStoreError("not_found", 404)
            db.execute(
                "INSERT INTO wb_project_settings(study_id,owner_user_id,use_reports,use_notes,use_global_memory,use_public_daily,updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(study_id) DO UPDATE SET use_reports=excluded.use_reports,use_notes=excluded.use_notes,use_global_memory=excluded.use_global_memory,use_public_daily=excluded.use_public_daily,updated_at=excluded.updated_at",
                (study_id, owner_user_id, *map(int, flags), self.clock()),
            )
            if explicit:
                db.execute(
                    "INSERT INTO wb_runtime_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    ("memory_choice:v2:" + study_id, str(int(use_global_memory))),
                )

    def get_project_settings(self, owner_user_id, study_id):
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM wb_project_settings WHERE owner_user_id=? AND study_id=?",
                (owner_user_id, study_id),
            ).fetchone()
            return dict(row) if row else None

    def record_stream_attempt(self, owner_user_id, *, authz_version):
        now = self.clock()
        with self.transaction() as db:
            self._member(db, owner_user_id, authz_version)
            meta = self._meta(db, owner_user_id)
            db.execute("DELETE FROM wb_agent_stream_attempts WHERE at<=?", (now - 60,))
            count = db.execute(
                "SELECT count(*) FROM wb_agent_stream_attempts WHERE owner_user_id=?",
                (owner_user_id,),
            ).fetchone()[0]
            db.execute(
                "INSERT INTO wb_agent_stream_attempts VALUES(?,?,?)",
                (str(uuid4()), owner_user_id, now),
            )
        if count >= meta["burst_60s_limit"]:
            raise ControlStoreError("rate_limited", 429)

    def acquire_stream_lease(
        self,
        owner_user_id,
        turn_id,
        *,
        auth_session_hash,
        connection_id,
        authz_version,
        lease_seconds=30,
    ):
        _integer(lease_seconds, 1)
        self.record_stream_attempt(owner_user_id, authz_version=authz_version)
        with self.transaction() as db:
            member = self._session(db, auth_session_hash)
            if member["user_id"] != owner_user_id or member["authz_version"] != authz_version:
                raise ControlStoreError("authz_stale", 401)
            meta = self._meta(db, owner_user_id)
            if not db.execute(
                "SELECT 1 FROM wb_agent_usage_ledger WHERE turn_id=? AND owner_user_id=? AND authz_version=?",
                (turn_id, owner_user_id, authz_version),
            ).fetchone():
                raise ControlStoreError("not_found", 404)
            count = db.execute(
                "SELECT count(*) FROM wb_agent_stream_leases WHERE owner_user_id=? AND lease_until>? AND turn_id!=?",
                (owner_user_id, self.clock(), turn_id),
            ).fetchone()[0]
            if count >= meta["stream_limit"]:
                raise ControlStoreError("stream_conflict", 409)
            db.execute(
                "INSERT INTO wb_agent_stream_leases VALUES(?,?,?,?,?,1,?) ON CONFLICT(turn_id) DO UPDATE SET auth_session_hash=excluded.auth_session_hash,connection_id=excluded.connection_id,authz_version=excluded.authz_version,fence=wb_agent_stream_leases.fence+1,lease_until=excluded.lease_until",
                (
                    turn_id,
                    owner_user_id,
                    auth_session_hash,
                    connection_id,
                    authz_version,
                    self.clock() + lease_seconds,
                ),
            )
            return dict(
                db.execute(
                    "SELECT * FROM wb_agent_stream_leases WHERE turn_id=?", (turn_id,)
                ).fetchone()
            )

    def enqueue_agent_outbox(
        self,
        owner_user_id,
        *,
        event_key,
        kind,
        source_type,
        source_id,
        source_version,
        kb_generation,
        connection=None,
    ):
        if connection is None:
            with self.transaction() as db:
                return self.enqueue_agent_outbox(
                    owner_user_id,
                    event_key=event_key,
                    kind=kind,
                    source_type=source_type,
                    source_id=source_id,
                    source_version=source_version,
                    kb_generation=kb_generation,
                    connection=db,
                )
        values = (
            owner_user_id,
            kind,
            source_type,
            source_id,
            _integer(source_version, 1),
            _integer(kb_generation, 1),
        )
        old = connection.execute(
            "SELECT * FROM wb_agent_outbox WHERE event_key=?", (event_key,)
        ).fetchone()
        if old:
            if (
                tuple(
                    old[k]
                    for k in (
                        "owner_user_id",
                        "kind",
                        "source_type",
                        "source_id",
                        "source_version",
                        "kb_generation",
                    )
                )
                != values
            ):
                raise IdempotencyConflictError()
            return old["event_id"]
        event_id = str(uuid4())
        connection.execute(
            "INSERT INTO wb_agent_outbox(event_id,event_key,owner_user_id,kind,source_type,source_id,source_version,kb_generation,state,next_at,created_at) VALUES(?,?,?,?,?,?,?,?,'pending',?,?)",
            (event_id, event_key, *values, self.clock(), self.clock()),
        )
        return event_id

    def claim_agent_outbox(self, *, lease_seconds=30):
        _integer(lease_seconds, 1)
        with self.transaction() as db:
            row = db.execute(
                "SELECT event_id FROM wb_agent_outbox WHERE state!='done' AND next_at<=? AND (lease_until IS NULL OR lease_until<=?) ORDER BY next_at,created_at,event_id LIMIT 1",
                (self.clock(), self.clock()),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                "UPDATE wb_agent_outbox SET state='running',lease_token=?,lease_until=?,attempts=attempts+1 WHERE event_id=?",
                (secrets.token_hex(16), self.clock() + lease_seconds, row[0]),
            )
            return dict(
                db.execute("SELECT * FROM wb_agent_outbox WHERE event_id=?", (row[0],)).fetchone()
            )

    def ack_agent_outbox(self, event_id, lease_token):
        with self.transaction() as db:
            return bool(
                db.execute(
                    "UPDATE wb_agent_outbox SET state='done',lease_until=NULL WHERE event_id=? AND lease_token=? AND state='running' AND lease_until>?",
                    (event_id, lease_token, self.clock()),
                ).rowcount
            )

    def register_external_integration(
        self, integration_id, source_app, secret_ref, *, enabled=True
    ):
        if not secret_ref or not source_app or type(enabled) is not bool:
            raise ValueError("integration metadata required")
        with self.transaction() as db:
            db.execute(
                "INSERT INTO wb_external_integrations VALUES(?,?,?,?,?) ON CONFLICT(integration_id) DO UPDATE SET source_app=excluded.source_app,secret_ref=excluded.secret_ref,enabled=excluded.enabled",
                (integration_id, source_app, secret_ref, int(enabled), self.clock()),
            )

    def _integration(self, db, integration_id):
        if not db.execute(
            "SELECT 1 FROM wb_external_integrations WHERE integration_id=? AND enabled=1",
            (integration_id,),
        ).fetchone():
            raise ControlStoreError("forbidden", 403)

    def bind_integration_user(
        self, integration_id, owner_user_id, external_user_id, *, verified_at, enabled=True
    ):
        if (
            not external_user_id
            or verified_at is None
            or not math.isfinite(verified_at)
            or type(enabled) is not bool
        ):
            raise ValueError("verified stable external binding required")
        with self.transaction() as db:
            self._integration(db, integration_id)
            self._member(db, owner_user_id)
            old = db.execute(
                "SELECT * FROM wb_integration_bindings WHERE integration_id=? AND (external_user_id=? OR owner_user_id=?)",
                (integration_id, external_user_id, owner_user_id),
            ).fetchall()
            if old and (
                len(old) != 1
                or old[0]["owner_user_id"] != owner_user_id
                or old[0]["external_user_id"] != external_user_id
            ):
                raise IdempotencyConflictError()
            binding_id = old[0]["binding_id"] if old else str(uuid4())
            db.execute(
                "INSERT INTO wb_integration_bindings VALUES(?,?,?,?,?,?) ON CONFLICT(binding_id) DO UPDATE SET enabled=excluded.enabled,verified_at=excluded.verified_at",
                (
                    binding_id,
                    integration_id,
                    owner_user_id,
                    external_user_id,
                    int(enabled),
                    verified_at,
                ),
            )
            return binding_id

    def resolve_integration_binding(self, integration_id, external_user_id):
        with self.connection() as db:
            self._integration(db, integration_id)
            row = db.execute(
                "SELECT owner_user_id FROM wb_integration_bindings WHERE integration_id=? AND external_user_id=? AND enabled=1",
                (integration_id, external_user_id),
            ).fetchone()
            if row is None:
                raise ControlStoreError("not_found", 404)
            self._member(db, row[0])
            return row[0]

    def consume_integration_nonce(self, integration_id, nonce_digest, *, expires_at):
        if not nonce_digest or not math.isfinite(expires_at) or expires_at <= self.clock():
            raise ValueError("live nonce required")
        with self.transaction() as db:
            self._integration(db, integration_id)
            db.execute("DELETE FROM wb_integration_nonces WHERE expires_at<=?", (self.clock(),))
            try:
                db.execute(
                    "INSERT INTO wb_integration_nonces VALUES(?,?,?)",
                    (integration_id, nonce_digest, expires_at),
                )
            except sqlite3.IntegrityError as exc:
                raise ReplayDetectedError() from exc

    def record_integration_receipt(
        self,
        integration_id,
        idempotency_digest,
        body_digest,
        owner_user_id,
        *,
        state="received",
        result_codes=(),
    ):
        if (
            state not in {"received", "applied"}
            or isinstance(result_codes, str)
            or any(code not in SAFE_RESULT_CODES for code in result_codes)
        ):
            raise ValueError("content-free receipt codes required")
        codes = json.dumps(list(result_codes), separators=(",", ":"))
        with self.transaction() as db:
            self._integration(db, integration_id)
            self._member(db, owner_user_id)
            old = db.execute(
                "SELECT * FROM wb_integration_receipts WHERE integration_id=? AND idempotency_digest=?",
                (integration_id, idempotency_digest),
            ).fetchone()
            if old:
                if (
                    old["body_digest"] != body_digest
                    or old["owner_user_id"] != owner_user_id
                    or (
                        old["state"] == "applied"
                        and state == "applied"
                        and old["result_codes_json"] != codes
                    )
                ):
                    raise IdempotencyConflictError()
                if old["state"] == "applied" or state == "received":
                    return dict(old)
                db.execute(
                    "UPDATE wb_integration_receipts SET state='applied',result_codes_json=? WHERE integration_id=? AND idempotency_digest=?",
                    (codes, integration_id, idempotency_digest),
                )
            else:
                db.execute(
                    "INSERT INTO wb_integration_receipts VALUES(?,?,?,?,?,?,?)",
                    (
                        integration_id,
                        idempotency_digest,
                        body_digest,
                        owner_user_id,
                        state,
                        codes,
                        self.clock(),
                    ),
                )
            return dict(
                db.execute(
                    "SELECT * FROM wb_integration_receipts WHERE integration_id=? AND idempotency_digest=?",
                    (integration_id, idempotency_digest),
                ).fetchone()
            )

    def issue_notes_pat(self, owner_user_id, scopes, *, expires_at):
        scopes = set(scopes)
        if (
            not scopes
            or not scopes <= {"notes:read", "notes:write"}
            or not math.isfinite(expires_at)
            or expires_at <= self.clock()
        ):
            raise ValueError("valid PAT scopes and expiry required")
        prefix, secret = secrets.token_hex(6), secrets.token_urlsafe(32)
        with self.transaction() as db:
            member = self._member(db, owner_user_id, write="notes:write" in scopes)
            token_id = str(uuid4())
            if self._pat_denied(db, token_id):
                raise ControlStoreError("unauthenticated", 401)
            db.execute(
                "INSERT INTO wb_notes_tokens VALUES(?,?,?,?,?,?,?,?,NULL)",
                (
                    token_id,
                    prefix,
                    _hash_pat_secret(secret),
                    owner_user_id,
                    json.dumps(sorted(scopes)),
                    member["authz_version"],
                    self.clock(),
                    expires_at,
                ),
            )
        return f"wb_pat_{prefix}_{secret}"

    def verify_notes_pat(self, token, *, required_scope="notes:read"):
        if required_scope not in {"notes:read", "notes:write"}:
            raise ValueError("invalid required scope")
        match = re.fullmatch(r"wb_pat_([0-9a-f]{12})_([A-Za-z0-9_-]{43})", token)
        if not match:
            raise ControlStoreError("unauthenticated", 401)
        with self.connection() as db:
            row = db.execute("SELECT * FROM wb_notes_tokens WHERE prefix=?", (match[1],)).fetchone()
            valid = _verify_pat_secret(match[2], row["secret_hash"] if row else "")
            if (
                not valid
                or row is None
                or row["revoked_at"] is not None
                or self._pat_denied(db, row["token_id"])
                or row["expires_at"] <= self.clock()
            ):
                raise ControlStoreError("unauthenticated", 401)
            member = self._member(
                db,
                row["owner_user_id"],
                row["authz_version"],
                write=required_scope == "notes:write",
            )
            if required_scope not in json.loads(row["scopes"]):
                raise ControlStoreError("forbidden", 403)
            return member | {"token_id": row["token_id"], "scopes": json.loads(row["scopes"])}

    @staticmethod
    def _pat_denied(db, token_id):
        from .revocation_log import control_denial_key

        return (
            db.execute(
                "SELECT 1 FROM wb_runtime_meta WHERE key=?", (control_denial_key("pat", token_id),)
            ).fetchone()
            is not None
        )

    def revoke_notes_pat(self, owner_user_id, token_id):
        from .revocation_log import control_denial_key, record_revocation

        with self.transaction() as db:
            if not db.execute(
                "SELECT 1 FROM wb_notes_tokens WHERE owner_user_id=? AND token_id=?",
                (owner_user_id, token_id),
            ).fetchone():
                return False
            record_revocation(
                self.database_path.parent,
                kind="pat",
                owner_user_id=owner_user_id,
                target_id=token_id,
                revocation_dir=self.revocation_dir,
            )
            db.execute(
                "INSERT OR IGNORE INTO wb_runtime_meta VALUES(?, 'true')",
                (control_denial_key("pat", token_id),),
            )
            db.execute(
                "UPDATE wb_notes_tokens SET revoked_at=COALESCE(revoked_at,?) WHERE owner_user_id=? AND token_id=?",
                (self.clock(), owner_user_id, token_id),
            )
            return True


@dataclass(frozen=True)
class AgentQuotaDefaults:
    daily_turn_limit: int
    daily_token_limit: int
    daily_cost_nusd_limit: int
    execution_limit: int
    stream_limit: int
    burst_60s_limit: int


DEFAULT_AGENT_QUOTAS = AgentQuotaDefaults(100, 1_000_000, 5_000_000_000, 1, 2, 30)


class QuotaSeedResult(TypedDict):
    seeded: int
    skipped: int
    total_active: int


def seed_default_agent_quotas(
    db_or_path: sqlite3.Connection | Pathish,
    defaults: AgentQuotaDefaults | Mapping[str, int] | None = None,
    *,
    clock: Callable[[], float] = time,
) -> QuotaSeedResult:
    if defaults is None:
        defaults = DEFAULT_AGENT_QUOTAS
    if isinstance(defaults, Mapping):
        if set(defaults) != set(AgentQuotaDefaults.__dataclass_fields__):
            raise ValueError("exact quota fields required")
        defaults = AgentQuotaDefaults(**defaults)
    if not isinstance(defaults, AgentQuotaDefaults):
        raise ValueError("quota defaults required")
    values = tuple(getattr(defaults, key) for key in AgentQuotaDefaults.__dataclass_fields__)
    for index, value in enumerate(values):
        _integer(value, int(index >= 3))

    def seed(db):
        total = db.execute("SELECT count(*) FROM wb_auth_members WHERE status='active'").fetchone()[
            0
        ]
        seeded = db.execute(
            "INSERT INTO wb_agent_meta(owner_user_id,daily_turn_limit,daily_token_limit,daily_cost_nusd_limit,execution_limit,stream_limit,burst_60s_limit,state,updated_at) "
            "SELECT user_id,?,?,?,?,?,?,'ready',? FROM wb_auth_members WHERE status='active' ON CONFLICT(owner_user_id) DO NOTHING",
            (*values, clock()),
        ).rowcount
        return QuotaSeedResult(seeded=seeded, skipped=total - seeded, total_active=total)

    if isinstance(db_or_path, sqlite3.Connection):
        if db_or_path.in_transaction:
            name = "quota_" + uuid4().hex
            db_or_path.execute(f"SAVEPOINT {name}")
            try:
                result = seed(db_or_path)
                db_or_path.execute(f"RELEASE {name}")
                return result
            except BaseException:
                db_or_path.execute(f"ROLLBACK TO {name}")
                db_or_path.execute(f"RELEASE {name}")
                raise
        with writer_transaction(db_or_path):
            return seed(db_or_path)
    with _open_control(db_or_path) as db, writer_transaction(db):
        return seed(db)
