"""Phase 2A real-schema, concurrency, isolation, retention and recovery regressions."""

import errno
import gc
import gzip
import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import pytest
from test_auth_v3_dual_migration import production_database
from test_local_auth_and_migration import snapshot

from research_workbench.agent_storage import (
    ALL_RBAC_ROLES,
    CONTROL_PLANE_V4_TABLES,
    EXPECTED_WEBSITE_V4_TABLES,
    MAX_RETAINED_SUMMARY_CHARS,
    ColdArchiveError,
    ConnectionPoolExhaustedError,
    ControlPlaneStore,
    ControlSchemaError,
    ControlStoreError,
    IdempotencyConflictError,
    InvalidUserIdError,
    OwnerMismatchError,
    PrivateJournalError,
    ReplayDetectedError,
    RevocationReplayError,
    SourceArchivedError,
    SourceDeletedError,
    UserKBConnectionPool,
    UserKBStore,
    VersionConflictError,
    apply_report_cold_archive,
    archive_inactive_sessions,
    build_safe_fts_query,
    build_search_text,
    load_cold_session,
    migrate_control_plane_to_v4,
    nusd_to_usd_str,
    purge_deleted_report,
    replay_private_deletion_journal,
    sweep_expired_reports,
    usd_to_nusd,
    utc_day_for_timestamp,
    validate_strict_user_id,
    verify_control_plane_v4,
)
from research_workbench.agent_storage import cold_retention as cold_module
from research_workbench.agent_storage import control_schema as control_module
from research_workbench.agent_storage import user_kb_store as kb_module
from research_workbench.agent_storage.control_schema import LEGACY_WEBSITE_TABLES, WORKSPACE_TABLES
from research_workbench.archive_contract import (
    ARCHIVE_SCHEMA_VERSION,
    EXPECTED_WEBSITE_TABLES,
    OPTIONAL_PRE_LOCAL_AUTH_TABLES,
)
from research_workbench.auth import AuthStore

NOW = 1_800_000_000.0
OWNER = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
ADMIN = "33333333-3333-4333-8333-333333333333"
REPORT = "44444444-4444-4444-8444-444444444444"
WORKSPACE_INDEXES = ["wb_conversations_owner", "wb_conversation_jobs"] if WORKSPACE_TABLES else []
WORKSPACE_CONSTRAINTS = (
    [
        ("wb_research_conversations", "CHECK(project_id IS NULL OR project_id=storage_study_id)"),
        ("wb_research_conversations", "UNIQUE(id,owner_user_id)"),
        ("wb_research_conversations", "REFERENCES wb_research_studies(id) ON DELETE CASCADE"),
        ("wb_research_independent_roots", "UNIQUE"),
        ("wb_research_independent_roots", "REFERENCES wb_research_studies(id) ON DELETE CASCADE"),
        (
            "wb_research_conversation_jobs",
            "REFERENCES wb_research_conversations(id) ON DELETE CASCADE",
        ),
    ]
    if WORKSPACE_TABLES
    else []
)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def baseline(path, version=3):
    production_database(path, min(version, 2))
    if version == 3:
        AuthStore(path).initialize()


def current_baseline(path):
    from research_workbench.research import ResearchStore

    auth = AuthStore(path)
    auth.initialize()
    ResearchStore(path, member_resolver=auth.require_active_member, clock=lambda: NOW)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE wb_runtime_meta(key TEXT PRIMARY KEY,value TEXT)")
        db.execute("PRAGMA user_version=73")
        db.commit()


@pytest.fixture
def workspace_baseline(tmp_path):
    if not WORKSPACE_TABLES:
        pytest.skip("workspace schema requires PR #111")
    path = tmp_path / "workspace.sqlite3"
    current_baseline(path)
    assert snapshot(path).keys() == EXPECTED_WEBSITE_TABLES
    return path


def assert_readonly_rejection(path, monkeypatch, *, match, v4=False):
    contents, state = path.read_bytes(), snapshot(path)
    original = control_module._open_control
    opens = []

    @contextmanager
    def readonly_only(database_path, *, readonly=False):
        opens.append(readonly)
        assert readonly, "invalid baseline reached writable open"
        with original(database_path, readonly=True) as db:
            yield db

    with monkeypatch.context() as patch:
        patch.setattr(control_module, "_open_control", readonly_only)
        actions = [migrate_control_plane_to_v4]
        if v4:
            actions.append(verify_control_plane_v4)
        for action in actions:
            with pytest.raises(ControlSchemaError, match=match):
                action(path)
            assert path.read_bytes() == contents and snapshot(path) == state
    assert opens and all(opens)


@pytest.fixture
def control(tmp_path):
    path = tmp_path / "workbench.sqlite3"
    baseline(path)
    migrate_control_plane_to_v4(path)
    clock = [NOW]
    store = ControlPlaneStore(path, clock=lambda: clock[0])
    with store.transaction() as db:
        for user, github, role in (
            (OWNER, 7001, "researcher"),
            (OTHER, 7002, "researcher"),
            (ADMIN, 7003, "admin"),
        ):
            db.execute(
                "INSERT INTO wb_auth_members(user_id,github_id,github_login,is_admin,status,daily_generation_limit,active_job_limit,created_at,role) VALUES(?,?,?,?,'active',10,2,?,?)",
                (user, github, "member", int(role == "admin"), NOW, role),
            )
    configure(store)
    return store, clock


def configure(store, **overrides):
    store.configure_agent_meta(
        OWNER,
        **(
            dict(
                daily_turn_limit=10,
                daily_token_limit=1000,
                daily_cost_nusd_limit=10000,
                execution_limit=2,
                stream_limit=1,
                burst_60s_limit=5,
            )
            | overrides
        ),
    )


def reserve(store, key="one", **overrides):
    return store.reserve_agent_turn(
        OWNER,
        "session",
        **(
            dict(
                idempotency_digest=sha(key),
                request_digest=sha("request"),
                authz_version=store.get_member_authz(OWNER)["authz_version"],
                reserved_tokens=100,
                reserved_cost_nusd=1000,
                price_version="list-2026-12",
            )
            | overrides
        ),
    )


@pytest.fixture
def kb(tmp_path):
    store = UserKBStore(tmp_path, clock=lambda: NOW)
    yield store
    store.pool.close_all()


def source(store, source_id=REPORT, **kwargs):
    return store.upsert_kb_source(
        OWNER, source_id, **(dict(title="Research", readable_until=NOW + 30 * 86400) | kwargs)
    )


def note(store, version=1, **kwargs):
    return store.upsert_highlight_note(
        OWNER,
        **(
            dict(
                source_app="reader",
                external_note_id="external-1",
                source_id=REPORT,
                version=version,
                highlight_text="报告原文excerptsecret",
                note_markdown="用户笔记notesecret",
            )
            | kwargs
        ),
    )


def fts_count(store, query):
    with store.connection(OWNER) as db:
        return db.execute(
            "SELECT count(*) FROM kb_nodes_fts WHERE kb_nodes_fts MATCH ?",
            (build_safe_fts_query(query),),
        ).fetchone()[0]


@pytest.mark.parametrize("version", [1, 2, 3])
def test_lossless_real_baselines_and_byte_identical_reentry(tmp_path, version):
    path = tmp_path / "workbench.sqlite3"
    baseline(path, version)
    before = snapshot(path)
    assert before.keys() == (
        LEGACY_WEBSITE_TABLES - OPTIONAL_PRE_LOCAL_AUTH_TABLES
        if version == 1
        else LEGACY_WEBSITE_TABLES
    )
    result = migrate_control_plane_to_v4(path, clock=lambda: NOW)
    assert result.upgraded and result.status.tables == EXPECTED_WEBSITE_V4_TABLES
    assert len(CONTROL_PLANE_V4_TABLES) == 12
    assert EXPECTED_WEBSITE_V4_TABLES == EXPECTED_WEBSITE_TABLES | CONTROL_PLANE_V4_TABLES
    assert ARCHIVE_SCHEMA_VERSION == 3
    assert EXPECTED_WEBSITE_TABLES == LEGACY_WEBSITE_TABLES | WORKSPACE_TABLES
    after = snapshot(path)
    assert after.keys() == EXPECTED_WEBSITE_V4_TABLES
    if WORKSPACE_TABLES:
        assert after["wb_workspace_meta"] == [(1,)]
        assert all(after[table] == [] for table in WORKSPACE_TABLES - {"wb_workspace_meta"})
    for table, rows in before.items():
        if table not in {
            "wb_auth_schema",
            "wb_auth_members",
            "wb_auth_sessions",
            "wb_auth_local_credentials",
            "wb_runtime_meta",
        }:
            assert rows == after[table], table
    assert after["wb_research_meta"] == [(3,)]
    assert after["wb_auth_schema"] == [(3,)]
    assert set(before["wb_runtime_meta"]) <= set(after["wb_runtime_meta"])
    assert after["wb_auth_sessions"] == [
        (
            *row[:5],
            row[5] if row[5] is not None else NOW,
            row[6] if row[5] is not None else "migration_v4",
            0,
        )
        for row in before["wb_auth_sessions"]
    ]
    assert result.sessions_total == len(before["wb_auth_sessions"])
    assert result.sessions_invalidated == sum(row[5] is None for row in before["wb_auth_sessions"])
    assert result.session_epochs_reset == 0
    if version == 2:
        assert after["wb_auth_local_credentials"] == [
            (*row, 0, None) for row in before["wb_auth_local_credentials"]
        ]
    elif version == 3:
        assert after["wb_auth_local_credentials"] == before["wb_auth_local_credentials"]
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (42,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        db.row_factory = sqlite3.Row
        for old in before["wb_auth_members"]:
            row = db.execute("SELECT * FROM wb_auth_members WHERE user_id=?", (old[0],)).fetchone()
            old_admin = old[3] if version < 3 else old[6]
            assert row["role"] == ("admin" if old_admin else "researcher")
            assert row["authz_version"] == 1
            if version < 3:
                assert (
                    row["is_admin"],
                    row["status"],
                    row["daily_generation_limit"],
                    row["active_job_limit"],
                    row["created_at"],
                    row["last_login_at"],
                ) == old[3:9]
                provider = "github" if version == 1 else old[9]
                assert row["auth_provider"] == provider
                assert row["github_id"] == old[1]
                name = next(
                    (c[1] for c in before.get("wb_auth_local_credentials", []) if c[0] == old[0]),
                    old[2],
                )
                assert row["username"] == name and row["display_name"] == name
            else:
                assert tuple(row)[:-2] == old
        users = [r[0] for r in db.execute("SELECT user_id FROM wb_auth_members LIMIT 2")]
        db.execute(
            "UPDATE wb_auth_members SET role='viewer',is_admin=0,authz_version=7 WHERE user_id=?",
            (users[0],),
        )
        db.execute(
            "UPDATE wb_auth_members SET role='maintainer',is_admin=0,authz_version=11 WHERE user_id=?",
            (users[1],),
        )
        db.commit()
    contents, state = path.read_bytes(), snapshot(path)
    assert verify_control_plane_v4(path).workbench_schema_version == 4
    assert not migrate_control_plane_to_v4(path).upgraded
    assert snapshot(path) == state and path.read_bytes() == contents
    store = ControlPlaneStore(path, clock=lambda: NOW)
    with store.connection() as db:
        token_hash = db.execute("SELECT token_hash FROM wb_auth_sessions LIMIT 1").fetchone()[0]
        with pytest.raises(ControlStoreError):
            store._session(db, token_hash)


@pytest.mark.parametrize(
    "damage", ["missing_meta", "archive_version", "extra_table", "foreign_key", "auth_version"]
)
def test_migration_fails_closed_without_persistent_changes(tmp_path, damage):
    path = tmp_path / "workbench.sqlite3"
    baseline(path, 2)
    with closing(sqlite3.connect(path)) as db:
        db.execute(
            {
                "missing_meta": "DROP TABLE wb_research_meta",
                "archive_version": "UPDATE wb_research_meta SET version=2",
                "extra_table": "CREATE TABLE unexpected(secret TEXT)",
                "foreign_key": "UPDATE wb_auth_sessions SET user_id='missing'",
                "auth_version": "UPDATE wb_auth_schema SET version=99",
            }[damage]
        )
        db.commit()
    contents, before = path.read_bytes(), snapshot(path)
    with pytest.raises(ControlSchemaError):
        migrate_control_plane_to_v4(path)
    assert before == snapshot(path) and contents == path.read_bytes()


def test_control_readonly_verifier_and_symlink_rejection(tmp_path):
    path = tmp_path / "workbench.sqlite3"
    baseline(path)
    with pytest.raises(ControlSchemaError):
        verify_control_plane_v4(path)
    migrate_control_plane_to_v4(path)
    link = tmp_path / "alias"
    link.symlink_to(path)
    for fn in (migrate_control_plane_to_v4, verify_control_plane_v4):
        with pytest.raises(ControlSchemaError):
            fn(link)
    before = path.read_bytes()
    path.chmod(0o400)
    assert verify_control_plane_v4(path).archive_schema_version == 3
    assert path.read_bytes() == before


def test_concurrent_migrators_and_authz_changes(tmp_path, control):
    path = tmp_path / "legacy.sqlite3"
    baseline(path, 1)
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(lambda _: migrate_control_plane_to_v4(path), range(4)))
    assert sum(result.upgraded for result in results) == 1
    store, _ = control
    with ThreadPoolExecutor(max_workers=8) as workers:
        epochs = list(
            workers.map(
                lambda i: store.set_member_role(OWNER, "maintainer" if i % 2 else "researcher"),
                range(20),
            )
        )
    assert sorted(epochs) == list(range(2, 22))
    assert store.get_member_authz(OWNER)["authz_version"] == 21


@pytest.mark.parametrize("role", ["viewer", "researcher", "maintainer", "admin"])
def test_rbac_sessions_pat_immediate_epoch_invalidation(control, role):
    store, clock = control
    token = store.create_v4_session(OWNER)
    pat = store.issue_notes_pat(OWNER, {"notes:read"}, expires_at=NOW + 100)
    assert store.verify_session_authz(token)["authz_version"] == 1
    epoch = store.set_member_role(OWNER, role, actor_user_id=ADMIN)
    assert epoch == 2
    for fn, credential in ((store.verify_session_authz, token), (store.verify_notes_pat, pat)):
        with pytest.raises(ControlStoreError, match="authz_stale"):
            fn(credential)
    with store.connection() as db:
        assert db.execute(
            "SELECT is_admin FROM wb_auth_members WHERE user_id=?", (OWNER,)
        ).fetchone()[0] == int(role == "admin")
    token = store.create_v4_session(OWNER, 10)
    store.set_member_status(OWNER, "disabled", actor_user_id=ADMIN)
    with pytest.raises(ControlStoreError):
        store.verify_session_authz(token)
    assert store.set_member_status(OWNER, "active") == 4
    token = store.create_v4_session(OWNER, 10)
    clock[0] += 10
    with pytest.raises(ControlStoreError, match="unauthenticated"):
        store.verify_session_authz(token)
    assert store.reconcile_authz_version_floor(OWNER, 50) == 50
    assert store.reconcile_authz_version_floor(OWNER, 3) == 50
    assert store.bump_authz_version(OWNER) == 51
    assert ALL_RBAC_ROLES == {"anonymous", "viewer", "researcher", "maintainer", "admin"}
    with pytest.raises(ValueError):
        store.set_member_role(OWNER, "anonymous")


def test_nonadmin_cannot_govern_and_revoked_session_denied(control):
    store, _ = control
    with pytest.raises(ControlStoreError):
        store.set_member_role(OWNER, "admin", actor_user_id=OWNER)
    assert store.get_member_authz(OWNER)["role"] == "researcher"
    token = store.create_v4_session(OWNER)
    with store.transaction() as db:
        db.execute("UPDATE wb_auth_sessions SET revoked_at=? WHERE token_hash=?", (NOW, sha(token)))
    with pytest.raises(ControlStoreError):
        store.verify_session_authz(token)


@pytest.mark.parametrize(
    "amount,expected", [(0, 0), ("0.000000001", 1), (Decimal("1.25"), 1250000000), (3, 3000000000)]
)
def test_exact_nano_usd(amount, expected):
    assert usd_to_nusd(amount) == expected
    assert usd_to_nusd(nusd_to_usd_str(expected)) == expected


@pytest.mark.parametrize(
    "amount",
    [1.0, True, False, "-1", "0.0000000001", "NaN", "Infinity", "100000000000000000000", "bogus"],
)
def test_nano_usd_rejects_unsafe_values(amount):
    with pytest.raises(ValueError):
        usd_to_nusd(amount)


def test_utc_boundary_and_independent_execution_limit(control):
    store, clock = control
    midnight = datetime(2026, 12, 2, tzinfo=timezone.utc).timestamp()
    clock[0] = midnight - 0.01
    configure(store, daily_turn_limit=1)
    first = reserve(store)
    assert first["utc_day"] == "2026-12-01"
    with pytest.raises(ControlStoreError, match="quota_exceeded"):
        reserve(store, "two")
    clock[0] = midnight
    assert utc_day_for_timestamp(clock[0]) == "2026-12-02"
    second = reserve(store, "two")
    assert second["utc_day"] == "2026-12-02"
    assert store.get_daily_usage_summary(OWNER)["turns"] == 1
    assert store.get_daily_usage_summary(OWNER, utc_day="2026-12-01")["turns"] == 1


@pytest.mark.parametrize(
    "limit", ["daily_turn_limit", "daily_token_limit", "daily_cost_nusd_limit", "execution_limit"]
)
def test_concurrent_reservation_caps(control, limit):
    store, _ = control
    configure(
        store,
        **(
            dict(
                daily_turn_limit=100,
                daily_token_limit=10000,
                daily_cost_nusd_limit=100000,
                execution_limit=100,
            )
            | {
                limit: {
                    "daily_turn_limit": 3,
                    "daily_token_limit": 300,
                    "daily_cost_nusd_limit": 3000,
                    "execution_limit": 3,
                }[limit]
            }
        ),
    )

    def attempt(i):
        try:
            return reserve(store, str(i))
        except ControlStoreError as exc:
            assert exc.code == "quota_exceeded"
            return None

    with ThreadPoolExecutor(max_workers=8) as workers:
        accepted = [r for r in workers.map(attempt, range(20)) if r]
    assert len(accepted) == 3
    assert store.get_daily_usage_summary(OWNER) == dict(turns=3, tokens=300, cost_nusd=3000)


def test_reservation_idempotency_settlement_dedup_and_unknown_send(control):
    store, _ = control
    turn = reserve(store)
    assert reserve(store)["turn_id"] == turn["turn_id"]
    with pytest.raises(IdempotencyConflictError) as conflict:
        reserve(store, request_digest=sha("different"))
    assert conflict.value.status_code == 409
    call = dict(
        call_id="call",
        provider="opencode",
        model_id="jev-1.14",
        canonical_id="typesafe/jev-1.14.0",
        usage_identity="provider-1",
        state="sent_unknown",
    )
    store.record_agent_call(turn["turn_id"], **call)
    with pytest.raises(ControlStoreError, match="already_started"):
        store.release_unstarted_turn(turn["turn_id"])
    with pytest.raises(ControlStoreError, match="unreconciled"):
        store.settle_agent_turn(turn["turn_id"], actual_tokens=0, actual_cost_nusd=0)
    complete = call | dict(
        state="completed", input_tokens=10, output_tokens=20, cached_tokens=3, cost_nusd=77
    )
    first = store.record_agent_call(turn["turn_id"], **complete)
    assert store.record_agent_call(turn["turn_id"], **(complete | {"call_id": "retry"})) == first
    with pytest.raises(IdempotencyConflictError):
        store.record_agent_call(turn["turn_id"], **(complete | {"cost_nusd": 78}))
    with pytest.raises(ControlStoreError):
        store.settle_agent_turn(turn["turn_id"], actual_tokens=10, actual_cost_nusd=1)
    settled = store.settle_agent_turn(turn["turn_id"], actual_tokens=30, actual_cost_nusd=77)
    assert (
        store.settle_agent_turn(turn["turn_id"], actual_tokens=30, actual_cost_nusd=77) == settled
    )
    with pytest.raises(IdempotencyConflictError):
        store.settle_agent_turn(turn["turn_id"], actual_tokens=30, actual_cost_nusd=78)
    assert store.get_daily_usage_summary(OWNER) == dict(turns=1, tokens=30, cost_nusd=77)
    metrics = store.get_admin_agent_metrics()
    assert all(type(value) is int for value in metrics.values())
    assert metrics["actual_cost_nusd"] == 77 and metrics["turn_count"] == 1
    assert not {"owner_user_id", "session_id", "prompt", "response", "body"} & metrics.keys()


def test_release_float_denial_disabled_and_viewer_quota(control):
    store, _ = control
    with pytest.raises(ValueError):
        reserve(store, reserved_cost_nusd=1.1)
    with pytest.raises(TypeError):
        store.configure_agent_meta(OWNER)
    turn = reserve(store)
    assert store.release_unstarted_turn(turn["turn_id"])
    assert not store.release_unstarted_turn(turn["turn_id"])
    assert store.get_daily_usage_summary(OWNER) == dict(turns=0, tokens=0, cost_nusd=0)
    turn = reserve(store, "running")
    store.mark_turn_running(turn["turn_id"])
    with pytest.raises(ControlStoreError):
        store.release_unstarted_turn(turn["turn_id"])
    with pytest.raises(ValueError):
        store.settle_agent_turn(turn["turn_id"], actual_tokens=1, actual_cost_nusd=True)
    store.set_member_role(OWNER, "viewer")
    with pytest.raises(ControlStoreError, match="forbidden"):
        reserve(store, "viewer")
    store.set_member_status(OWNER, "disabled")
    with pytest.raises(ControlStoreError):
        reserve(store, "disabled")


def test_outbox_atomic_publication_lease_fencing_and_project_owner(control):
    store, clock = control
    args = dict(
        event_key="report:ready:1",
        kind="report_ready",
        source_type="report",
        source_id=REPORT,
        source_version=1,
        kb_generation=1,
    )
    with pytest.raises(RuntimeError):
        with store.transaction() as db:
            store.enqueue_agent_outbox(OWNER, **args, connection=db)
            raise RuntimeError("publication rolled back")
    assert store.claim_agent_outbox() is None
    event = store.enqueue_agent_outbox(OWNER, **args)
    assert store.enqueue_agent_outbox(OWNER, **args) == event
    with pytest.raises(IdempotencyConflictError):
        store.enqueue_agent_outbox(OTHER, **args)
    first = store.claim_agent_outbox(lease_seconds=2)
    assert store.claim_agent_outbox() is None
    clock[0] += 2
    second = store.claim_agent_outbox()
    assert second["attempts"] == 2
    assert not store.ack_agent_outbox(event, first["lease_token"])
    assert store.ack_agent_outbox(event, second["lease_token"])
    assert store.claim_agent_outbox() is None
    with store.transaction() as db:
        study = db.execute("SELECT id,owner_user_id FROM wb_research_studies LIMIT 1").fetchone()
        # The independently frozen archive fixture uses an unadmitted owner ID.
        db.execute("UPDATE wb_research_studies SET owner_user_id=? WHERE id=?", (OTHER, study[0]))
    store.upsert_project_settings(OTHER, study[0], use_global_memory=True)
    assert store.get_project_settings(OTHER, study[0])["use_global_memory"] == 1
    with pytest.raises(ControlStoreError):
        store.upsert_project_settings(OWNER, study[0])
    assert store.get_project_settings(OWNER, study[0]) is None


def test_stream_connection_cap_takeover_burst_and_epoch(control):
    store, clock = control
    token = store.create_v4_session(OWNER)
    first, second = reserve(store), reserve(store, "two")
    args = dict(auth_session_hash=sha(token), authz_version=1, connection_id="a")
    lease = store.acquire_stream_lease(OWNER, first["turn_id"], **args)
    replacement = store.acquire_stream_lease(
        OWNER, first["turn_id"], **(args | {"connection_id": "b"})
    )
    assert replacement["fence"] == lease["fence"] + 1
    with pytest.raises(ControlStoreError, match="stream_conflict"):
        store.acquire_stream_lease(OWNER, second["turn_id"], **(args | {"connection_id": "c"}))
    clock[0] += 31
    store.acquire_stream_lease(OWNER, second["turn_id"], **(args | {"connection_id": "c"}))
    store.record_stream_attempt(OWNER, authz_version=1)
    with pytest.raises(ControlStoreError, match="rate_limited"):
        store.record_stream_attempt(OWNER, authz_version=1)
    clock[0] += 61
    store.record_stream_attempt(OWNER, authz_version=1)
    store.bump_authz_version(OWNER)
    with pytest.raises(ControlStoreError, match="authz_stale"):
        store.acquire_stream_lease(OWNER, first["turn_id"], **args)


def test_integration_binding_nonce_receipts_and_pat_lifecycle(control):
    store, clock = control
    store.register_external_integration("reader", "reader-app", "secret-ref://reader")
    binding = store.bind_integration_user("reader", OWNER, "stable-external-1", verified_at=NOW)
    assert (
        store.bind_integration_user("reader", OWNER, "stable-external-1", verified_at=NOW)
        == binding
    )
    assert store.resolve_integration_binding("reader", "stable-external-1") == OWNER
    with pytest.raises(IdempotencyConflictError):
        store.bind_integration_user("reader", OTHER, "stable-external-1", verified_at=NOW)
    with pytest.raises(IdempotencyConflictError):
        store.bind_integration_user("reader", OWNER, "mutable-login", verified_at=NOW)
    with pytest.raises(ValueError):
        store.bind_integration_user("reader", OWNER, "x", verified_at=None)
    store.consume_integration_nonce("reader", sha("nonce"), expires_at=NOW + 300)
    with pytest.raises(ReplayDetectedError):
        store.consume_integration_nonce("reader", sha("nonce"), expires_at=NOW + 300)
    received = store.record_integration_receipt("reader", sha("key"), sha("body"), OWNER)
    assert received["state"] == "received"
    applied = store.record_integration_receipt(
        "reader",
        sha("key"),
        sha("body"),
        OWNER,
        state="applied",
        result_codes=["created", "ignored_stale"],
    )
    assert store.record_integration_receipt("reader", sha("key"), sha("body"), OWNER) == applied
    with pytest.raises(IdempotencyConflictError):
        store.record_integration_receipt("reader", sha("key"), sha("other"), OWNER)
    with pytest.raises(ValueError):
        store.record_integration_receipt(
            "reader", sha("x"), sha("body"), OWNER, result_codes=["private note body"]
        )
    pat = store.issue_notes_pat(OWNER, {"notes:read", "notes:write"}, expires_at=NOW + 60)
    member = store.verify_notes_pat(pat, required_scope="notes:write")
    with store.connection() as db:
        row = db.execute(
            "SELECT * FROM wb_notes_tokens WHERE token_id=?", (member["token_id"],)
        ).fetchone()
        assert pat not in str(tuple(row))
        version, salt, digest = row["secret_hash"].split("$")
        assert version == "hmac-sha256-v1" and len(bytes.fromhex(salt)) == 16
        assert (
            digest
            == hmac.new(
                bytes.fromhex(salt), pat.split("_", 3)[3].encode(), hashlib.sha256
            ).hexdigest()
        )
    with pytest.raises(ControlStoreError):
        store.verify_notes_pat(pat[:-1] + ("a" if pat[-1] != "a" else "b"))
    assert store.revoke_notes_pat(OWNER, member["token_id"])
    with pytest.raises(ControlStoreError):
        store.verify_notes_pat(pat)
    readonly = store.issue_notes_pat(OWNER, {"notes:read"}, expires_at=NOW + 60)
    with pytest.raises(ControlStoreError):
        store.verify_notes_pat(readonly, required_scope="notes:write")
    clock[0] += 60
    with pytest.raises(ControlStoreError):
        store.verify_notes_pat(readonly)
    store.set_member_role(OWNER, "viewer")
    with pytest.raises(ControlStoreError):
        store.issue_notes_pat(OWNER, {"notes:write"}, expires_at=NOW + 100)
    clock[0] = NOW + 301
    store.consume_integration_nonce("reader", sha("nonce"), expires_at=clock[0] + 300)
    store.register_external_integration(
        "reader", "reader-app", "secret-ref://reader", enabled=False
    )
    with pytest.raises(ControlStoreError):
        store.resolve_integration_binding("reader", "stable-external-1")


@pytest.mark.parametrize(
    "bad",
    [
        "../other",
        "/etc/passwd",
        "a/b",
        "a\\b",
        "",
        " " + OWNER,
        OWNER + " ",
        OWNER + "\x00",
        "ABCDEF12-1111-4111-8111-111111111111",
        "11111111111141118111111111111111",
        None,
        123,
    ],
)
def test_strict_owner_ids(bad):
    with pytest.raises(InvalidUserIdError):
        validate_strict_user_id(bad)


def test_private_paths_modes_owner_content_isolation(kb):
    assert validate_strict_user_id(OWNER) == OWNER
    source(kb)
    kb.upsert_kb_node(OWNER, "secret-node", REPORT, body="ownerprivatesentinel", source_version=1)
    for user in (OTHER, ADMIN):
        assert kb.search_kb_nodes(user, "ownerprivatesentinel") == []
    directory = kb.data_dir / "private-agents" / OWNER
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(directory.parent.stat().st_mode) == 0o700
    for path in directory.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not hasattr(kb, "admin_search") and not hasattr(kb, "list_users")
    with kb.connection(OWNER) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT owner_user_id FROM agent_kb_meta").fetchone()[0] == OWNER


@pytest.mark.parametrize(
    "unsafe",
    [
        "base_symlink",
        "private_symlink",
        "owner_symlink",
        "db_symlink",
        "hardlink",
        "loose_dir",
        "loose_db",
        "wal_symlink",
        "fifo",
    ],
)
def test_private_filesystem_rejects_unsafe_paths(tmp_path, unsafe):
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    other = tmp_path / "outside"
    other.mkdir(mode=0o700)
    store = UserKBStore(data)
    with store.connection(OWNER):
        pass
    store.pool.close_all()
    root, owner = data / "private-agents", data / "private-agents" / OWNER
    path = owner / "agent_kb.sqlite3"
    if unsafe == "base_symlink":
        link = tmp_path / "link"
        link.symlink_to(data, target_is_directory=True)
        data = link
    elif unsafe == "private_symlink":
        root.rename(data / "original")
        root.symlink_to(data / "original", target_is_directory=True)
    elif unsafe == "owner_symlink":
        owner.rename(root / "original")
        owner.symlink_to(root / "original", target_is_directory=True)
    elif unsafe in {"db_symlink", "hardlink", "fifo"}:
        target = other / "db"
        path.rename(target)
        if unsafe == "db_symlink":
            path.symlink_to(target)
        elif unsafe == "hardlink":
            os.link(target, path)
        else:
            os.mkfifo(path, 0o600)
    elif unsafe == "loose_dir":
        owner.chmod(0o750)
    elif unsafe == "loose_db":
        path.chmod(0o640)
    else:
        (owner / "agent_kb.sqlite3-wal").symlink_to(other / "wal")
    pool = UserKBConnectionPool(data)
    try:
        with pytest.raises((ValueError, OSError)):
            with pool.acquire(OWNER):
                pass
    finally:
        pool.close_all()


def test_cross_user_database_swap_and_checkout_owner_recheck(tmp_path):
    store = UserKBStore(tmp_path)
    for owner in (OWNER, OTHER):
        with store.connection(owner):
            pass
    store.pool.close_all()
    first = tmp_path / "private-agents" / OWNER / "agent_kb.sqlite3"
    second = tmp_path / "private-agents" / OTHER / "agent_kb.sqlite3"
    shutil.copyfile(second, first)
    pool = UserKBConnectionPool(tmp_path)
    with pytest.raises(OwnerMismatchError):
        with pool.acquire(OWNER):
            pass
    pool.close_all()
    store = UserKBStore(tmp_path)
    with store.connection(OTHER) as db:
        db.execute("UPDATE agent_kb_meta SET owner_user_id=?", (ADMIN,))
    with pytest.raises(OwnerMismatchError):
        with store.connection(OTHER):
            pass
    store.pool.close_all()


def test_pool_40_users_lru_cap_and_reentrant_pinning(tmp_path):
    pool = UserKBConnectionPool(tmp_path)
    users = [str(uuid4()) for _ in range(40)]
    try:
        with pool.acquire(users[0]) as pinned:
            pinned.execute("BEGIN IMMEDIATE")
            with pool.acquire(users[0]) as same:
                assert same is pinned and pinned.in_transaction
            for user in users[1:]:
                with pool.acquire(user):
                    assert pool.stats()["open_count"] <= 32
            assert pinned.in_transaction
            assert not pool.evict(users[0])
            pinned.rollback()
        assert pool.stats() == dict(
            open_count=32, in_use_count=0, eviction_count=8, max_connections=32
        )
        assert users[0] in pool._entries and users[1] not in pool._entries
        assert pool.evict(users[0])
    finally:
        pool.close_all()
    assert pool.stats()["open_count"] == 0


def test_pool_timeout_exclusive_threads_and_graceful_shutdown(tmp_path):
    pool = UserKBConnectionPool(tmp_path, max_connections=1, acquire_timeout=0.05)
    with pool.acquire(OWNER):
        with pytest.raises(ConnectionPoolExhaustedError):
            with pool.acquire(OTHER):
                pass
    pool.acquire_timeout = 5
    store = UserKBStore(tmp_path, pool=pool)

    def increment(_):
        with store.transaction(OWNER) as db:
            db.execute("UPDATE agent_kb_meta SET change_seq=change_seq+1")

    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(increment, range(30)))
    with store.connection(OWNER) as db:
        assert db.execute("SELECT change_seq FROM agent_kb_meta").fetchone()[0] == 30
    entered, release, closed = threading.Event(), threading.Event(), threading.Event()

    def active():
        with pool.acquire(OWNER):
            entered.set()
            assert release.wait(5)

    def close():
        pool.close_all()
        closed.set()

    with ThreadPoolExecutor(max_workers=2) as workers:
        holding = workers.submit(active)
        assert entered.wait(5)
        shutdown = workers.submit(close)
        assert not closed.wait(0.05)
        release.set()
        holding.result()
        shutdown.result()
    assert closed.is_set() and pool.stats()["open_count"] == 0


def test_bilingual_fts_insert_update_delete_integrity_and_safe_query(kb):
    source(kb)
    text = "中文向量检索优化 vLLM KV-Offload 2610.35868"
    search_text = build_search_text(text)
    assert all(t in search_text for t in ("中", "中文", "向量", "vLLM", "KV-Offload", "2610.35868"))
    kb.upsert_kb_node(OWNER, "n", REPORT, body=text, source_version=1)
    for query in ("中文", "向量检索", "中", "vLLM", "KV-Offload", "2610.35868"):
        assert [r["node_id"] for r in kb.search_kb_nodes(OWNER, query)] == ["n"]
    for query in ('" OR *', "NOT NEAR(foo) ^ : column", "vLLM OR private", "***", "()"):
        assert kb.search_kb_nodes(OWNER, query) == []
    assert '"OR"' in build_safe_fts_query('OR "')
    assert kb.verify_fts_integrity(OWNER)
    kb.upsert_kb_node(OWNER, "n", REPORT, body="更新后的数据 replacement", source_version=1)
    assert not kb.search_kb_nodes(OWNER, "vLLM")
    assert kb.search_kb_nodes(OWNER, "更新")
    kb.delete_kb_node(OWNER, "n")
    assert fts_count(kb, "replacement") == 0
    assert kb.verify_fts_integrity(OWNER)


def test_sessions_events_terminal_size_and_source_provenance(kb):
    source(kb)
    session = kb.create_session(OWNER)
    turn = kb.create_turn(OWNER, session)
    kb.append_message(OWNER, session, "sensitive", turn_id=turn, source_ids=[REPORT])
    assert (
        kb.append_turn_event(OWNER, turn, "message.delta", {"text": "delta"}, source_ids=[REPORT])
        == 1
    )
    with pytest.raises(ValueError, match="60000"):
        kb.append_turn_event(OWNER, turn, "message.delta", {"text": "中" * 21000})
    assert kb.append_turn_event(OWNER, turn, "turn.completed", {"status": "completed"}) == 2
    with pytest.raises(ValueError, match="after turn.completed"):
        kb.append_turn_event(OWNER, turn, "memory.updated", {})
    other_session = kb.create_session(OWNER)
    with pytest.raises(ValueError):
        kb.append_message(OWNER, other_session, "bad", turn_id=turn)
    with kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT state FROM agent_turns WHERE turn_id=?", (turn,)).fetchone()[0]
            == "completed"
        )
        assert (
            db.execute(
                "SELECT count(*) FROM agent_source_refs WHERE source_id=?", (REPORT,)
            ).fetchone()[0]
            == 3
        )


def test_memory_default_confirmation_optin_and_atomic_undo(kb):
    session = kb.create_session(OWNER)
    memory = kb.propose_memory(OWNER, session, "memorysentinel 记忆内容")
    assert not kb.search_kb_nodes(OWNER, "memorysentinel")
    with pytest.raises(ValueError):
        kb.auto_commit_memory(OWNER, session, "not consented")
    with pytest.raises(ValueError):
        kb.set_session_memory_mode(OWNER, session, "auto_commit_with_undo", consent_version=" ")
    kb.confirm_memory(OWNER, memory)
    assert kb.search_kb_nodes(OWNER, "记忆内容")
    with kb.connection(OWNER) as db:
        previous = tuple(
            db.execute("SELECT kb_generation,change_seq FROM agent_kb_meta").fetchone()
        )
    kb.undo_memory(OWNER, memory)
    with kb.connection(OWNER) as db:
        row = db.execute("SELECT * FROM agent_memories WHERE memory_id=?", (memory,)).fetchone()
        assert (
            row["body"] == ""
            and row["state"] == "retracted"
            and row["version"] == 2
            and row["deleted_at"] == NOW
        )
        assert not db.execute(
            "SELECT 1 FROM agent_source_refs WHERE target_id=?", (memory,)
        ).fetchone()
        assert tuple(
            db.execute("SELECT kb_generation,change_seq FROM agent_kb_meta").fetchone()
        ) == (previous[0] + 1, previous[1] + 1)
    assert fts_count(kb, "memorysentinel") == 0
    kb.set_session_memory_mode(
        OWNER, session, "auto_commit_with_undo", consent_version="consent-2026-12"
    )
    automatic = kb.auto_commit_memory(OWNER, session, "autocommitcontent")
    with kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT consent_version FROM agent_memories WHERE memory_id=?", (automatic,)
            ).fetchone()[0]
            == "consent-2026-12"
        )
    assert kb.search_kb_nodes(OWNER, "autocommitcontent")
    kb.undo_memory(OWNER, automatic)
    assert fts_count(kb, "autocommitcontent") == 0
    kb.set_session_memory_mode(OWNER, session, "confirm_first")
    with pytest.raises(ValueError):
        kb.auto_commit_memory(OWNER, session, "again")


def test_memory_source_tombstones_and_multisource_query_denial(kb):
    source(kb)
    source(kb, "second", readable_until=NOW + 1)
    session = kb.create_session(OWNER)
    proposal = kb.propose_memory(
        OWNER, session, "reportmemorysecret", source_ids=[REPORT, "second"]
    )
    kb.confirm_memory(OWNER, proposal)
    assert kb.search_kb_nodes(OWNER, "reportmemorysecret", now=NOW)
    assert not kb.search_kb_nodes(OWNER, "reportmemorysecret", now=NOW + 1)
    purge_deleted_report(kb, OWNER, REPORT)
    assert fts_count(kb, "reportmemorysecret") == 0
    with pytest.raises(SourceDeletedError):
        kb.propose_memory(OWNER, session, "late memory", source_ids=[REPORT])


def test_note_optimistic_concurrency_receipts_and_deletion(kb):
    source(kb)
    first = note(kb, idempotency_key="receipt1")
    assert first["result_code"] == "created"
    assert note(kb, idempotency_key="receipt1") == first
    assert note(kb)["result_code"] == "duplicate"
    with pytest.raises(VersionConflictError):
        note(kb, note_markdown="changed")
    with pytest.raises(VersionConflictError):
        note(kb, 2, idempotency_key="receipt1")
    assert note(kb, 3, note_markdown="new user note")["result_code"] == "updated"
    assert note(kb, 2)["result_code"] == "ignored_stale"
    with pytest.raises(VersionConflictError):
        kb.delete_highlight_note(OWNER, first["note_id"], version=3)
    assert (
        kb.delete_highlight_note(OWNER, first["note_id"], version=2)["result_code"]
        == "ignored_stale"
    )
    result = kb.delete_highlight_note(OWNER, first["note_id"], version=4, idempotency_key="delete")
    assert result["result_code"] == "deleted"
    assert (
        kb.delete_highlight_note(OWNER, first["note_id"], version=4)["result_code"] == "duplicate"
    )
    assert (
        kb.delete_highlight_note(OWNER, first["note_id"], version=4, idempotency_key="delete")
        == result
    )
    assert fts_count(kb, "excerptsecret") == 0 and fts_count(kb, "new user note") == 0
    with kb.connection(OWNER) as db:
        row = db.execute("SELECT * FROM highlight_notes").fetchone()
        assert row["highlight_text"] == row["note_markdown"] == "" and row["deleted_at"] is not None
        assert db.execute("SELECT count(*) FROM agent_source_refs").fetchone()[0] == 0
    with pytest.raises(SourceDeletedError):
        note(kb, 5)
    assert note(kb, 1)["result_code"] == "ignored_stale"


def test_unknown_note_tombstones_identity_and_visibility(kb):
    source(kb)
    result = kb.delete_highlight_note(
        OWNER, source_app="reader", external_note_id="external-1", version=5
    )
    assert result["result_code"] == "deleted"
    assert note(kb, 4)["result_code"] == "ignored_stale"
    with pytest.raises(SourceDeletedError):
        note(kb, 6)
    with pytest.raises(ValueError):
        note(kb, visibility="public", external_note_id="other")
    with pytest.raises(ValueError):
        note(kb, highlight_text="", note_markdown="", external_note_id="other")
    with pytest.raises(ValueError):
        note(kb, version=0, external_note_id="other")
    first = note(kb, external_note_id="other")
    with pytest.raises(VersionConflictError):
        note(kb, external_note_id="third", note_id=first["note_id"])
    unknown_id = str(uuid4())
    kb.delete_highlight_note(OWNER, unknown_id, version=1)
    with pytest.raises(SourceDeletedError):
        note(kb, external_note_id="fourth", note_id=unknown_id)


def test_cutoff_query_and_cleaner_keep_only_bounded_summaries_notes_identifiers(kb):
    source(kb, readable_until=NOW + 1)
    kb.upsert_kb_node(OWNER, "excerpt", REPORT, body="originalexcerptsecret", source_version=1)
    kb.upsert_kb_node(
        OWNER,
        "summary",
        REPORT,
        retention_class="user_summary",
        body=("concisesummary " + "字" * 2000)[:MAX_RETAINED_SUMMARY_CHARS],
        source_version=1,
    )
    kb.upsert_kb_node(
        OWNER,
        "metadata",
        REPORT,
        retention_class="metadata",
        body="mustnotbeindexed",
        source_version=1,
    )
    note(kb)
    assert kb.search_kb_nodes(OWNER, "originalexcerptsecret", now=NOW)
    assert not kb.search_kb_nodes(OWNER, "originalexcerptsecret", now=NOW + 1)
    assert kb.search_kb_nodes(OWNER, "concisesummary", now=NOW + 1)[0]["source_archived"]
    assert not apply_report_cold_archive(kb, OWNER, REPORT, now=NOW)
    assert sweep_expired_reports(kb, OWNER, now=NOW + 1) == 1
    with kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT state FROM kb_sources WHERE source_id=?", (REPORT,)).fetchone()[0]
            == "summary_only"
        )
        assert not db.execute(
            "SELECT 1 FROM kb_nodes WHERE retention_class='source_excerpt'"
        ).fetchone()
        summary = db.execute("SELECT body FROM kb_nodes WHERE node_id='summary'").fetchone()[0]
        assert len(summary) == MAX_RETAINED_SUMMARY_CHARS
        highlight = db.execute(
            "SELECT highlight_text,note_markdown,source_archived FROM highlight_notes"
        ).fetchone()
        assert tuple(highlight) == ("", "用户笔记notesecret", 1)
    for query in ("originalexcerptsecret", "excerptsecret", "mustnotbeindexed"):
        assert fts_count(kb, query) == 0
    assert kb.search_kb_nodes(OWNER, "notesecret", now=NOW + 1)[0]["source_archived"]
    assert kb.search_kb_nodes(OWNER, REPORT, now=NOW + 1)
    with pytest.raises(SourceArchivedError):
        note(kb, 2, now=NOW + 1)
    assert note(kb, 2, highlight_text="", now=NOW + 1)["result_code"] == "updated"
    source(kb, source_version=2, readable_until=NOW + 10000)
    with pytest.raises(SourceArchivedError):
        kb.upsert_kb_node(OWNER, "late", REPORT, body="lateexcerpt", source_version=2)
    assert kb.verify_fts_integrity(OWNER)


def prepare_archive(store, *, report=True, at=NOW - 181 * 86400):
    if report:
        source(store, readable_until=NOW + 100, now=at)
    session = store.create_session(OWNER, summary="archived session summary", now=at)
    turn = store.create_turn(OWNER, session, state="completed", now=at)
    store.append_message(
        OWNER,
        session,
        "coldexcerptsecret",
        turn_id=turn,
        source_ids=[REPORT] if report else [],
        now=at,
    )
    store.append_turn_event(
        OWNER,
        turn,
        "message.delta",
        {"text": "coldeventsecret"},
        source_ids=[REPORT] if report else [],
        now=at,
    )
    store.append_turn_event(OWNER, turn, "turn.completed", {"status": "completed"}, now=at)
    store.update_session_notepad(
        OWNER, session, {"text": "coldnotepadsecret"}, source_ids=[REPORT] if report else [], now=at
    )
    if report:
        store.upsert_kb_node(
            OWNER,
            "detail",
            REPORT,
            session_id=session,
            body="sessiondetailsecret",
            now=at,
            source_version=1,
        )
    return session


def cold_path(store, session):
    with store.connection(OWNER) as db:
        key = db.execute(
            "SELECT cold_storage_key FROM agent_sessions WHERE session_id=?", (session,)
        ).fetchone()[0]
    return store.data_dir / "private-agents" / OWNER / key


def test_180day_archive_l1_summary_lazy_load_and_cutoff(kb):
    session = prepare_archive(kb)
    assert archive_inactive_sessions(kb, OWNER) == 1
    path = cold_path(kb, session)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert archive_inactive_sessions(kb, OWNER) == 0
    with kb.connection(OWNER) as db:
        assert all(
            db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
            for table in ("agent_turns", "agent_messages", "agent_turn_events", "agent_tool_calls")
        )
        assert (
            db.execute("SELECT level FROM kb_nodes WHERE kind='session_summary'").fetchone()[0] == 1
        )
    assert fts_count(kb, "sessiondetailsecret") == 0
    before = load_cold_session(kb, OWNER, session, now=NOW)
    assert "coldexcerptsecret" in json.dumps(before)
    expired = load_cold_session(kb, OWNER, session, now=NOW + 100)
    assert all(
        secret not in json.dumps(expired)
        for secret in ("coldexcerptsecret", "coldeventsecret", "coldnotepadsecret")
    )
    with pytest.raises(ValueError):
        load_cold_session(kb, OTHER, session)
    with pytest.raises(ValueError):
        kb.append_message(OWNER, session, "new activity")


def test_archive_skips_active_deleted_and_exact_boundary(kb):
    threshold = NOW - 180 * 86400
    eligible = kb.create_session(OWNER, now=threshold)
    recent = kb.create_session(OWNER, now=threshold + 0.1)
    running = kb.create_session(OWNER, now=threshold)
    kb.create_turn(OWNER, running, state="running", now=threshold)
    prepared = kb.create_session(OWNER, now=threshold)
    kb.create_turn(OWNER, prepared, state="prepared", now=threshold)
    deleted = kb.create_session(OWNER, now=threshold)
    with kb.transaction(OWNER) as db:
        db.execute("UPDATE agent_sessions SET deleted_at=? WHERE session_id=?", (NOW, deleted))
    assert archive_inactive_sessions(kb, OWNER) == 1
    with kb.connection(OWNER) as db:
        archived = {
            r[0]
            for r in db.execute(
                "SELECT session_id FROM agent_sessions WHERE archived_at IS NOT NULL"
            )
        }
    assert archived == {eligible} and recent not in archived


@pytest.mark.parametrize(
    "damage",
    [
        "hash",
        "traversal",
        "symlink",
        "hardlink",
        "loose",
        "compressed_limit",
        "line_limit",
        "gzip_bomb",
    ],
)
def test_cold_loader_tamper_and_resource_limits(kb, tmp_path, damage):
    session = prepare_archive(kb, report=False)
    archive_inactive_sessions(kb, OWNER)
    path = cold_path(kb, session)
    kwargs = {}
    if damage == "hash":
        path.write_bytes(path.read_bytes() + b"tampered")
    elif damage == "traversal":
        with kb.transaction(OWNER) as db:
            db.execute(
                "UPDATE agent_sessions SET cold_storage_key='../outside' WHERE session_id=?",
                (session,),
            )
    elif damage in {"symlink", "hardlink"}:
        target = tmp_path / "copy.gz"
        path.rename(target)
        if damage == "symlink":
            path.symlink_to(target)
        else:
            os.link(target, path)
    elif damage == "loose":
        path.chmod(0o644)
    elif damage == "compressed_limit":
        kwargs["max_compressed_bytes"] = 10
    elif damage == "line_limit":
        kwargs["max_line_bytes"] = 20
    else:
        bomb = gzip.compress(b"x" * (1024 * 1024), mtime=0)
        path.write_bytes(bomb)
        with kb.transaction(OWNER) as db:
            db.execute(
                "UPDATE agent_sessions SET cold_sha256=? WHERE session_id=?",
                (hashlib.sha256(bomb).hexdigest(), session),
            )
        kwargs |= dict(max_line_bytes=100000, max_decompressed_bytes=1000)
    with pytest.raises(ColdArchiveError) as error:
        load_cold_session(kb, OWNER, session, **kwargs)
    assert (
        error.value.code
        == {
            "hash": "cold_hash_mismatch",
            "traversal": "cold_identity_mismatch",
            "symlink": "cold_io_error",
            "hardlink": "cold_corrupt",
            "loose": "cold_corrupt",
            "compressed_limit": "cold_compressed_limit",
            "line_limit": "cold_line_limit",
            "gzip_bomb": "cold_decompressed_limit",
        }[damage]
    )


def test_report_deletion_cascade_cold_rewrite_and_backup_journal_replay(kb, tmp_path):
    session = prepare_archive(kb)
    archive_inactive_sessions(kb, OWNER)
    live = kb.create_session(OWNER)
    turn = kb.create_turn(OWNER, live)
    kb.append_message(OWNER, live, "hotexcerptsecret", turn_id=turn, source_ids=[REPORT])
    kb.append_turn_event(
        OWNER, turn, "message.delta", {"text": "hoteventsecret"}, source_ids=[REPORT]
    )
    kb.update_session_notepad(
        OWNER, live, {"report_id": REPORT, "body": "notepadsecret"}, source_ids=[REPORT]
    )
    memory = kb.propose_memory(OWNER, live, "memoryreportsecret", source_ids=[REPORT])
    kb.confirm_memory(OWNER, memory)
    note(kb)
    kb.upsert_kb_node(
        OWNER,
        "summary",
        REPORT,
        retention_class="user_summary",
        body="retainedsummarysecret",
        source_version=1,
    )
    kb.upsert_kb_node(OWNER, "metadata", REPORT, retention_class="metadata", source_version=1)
    with kb.transaction(OWNER) as db:
        db.execute(
            "INSERT INTO agent_tool_calls VALUES('tool',?,'read','{}',?, ?,?)",
            (turn, json.dumps({"body": "toolsecret"}), json.dumps([REPORT]), NOW),
        )
        db.execute(
            "INSERT INTO kb_ingest_outbox VALUES('late',?,1,1,'upsert','pending',?,NULL)",
            (REPORT, NOW),
        )
    backup = tmp_path / "backup.sqlite3"
    with kb.connection(OWNER) as db, closing(sqlite3.connect(backup)) as target:
        db.backup(target)
    archive_copy = cold_path(kb, session).read_bytes()
    purge_deleted_report(kb, OWNER, REPORT)
    for query in (
        "excerptsecret",
        "retainedsummarysecret",
        "notesecret",
        "memoryreportsecret",
        REPORT,
    ):
        assert fts_count(kb, query) == 0
    with kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT body FROM agent_memories WHERE memory_id=?", (memory,)).fetchone()[0]
            == ""
        )
        assert (
            db.execute("SELECT state FROM kb_sources WHERE source_id=?", (REPORT,)).fetchone()[0]
            == "deleted"
        )
        assert (
            db.execute(
                "SELECT permanently_blocked FROM kb_tombstones WHERE source_type='report'"
            ).fetchone()[0]
            == 1
        )
        assert not db.execute(
            "SELECT 1 FROM agent_source_refs WHERE source_id=? AND target_type NOT IN ('session','source')",
            (REPORT,),
        ).fetchone()
        assert db.execute("SELECT state FROM kb_ingest_outbox").fetchone()[0] == "cancelled"
        assert db.execute("SELECT body FROM agent_messages").fetchone()[0] == ""
        assert (
            db.execute(
                "SELECT payload_json FROM agent_turn_events WHERE turn_id=?", (turn,)
            ).fetchone()[0]
            == "{}"
        )
        assert db.execute("SELECT output_json FROM agent_tool_calls").fetchone()[0] == "{}"
        assert (
            db.execute(
                "SELECT notepad_json FROM agent_sessions WHERE session_id=?", (live,)
            ).fetchone()[0]
            == "{}"
        )
    raw = gzip.decompress(cold_path(kb, session).read_bytes()).decode()
    assert all(
        secret not in raw
        for secret in ("coldexcerptsecret", "coldeventsecret", "coldnotepadsecret")
    )
    assert "coldexcerptsecret" not in json.dumps(load_cold_session(kb, OWNER, session))
    assert not apply_report_cold_archive(kb, OWNER, REPORT, now=NOW + 1000)
    with pytest.raises(SourceDeletedError):
        source(kb, source_version=99)
    with pytest.raises(SourceDeletedError):
        note(kb, 99)
    journal = tmp_path / "private-agents" / OWNER / "private-deletions.jsonl"
    assert stat.S_IMODE(journal.stat().st_mode) == 0o600
    assert not (journal.parent / "research-deletions.jsonl").exists()
    frame = json.loads(journal.read_text())
    assert frame["privateJournalVersion"] == 1 and frame["fact"]["objectId"] == REPORT
    assert kb.verify_fts_integrity(OWNER)
    # Restore both old DB and old compressed payload; retain latest independent journal.
    path = cold_path(kb, session)
    kb.pool.evict(OWNER)
    shutil.copyfile(backup, journal.parent / "agent_kb.sqlite3")
    path.write_bytes(archive_copy)
    assert replay_private_deletion_journal(kb, OWNER) == 1
    assert fts_count(kb, "retainedsummarysecret") == 0
    assert fts_count(kb, "memoryreportsecret") == 0
    assert "coldexcerptsecret" not in gzip.decompress(path.read_bytes()).decode()
    with pytest.raises(SourceDeletedError):
        source(kb)
    assert replay_private_deletion_journal(kb, OWNER) == 1


@pytest.mark.parametrize("damage", ["checksum", "truncated", "owner", "symlink"])
def test_private_journal_corruption_is_fail_closed(kb, tmp_path, damage):
    source(kb)
    purge_deleted_report(kb, OWNER, REPORT)
    path = tmp_path / "private-agents" / OWNER / "private-deletions.jsonl"
    if damage == "checksum":
        frame = json.loads(path.read_text())
        frame["sha256"] = "0" * 64
        path.write_text(json.dumps(frame) + "\n")
    elif damage == "truncated":
        path.write_bytes(path.read_bytes()[:-1])
    elif damage == "owner":
        frame = json.loads(path.read_text())
        frame["fact"]["ownerUserId"] = OTHER
        path.write_text(json.dumps(frame) + "\n")
    else:
        copy = tmp_path / "journal"
        path.rename(copy)
        path.symlink_to(copy)
    with pytest.raises((PrivateJournalError, OSError)):
        replay_private_deletion_journal(kb, OWNER)


def test_actual_current_research_schema_migrates_without_rebuilding_content(tmp_path):
    path = tmp_path / "current.sqlite3"
    current_baseline(path)
    before = snapshot(path)
    assert before.keys() == EXPECTED_WEBSITE_TABLES
    migrate_control_plane_to_v4(path)
    after = snapshot(path)
    assert after.keys() == EXPECTED_WEBSITE_V4_TABLES
    assert all(
        after[t] == rows
        for t, rows in before.items()
        if t.startswith("wb_research_") or t in WORKSPACE_TABLES | {"wb_artifact_operations"}
    )
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 73
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_populated_workspace_migrates_losslessly_and_reentry_is_byte_identical(workspace_baseline):
    path = workspace_baseline
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        for study in ("independent-root", "project"):
            db.execute(
                "INSERT INTO wb_research_studies(id,owner_user_id,name,description,created_at,updated_at) VALUES(?,?,?,'',?,?)",
                (study, OWNER, study, NOW, NOW),
            )
        db.execute(
            "INSERT INTO wb_research_independent_roots VALUES(?,?)", (OWNER, "independent-root")
        )
        for conversation, study, project in (
            ("independent", "independent-root", None),
            ("in-project", "project", "project"),
        ):
            db.execute(
                "INSERT INTO wb_research_conversations VALUES(?,?,?,?,?,?,?)",
                (conversation, OWNER, study, project, "Conversation", NOW, NOW + 1),
            )
            # PR #111 intentionally retains these links after job history cleanup.
            db.execute(
                "INSERT INTO wb_research_conversation_jobs VALUES(?,?)",
                ("archived-job-" + conversation, conversation),
            )
        db.commit()
    before = snapshot(path)
    assert before.keys() == EXPECTED_WEBSITE_TABLES
    assert all(before[table] for table in WORKSPACE_TABLES)
    assert migrate_control_plane_to_v4(path).status.tables == EXPECTED_WEBSITE_V4_TABLES
    after = snapshot(path)
    assert all(
        after[table] == before[table] for table in WORKSPACE_TABLES | {"wb_research_studies"}
    )
    contents = path.read_bytes()
    assert not migrate_control_plane_to_v4(path).upgraded
    assert verify_control_plane_v4(path).tables == EXPECTED_WEBSITE_V4_TABLES
    assert path.read_bytes() == contents and snapshot(path) == after


@pytest.mark.skipif(not WORKSPACE_TABLES, reason="workspace schema requires PR #111")
@pytest.mark.parametrize("version", [1, 2, 3])
def test_workspace_with_all_auth_baselines(tmp_path, version):
    path = tmp_path / "workspace-auth.sqlite3"
    baseline(path, version)
    with closing(sqlite3.connect(path)) as db:
        control_module._execute_schema(db, control_module.WORKSPACE_SCHEMA)
        db.commit()
    assert snapshot(path).keys() == (
        EXPECTED_WEBSITE_TABLES - OPTIONAL_PRE_LOCAL_AUTH_TABLES
        if version == 1
        else EXPECTED_WEBSITE_TABLES
    )
    assert migrate_control_plane_to_v4(path).status.tables == EXPECTED_WEBSITE_V4_TABLES


@pytest.mark.parametrize(
    "retained",
    [subset for size in (1, 2, 3) for subset in combinations(sorted(WORKSPACE_TABLES), size)],
)
def test_partial_workspace_rejected_before_writable_open(workspace_baseline, monkeypatch, retained):
    with closing(sqlite3.connect(workspace_baseline)) as db:
        for table in WORKSPACE_TABLES - set(retained):
            db.execute(f'DROP TABLE "{table}"')
        db.commit()
    assert_readonly_rejection(
        workspace_baseline, monkeypatch, match="unexpected baseline table set"
    )


def test_workspace_with_unknown_table_rejected_before_writable_open(
    workspace_baseline, monkeypatch
):
    with closing(sqlite3.connect(workspace_baseline)) as db:
        db.execute("CREATE TABLE unexpected(secret TEXT)")
        db.commit()
    assert_readonly_rejection(
        workspace_baseline, monkeypatch, match="unexpected baseline table set"
    )


@pytest.mark.parametrize("v4", [False, True])
@pytest.mark.parametrize("versions", [[], [0], [2], [1, 1]])
def test_invalid_workspace_version_is_byte_identical_rejection(
    workspace_baseline, monkeypatch, versions, v4
):
    path = workspace_baseline
    if v4:
        migrate_control_plane_to_v4(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("DELETE FROM wb_workspace_meta")
        db.executemany("INSERT INTO wb_workspace_meta VALUES(?)", [(v,) for v in versions])
        db.commit()
    assert_readonly_rejection(path, monkeypatch, match="Workspace v1 required", v4=v4)


@pytest.mark.parametrize("index", WORKSPACE_INDEXES)
def test_workspace_baseline_indexes_required_before_writable_open(
    workspace_baseline, monkeypatch, index
):
    with closing(sqlite3.connect(workspace_baseline)) as db:
        db.execute(f'DROP INDEX "{index}"')
        db.commit()
    assert_readonly_rejection(workspace_baseline, monkeypatch, match="missing or malformed index")


def remove_schema_fragment(sql, fragment):
    pattern = re.escape(fragment).replace(r"\ ", r"\s+")
    if fragment.startswith(("CHECK(", "UNIQUE(")):
        pattern = r",\s*" + pattern
    changed, count = re.subn(pattern, "", sql, count=1)
    assert count == 1
    return changed


@pytest.mark.parametrize("table,fragment", WORKSPACE_CONSTRAINTS)
def test_workspace_baseline_constraints_required_before_writable_open(
    workspace_baseline, monkeypatch, table, fragment
):
    with closing(sqlite3.connect(workspace_baseline)) as db:
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
        indexes = list(
            db.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                (table,),
            )
        )
        db.execute(f'DROP TABLE "{table}"')
        db.execute(remove_schema_fragment(sql, fragment))
        for (index_sql,) in indexes:
            db.execute(index_sql)
        db.commit()
    assert_readonly_rejection(
        workspace_baseline, monkeypatch, match="missing (CHECK|UNIQUE|foreign key)"
    )


@pytest.mark.parametrize("table", sorted(WORKSPACE_TABLES))
def test_workspace_baseline_columns_are_not_legacy_optional(workspace_baseline, monkeypatch, table):
    corrupt_table_definition(workspace_baseline, table, lambda sql: sql.replace("NOT NULL", "", 1))
    assert_readonly_rejection(workspace_baseline, monkeypatch, match="invalid column definitions")


@pytest.mark.skipif(not WORKSPACE_TABLES, reason="workspace schema requires PR #111")
def test_workspace_upgrade_is_atomic_and_skips_comment_only_fragments(tmp_path, monkeypatch):
    path = tmp_path / "rollback.sqlite3"
    baseline(path)
    contents, state = path.read_bytes(), snapshot(path)
    original = control_module._verify

    def fail_after_workspace_creation(db):
        assert db.in_transaction
        assert original(db).tables == EXPECTED_WEBSITE_V4_TABLES
        raise RuntimeError("injected migration failure")

    schema = (
        "-- comment-only prefix;\n" + control_module.WORKSPACE_SCHEMA + "; /* comment-only tail */"
    )
    with monkeypatch.context() as patch:
        patch.setattr(control_module, "WORKSPACE_SCHEMA", schema)
        control_module._schema_contract.cache_clear()
        try:
            with patch.context() as failing:
                failing.setattr(control_module, "_verify", fail_after_workspace_creation)
                with pytest.raises(RuntimeError, match="injected migration failure"):
                    migrate_control_plane_to_v4(path)
            assert snapshot(path) == state and path.read_bytes() == contents
            assert migrate_control_plane_to_v4(path).status.tables == EXPECTED_WEBSITE_V4_TABLES
        finally:
            control_module._schema_contract.cache_clear()


@pytest.mark.parametrize("limit", [0, 33, True, 1.5])
def test_connection_pool_limit_is_strict(tmp_path, limit):
    with pytest.raises(ValueError):
        UserKBConnectionPool(tmp_path, max_connections=limit)


def test_memory_atomicity_on_indexing_failure(kb, monkeypatch):
    session = kb.create_session(OWNER)
    memory = kb.propose_memory(OWNER, session, "uncommittedmemory")
    original = kb._node

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("controlled failure after FTS insert")

    monkeypatch.setattr(kb, "_node", fail)
    with pytest.raises(RuntimeError):
        kb.confirm_memory(OWNER, memory)
    with kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT state FROM agent_memories WHERE memory_id=?", (memory,)).fetchone()[
                0
            ]
            == "proposed"
        )
    assert fts_count(kb, "uncommittedmemory") == 0
    kb.set_session_memory_mode(OWNER, session, "auto_commit_with_undo", consent_version="v1")
    with pytest.raises(RuntimeError):
        kb.auto_commit_memory(OWNER, session, "autofailure", memory_id="auto-failure")
    with kb.connection(OWNER) as db:
        assert not db.execute(
            "SELECT 1 FROM agent_memories WHERE memory_id='auto-failure'"
        ).fetchone()
    assert fts_count(kb, "autofailure") == 0


def test_notes_concurrent_version_writers_and_source_state_query_filter(kb):
    source(kb)
    note(kb)

    def write(i):
        try:
            return note(kb, 2, note_markdown=f"concurrent note {i}")["result_code"]
        except VersionConflictError:
            return "version_conflict"

    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(write, range(4)))
    assert sorted(results) == [
        "updated",
        "version_conflict",
        "version_conflict",
        "version_conflict",
    ]
    source(kb, source_version=2, state="blocked")
    assert not kb.search_kb_nodes(OWNER, "concurrent")
    with pytest.raises(SourceDeletedError):
        note(kb, 3)


def test_summary_provenance_cold_cutoff_and_delete_also_purge_orphan_archives(kb):
    session = prepare_archive(kb)
    archive_inactive_sessions(kb, OWNER)
    path = cold_path(kb, session)
    orphan = path.with_name(str(uuid4()) + ".jsonl.gz")
    stage = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    for copy in (orphan, stage):
        copy.write_bytes(path.read_bytes())
        copy.chmod(0o600)
    hits = kb.search_kb_nodes(OWNER, "archived session summary", now=NOW + 100)
    assert hits and hits[0]["source_archived"]
    purge_deleted_report(kb, OWNER, REPORT)
    assert not orphan.exists() and not stage.exists()
    assert fts_count(kb, "archived session summary") == 0
    with kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT summary FROM agent_sessions WHERE session_id=?", (session,)
            ).fetchone()[0]
            == ""
        )


def test_cold_archive_rechecks_activity_after_snapshot(kb, monkeypatch):
    from research_workbench.agent_storage import cold_retention

    session = prepare_archive(kb, report=False)
    original = cold_retention._write_archive
    other = UserKBStore(kb.data_dir, clock=lambda: NOW)

    def race(*args, **kwargs):
        result = original(*args, **kwargs)
        other.append_message(OWNER, session, "new concurrent activity", now=NOW)
        return result

    monkeypatch.setattr(cold_retention, "_write_archive", race)
    try:
        assert archive_inactive_sessions(kb, OWNER) == 0
        with kb.connection(OWNER) as db:
            row = db.execute(
                "SELECT archived_at,last_active_at FROM agent_sessions WHERE session_id=?",
                (session,),
            ).fetchone()
            assert tuple(row) == (None, NOW)
            assert db.execute("SELECT count(*) FROM agent_messages").fetchone()[0] == 2
        cold_root = kb.data_dir / "private-agents" / OWNER / "cold"
        assert not list(cold_root.rglob("*.jsonl.gz"))
    finally:
        other.pool.close_all()


def test_fts_cleanup_rebuilds_only_retained_text_and_wipes_expired_hot_payloads(kb):
    source(kb, readable_until=NOW + 1)
    kb.upsert_kb_node(
        OWNER,
        "summary",
        REPORT,
        retention_class="user_summary",
        body="concise retainedsummary",
        source_version=1,
    )
    session = kb.create_session(OWNER)
    turn = kb.create_turn(OWNER, session)
    kb.append_message(OWNER, session, "secretquotetext", turn_id=turn, source_ids=[REPORT])
    kb.append_turn_event(
        OWNER, turn, "message.delta", {"text": "secretquotetext"}, source_ids=[REPORT]
    )
    kb.update_session_notepad(OWNER, session, {"text": "secretquotetext"}, source_ids=[REPORT])
    memory = kb.propose_memory(OWNER, session, "secretquotetext", source_ids=[REPORT])
    kb.confirm_memory(OWNER, memory)
    with kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE kb_nodes SET search_text=search_text || ' secretquotetext' WHERE node_id='summary'"
        )
        db.execute(
            "INSERT INTO kb_ingest_outbox VALUES('upsert',?,1,1,'upsert','running',?,NULL)",
            (REPORT, NOW),
        )
    assert fts_count(kb, "secretquotetext") == 2
    apply_report_cold_archive(kb, OWNER, REPORT, now=NOW + 1)
    assert fts_count(kb, "secretquotetext") == 0
    assert kb.search_kb_nodes(OWNER, "retainedsummary", now=NOW + 1)
    with kb.connection(OWNER) as db:
        assert db.execute("SELECT state FROM kb_ingest_outbox").fetchone()[0] == "cancelled"
        assert db.execute("SELECT body FROM agent_messages").fetchone()[0] == ""
        assert db.execute("SELECT payload_json FROM agent_turn_events").fetchone()[0] == "{}"
        assert db.execute("SELECT body FROM agent_memories").fetchone()[0] == ""
        assert db.execute("SELECT notepad_json FROM agent_sessions").fetchone()[0] == "{}"
    assert kb.verify_fts_integrity(OWNER)


def test_viewer_pat_write_denied_even_if_stored_epoch_matches(control):
    store, _ = control
    pat = store.issue_notes_pat(OWNER, {"notes:write", "notes:read"}, expires_at=NOW + 100)
    epoch = store.set_member_role(OWNER, "viewer")
    with store.transaction() as db:
        db.execute(
            "UPDATE wb_notes_tokens SET authz_version=? WHERE owner_user_id=?", (epoch, OWNER)
        )
    assert store.verify_notes_pat(pat)["role"] == "viewer"
    with pytest.raises(ControlStoreError, match="forbidden"):
        store.verify_notes_pat(pat, required_scope="notes:write")


def corrupt_table_definition(path, table, transform):
    with closing(sqlite3.connect(path)) as db:
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
        changed = transform(sql)
        assert changed != sql
        db.execute("PRAGMA writable_schema=ON")
        db.execute("UPDATE sqlite_master SET sql=? WHERE name=?", (changed, table))
        db.commit()


@pytest.mark.parametrize("marker", ["999", "5", "3", ""])
def test_unknown_workbench_version_is_byte_identical_rejection(tmp_path, marker):
    path = tmp_path / "control.sqlite3"
    baseline(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("INSERT INTO wb_runtime_meta VALUES('workbench_schema_version',?)", (marker,))
        db.commit()
    before = path.read_bytes()
    with pytest.raises(ControlSchemaError):
        migrate_control_plane_to_v4(path)
    assert path.read_bytes() == before


def test_exact_table_names_with_junk_columns_cannot_impersonate_v4(tmp_path):
    path = tmp_path / "junk.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        for table in EXPECTED_WEBSITE_V4_TABLES:
            db.execute(f'CREATE TABLE "{table}"(junk TEXT)')
        db.commit()
    before = path.read_bytes()
    for action in (verify_control_plane_v4, migrate_control_plane_to_v4):
        with pytest.raises(ControlSchemaError):
            action(path)
        assert path.read_bytes() == before


@pytest.mark.parametrize("table", sorted(EXPECTED_WEBSITE_V4_TABLES))
def test_every_control_table_has_verified_column_definitions(control, table):
    store, _ = control
    corrupt_table_definition(
        store.database_path,
        table,
        lambda sql: sql.replace("TEXT", "BLOB", 1)
        if "TEXT" in sql
        else sql.replace("INTEGER", "TEXT", 1),
    )
    before = store.database_path.read_bytes()
    for action in (verify_control_plane_v4, migrate_control_plane_to_v4):
        with pytest.raises(ControlSchemaError):
            action(store.database_path)
        assert store.database_path.read_bytes() == before


@pytest.mark.parametrize(
    "table", ["wb_auth_members", "wb_auth_sessions", "wb_research_studies", "wb_research_usage"]
)
def test_malformed_baseline_rejected_before_writable_open(tmp_path, table):
    path = tmp_path / "baseline.sqlite3"
    baseline(path)
    corrupt_table_definition(path, table, lambda sql: sql.replace("TEXT", "BLOB", 1))
    before = path.read_bytes()
    with pytest.raises(ControlSchemaError):
        migrate_control_plane_to_v4(path)
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "index",
    [
        "wb_agent_usage_day",
        "wb_agent_stream_owner",
        "wb_agent_stream_burst",
        "wb_agent_outbox_due",
        "wb_auth_members_github_id_unique",
        "wb_auth_members_username_nocase",
    ],
)
def test_required_control_indexes_are_verified(control, index):
    store, _ = control
    with store.transaction() as db:
        db.execute(f'DROP INDEX "{index}"')
    with pytest.raises(ControlSchemaError):
        verify_control_plane_v4(store.database_path)


@pytest.mark.parametrize(
    "table,fragment",
    [
        ("wb_agent_usage_ledger", ", UNIQUE(owner_user_id,idempotency_digest)"),
        ("wb_agent_calls", ", UNIQUE(provider,usage_identity)"),
        ("wb_agent_stream_leases", " UNIQUE"),
        ("wb_agent_outbox", " UNIQUE"),
        ("wb_integration_bindings", ",UNIQUE(integration_id,external_user_id)"),
        ("wb_integration_bindings", ",UNIQUE(integration_id,owner_user_id)"),
        ("wb_notes_tokens", " UNIQUE"),
        (
            "wb_project_settings",
            ",\n FOREIGN KEY(study_id,owner_user_id) REFERENCES wb_research_studies(id,owner_user_id) ON DELETE CASCADE",
        ),
        ("wb_agent_calls", " REFERENCES wb_agent_usage_ledger(turn_id)"),
        ("wb_agent_stream_leases", " REFERENCES wb_agent_usage_ledger(turn_id)"),
        ("wb_integration_bindings", " REFERENCES wb_external_integrations(integration_id)"),
        ("wb_integration_nonces", " REFERENCES wb_external_integrations(integration_id)"),
        ("wb_integration_receipts", " REFERENCES wb_external_integrations(integration_id)"),
        ("wb_auth_members", " CHECK(authz_version>=1)"),
        ("wb_auth_sessions", " CHECK(authz_version>=0)"),
        ("wb_agent_calls", " CHECK(length(price_version)>0)"),
        ("wb_auth_members", " DEFAULT 'researcher'"),
        ("wb_auth_members", " DEFAULT 1"),
        ("wb_auth_sessions", " DEFAULT 0"),
    ],
)
def test_missing_constraints_and_defaults_rejected(control, tmp_path, table, fragment):
    store, _ = control
    with store.connection() as db:
        statements = list(db.iterdump())
    damaged = tmp_path / "damaged.sqlite3"
    changed = False
    with closing(sqlite3.connect(damaged)) as db:
        for sql in statements:
            if sql.startswith(f"CREATE TABLE {table} ") or sql.startswith(
                f'CREATE TABLE "{table}" '
            ):
                assert fragment in sql
                sql = sql.replace(fragment, "", 1)
                changed = True
            db.execute(sql)
    assert changed
    before = damaged.read_bytes()
    with pytest.raises(ControlSchemaError):
        migrate_control_plane_to_v4(damaged)
    assert damaged.read_bytes() == before


@pytest.mark.parametrize("mode", [0o666, 0o602, 0o620, 0o077, 0o022, 0o700])
def test_control_rejects_unsafe_file_modes(control, mode):
    store, _ = control
    store.database_path.chmod(mode)
    with pytest.raises(ControlSchemaError):
        verify_control_plane_v4(store.database_path)


@pytest.mark.parametrize("mode", [0o600, 0o640, 0o644])
def test_control_accepts_safe_file_modes(control, mode):
    store, _ = control
    store.database_path.chmod(mode)
    assert verify_control_plane_v4(store.database_path).tables == EXPECTED_WEBSITE_V4_TABLES


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
@pytest.mark.parametrize("damage", ["symlink", "hardlink", "loose", "fifo"])
def test_control_file_and_sidecar_safety(control, tmp_path, suffix, damage):
    store, _ = control
    path = store.database_path.with_name(store.database_path.name + suffix)
    target = tmp_path / "target"
    target.write_bytes(b"")
    target.chmod(0o600)
    if path.exists():
        path.unlink()
    if damage == "symlink":
        path.symlink_to(target)
    elif damage == "hardlink":
        os.link(target, path)
    elif damage == "fifo":
        os.mkfifo(path, 0o600)
    else:
        path.write_bytes(b"")
        path.chmod(0o666)
    with pytest.raises(ControlSchemaError):
        verify_control_plane_v4(store.database_path)


@pytest.mark.parametrize("operation", ["verify", "migrate", "store"])
@pytest.mark.parametrize("restore_name", [False, True])
def test_control_toctou_rejects_sqlite_inode_substitution(
    control, tmp_path, monkeypatch, operation, restore_name
):
    store, _ = control
    path, spare, held = store.database_path, tmp_path / "spare.sqlite3", tmp_path / "held.sqlite3"
    shutil.copyfile(path, spare)
    connect = sqlite3.connect

    def substitute(*args, **kwargs):
        path.rename(held)
        spare.rename(path)
        db = connect(*args, **kwargs)
        db.execute("PRAGMA schema_version")
        if restore_name:
            path.rename(spare)
            held.rename(path)
        return db

    with closing(connect(path)) as preexisting:
        preexisting.execute("PRAGMA schema_version")
        monkeypatch.setattr(control_module.sqlite3, "connect", substitute)
        with pytest.raises(ControlSchemaError):
            if operation == "store":
                with store.connection():
                    pass
            else:
                (verify_control_plane_v4 if operation == "verify" else migrate_control_plane_to_v4)(
                    path
                )


@pytest.mark.parametrize("readonly", [False, True])
@pytest.mark.parametrize("ancestor", ["parent", "grandparent"])
@pytest.mark.parametrize("cached_substitute", [False, True])
def test_control_ancestor_directory_swap_with_inherited_fd_fails_closed(
    tmp_path, monkeypatch, readonly, ancestor, cached_substitute
):
    from research_workbench.research import ResearchStore

    live, spare, held = (tmp_path / name for name in ("live", "spare", "held"))
    parent = live / "nested" if ancestor == "grandparent" else live
    parent.mkdir(parents=True, mode=0o700)
    path = parent / "workbench.sqlite3"
    baseline(path)
    migrate_control_plane_to_v4(path)
    research, auth = ResearchStore(path), AuthStore(path)
    with auth.connection() as db:
        db.execute("PRAGMA user_version=111")
    shutil.copytree(live, spare)
    alternate = spare / path.relative_to(live)
    connect = sqlite3.connect
    with closing(connect(alternate)) as db:
        db.execute("PRAGMA user_version=222")
    mode = "ro" if readonly else "rw"
    observed = []
    alternate_info = alternate.stat()

    def substitute_descriptors():
        found = set()
        for descriptor in os.listdir("/proc/self/fd"):
            try:
                info = os.fstat(int(descriptor))
            except OSError:
                continue
            if (info.st_dev, info.st_ino) == (alternate_info.st_dev, alternate_info.st_ino):
                found.add(int(descriptor))
        return found

    with ExitStack() as stack:
        # Both other stores can retain A while this connection actually opens B.
        for context in (auth.connection(), research._connection()):
            db = stack.enter_context(context)
            db.execute("BEGIN")
            db.execute("SELECT * FROM wb_auth_schema").fetchall()
        if cached_substitute:
            # Force B's descriptor into SQLite's pUnused cache, too: there need
            # not even be a newly opened regular fd to reveal the substitution.
            keeper = stack.enter_context(closing(connect(alternate)))
            keeper.execute("BEGIN")
            keeper.execute("PRAGMA schema_version").fetchone()
            with closing(connect(alternate.as_uri() + f"?mode={mode}", uri=True)) as cached:
                cached.execute("PRAGMA schema_version").fetchone()
        before = path.stat()
        previous_substitute_fds = substitute_descriptors()

        def substitute(database, *args, **kwargs):
            # Model the race AFTER SQLite's VFS resolves /proc/self/fd/dir/name
            # to a pathname, but BEFORE its open/cache lookup of that pathname.
            parsed = urlsplit(database)
            resolved = Path(unquote(parsed.path)).resolve()
            assert resolved == path
            live.rename(held)
            spare.rename(live)
            try:
                db = connect(resolved.as_uri() + "?" + parsed.query, *args, **kwargs)
                try:
                    assert db.execute("PRAGMA user_version").fetchone() == (222,)
                    opened_fds = substitute_descriptors()
                    assert opened_fds
                    if cached_substitute:
                        assert opened_fds == previous_substitute_fds
                    else:
                        assert opened_fds - previous_substitute_fds
                    observed.append(db)
                except BaseException:
                    db.close()
                    raise
            finally:
                live.rename(spare)
                held.rename(live)
            # Exactly the audit repro: A's ctime and SQLite's reported filename
            # are unchanged, while B's descriptor now points into the spare tree.
            assert path.stat().st_ctime_ns == before.st_ctime_ns
            assert db.execute("PRAGMA database_list").fetchone()[2] == str(path)
            return db

        with monkeypatch.context() as patch:
            patch.setattr(control_module.sqlite3, "connect", substitute)
            with pytest.raises(ControlSchemaError, match="path changed during open"):
                with control_module._open_control(path, readonly=readonly):
                    pytest.fail("substituted connection reached the caller")
        assert len(observed) == 1
        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            observed[0].execute("SELECT 1")
        assert path.stat().st_ino == before.st_ino
        # The failed open must drain only its own watches/events; the next open
        # must still verify A correctly with both stores retaining its inode.
        with control_module._open_control(path, readonly=readonly) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (111,)


@pytest.mark.parametrize("readonly", [False, True])
@pytest.mark.parametrize("retain_cached", [False, True])
def test_control_same_database_100_concurrent_requests_and_cached_descriptors(
    control, readonly, retain_cached
):
    from research_workbench.research import ResearchStore

    store, _ = control
    path = store.database_path
    auth, research = AuthStore(path), ResearchStore(path)
    barrier = threading.Barrier(100)
    with auth.connection() as db:
        expected = db.execute("SELECT count(*) FROM wb_auth_members").fetchone()[0]

    def request(index):
        barrier.wait(timeout=30)
        for _ in range(3):
            # Every request opens/closes all three stores on the same inode;
            # their reads and writes overlap the other requests' verification.
            with auth.connection() as db:
                assert db.execute("SELECT count(*) FROM wb_auth_members").fetchone()[0] == expected
            with research._connection(write=True) as db:
                db.execute(
                    "UPDATE wb_auth_members SET last_login_at=? WHERE user_id=?", (NOW, OWNER)
                )
            if readonly:
                context = control_module._open_control(path, readonly=True)
            else:
                context = store.connection()
            with context as db:
                assert db.execute("SELECT count(*) FROM wb_auth_members").fetchone()[0] == expected
        return index

    # An active reader forces SQLite to retain closed unix descriptors in pUnused.
    # Use the same access mode as the control opens so reuse is actually eligible.
    mode = "ro" if readonly else "rw"
    with ExitStack() as stack:
        if retain_cached:
            anchor = stack.enter_context(auth.connection())
            anchor.execute("BEGIN")
            anchor.execute("SELECT * FROM wb_auth_schema").fetchall()
            with closing(sqlite3.connect(path.as_uri() + f"?mode={mode}", uri=True)) as cached:
                cached.execute("PRAGMA schema_version").fetchone()
        with ThreadPoolExecutor(max_workers=100) as executor:
            assert list(executor.map(request, range(100))) == list(range(100))


def test_inflight_actual_spend_and_atomic_extensions(control):
    store, _ = control
    configure(store, daily_token_limit=100, daily_cost_nusd_limit=100, execution_limit=5)
    turn = reserve(store, reserved_tokens=10, reserved_cost_nusd=10)["turn_id"]
    store.record_agent_call(
        turn,
        call_id="expensive",
        provider="p",
        model_id="m",
        canonical_id="c",
        usage_identity="u",
        state="completed",
        input_tokens=900,
        output_tokens=100,
        cached_tokens=800,
        cost_nusd=1000,
    )
    assert store.get_daily_usage_summary(OWNER) == dict(turns=1, tokens=1000, cost_nusd=1000)
    with pytest.raises(ControlStoreError, match="quota_exceeded"):
        reserve(store, "next", reserved_tokens=0, reserved_cost_nusd=0)
    with pytest.raises(ControlStoreError, match="quota_exceeded"):
        store.extend_turn_reservation(turn, additional_tokens=1)
    configure(store, daily_token_limit=1100, daily_cost_nusd_limit=1100)
    assert (
        store.extend_turn_reservation(turn, additional_tokens=990, additional_cost_nusd=990)[
            "reserved_tokens"
        ]
        == 1000
    )
    with pytest.raises(ControlStoreError, match="quota_exceeded"):
        store.extend_turn_reservation(turn, additional_tokens=101)
    with pytest.raises(ControlStoreError, match="quota_exceeded"):
        store.extend_turn_reservation(turn, additional_cost_nusd=101)
    store.bump_authz_version(OWNER)
    with pytest.raises(ControlStoreError, match="authz_stale"):
        store.extend_turn_reservation(turn, additional_tokens=1)


def test_pat_random_salt_constant_time_and_legacy_hash_rejection(control, monkeypatch):
    store, _ = control
    monkeypatch.setattr(control_module.secrets, "token_urlsafe", lambda _: "s" * 43)
    first = store.issue_notes_pat(OWNER, ["notes:read"], expires_at=NOW + 60)
    second = store.issue_notes_pat(OWNER, ["notes:read"], expires_at=NOW + 60)
    with store.connection() as db:
        hashes = [r[0] for r in db.execute("SELECT secret_hash FROM wb_notes_tokens")]
    assert len(set(hashes)) == 2
    compare = hmac.compare_digest
    calls = []

    def compared(a, b):
        calls.append((a, b))
        return compare(a, b)

    monkeypatch.setattr(control_module.hmac, "compare_digest", compared)
    assert store.verify_notes_pat(first)["user_id"] == OWNER
    assert calls and len(calls[-1][0]) == len(calls[-1][1]) == 64
    for bad in [
        sha("s" * 43),
        "hmac-sha256-v2$" + "00" * 16 + "$" + "0" * 64,
        "hmac-sha256-v1$bad$bad",
    ]:
        with store.transaction() as db:
            db.execute(
                "UPDATE wb_notes_tokens SET secret_hash=? WHERE prefix=?",
                (bad, second.split("_", 3)[2]),
            )
        with pytest.raises(ControlStoreError, match="unauthenticated"):
            store.verify_notes_pat(second)


def test_call_price_version_is_immutable(control):
    store, _ = control
    turn = reserve(store)["turn_id"]
    args = dict(
        call_id="priced",
        provider="p",
        model_id="m",
        canonical_id="c",
        usage_identity="u",
        state="prepared",
    )
    assert store.record_agent_call(turn, **args)["price_version"] == "list-2026-12"
    with pytest.raises(IdempotencyConflictError):
        store.record_agent_call(turn, **args, price_version="new-price")
    with pytest.raises(IdempotencyConflictError):
        store.record_agent_call(turn, **(args | dict(usage_identity="different")))
    with pytest.raises(ValueError):
        store.record_agent_call(turn, **args, price_version="")
    completed = store.record_agent_call(
        turn, **(args | dict(state="completed")), price_version="list-2026-12"
    )
    assert (
        store.record_agent_call(turn, **(args | dict(state="completed", call_id="retry")))
        == completed
    )
    with pytest.raises(IdempotencyConflictError):
        store.record_agent_call(
            turn, **(args | dict(state="completed", call_id="retry")), price_version="new-price"
        )


@pytest.mark.parametrize("action", ["demote", "disable"])
def test_last_active_admin_protected_atomically(control, action):
    store, _ = control
    with store.transaction() as db:
        db.execute(
            "UPDATE wb_auth_members SET role='researcher',is_admin=0 WHERE user_id NOT IN (?,?)",
            (OWNER, ADMIN),
        )
    store.set_member_role(OWNER, "admin")
    change = (
        (lambda user: store.set_member_role(user, "researcher"))
        if action == "demote"
        else (lambda user: store.set_member_status(user, "disabled"))
    )
    change(OWNER)
    before = store.get_member_authz(ADMIN)
    with pytest.raises(ControlStoreError, match="last_admin_protected") as exc:
        change(ADMIN)
    assert exc.value.status_code == 409 and store.get_member_authz(ADMIN) == before


def test_memory_undo_permanently_fences_all_late_writes(kb):
    session = kb.create_session(OWNER)
    memory = kb.propose_memory(OWNER, session, "undoprivatesecret")
    kb.confirm_memory(OWNER, memory)
    with kb.connection(OWNER) as db:
        generation = db.execute("SELECT kb_generation FROM agent_kb_meta").fetchone()[0]
    kb.undo_memory(OWNER, memory)
    with kb.connection(OWNER) as db:
        assert tuple(
            db.execute(
                "SELECT version,permanently_blocked FROM kb_tombstones WHERE source_type='memory' AND source_id=?",
                (memory,),
            ).fetchone()
        ) == (2, 1)
        assert tuple(
            db.execute(
                "SELECT source_id,source_version,state FROM kb_sources WHERE source_key=?",
                ("memory:" + memory,),
            ).fetchone()
        ) == (memory, "2", "deleted")
    with pytest.raises(SourceDeletedError):
        kb.upsert_kb_source(
            OWNER, memory, source_key="memory:" + memory, source_type="memory", source_version="3"
        )
    with pytest.raises(SourceDeletedError):
        kb.upsert_kb_node(
            OWNER,
            "ghost",
            "memory:" + memory,
            retention_class="user_note",
            body="undoprivatesecret",
            source_version=1,
        )
    kb.upsert_kb_source(OWNER, "safe", source_type="note")
    for action in (
        lambda: kb.upsert_kb_source(
            OWNER, "safe", source_type="note", expected_kb_generation=generation
        ),
        lambda: kb.upsert_kb_node(
            OWNER, "stale", "safe", expected_kb_generation=generation, source_version=1
        ),
    ):
        with pytest.raises(VersionConflictError):
            action()
    for action in (
        lambda: kb.upsert_kb_source(
            OWNER, "safe", source_type="note", source_refs=["memory:" + memory]
        ),
        lambda: kb.upsert_kb_node(
            OWNER, "refghost", "safe", source_refs=["memory:" + memory], source_version=1
        ),
    ):
        with pytest.raises(SourceDeletedError):
            action()


@pytest.mark.parametrize(
    "old,new", [("1", "2"), ("v1", "v2"), ("1.9.9", "2.0.0"), ("v2.0.0-rc.1", "v2.0.0")]
)
def test_source_version_monotonicity_and_node_compare_and_swap(kb, old, new):
    source(kb, source_version=old)
    kb.upsert_kb_node(
        OWNER, "versioned", source_key=REPORT, source_version=old, body="oldversionsecret"
    )
    source(kb, source_version=new, expected_source_version=old)
    for action in (
        lambda: source(kb, source_version=old),
        lambda: source(kb, source_version=new, expected_source_version=old),
        lambda: kb.upsert_kb_node(
            OWNER, "versioned", REPORT, source_version=old, body="staleoverwrite"
        ),
        lambda: kb.upsert_kb_node(
            OWNER, "versioned", REPORT, source_version=new, expected_source_version=old
        ),
        lambda: kb.upsert_kb_node(OWNER, "versioned", source_key=REPORT),
    ):
        with pytest.raises(VersionConflictError):
            action()
    kb.upsert_kb_node(
        OWNER,
        "versioned",
        source_key=REPORT,
        source_version=new,
        expected_source_version=new,
        body="currentversion",
    )
    assert kb.search_kb_nodes(OWNER, "currentversion")


@pytest.mark.parametrize(
    "cutoff", [None, 0, -1, float("nan"), float("inf"), -float("inf"), True, "1800000001"]
)
def test_reports_require_authoritative_finite_cutoff(kb, cutoff):
    with pytest.raises(ValueError, match="report sources require a finite readable_until cutoff"):
        kb.upsert_kb_source(OWNER, REPORT, readable_until=cutoff)


def test_corrupt_null_report_cutoff_denies_all_excerpt_paths(kb):
    session = prepare_archive(kb)
    note(kb)
    archive_inactive_sessions(kb, OWNER)
    with kb.transaction(OWNER) as db:
        db.execute("UPDATE kb_sources SET readable_until=NULL WHERE source_key=?", (REPORT,))
    assert not kb.search_kb_nodes(OWNER, "excerptsecret")
    with pytest.raises(SourceArchivedError):
        kb.upsert_kb_node(OWNER, "invalidcutoff", REPORT, body="excerptsecret", source_version=1)
    with pytest.raises(SourceArchivedError):
        note(kb, 2)
    assert "coldexcerptsecret" not in json.dumps(load_cold_session(kb, OWNER, session))
    assert sweep_expired_reports(kb, OWNER) == 1
    assert fts_count(kb, "excerptsecret") == 0
    assert kb.verify_fts_integrity(OWNER)
    for kind in ("note", "session", "memory", "public_daily"):
        kb.upsert_kb_source(OWNER, kind, source_type=kind)


def test_node_self_fk_cascades_subtree_refs_and_vacuum_preserves_fts(kb):
    source(kb)
    for name, parent in [("gap", None), ("root", None), ("child", "root"), ("grandchild", "child")]:
        kb.upsert_kb_node(
            OWNER, name, REPORT, parent_node_id=parent, body=name + "secret", source_version=1
        )
    with pytest.raises(ValueError, match="cycle"):
        kb.upsert_kb_node(OWNER, "root", REPORT, parent_node_id="grandchild", source_version=1)
    kb.delete_kb_node(OWNER, "gap")
    with kb.connection(OWNER) as db:
        before = [tuple(r) for r in db.execute("SELECT id,node_id FROM kb_nodes ORDER BY id")]
        db.execute("VACUUM")
        assert [
            tuple(r) for r in db.execute("SELECT id,node_id FROM kb_nodes ORDER BY id")
        ] == before
        assert any(
            r[2:5] == ("kb_nodes", "parent_id", "id") and r[6] == "CASCADE"
            for r in db.execute("PRAGMA foreign_key_list(kb_nodes)")
        )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO agent_kb_meta VALUES(2,?,1,1,0)", (OTHER,))
        db.execute("PRAGMA recursive_triggers=OFF")
    assert kb.verify_fts_integrity(OWNER)
    kb.delete_kb_node(OWNER, "root")
    with kb.connection(OWNER) as db:
        assert db.execute("SELECT count(*) FROM kb_nodes").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT count(*) FROM agent_source_refs WHERE target_type='node'"
            ).fetchone()[0]
            == 0
        )
    for text in ("rootsecret", "childsecret", "grandchildsecret"):
        assert fts_count(kb, text) == 0
    assert kb.verify_fts_integrity(OWNER)


@pytest.mark.parametrize(
    "operation", ["delete", "undo", "note", "expire", "purge", "archive", "replay"]
)
def test_deleted_private_terms_erased_from_fts_shadow_blocks(kb, operation):
    secret = "zzuniqueforgottenprivatebytes"
    source(kb, readable_until=NOW + 1)
    if operation == "undo":
        session = kb.create_session(OWNER)
        memory = kb.propose_memory(OWNER, session, secret)
        kb.confirm_memory(OWNER, memory)
    elif operation == "note":
        created = note(kb, highlight_text=secret, note_markdown="")
    elif operation == "archive":
        session = kb.create_session(OWNER, now=NOW - 181 * 86400)
        kb.upsert_kb_source(OWNER, "sessiondetail", source_type="session")
        kb.upsert_kb_node(
            OWNER, "erase", "sessiondetail", body=secret, session_id=session, source_version=1
        )
    else:
        kb.upsert_kb_node(OWNER, "erase", REPORT, body=secret, source_version=1)
    with kb.connection(OWNER) as db:
        assert db.execute("PRAGMA secure_delete").fetchone()[0] == 1
        assert any(
            secret.encode() in bytes(r[0])
            for r in db.execute("SELECT block FROM kb_nodes_fts_data")
        )
    if operation == "delete":
        kb.delete_kb_node(OWNER, "erase")
    elif operation == "undo":
        kb.undo_memory(OWNER, memory)
    elif operation == "note":
        kb.delete_highlight_note(OWNER, created["note_id"], version=2)
    elif operation == "expire":
        apply_report_cold_archive(kb, OWNER, REPORT, now=NOW + 1)
    elif operation == "archive":
        archive_inactive_sessions(kb, OWNER)
    elif operation == "replay":
        cold_module._append_private_journal(kb, OWNER, REPORT, NOW)
        replay_private_deletion_journal(kb, OWNER)
    else:
        purge_deleted_report(kb, OWNER, REPORT)
    with kb.connection(OWNER) as db:
        assert all(
            secret.encode() not in bytes(r[0])
            for r in db.execute("SELECT block FROM kb_nodes_fts_data")
        )
    assert not kb.search_kb_nodes(OWNER, secret) and kb.verify_fts_integrity(OWNER)


def test_delete_note_cross_resolves_both_identifiers(kb):
    source(kb)
    first = note(kb)
    second = note(kb, external_note_id="another")
    for supplied in [str(uuid4()), second["note_id"]]:
        with pytest.raises(VersionConflictError):
            kb.delete_highlight_note(
                OWNER, supplied, source_app="reader", external_note_id="external-1", version=2
            )
    with kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT count(*) FROM highlight_notes WHERE deleted_at IS NULL").fetchone()[
                0
            ]
            == 2
        )
    assert kb.search_kb_nodes(OWNER, "notesecret")
    assert (
        kb.delete_highlight_note(
            OWNER, first["note_id"], source_app="reader", external_note_id="external-1", version=2
        )["result_code"]
        == "deleted"
    )


def test_two_independent_pools_concurrently_initialize_same_new_db(tmp_path, monkeypatch):
    pools = [UserKBConnectionPool(tmp_path), UserKBConnectionPool(tmp_path)]
    barrier = threading.Barrier(2)
    connect = sqlite3.connect

    class SimultaneousInitialization(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if sql == "BEGIN IMMEDIATE":
                # Both pools must reach schema initialization after releasing
                # the descriptor mutex; neither may initialize ahead of the other.
                barrier.wait(timeout=10)
            return super().execute(sql, *args, **kwargs)

    def simultaneous(*args, **kwargs):
        return connect(*args, factory=SimultaneousInitialization, **kwargs)

    monkeypatch.setattr(kb_module.sqlite3, "connect", simultaneous)

    def opened(pool):
        with pool.acquire(OWNER) as db:
            return tuple(
                db.execute(
                    "SELECT singleton,owner_user_id,schema_version FROM agent_kb_meta"
                ).fetchone()
            )

    try:
        with ThreadPoolExecutor(max_workers=2) as threads:
            assert list(threads.map(opened, pools)) == [(1, OWNER, 1)] * 2
    finally:
        for pool in pools:
            pool.close_all()


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_existing_loose_private_sidecar_is_never_chmodded(tmp_path, suffix):
    pool = UserKBConnectionPool(tmp_path)
    with pool.acquire(OWNER):
        pass
    pool.close_all()
    sidecar = tmp_path / "private-agents" / OWNER / ("agent_kb.sqlite3" + suffix)
    sidecar.write_bytes(b"preexisting")
    sidecar.chmod(0o644)
    other = UserKBConnectionPool(tmp_path)
    try:
        with pytest.raises(ValueError, match="0600"):
            with other.acquire(OWNER):
                pass
        assert stat.S_IMODE(sidecar.stat().st_mode) == 0o644
        assert sidecar.read_bytes() == b"preexisting"
    finally:
        other.close_all()


def test_report_summary_budget_is_cumulative_at_ingest_and_cleanup(kb):
    source(kb, readable_until=NOW + 1)
    for name in ("a", "b"):
        kb.upsert_kb_node(
            OWNER, name, REPORT, retention_class="user_summary", body=name * 600, source_version=1
        )
    with pytest.raises(ValueError, match="summary budget"):
        kb.upsert_kb_node(
            OWNER, "c", REPORT, retention_class="user_summary", body="overflow", source_version=1
        )
    with pytest.raises(ValueError, match="summary budget"):
        kb.upsert_kb_node(
            OWNER, "a", REPORT, retention_class="user_summary", body="a" * 601, source_version=1
        )
    kb.upsert_kb_source(OWNER, "alias", source_type="note")
    with pytest.raises(ValueError, match="summary budget"):
        kb.upsert_kb_node(
            OWNER,
            "alias-summary",
            "alias",
            source_refs=[REPORT],
            retention_class="user_summary",
            body="overflow",
            source_version=1,
        )
    with kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE kb_nodes SET body=body||?,search_text=search_text||? WHERE node_id='b'",
            ("legacyoversummary" * 100, " legacyoversummary"),
        )
    sweep_expired_reports(kb, OWNER, now=NOW + 1)
    with kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT sum(length(body)+length(title)) FROM kb_nodes WHERE retention_class='user_summary'"
            ).fetchone()[0]
            <= 1200
        )
        assert all(
            b"legacyoversummary" not in bytes(r[0])
            for r in db.execute("SELECT block FROM kb_nodes_fts_data")
        )
    assert kb.verify_fts_integrity(OWNER)


def test_true_33_user_concurrent_pool_saturation(tmp_path):
    pool = UserKBConnectionPool(tmp_path, acquire_timeout=0.1)
    owners = [str(uuid4()) for _ in range(33)]
    ready, release = threading.Barrier(33), threading.Event()

    def hold(owner):
        with pool.acquire(owner):
            ready.wait(timeout=30)
            assert release.wait(30)

    try:
        with ThreadPoolExecutor(max_workers=33) as threads:
            futures = [threads.submit(hold, owner) for owner in owners[:32]]
            try:
                ready.wait(timeout=30)
                assert pool.stats()["open_count"] == pool.stats()["in_use_count"] == 32
                with pytest.raises(ConnectionPoolExhaustedError):
                    with pool.acquire(owners[32]):
                        pass
            finally:
                release.set()
            for future in futures:
                future.result(timeout=10)
        with pool.acquire(owners[32]):
            assert pool.stats()["open_count"] == 32
    finally:
        pool.close_all()


@pytest.mark.parametrize(
    "provenance", ["session", "message", "memory", "node", "notepad", "tool", "event", "turn"]
)
def test_deleted_report_session_titles_cannot_reappear_in_cold_or_l1(kb, provenance):
    old = NOW - 181 * 86400
    source(kb, now=old)
    session = kb.create_session(
        OWNER, title="taintedtitlesecret", summary="taintedsummarysecret", now=old
    )
    turn = kb.create_turn(OWNER, session, state="completed", now=old)
    message = kb.append_message(OWNER, session, "taintedmessagesecret", turn_id=turn, now=old)
    memory = kb.propose_memory(OWNER, session, "taintedmemorysecret", now=old)
    kb.upsert_kb_node(
        OWNER,
        "taintednode",
        REPORT,
        session_id=session,
        body="taintednodesecret",
        now=old,
        source_version=1,
    )
    with kb.transaction(OWNER) as db:
        db.execute("DELETE FROM agent_source_refs")
        db.execute(
            "INSERT INTO agent_tool_calls VALUES('tool',?,'read','{}',?,'[]',?)",
            (turn, json.dumps({"text": "taintedtoolsecret"}), old),
        )
        db.execute(
            "INSERT INTO agent_turn_events VALUES(?,1,'message.delta',?,'[]',?)",
            (turn, json.dumps({"text": "taintedeventsecret"}), old),
        )
        targets = dict(
            session=session,
            message=message,
            memory=memory,
            node="taintednode",
            notepad=session,
            tool="tool",
            event=turn + ":1",
            turn=turn,
        )
        if provenance == "notepad":
            db.execute(
                "UPDATE agent_sessions SET notepad_json=? WHERE session_id=?",
                (json.dumps({"report": REPORT, "text": "taintednotepadsecret"}), session),
            )
        else:
            db.execute(
                "INSERT INTO agent_source_refs VALUES(?,?,?)",
                (REPORT, provenance, targets[provenance]),
            )
        # Remove the node's primary provenance except in its dedicated case.
        if provenance != "node":
            db.execute("DELETE FROM kb_nodes")
    purge_deleted_report(kb, OWNER, REPORT)
    with kb.connection(OWNER) as db:
        assert tuple(
            db.execute(
                "SELECT title,summary,notepad_json FROM agent_sessions WHERE session_id=?",
                (session,),
            ).fetchone()
        ) == ("", "", "{}")
        assert db.execute(
            "SELECT 1 FROM agent_source_refs WHERE source_id=? AND target_type='session' AND target_id=?",
            (REPORT, session),
        ).fetchone()
    assert archive_inactive_sessions(kb, OWNER) == 1
    raw = gzip.decompress(cold_path(kb, session).read_bytes()).decode()
    assert "tainted" not in raw
    assert not kb.search_kb_nodes(OWNER, "taintedtitlesecret")
    with kb.connection(OWNER) as db:
        assert not db.execute("SELECT 1 FROM kb_nodes WHERE kind='session_summary'").fetchone()
    assert kb.verify_fts_integrity(OWNER)


def test_cold_directory_creation_and_publication_are_fsynced_before_db_pointer(kb, monkeypatch):
    events = []
    mkdir, fsync, replace = os.mkdir, os.fsync, os.replace

    def made(name, mode=0o777, *, dir_fd=None):
        result = mkdir(name, mode, dir_fd=dir_fd)
        if dir_fd is not None:
            events.append(("mkdir", name, os.readlink(f"/proc/self/fd/{dir_fd}")))
        return result

    def synced(fd):
        events.append(("fsync", os.readlink(f"/proc/self/fd/{fd}")))
        return fsync(fd)

    def replaced(src, dst, **kwargs):
        result = replace(src, dst, **kwargs)
        events.append(("replace", dst, os.readlink(f"/proc/self/fd/{kwargs['dst_dir_fd']}")))
        return result

    monkeypatch.setattr(kb_module.os, "mkdir", made)
    monkeypatch.setattr(kb_module.os, "fsync", synced)
    monkeypatch.setattr(cold_module.os, "replace", replaced)
    session = prepare_archive(kb)
    with kb.connection(OWNER) as db:
        db.set_trace_callback(lambda sql: events.append(("sql", sql)))
    archive_inactive_sessions(kb, OWNER)
    purge_deleted_report(kb, OWNER, REPORT)
    with kb.connection(OWNER) as db:
        db.set_trace_callback(None)
    names = {e[1] for e in events if e[0] == "mkdir"}
    assert {"private-agents", OWNER, "cold", "sessions", ".rewrite-intents"} <= names
    assert any(e[0] == "mkdir" and e[1].startswith("2027-") for e in events)
    for i, event in enumerate(events):
        if event[0] == "mkdir":
            assert events[i + 1] == ("fsync", event[2])
        if event[0] == "replace" and event[1].endswith(".jsonl.gz"):
            assert events[i + 1] == ("fsync", event[2])
            next_update = next(
                j
                for j in range(i + 1, len(events))
                if events[j][0] == "sql" and "UPDATE agent_sessions SET cold_" in events[j][1]
            )
            assert i + 1 < next_update
            assert any(e[0] == "fsync" and e[1].endswith(".tmp") for e in events[:i])
    assert "coldexcerptsecret" not in gzip.decompress(cold_path(kb, session).read_bytes()).decode()


@pytest.mark.parametrize("point", ["before_replace", "after_replace", "tampered"])
def test_durable_cold_rewrite_intent_recovers_or_rejects_tampering(kb, monkeypatch, point):
    session = prepare_archive(kb)
    archive_inactive_sessions(kb, OWNER)
    path = cold_path(kb, session)
    old_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    replace = os.replace

    def interrupted(src, dst, **kwargs):
        archive = str(dst).endswith(".jsonl.gz")
        if archive and point == "before_replace":
            raise RuntimeError("simulated process death")
        result = replace(src, dst, **kwargs)
        if archive:
            os.fsync(kwargs["dst_dir_fd"])
            raise RuntimeError("simulated process death")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(cold_module.os, "replace", interrupted)
        with pytest.raises(RuntimeError, match="simulated process death"):
            purge_deleted_report(kb, OWNER, REPORT)
    intent_path = path.parents[2] / ".rewrite-intents" / (session + ".json")
    intent = json.loads(intent_path.read_text())
    assert intent["old_sha256"] == old_hash
    # Inspect the crash state without invoking the new mandatory read gate.
    with closing(
        sqlite3.connect(kb.data_dir / "private-agents" / OWNER / "agent_kb.sqlite3")
    ) as db:
        assert (
            db.execute(
                "SELECT cold_sha256 FROM agent_sessions WHERE session_id=?", (session,)
            ).fetchone()[0]
            == old_hash
        )
    if point == "tampered":
        path.write_bytes(b"third-unrecognized-hash")
        with pytest.raises(RevocationReplayError, match="replay_failed"):
            replay_private_deletion_journal(kb, OWNER)
        with pytest.raises(RevocationReplayError):
            load_cold_session(kb, OWNER, session)
        assert intent_path.exists()
    else:
        assert replay_private_deletion_journal(kb, OWNER) == 1
        assert not intent_path.exists()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == intent["new_sha256"]
        assert "coldexcerptsecret" not in json.dumps(load_cold_session(kb, OWNER, session))
        assert "coldexcerptsecret" not in gzip.decompress(path.read_bytes()).decode()


def test_report_key_alias_cannot_bypass_identity_budget_or_deletion(kb):
    key = "report:" + REPORT
    kb.upsert_kb_source(OWNER, REPORT, source_key=key, readable_until=NOW + 1)
    with pytest.raises(VersionConflictError):
        kb.upsert_kb_source(OWNER, REPORT, source_key="another-key", readable_until=NOW + 1)
    kb.upsert_kb_node(
        OWNER, "alias-excerpt", source_key=key, source_version="1", body="aliasexcerptsecret"
    )
    session = kb.create_session(
        OWNER, title="aliastitlesecret", summary="aliassummarysecret", now=NOW - 181 * 86400
    )
    with kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_sessions SET notepad_json=? WHERE session_id=?",
            (json.dumps({"report_id": REPORT}), session),
        )
    assert apply_report_cold_archive(kb, OWNER, REPORT, now=NOW + 1)
    purge_deleted_report(kb, OWNER, REPORT)
    with pytest.raises(SourceDeletedError):
        kb.upsert_kb_source(OWNER, REPORT, source_key="yet-another-key", readable_until=NOW + 100)
    with kb.connection(OWNER) as db:
        assert tuple(
            db.execute(
                "SELECT title,summary FROM agent_sessions WHERE session_id=?", (session,)
            ).fetchone()
        ) == ("", "")
    assert archive_inactive_sessions(kb, OWNER) == 1
    assert "alias" not in gzip.decompress(cold_path(kb, session).read_bytes()).decode()
    assert replay_private_deletion_journal(kb, OWNER) == 1
    assert not kb.search_kb_nodes(OWNER, "aliasexcerptsecret")


def test_summary_budget_counts_text_after_embedded_nul(kb):
    source(kb)
    kb.upsert_kb_node(
        OWNER,
        "nul-summary",
        REPORT,
        retention_class="user_summary",
        body="\x00" + "私" * 1199,
        source_version=1,
    )
    with pytest.raises(ValueError, match="summary budget"):
        kb.upsert_kb_node(
            OWNER,
            "overflow-summary",
            REPORT,
            retention_class="user_summary",
            body="overflow",
            source_version=1,
        )


def test_epoch_floor_after_restoring_older_backup(control, tmp_path):
    store, _ = control
    token = store.create_v4_session(OWNER)
    backup = tmp_path / "control-backup.sqlite3"
    with store.connection() as db, closing(sqlite3.connect(backup)) as destination:
        db.backup(destination)
    floor = store.bump_authz_version(OWNER)
    restored = ControlPlaneStore(backup, clock=lambda: NOW)
    restored.reconcile_authz_version_floor(OWNER, floor)
    with pytest.raises(ControlStoreError, match="authz_stale"):
        restored.verify_session_authz(token)


def _posix_record_lock(fd):
    import fcntl
    import struct

    # Linux struct flock: test byte is outside SQLite's DB and SHM lock ranges.
    fcntl.fcntl(fd, fcntl.F_SETLK, struct.pack("hhqqi4x", fcntl.F_WRLCK, os.SEEK_SET, 4096, 1, 0))


def _probe_parent_record_lock(path, *, held):
    import subprocess
    import sys

    child = r"""
import errno, fcntl, os, struct, sys
fd = os.open(sys.argv[1], os.O_RDWR)
lock = struct.pack('hhqqi4x', fcntl.F_WRLCK, os.SEEK_SET, 4096, 1, 0)
found = struct.unpack('hhqqi4x', fcntl.fcntl(fd, fcntl.F_GETLK, lock))
held = sys.argv[2] == 'True'
assert (found[0] != fcntl.F_UNLCK) == held, found
if held:
    assert found[4] == int(sys.argv[3]), found
try:
    fcntl.fcntl(fd, fcntl.F_SETLK, lock)
except OSError as exc:
    assert held and exc.errno in (errno.EAGAIN, errno.EACCES), exc
else:
    assert not held, 'parent POSIX lock was released'
os.close(fd)
"""
    result = subprocess.run(
        [sys.executable, "-c", child, str(path), str(held), str(os.getpid())],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_first_create_closes_descriptor_before_second_pool_opens_and_locks(tmp_path, monkeypatch):
    pools = [UserKBConnectionPool(tmp_path), UserKBConnectionPool(tmp_path)]
    path = tmp_path / "private-agents" / OWNER / "agent_kb.sqlite3"
    descriptor_lock = kb_module._SQLITE_DESCRIPTOR_LOCK
    original_open, original_close = os.open, os.close
    connect, check_inode = sqlite3.connect, kb_module._check_kb_inode
    creation_paused, finish_creation = threading.Event(), threading.Event()
    second_attempted, second_opened = threading.Event(), threading.Event()
    creation_closed = threading.Event()
    worker = threading.local()
    creation_fd = None
    second_acquired, ordering = [], []

    class ObservedDescriptorLock:
        def __enter__(self):
            if getattr(worker, "second", False):
                # A failed nonblocking acquisition proves the second pool is
                # blocked on the real shared mutex while the creation fd is live.
                acquired = descriptor_lock.acquire(blocking=False)
                second_acquired.append(acquired)
                second_attempted.set()
                if acquired:
                    return self
            descriptor_lock.acquire()
            return self

        def __exit__(self, *exc):
            descriptor_lock.release()

    def track_creation(name, flags, *args, **kwargs):
        nonlocal creation_fd
        fd = original_open(name, flags, *args, **kwargs)
        if name == "agent_kb.sqlite3" and flags & os.O_CREAT and flags & os.O_EXCL:
            assert flags & os.O_NOFOLLOW
            creation_fd = fd
            ordering.append("created")
        return fd

    def pause_before_close(fd):
        if fd == creation_fd and not creation_closed.is_set():
            creation_paused.set()
            try:
                assert finish_creation.wait(10)
            finally:
                original_close(fd)
                ordering.append("creation_closed")
                creation_closed.set()
        else:
            original_close(fd)

    def track_connect(*args, **kwargs):
        if getattr(worker, "second", False):
            ordering.append("second_opened")
            second_opened.set()
        return connect(*args, **kwargs)

    def lock_second_descriptor(directory, identity, previous_fds=None, **kwargs):
        fd = check_inode(directory, identity, previous_fds, **kwargs)
        if getattr(worker, "second", False) and previous_fds is not None:
            _posix_record_lock(fd)
            ordering.append("second_locked")
        return fd

    def opened(pool, *, second=False):
        worker.second = second
        with pool.acquire(OWNER) as db:
            return db.execute("SELECT owner_user_id FROM agent_kb_meta").fetchone()[0]

    monkeypatch.setattr(kb_module, "_SQLITE_DESCRIPTOR_LOCK", ObservedDescriptorLock())
    monkeypatch.setattr(os, "open", track_creation)
    monkeypatch.setattr(os, "close", pause_before_close)
    monkeypatch.setattr(kb_module.sqlite3, "connect", track_connect)
    monkeypatch.setattr(kb_module, "_check_kb_inode", lock_second_descriptor)
    try:
        with ThreadPoolExecutor(max_workers=2) as threads:
            first = threads.submit(opened, pools[0])
            try:
                assert creation_paused.wait(10)
                second = threads.submit(opened, pools[1], second=True)
                assert second_attempted.wait(10)
                assert second_acquired == [False]
                assert not second_opened.is_set()
                assert not creation_closed.is_set()
            finally:
                finish_creation.set()
            assert first.result(timeout=20) == second.result(timeout=20) == OWNER
        assert ordering == ["created", "creation_closed", "second_opened", "second_locked"]
        _probe_parent_record_lock(path, held=True)
    finally:
        for pool in pools:
            pool.close_all()
    _probe_parent_record_lock(path, held=False)


@pytest.mark.parametrize("operation", ["verify", "migrate", "upgrade", "store"])
@pytest.mark.parametrize("proc_fd", [True, False], ids=["proc", "no-proc"])
def test_control_operations_preserve_real_posix_record_locks(
    tmp_path, operation, proc_fd, monkeypatch
):
    monkeypatch.setattr(control_module, "_proc_fd_available", lambda: proc_fd)
    path = tmp_path / "workbench.sqlite3"
    baseline(path)
    if operation != "upgrade":
        migrate_control_plane_to_v4(path)
    with closing(sqlite3.connect(path)) as anchor:
        anchor.execute("PRAGMA journal_mode=WAL")
        anchor.execute("BEGIN")
        anchor.execute("SELECT * FROM wb_auth_schema").fetchall()
        fd = os.open(path, os.O_RDWR)
        try:
            _posix_record_lock(fd)
            _probe_parent_record_lock(path, held=True)
            if operation == "verify":
                verify_control_plane_v4(path)
            elif operation in {"migrate", "upgrade"}:
                migrate_control_plane_to_v4(path)
            else:
                with ControlPlaneStore(path).connection() as db:
                    assert db.execute("SELECT count(*) FROM wb_auth_members").fetchone()[0]
            _probe_parent_record_lock(path, held=True)
        finally:
            os.close(fd)
        _probe_parent_record_lock(path, held=False)


@pytest.mark.parametrize("suffix", ["", "-shm", "-wal"])
@pytest.mark.parametrize("proc_fd", [True, False], ids=["proc", "no-proc"])
def test_private_checkout_and_new_pool_preserve_real_posix_record_locks(
    kb, suffix, proc_fd, monkeypatch
):
    monkeypatch.setattr(kb_module, "_proc_fd_available", lambda: proc_fd)
    path = kb.data_dir / "private-agents" / OWNER / ("agent_kb.sqlite3" + suffix)
    other = UserKBStore(kb.data_dir)
    with kb.connection(OWNER) as anchor:
        anchor.execute("BEGIN")
        anchor.execute("SELECT * FROM agent_kb_meta").fetchall()
        fd = os.open(path, os.O_RDWR)
        try:
            _posix_record_lock(fd)
            _probe_parent_record_lock(path, held=True)
            with kb.connection(OWNER):
                _probe_parent_record_lock(path, held=True)
            with other.connection(OWNER):
                _probe_parent_record_lock(path, held=True)
            if suffix != "-wal":
                # SQLite uses record locks on DB/SHM, and retains their fds while
                # another connection holds a read transaction. WAL has no such locks.
                other.pool.close_all()
                _probe_parent_record_lock(path, held=True)
        finally:
            other.pool.close_all()
            os.close(fd)
            anchor.rollback()
        _probe_parent_record_lock(path, held=False)


@pytest.mark.parametrize(
    "table,fragment",
    [
        ("wb_research_reports", " CHECK(visibility_days=30)"),
        ("wb_research_artifacts", " REFERENCES wb_research_reports(report_id) ON DELETE RESTRICT"),
        ("wb_research_deliveries", " UNIQUE"),
        (
            "wb_research_jobs",
            ", FOREIGN KEY(study_id,owner_user_id) REFERENCES wb_research_studies(id,owner_user_id) ON DELETE CASCADE",
        ),
    ]
    + WORKSPACE_CONSTRAINTS,
)
def test_full_baseline_constraints_verified(control, tmp_path, monkeypatch, table, fragment):
    store, _ = control
    with store.connection() as db:
        statements = list(db.iterdump())
    damaged = tmp_path / "damaged-baseline.sqlite3"
    changed = False
    with closing(sqlite3.connect(damaged)) as db:
        for sql in statements:
            if sql.startswith((f"CREATE TABLE {table} ", f'CREATE TABLE "{table}" ')):
                sql = remove_schema_fragment(sql, fragment)
                changed = True
            db.execute(sql)
    assert changed
    assert_readonly_rejection(damaged, monkeypatch, match="missing", v4=True)


@pytest.mark.parametrize(
    "index",
    [
        "wb_reports_archive_due",
        "wb_reports_owner_study",
        "wb_reports_time",
        "wb_reports_study_delete",
        "wb_reports_owner_time",
        "wb_reports_owner_expiry",
        "wb_research_delivery_due",
        "wb_research_delivery_finalized",
        "wb_research_owner",
        "wb_research_study_expiry",
        "wb_research_job_study_status",
        "wb_artifact_ops_due",
        "wb_artifact_ops_unfinished",
        "wb_auth_session_user",
        "wb_auth_audit_created_event",
        "wb_auth_audit_action_created",
    ]
    + WORKSPACE_INDEXES,
)
def test_all_baseline_named_indexes_are_required(control, index):
    store, _ = control
    with store.transaction() as db:
        db.execute(f'DROP INDEX "{index}"')
    with pytest.raises(ControlSchemaError):
        verify_control_plane_v4(store.database_path)


@pytest.mark.parametrize("style", ["positional", "source_id", "source_key"])
def test_all_source_argument_forms_require_node_version(kb, style):
    source(kb, source_version="v2")
    args = (REPORT,) if style == "positional" else ()
    kwargs = {} if args else {style: REPORT}
    for extra in (
        {},
        {"source_version": "v1"},
        {"source_version": "v2", "expected_source_version": "v1"},
        {"source_version": "v2", "expected_kb_generation": 0},
    ):
        with pytest.raises(VersionConflictError):
            kb.upsert_kb_node(OWNER, "positionghost", *args, **kwargs, **extra)
    kb.upsert_kb_node(OWNER, "positionghost", *args, **kwargs, source_version="v2", body="current")
    purge_deleted_report(kb, OWNER, REPORT)
    with pytest.raises(SourceDeletedError):
        kb.upsert_kb_node(OWNER, "positionghost", *args, **kwargs, source_version="v2")


@pytest.mark.parametrize(
    "old,new", [("revision-a", "revision-b"), ("revision-a", "2"), ("2", "revision-b")]
)
def test_opaque_source_version_changes_require_explicit_cas(kb, old, new):
    source(kb, source_version=old)
    source(kb, source_version=old)  # Same-version idempotence.
    for version, expected in [(new, None), (new, "wrong"), (old, "wrong")]:
        with pytest.raises(VersionConflictError):
            source(kb, source_version=version, expected_source_version=expected)
    source(kb, source_version=new, expected_source_version=old)
    with kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT source_version FROM kb_sources WHERE source_key=?", (REPORT,)
            ).fetchone()[0]
            == new
        )


@pytest.mark.parametrize("tombstone", [True, False])
def test_memory_node_identity_cannot_resurrect_under_original_report(kb, tombstone):
    source(kb)
    session = kb.create_session(OWNER)
    memory = kb.propose_memory(OWNER, session, "withdrawnsecret", source_ids=[REPORT])
    kb.confirm_memory(OWNER, memory)
    kb.undo_memory(OWNER, memory)
    if not tombstone:
        with kb.transaction(OWNER) as db:
            db.execute("DELETE FROM kb_tombstones WHERE source_type='memory'")
    for identity, kind in [("memory:" + memory, "chunk"), (memory, "memory_atom")]:
        with pytest.raises(SourceDeletedError):
            kb.upsert_kb_node(
                OWNER, identity, REPORT, source_version=1, kind=kind, body="withdrawnsecret"
            )
    assert not kb.search_kb_nodes(OWNER, "withdrawnsecret")


def test_node_cannot_change_source_or_reuse_deleted_note_identity(kb):
    source(kb)
    source(kb, "other-report")
    kb.upsert_kb_node(OWNER, "stable-node", REPORT, source_version=1)
    with pytest.raises(VersionConflictError):
        kb.upsert_kb_node(OWNER, "stable-node", "other-report", source_version=1)
    created = note(kb)
    kb.delete_highlight_note(OWNER, created["note_id"], version=2)
    for node_id in ["note:" + created["note_id"], "note:" + created["note_id"] + ":highlight"]:
        with pytest.raises(SourceDeletedError):
            kb.upsert_kb_node(OWNER, node_id, "other-report", source_version=1)


def _derived_chain(kb, *, now=NOW, cutoff=NOW + 100):
    source(kb, readable_until=cutoff, now=now)
    kb.upsert_kb_source(OWNER, "derived", source_type="session", source_refs=[REPORT], now=now)
    kb.upsert_kb_source(
        OWNER, "twice-derived", source_type="note", source_refs=["derived"], now=now
    )


def test_source_lineage_is_persisted_transitive_and_cannot_be_laundered(kb):
    _derived_chain(kb)
    for key in ["derived", "twice-derived"]:
        kb.upsert_kb_node(
            OWNER, key + ":node", key, source_version=1, body="zzderivedprivatesecret"
        )
    with kb.connection(OWNER) as db:
        assert db.execute(
            "SELECT 1 FROM agent_source_refs WHERE source_id=? AND target_type='source' AND target_id='derived'",
            (REPORT,),
        ).fetchone()
        # Simulate denial before the cleaner runs.
        db.execute("INSERT INTO kb_tombstones VALUES('report',?,1,1,?)", (REPORT, NOW))
    assert not kb.search_kb_nodes(OWNER, "zzderivedprivatesecret")
    with pytest.raises(SourceDeletedError):
        kb.upsert_kb_source(
            OWNER, "derived", source_type="session", source_version=2, source_refs=[]
        )
    purge_deleted_report(kb, OWNER, REPORT)
    with kb.connection(OWNER) as db:
        for key in ["derived", "twice-derived"]:
            assert (
                db.execute("SELECT state FROM kb_sources WHERE source_key=?", (key,)).fetchone()[0]
                == "deleted"
            )
            assert db.execute(
                "SELECT 1 FROM kb_tombstones WHERE source_id=? AND permanently_blocked=1", (key,)
            ).fetchone()
        assert db.execute("SELECT count(*) FROM kb_nodes").fetchone()[0] == 0
        assert all(
            b"zzderivedprivatesecret" not in bytes(r[0])
            for r in db.execute("SELECT block FROM kb_nodes_fts_data")
        )
    assert fts_count(kb, "zzderivedprivatesecret") == 0
    assert kb.verify_fts_integrity(OWNER)


def test_transitive_source_summaries_share_budget_and_expiry_cleanup(kb):
    _derived_chain(kb, cutoff=NOW + 1)
    for key in [REPORT, "derived", "twice-derived"]:
        kb.upsert_kb_node(
            OWNER,
            key + ":summary",
            key,
            source_version=1,
            retention_class="user_summary",
            body="s" * 400,
        )
        kb.upsert_kb_node(
            OWNER, key + ":excerpt", key, source_version=1, body="zztransitiveexcerpt"
        )
    with pytest.raises(ValueError, match="budget"):
        kb.upsert_kb_node(
            OWNER,
            "overflow",
            "twice-derived",
            source_version=1,
            retention_class="user_summary",
            body="x",
        )
    # Omitting source_refs on update must preserve inherited expiry.
    kb.upsert_kb_source(OWNER, "derived", source_type="session", source_version=2, source_refs=[])
    assert not kb.search_kb_nodes(OWNER, "zztransitiveexcerpt", now=NOW + 1)
    assert all(row["source_archived"] for row in kb.search_kb_nodes(OWNER, "s" * 400, now=NOW + 1))
    with pytest.raises(SourceArchivedError):
        kb.upsert_kb_node(
            OWNER, "late-derived", "twice-derived", source_version=1, body="excerpt", now=NOW + 1
        )
    # Simulate an older producer exceeding the combined budget, including titles.
    with kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE kb_nodes SET title='title',body=? WHERE retention_class='user_summary'",
            ("s" * 700,),
        )
    assert sweep_expired_reports(kb, OWNER, now=NOW + 1) == 1
    with kb.connection(OWNER) as db:
        assert kb_module._summary_chars(db, REPORT) <= 1200
        assert not db.execute(
            "SELECT 1 FROM kb_nodes WHERE retention_class='source_excerpt'"
        ).fetchone()
        assert all(
            b"zztransitiveexcerpt" not in bytes(r[0])
            for r in db.execute("SELECT block FROM kb_nodes_fts_data")
        )


@pytest.mark.parametrize("value", ["9e999", "-9e999", "0", "-1", "'invalid'", "NULL"])
def test_corrupt_cutoffs_fail_closed_in_search_cold_load_and_cleanup(kb, value):
    session = prepare_archive(kb)
    note(kb)
    archive_inactive_sessions(kb, OWNER)
    with kb.connection(OWNER) as db:
        if value != "NULL":
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(
                    f"UPDATE kb_sources SET readable_until={value} WHERE source_key=?", (REPORT,)
                )
        db.execute("PRAGMA ignore_check_constraints=ON")
        db.execute(f"UPDATE kb_sources SET readable_until={value} WHERE source_key=?", (REPORT,))
        db.execute("PRAGMA ignore_check_constraints=OFF")
    try:
        assert not kb.search_kb_nodes(OWNER, "excerptsecret")
        assert "coldexcerptsecret" not in json.dumps(load_cold_session(kb, OWNER, session))
        with pytest.raises(SourceArchivedError):
            kb.upsert_kb_node(OWNER, "corrupt-cutoff", REPORT, source_version=1, body="excerpt")
        with pytest.raises(SourceArchivedError):
            note(kb, 2)
        assert sweep_expired_reports(kb, OWNER) == 1
        assert not fts_count(kb, "excerptsecret")
        assert (
            "coldexcerptsecret" not in gzip.decompress(cold_path(kb, session).read_bytes()).decode()
        )
    finally:
        with kb.connection(OWNER) as db:
            db.execute("PRAGMA ignore_check_constraints=OFF")


@pytest.mark.parametrize("fsync_fails", [False, True])
def test_recovery_syncs_already_replaced_archive_before_commit_and_intent_unlink(
    kb, monkeypatch, fsync_fails
):
    session = prepare_archive(kb)
    archive_inactive_sessions(kb, OWNER)
    path = cold_path(kb, session)
    replace = os.replace

    def crash_after_rename(src, dst, **kwargs):
        result = replace(src, dst, **kwargs)
        if str(dst).endswith(".jsonl.gz"):
            raise RuntimeError("crash before directory fsync")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(cold_module.os, "replace", crash_after_rename)
        with pytest.raises(RuntimeError, match="crash"):
            purge_deleted_report(kb, OWNER, REPORT)
    intent_path = path.parents[2] / ".rewrite-intents" / (session + ".json")
    intent = json.loads(intent_path.read_text())
    assert hashlib.sha256(path.read_bytes()).hexdigest() == intent["new_sha256"]
    events = []
    fsync, unlink = os.fsync, os.unlink

    def synced(fd):
        target = os.readlink(f"/proc/self/fd/{fd}")
        events.append(("fsync", target))
        if fsync_fails and target == str(path.parent):
            raise OSError("directory sync failed")
        return fsync(fd)

    def unlinked(name, **kwargs):
        events.append(("unlink", name))
        return unlink(name, **kwargs)

    # A failed gate evicts its connection; observe the next connection from open.
    connect = kb_module.sqlite3.connect

    def observed_connect(*args, **kwargs):
        db = connect(*args, **kwargs)
        if str(args[0]).endswith("agent_kb.sqlite3"):
            db.set_trace_callback(lambda sql: events.append(("sql", sql)))
        return db

    with monkeypatch.context() as patch:
        patch.setattr(kb_module.sqlite3, "connect", observed_connect)
        patch.setattr(cold_module.os, "fsync", synced)
        patch.setattr(cold_module.os, "unlink", unlinked)
        if fsync_fails:
            with pytest.raises(RevocationReplayError, match="replay_failed"):
                load_cold_session(kb, OWNER, session)
        else:
            load_cold_session(kb, OWNER, session)
    if OWNER in kb.pool._entries:
        kb.pool._entries[OWNER].connection.set_trace_callback(None)
    with closing(
        sqlite3.connect(kb.data_dir / "private-agents" / OWNER / "agent_kb.sqlite3")
    ) as inspection:
        digest = inspection.execute(
            "SELECT cold_sha256 FROM agent_sessions WHERE session_id=?", (session,)
        ).fetchone()[0]
    sync_index = events.index(("fsync", str(path.parent)))
    if fsync_fails:
        assert digest == intent["old_sha256"] and intent_path.exists()
        assert not any(
            e
            in {("unlink", session + ".json"), ("unlink", intent["staged_name"]), ("sql", "COMMIT")}
            for e in events
        )
    else:
        commit_index = events.index(("sql", "COMMIT"))
        unlink_index = events.index(("unlink", session + ".json"))
        assert sync_index < commit_index < unlink_index
        assert events[unlink_index + 1] == ("fsync", str(intent_path.parent))
        assert digest == intent["new_sha256"] and not intent_path.exists()


@pytest.mark.parametrize("used", [1190, 1200])
def test_full_or_partial_summary_budget_never_blocks_cold_session_routing(kb, used):
    at = NOW - 181 * 86400
    _derived_chain(kb, now=at)
    kb.upsert_kb_node(
        OWNER,
        "existing-summary",
        "twice-derived",
        source_version=1,
        retention_class="user_summary",
        body="x" * used,
        now=at,
    )
    session = kb.create_session(
        OWNER,
        title="reportderivedtitle",
        summary="reportderivedsummary",
        source_ids=["derived"],
        now=at,
    )
    kb.append_message(OWNER, session, "reportexcerptsecret", source_ids=["derived"], now=at)
    assert archive_inactive_sessions(kb, OWNER) == 1
    with kb.connection(OWNER) as db:
        node = db.execute(
            "SELECT * FROM kb_nodes WHERE session_id=? AND kind='session_summary'", (session,)
        ).fetchone()
        assert node is not None
        assert kb_module._summary_chars(db, REPORT) <= 1200
        if used == 1200:
            assert node["retention_class"] == "metadata" and node["body"] == ""
            assert node["title"] == "session:" + session
            assert "reportderived" not in node["search_text"]
        else:
            assert len(node["title"]) + len(node["body"]) <= 1200 - used
    assert "reportexcerptsecret" in json.dumps(load_cold_session(kb, OWNER, session))
    purge_deleted_report(kb, OWNER, REPORT)
    assert "reportexcerptsecret" not in json.dumps(load_cold_session(kb, OWNER, session))
    with kb.connection(OWNER) as db:
        assert db.execute("SELECT count(*) FROM kb_nodes").fetchone()[0] == 0
    assert kb.verify_fts_integrity(OWNER)


@pytest.mark.parametrize("restore_name", [False, True])
def test_private_sqlite_inode_substitution_with_existing_connection_fails_closed(
    kb, tmp_path, monkeypatch, restore_name
):
    source(kb)
    path = kb.data_dir / "private-agents" / OWNER / "agent_kb.sqlite3"
    spare, held = tmp_path / "spare.sqlite3", tmp_path / "held.sqlite3"
    other = UserKBStore(kb.data_dir)
    connect = sqlite3.connect
    with kb.connection(OWNER) as anchor, closing(connect(spare)) as target:
        anchor.backup(target)
    spare.chmod(0o600)

    def substitute(*args, **kwargs):
        path.rename(held)
        spare.rename(path)
        db = connect(*args, **kwargs)
        db.execute("PRAGMA schema_version")
        if restore_name:
            path.rename(spare)
            held.rename(path)
        return db

    try:
        with monkeypatch.context() as patch:
            patch.setattr(kb_module.sqlite3, "connect", substitute)
            with pytest.raises(OwnerMismatchError):
                with other.connection(OWNER):
                    pass
    finally:
        if held.exists():
            path.rename(spare)
            held.rename(path)
        other.pool.close_all()


def test_validation_never_opens_existing_sqlite_files(control, kb, monkeypatch):
    store, _ = control
    source(kb)
    other = UserKBStore(kb.data_dir)
    original = os.open
    calls = []

    def guarded(path, flags, *args, **kwargs):
        name = os.path.basename(os.fspath(path))
        if name.startswith(("workbench.sqlite3", "agent_kb.sqlite3")):
            calls.append(name)
            pytest.fail("validation opened an existing SQLite inode")
        return original(path, flags, *args, **kwargs)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, "open", guarded)
            verify_control_plane_v4(store.database_path)
            migrate_control_plane_to_v4(store.database_path)
            with store.connection(), kb.connection(OWNER), other.connection(OWNER):
                pass
        assert calls == []
    finally:
        other.pool.close_all()


@pytest.mark.parametrize(
    "outcome",
    [errno.ENOENT, errno.ENOTDIR, errno.EACCES, errno.EIO, errno.ELOOP, "file", "directory"],
)
def test_proc_fd_probe_only_accepts_missing_fixed_directory(monkeypatch, outcome):
    calls = []

    def probe(path):
        calls.append(path)
        if isinstance(outcome, int):
            raise OSError(outcome, "injected proc probe failure")
        return SimpleNamespace(st_mode=stat.S_IFDIR if outcome == "directory" else stat.S_IFREG)

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", probe)
        if outcome in (errno.ENOENT, errno.ENOTDIR):
            assert control_module._proc_fd_available() is False
        elif outcome == "directory":
            assert control_module._proc_fd_available() is True
        elif outcome == "file":
            with pytest.raises(ControlSchemaError):
                control_module._proc_fd_available()
        else:
            with pytest.raises(OSError) as rejected:
                control_module._proc_fd_available()
            assert rejected.value.errno == outcome
    assert calls == ["/proc/self/fd"]


@pytest.mark.parametrize("damage", [None, "pinned_type", "named_type", "device", "inode"])
def test_verified_chain_rejects_wrong_type_or_identity(monkeypatch, damage):
    pinned = SimpleNamespace(st_mode=stat.S_IFDIR, st_dev=1, st_ino=2)
    named = SimpleNamespace(st_mode=stat.S_IFDIR, st_dev=1, st_ino=2)
    if damage == "pinned_type":
        pinned.st_mode = stat.S_IFREG
    elif damage == "named_type":
        named.st_mode = stat.S_IFLNK
    elif damage == "device":
        named.st_dev = 3
    elif damage == "inode":
        named.st_ino = 4
    monkeypatch.setattr(os, "fstat", lambda fd: pinned)

    def named_stat(path, *, follow_symlinks):
        assert follow_symlinks is False
        return named

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", named_stat)
        if damage is None:
            control_module._verify_directory_chain([(123, "verified")])
        else:
            with pytest.raises(ControlSchemaError, match="path changed"):
                control_module._verify_directory_chain([(123, "verified")])


@pytest.mark.parametrize("entries", [False, True])
def test_no_proc_watch_registration_checks_identity_after_add(monkeypatch, entries):
    watch = object.__new__(control_module._ControlPathWatch)
    watch._invalidated = False
    watch.fd, watch._watches, watch._entry_names, watch._entries = 123, set(), {}, set()
    calls = []
    pinned = SimpleNamespace(st_mode=stat.S_IFDIR, st_dev=1, st_ino=2)
    named = SimpleNamespace(st_mode=stat.S_IFDIR, st_dev=1, st_ino=2)

    def add(fd, name, mask):
        calls.append((fd, name, mask))
        named.st_ino = 3  # Replacement inside registration, after the fd was pinned.
        return 7

    watch._add = add
    monkeypatch.setattr(os, "fstat", lambda fd: pinned)
    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", lambda *a, **kw: named)
        with pytest.raises(ControlSchemaError, match="path changed"):
            watch.add(456, entries=entries, verified_path="/verified")
    assert calls[0][0:2] == (123, b"/verified")
    assert calls[0][2] & 0x02000000
    assert bool(calls[0][2] & 0x20000000) is entries


@pytest.fixture
def no_proc(monkeypatch):
    """Disable proc access while counting real Linux descriptors outside the shim."""
    if not hasattr(os, "O_PATH"):
        pytest.skip("Linux path watches required")
    control_module._control_path_watch.cache_clear()
    gc.collect()
    original_stat, original_listdir, original_readlink = os.stat, os.listdir, os.readlink
    before = len(original_listdir("/proc/self/fd"))

    def without_proc(function):
        def call(path, *args, **kwargs):
            if not isinstance(path, int) and os.fsdecode(path).startswith("/proc/self/fd"):
                raise FileNotFoundError(errno.ENOENT, "simulated chroot without proc")
            return function(path, *args, **kwargs)

        return call

    with monkeypatch.context() as patch:
        patch.setattr(control_module, "_proc_fd_available", lambda: False)
        patch.setattr(kb_module, "_proc_fd_available", lambda: False)
        patch.setattr(os, "stat", without_proc(original_stat))
        patch.setattr(os, "listdir", without_proc(original_listdir))
        patch.setattr(os, "readlink", without_proc(original_readlink))
        yield
    gc.collect()
    control_module._control_path_watch.cache_clear()
    gc.collect()
    assert len(original_listdir("/proc/self/fd")) == before
    assert None not in kb_module._REUSABLE_SQLITE_FDS


def test_no_proc_control_read_write_migrate_and_reopen(tmp_path, no_proc):
    path = tmp_path / "workbench.sqlite3"
    baseline(path)
    path.chmod(0o600)
    assert migrate_control_plane_to_v4(path).upgraded
    assert verify_control_plane_v4(path).workbench_schema_version == 4
    with control_module._open_control(path) as db:
        db.execute("INSERT INTO wb_runtime_meta VALUES('no_proc','yes')")
    with control_module._open_control(path, readonly=True) as db:
        assert db.execute("SELECT value FROM wb_runtime_meta WHERE key='no_proc'").fetchone() == (
            "yes",
        )
    assert not migrate_control_plane_to_v4(path).upgraded


def test_no_proc_shared_watch_survives_instance_exhaustion(tmp_path, no_proc, monkeypatch):
    path = tmp_path / "workbench.sqlite3"
    baseline(path)
    path.chmod(0o600)
    with control_module._open_control(path):
        pass
    watch = control_module._control_path_watch(os.getpid())
    descriptor = watch.fd

    def exhausted():
        raise AssertionError("a primed process must not initialize another inotify instance")

    monkeypatch.setattr(control_module, "_inotify_functions", exhausted)
    for _ in range(200):
        with control_module._open_control(path) as db:
            assert db.execute("SELECT 1").fetchone() == (1,)
    assert watch.fd == descriptor

    from concurrent.futures import ThreadPoolExecutor

    def open_once(_):
        with control_module._open_control(path) as db:
            return db.execute("SELECT 1").fetchone()

    with ThreadPoolExecutor(max_workers=8) as executor:
        assert list(executor.map(open_once, range(200))) == [(1,)] * 200


def test_no_proc_shared_watch_overflow_fails_closed(tmp_path, no_proc, monkeypatch):
    import struct

    path = tmp_path / "workbench.sqlite3"
    baseline(path)
    path.chmod(0o600)
    with control_module._open_control(path):
        pass
    watch = control_module._control_path_watch(os.getpid())
    original = os.read
    injected = False

    def overflow(fd, size):
        nonlocal injected
        if fd == watch.fd and not injected:
            injected = True
            return struct.pack("iIII", -1, 0x4000, 0, 0)
        return original(fd, size)

    with monkeypatch.context() as patch:
        patch.setattr(os, "read", overflow)
        with pytest.raises(ControlSchemaError, match="path changed"):
            with control_module._open_control(path):
                pytest.fail("overflow must fail closed")
    with control_module._open_control(path) as db:
        assert db.execute("SELECT 1").fetchone() == (1,)


def test_no_proc_initial_instance_exhaustion_fails_closed(tmp_path, no_proc, monkeypatch):
    import ctypes

    path = tmp_path / "workbench.sqlite3"
    baseline(path)
    path.chmod(0o600)
    _, add, remove = control_module._inotify_functions()

    def exhausted(flags):
        ctypes.set_errno(errno.EMFILE)
        return -1

    monkeypatch.setattr(control_module, "_inotify_functions", lambda: (exhausted, add, remove))
    with pytest.raises(control_module.ControlPathResourceError, match="^inotify_emfile$"):
        with control_module._open_control(path):
            pytest.fail("resource exhaustion must fail closed")


@pytest.mark.parametrize("exhausted", [False, True])
def test_no_proc_fork_uses_independent_watch(tmp_path, no_proc, exhausted):
    import ctypes
    import signal
    from threading import Event, Thread

    path = tmp_path / "workbench.sqlite3"
    baseline(path)
    path.chmod(0o600)
    with control_module._open_control(path):
        pass
    parent_watch = control_module._control_path_watch(os.getpid())
    old_fd = parent_watch.fd
    locked, release = Event(), Event()

    def hold_parent_lock():
        with control_module._CONTROL_DESCRIPTOR_LOCK:
            locked.set()
            release.wait(10)

    thread = Thread(target=hold_parent_lock)
    thread.start()
    assert locked.wait(10)
    child = os.fork()
    if child == 0:
        signal.alarm(10)
        try:
            with pytest.raises(OSError) as closed:
                os.fstat(old_fd)
            assert closed.value.errno == errno.EBADF
            assert parent_watch.fd == -1 and not parent_watch._finalize.alive
            for operation in (
                parent_watch.__enter__,
                parent_watch.__exit__,
                parent_watch._initialize,
                parent_watch.close,
                lambda: parent_watch.check(path.name),
                lambda: parent_watch.add(-1),
            ):
                with pytest.raises(control_module.ControlPathError, match="invalidated"):
                    operation()
            if exhausted:
                _, add, remove = control_module._inotify_functions()

                def initialize(flags):
                    ctypes.set_errno(errno.EMFILE)
                    return -1

                control_module._inotify_functions = lambda: (initialize, add, remove)
                with pytest.raises(control_module.ControlPathResourceError) as failure:
                    with control_module._open_control(path):
                        pytest.fail("child initialization must fail closed")
                assert failure.value.code == str(failure.value) == "inotify_emfile"
                os._exit(0)
            with control_module._open_control(path) as db:
                assert db.execute("SELECT 1").fetchone() == (1,)
            assert control_module._control_path_watch(os.getpid()) is not parent_watch
        except BaseException:
            os._exit(1)
        os._exit(0)
    release.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    _, status = os.waitpid(child, 0)
    assert os.waitstatus_to_exitcode(status) == 0
    assert parent_watch.fd == old_fd and parent_watch._finalize.alive
    os.fstat(old_fd)
    with control_module._open_control(path) as db:
        assert db.execute("SELECT 1").fetchone() == (1,)


@pytest.mark.parametrize("reinitialize", [False, True])
@pytest.mark.parametrize("exhausted", [False, True])
def test_shared_watch_initialization_is_atomic_with_fork(monkeypatch, reinitialize, exhausted):
    import ctypes
    import signal
    from threading import Event, Thread, current_thread

    if not hasattr(os, "fork"):
        pytest.skip("Linux fork required")
    watch = object.__new__(control_module._ControlPathWatch)
    if reinitialize:
        control_module._ControlPathWatch.__init__(watch, shared=True)
        watch.close()
    initialize, add, remove = control_module._inotify_functions()
    entered, release, fork_waiting, fork_done = Event(), Event(), Event(), Event()
    failures, descriptors, statuses = [], [], []
    real_lock = control_module._SHARED_WATCH_LIFECYCLE_LOCK

    class ObservedLock:
        def acquire(self):
            if current_thread().name == "watch-fork":
                fork_waiting.set()
            return real_lock.acquire()

        def release(self):
            real_lock.release()

        def __enter__(self):
            self.acquire()

        def __exit__(self, *_):
            self.release()

    def paused_initialize(flags):
        if not exhausted:
            descriptors.append(initialize(flags))
            assert descriptors[-1] >= 0
        entered.set()
        assert release.wait(10)
        if exhausted:
            ctypes.set_errno(errno.EMFILE)
            return -1
        return descriptors[-1]

    def create():
        try:
            if reinitialize:
                watch._initialize()
            else:
                control_module._ControlPathWatch.__init__(watch, shared=True)
            assert not exhausted
        except control_module.ControlPathResourceError as exc:
            if not exhausted or exc.code != "inotify_emfile":
                failures.append(exc)
        except BaseException as exc:
            failures.append(exc)

    def fork():
        try:
            child = os.fork()
            if child == 0:
                signal.alarm(10)
                try:
                    if not exhausted:
                        with pytest.raises(OSError) as closed:
                            os.fstat(descriptors[-1])
                        assert closed.value.errno == errno.EBADF
                        with pytest.raises(control_module.ControlPathError, match="invalidated"):
                            watch.__enter__()
                    assert control_module._SHARED_WATCH_LIFECYCLE_LOCK.acquire(timeout=1)
                    control_module._SHARED_WATCH_LIFECYCLE_LOCK.release()
                except BaseException:
                    os._exit(1)
                os._exit(0)
            statuses.append(os.waitpid(child, 0)[1])
        except BaseException as exc:
            failures.append(exc)
        finally:
            fork_done.set()

    with monkeypatch.context() as patch:
        patch.setattr(control_module, "_SHARED_WATCH_LIFECYCLE_LOCK", ObservedLock())
        patch.setattr(
            control_module, "_inotify_functions", lambda: (paused_initialize, add, remove)
        )
        creator = Thread(target=create, daemon=True)
        forker = Thread(target=fork, name="watch-fork", daemon=True)
        creator.start()
        try:
            assert entered.wait(10)
            forker.start()
            assert fork_waiting.wait(10)
            assert not fork_done.wait(0.1)
        finally:
            release.set()
            creator.join(15)
            if forker.ident is not None:
                forker.join(15)
        assert not creator.is_alive() and not forker.is_alive()
        assert not failures and len(statuses) == 1
        assert os.waitstatus_to_exitcode(statuses[0]) == 0
        if not exhausted:
            os.fstat(watch.fd)
            assert not watch._invalidated
            watch.close()


@pytest.mark.parametrize("stage", ["finalizer", "registration"])
def test_shared_watch_publication_failure_closes_fd_and_unlocks(monkeypatch, stage):
    if not hasattr(os, "O_PATH"):
        pytest.skip("Linux inotify required")
    initialize, add, remove = control_module._inotify_functions()
    descriptors = []

    def tracked_initialize(flags):
        descriptors.append(initialize(flags))
        assert descriptors[-1] >= 0
        return descriptors[-1]

    def fail(*args):
        raise MemoryError("publication failed")

    with monkeypatch.context() as patch:
        patch.setattr(
            control_module, "_inotify_functions", lambda: (tracked_initialize, add, remove)
        )
        if stage == "finalizer":
            patch.setattr(control_module, "weakref", SimpleNamespace(finalize=fail))
        else:
            patch.setattr(control_module, "_SHARED_CONTROL_WATCHES", SimpleNamespace(add=fail))
        with pytest.raises(MemoryError):
            control_module._ControlPathWatch(shared=True)
        with pytest.raises(OSError) as closed:
            os.fstat(descriptors[-1])
        assert closed.value.errno == errno.EBADF
        assert control_module._SHARED_WATCH_LIFECYCLE_LOCK.acquire(timeout=1)
        control_module._SHARED_WATCH_LIFECYCLE_LOCK.release()
    watch = control_module._ControlPathWatch(shared=True)
    watch.close()


@pytest.mark.parametrize(
    "error,code",
    [
        (control_module.ControlPathResourceError("inotify_emfile"), "inotify_emfile"),
        (control_module.ControlPathResourceError("inotify_enfile"), "inotify_enfile"),
        (control_module.ControlPathError("secret-path"), "control_path_unsafe"),
        (ControlSchemaError("secret-sql"), "control_integrity_failed"),
    ],
)
def test_control_open_error_metadata_is_content_free(tmp_path, monkeypatch, error, code):
    import logging

    from research_workbench.agent_storage import revocation_log
    from research_workbench.logging import MetadataOnlyFormatter

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(revocation_log, "resolve_recovery_layout", fail)
    status = revocation_log.recovery_ready(tmp_path)
    assert status["ready"] is False and status["code"] == code
    record = logging.LogRecord(
        "test", logging.ERROR, "", 0, "Agent outbox failed (%s)", (error,), None
    )
    record.error_code = error.code
    rendered = MetadataOnlyFormatter().format(record)
    assert code in rendered and "secret" not in rendered


def test_no_proc_kb_first_create_reuse_reopen_replay_and_eviction(tmp_path, no_proc):
    from research_workbench.agent_storage.revocation_log import record_revocation

    store = UserKBStore(tmp_path)
    try:
        session = store.create_session(OWNER)
        memory = store.propose_memory(OWNER, session, "no proc memory")
        store.confirm_memory(OWNER, memory)
        entry = store.pool._entries[OWNER]
        assert entry.sqlite_fd is None and entry.path_guard is not None
        with store.connection(OWNER) as db:
            assert db is entry.connection
        record_revocation(tmp_path, kind="memory", owner_user_id=OWNER, target_id=memory)
        with store.connection(OWNER) as db:
            assert tuple(db.execute("SELECT body,state FROM agent_memories").fetchone()) == (
                "",
                "retracted",
            )
        assert store.pool.evict(OWNER)
        assert not entry.path_guard.chain and not entry.path_guard.watch._finalize.alive
        with store.connection(OWNER) as db:
            assert db.execute("SELECT owner_user_id FROM agent_kb_meta").fetchone()[0] == OWNER
    finally:
        store.pool.close_all()
    pool = UserKBConnectionPool(tmp_path, max_connections=1)
    try:
        for owner in (OWNER, OTHER, OWNER):
            with pool.acquire(owner):
                pass
        assert pool.stats()["eviction_count"] == 2
    finally:
        pool.close_all()


@pytest.mark.parametrize("close_error", [False, True])
def test_entry_without_sqlite_fd_closes_guard_and_directory(monkeypatch, close_error):
    calls = []

    def close_connection():
        calls.append("connection")
        if close_error:
            raise RuntimeError("injected close failure")

    entry = kb_module._Entry(
        SimpleNamespace(close=close_connection),
        123,
        (1, 2),
        None,
        path_guard=SimpleNamespace(close=lambda: calls.append("guard")),
    )
    monkeypatch.setattr(os, "fstat", lambda fd: pytest.fail(f"unexpected fstat({fd})"))
    monkeypatch.setattr(os, "close", lambda fd: calls.append(fd))
    if close_error:
        with pytest.raises(RuntimeError, match="close failure"):
            entry.close()
    else:
        entry.close()
    assert calls == ["connection", "guard", 123]
    assert None not in kb_module._REUSABLE_SQLITE_FDS


def test_invalid_checkout_evicts_without_touching_failed_connection(monkeypatch):
    pool = UserKBConnectionPool("unused")
    closed = []
    entry = kb_module._Entry(
        SimpleNamespace(close=lambda: closed.append("connection")),
        123,
        (1, 2),
        None,
        path_guard=SimpleNamespace(close=lambda: closed.append("guard")),
    )
    pool._entries[OWNER] = entry
    monkeypatch.setattr(pool, "_check_pending", lambda: None)

    def invalid(*args):
        raise OwnerMismatchError("injected invalid checkout")

    monkeypatch.setattr(pool, "_validate", invalid)
    monkeypatch.setattr(os, "close", lambda fd: closed.append(fd))
    with pytest.raises(OwnerMismatchError):
        with pool.acquire(OWNER):
            pytest.fail("invalid checkout reached caller")
    assert not pool._entries
    assert closed == ["connection", "guard", 123]


def test_pool_close_releases_all_entries_even_when_one_close_fails():
    pool = UserKBConnectionPool("unused")
    closed = []

    def fail():
        closed.append(OWNER)
        raise RuntimeError("injected close failure")

    pool._entries[OWNER] = SimpleNamespace(in_use=0, thread_id=None, close=fail)
    pool._entries[OTHER] = SimpleNamespace(
        in_use=0, thread_id=None, close=lambda: closed.append(OTHER)
    )
    with pytest.raises(RuntimeError, match="close failure"):
        pool.close_all()
    assert closed == [OWNER, OTHER] and not pool._entries


@pytest.mark.parametrize("kind", ["control", "kb"])
@pytest.mark.parametrize("level", ["ancestor", "leaf"])
@pytest.mark.parametrize("timing", ["before_watch", "rename_restore"])
def test_no_proc_directory_replacement_window(tmp_path, no_proc, monkeypatch, kind, level, timing):
    ancestor = tmp_path / "ancestor"
    ancestor.mkdir(mode=0o700)
    data = ancestor / "data"
    data.mkdir(mode=0o700)
    pool = UserKBConnectionPool(data)
    path = data / "workbench.sqlite3"
    if kind == "control":
        with closing(sqlite3.connect(path)):
            pass
        path.chmod(0o600)
        leaf = data
    else:
        with pool.acquire(OWNER):
            pass
        pool.evict(OWNER)
        leaf = data / "private-agents" / OWNER
    target = ancestor if level == "ancestor" else leaf
    identity = target.stat().st_dev, target.stat().st_ino
    held = target.with_name(target.name + "-held")
    original = control_module._ControlPathWatch.add
    raced = []

    def add(watch, directory, **kwargs):
        info = os.fstat(directory)
        if not raced and (info.st_dev, info.st_ino) == identity:
            raced.append(True)
            if timing == "before_watch":
                target.rename(held)
                target.mkdir(mode=0o700)
                return original(watch, directory, **kwargs)
            result = original(watch, directory, **kwargs)
            target.rename(held)
            held.rename(target)
            return result
        return original(watch, directory, **kwargs)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(control_module._ControlPathWatch, "add", add)
            with pytest.raises((ValueError, OSError)):
                with (
                    control_module._open_control(path) if kind == "control" else pool.acquire(OWNER)
                ):
                    pytest.fail("directory race reached caller")
        assert raced
    finally:
        pool.close_all()
        if held.exists():
            target.rmdir()
            held.rename(target)


@pytest.mark.parametrize("kind", ["control", "kb"])
@pytest.mark.parametrize(
    "attack", ["replace", "wrong_main", "alias_main", "symlink", "hardlink", "sidecar"]
)
def test_no_proc_database_attacks_fail_closed(tmp_path, no_proc, monkeypatch, kind, attack):
    pool = UserKBConnectionPool(tmp_path)
    path = tmp_path / "workbench.sqlite3"
    if kind == "kb":
        with pool.acquire(OWNER):
            pass
        pool.evict(OWNER)
        path = tmp_path / "private-agents" / OWNER / "agent_kb.sqlite3"
    else:
        with closing(sqlite3.connect(path)):
            pass
        path.chmod(0o600)
    held = tmp_path / "held.sqlite3"
    if attack == "symlink":
        path.rename(held)
        path.symlink_to(held)
    elif attack == "hardlink":
        os.link(path, held)
    elif attack == "sidecar":
        sidecar = path.with_name(path.name + "-journal")
        sidecar.write_bytes(b"unsafe")
        sidecar.chmod(0o660)
    elif attack == "alias_main":
        path.with_name("alias.sqlite3").symlink_to(path)
    original = sqlite3.connect
    observed = []

    class WrongMain(sqlite3.Connection):
        def execute(self, statement, *args, **kwargs):
            if statement == "PRAGMA database_list":
                main = (
                    path.with_name("alias.sqlite3")
                    if attack == "alias_main"
                    else tmp_path / "wrong.sqlite3"
                )
                return iter([(0, "main", str(main))])
            return super().execute(statement, *args, **kwargs)

    def connect(*args, **kwargs):
        if attack == "replace":
            path.rename(held)
            shutil.copyfile(held, path)
            path.chmod(0o600)
        if attack in {"wrong_main", "alias_main"}:
            kwargs["factory"] = WrongMain
        db = original(*args, **kwargs)
        observed.append(db)
        return db

    try:
        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, "connect", connect)
            with pytest.raises((ValueError, OSError)):
                with (
                    control_module._open_control(path) if kind == "control" else pool.acquire(OWNER)
                ):
                    pytest.fail("database attack reached caller")
        for db in observed:
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                db.execute("SELECT 1")
        assert not pool._entries
    finally:
        pool.close_all()


def test_no_proc_kb_rechecks_guard_after_replay_and_evicts(tmp_path, no_proc, monkeypatch):
    pool = UserKBConnectionPool(tmp_path)
    try:
        with pool.acquire(OWNER):
            pass
        entry = pool._entries[OWNER]
        leaf = tmp_path / "private-agents" / OWNER

        def replay(*args):
            moved = leaf.with_name("moved")
            leaf.rename(moved)
            moved.rename(leaf)

        monkeypatch.setattr(pool, "_replay", replay)
        with pytest.raises(ControlSchemaError, match="path changed"):
            with pool.acquire(OWNER):
                pytest.fail("post-replay race accepted")
        assert not pool._entries and not entry.path_guard.chain
        assert not entry.path_guard.watch._finalize.alive
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            entry.connection.execute("SELECT 1")
    finally:
        pool.close_all()


def test_no_proc_kb_guard_must_match_original_private_directory(tmp_path, no_proc, monkeypatch):
    pool = UserKBConnectionPool(tmp_path)
    leaf = tmp_path / "private-agents" / OWNER
    held = leaf.with_name("held")
    original = kb_module._ControlPathGuard

    def substitute(path):
        leaf.rename(held)
        leaf.mkdir(mode=0o700)
        return original(path)

    try:
        with pool.acquire(OWNER):
            pass
        pool.evict(OWNER)
        monkeypatch.setattr(kb_module, "_ControlPathGuard", substitute)
        with pytest.raises(OwnerMismatchError, match="directory replaced"):
            with pool.acquire(OWNER):
                pytest.fail("guard for a different private directory accepted")
        assert not (leaf / "agent_kb.sqlite3").exists()
        assert not pool._entries
    finally:
        pool.close_all()
        if held.exists():
            leaf.rmdir()
            held.rename(leaf)


def test_no_proc_validation_never_opens_auxiliary_sqlite_fds(tmp_path, no_proc, monkeypatch):
    path = tmp_path / "workbench.sqlite3"
    baseline(path)
    path.chmod(0o600)
    migrate_control_plane_to_v4(path)
    pools = [UserKBConnectionPool(tmp_path), UserKBConnectionPool(tmp_path)]
    original = os.open

    def guarded(path, flags, *args, **kwargs):
        if os.path.basename(os.fspath(path)).startswith(("workbench.sqlite3", "agent_kb.sqlite3")):
            pytest.fail("validation opened an auxiliary SQLite descriptor")
        return original(path, flags, *args, **kwargs)

    try:
        with pools[0].acquire(OWNER):
            pass
        with monkeypatch.context() as patch:
            patch.setattr(os, "open", guarded)
            verify_control_plane_v4(path)
            with pools[0].acquire(OWNER), pools[1].acquire(OWNER):
                pass
    finally:
        for pool in pools:
            pool.close_all()


@pytest.mark.parametrize("stage", ["connect", "schema", "replay", "dup"])
def test_no_proc_kb_failed_open_releases_all_guards(tmp_path, no_proc, monkeypatch, stage):
    pool = UserKBConnectionPool(tmp_path)

    def fail(*args, **kwargs):
        raise RuntimeError("injected open failure")

    class FailedSchema(sqlite3.Connection):
        def execute(self, statement, *args, **kwargs):
            if statement == "PRAGMA schema_version":
                fail()
            return super().execute(statement, *args, **kwargs)

    original = sqlite3.connect
    with monkeypatch.context() as patch:
        if stage == "connect":
            patch.setattr(sqlite3, "connect", fail)
        elif stage == "schema":
            patch.setattr(
                sqlite3, "connect", lambda *a, **kw: original(*a, **kw, factory=FailedSchema)
            )
        elif stage == "replay":
            patch.setattr(pool, "_replay", fail)
        else:
            patch.setattr(os, "dup", fail)
        with pytest.raises(RuntimeError, match="open failure"):
            with pool.acquire(OWNER):
                pass
    assert not pool._entries and not pool._opening
    pool.close_all()
