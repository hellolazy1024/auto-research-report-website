"""Phase 2D recovery acceptance and fault injection."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
from threading import Barrier

import pytest
from test_agent_v4_storage_and_kb import ADMIN, NOW, OWNER

from research_workbench.agent_storage import (
    DEFAULT_AGENT_QUOTAS,
    AgentQuotaDefaults,
    migrate_control_plane_to_v4,
    seed_default_agent_quotas,
)

from ._support import DISABLED, OTHER, QUOTA_FIELDS, add_member, make_baseline


@pytest.mark.parametrize("epoch", [None, 0, 1], ids=["missing", "zero", "preexisting-positive"])
def test_first_upgrade_invalidates_every_browser_session_exactly_once(tmp_path, epoch):
    path = make_baseline(tmp_path / "workbench.sqlite3")
    with closing(sqlite3.connect(path)) as db, db:
        if epoch is not None:
            db.execute(
                "ALTER TABLE wb_auth_sessions ADD COLUMN authz_version INTEGER NOT NULL DEFAULT 0 CHECK(authz_version>=0)"
            )
        for index in range(4):
            db.execute(
                "INSERT INTO wb_auth_sessions(token_hash,user_id,created_at,last_seen_at,expires_at,revoked_at,revoke_reason) VALUES(?,?,?,?,?,?,?)",
                (
                    str(index),
                    OWNER,
                    NOW - 10,
                    NOW - 5,
                    NOW - 1 if index == 2 else NOW + 100,
                    NOW - 2 if index == 3 else None,
                    "already-revoked" if index == 3 else None,
                ),
            )
        if epoch is not None:
            db.execute("UPDATE wb_auth_sessions SET authz_version=?", (epoch,))
    result = migrate_control_plane_to_v4(path, clock=lambda: NOW)
    assert (result.sessions_total, result.sessions_invalidated, result.session_epochs_reset) == (
        4,
        3,
        4 if epoch == 1 else 0,
    )
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute(
            "SELECT revoked_at,revoke_reason,authz_version FROM wb_auth_sessions ORDER BY token_hash"
        ).fetchall()
        assert rows == [(NOW, "migration_v4", 0)] * 3 + [(NOW - 2, "already-revoked", 0)]
    before = path.read_bytes()
    rerun = migrate_control_plane_to_v4(path, clock=lambda: NOW + 1000)
    assert not rerun.upgraded
    assert (rerun.sessions_total, rerun.sessions_invalidated, rerun.session_epochs_reset) == (
        4,
        0,
        0,
    )
    assert path.read_bytes() == before


@pytest.mark.parametrize("defaults", [DEFAULT_AGENT_QUOTAS, asdict(DEFAULT_AGENT_QUOTAS), None])
def test_seed_covers_active_viewers_and_admins_and_preserves_existing_policy(control, defaults):
    with control.transaction() as db:
        add_member(db, OTHER, role="viewer", github_id=3)
        add_member(db, DISABLED, status="disabled", github_id=4)
    assert seed_default_agent_quotas(control.database_path, defaults, clock=lambda: NOW) == {
        "seeded": 3,
        "skipped": 0,
        "total_active": 3,
    }
    with control.transaction() as db:
        db.execute(
            "UPDATE wb_agent_meta SET daily_turn_limit=0,daily_token_limit=0,daily_cost_nusd_limit=0,state='blocked' WHERE owner_user_id=?",
            (OWNER,),
        )
        db.execute(
            "UPDATE wb_agent_meta SET daily_turn_limit=17,daily_cost_nusd_limit=123 WHERE owner_user_id=?",
            (ADMIN,),
        )
        before = db.execute("SELECT * FROM wb_agent_meta ORDER BY owner_user_id").fetchall()
    assert seed_default_agent_quotas(control.database_path, clock=lambda: NOW + 10) == {
        "seeded": 0,
        "skipped": 3,
        "total_active": 3,
    }
    with control.connection() as db:
        assert db.execute("SELECT * FROM wb_agent_meta ORDER BY owner_user_id").fetchall() == before
        assert not db.execute(
            "SELECT 1 FROM wb_agent_meta WHERE owner_user_id=?", (DISABLED,)
        ).fetchone()


@pytest.mark.parametrize("field", QUOTA_FIELDS)
@pytest.mark.parametrize("value", [True, -1, 1.5, "2", 2**63])
def test_quota_values_are_strict_bounded_integers(control, field, value):
    defaults = asdict(DEFAULT_AGENT_QUOTAS) | {field: value}
    with pytest.raises(ValueError):
        seed_default_agent_quotas(control.database_path, defaults)
    with control.connection() as db:
        assert db.execute("SELECT count(*) FROM wb_agent_meta").fetchone()[0] == 0


@pytest.mark.parametrize("field", QUOTA_FIELDS)
def test_missing_quota_field_rejected(control, field):
    defaults = asdict(DEFAULT_AGENT_QUOTAS)
    del defaults[field]
    with pytest.raises(ValueError):
        seed_default_agent_quotas(control.database_path, defaults)


@pytest.mark.parametrize("field", QUOTA_FIELDS[3:])
def test_concurrency_and_burst_must_be_positive(control, field):
    with pytest.raises(ValueError):
        seed_default_agent_quotas(control.database_path, asdict(DEFAULT_AGENT_QUOTAS) | {field: 0})


def test_zero_consumption_limits_and_custom_mapping_are_valid(control):
    defaults = AgentQuotaDefaults(0, 0, 0, 3, 4, 5)
    assert seed_default_agent_quotas(control.database_path, asdict(defaults))["seeded"] == 2
    with control.connection() as db:
        assert tuple(
            db.execute(f"SELECT {','.join(QUOTA_FIELDS)} FROM wb_agent_meta LIMIT 1").fetchone()
        ) == (0, 0, 0, 3, 4, 5)


def test_quota_savepoint_failure_preserves_caller_transaction(control):
    with control.connection() as db:
        db.execute(
            "CREATE TRIGGER reject_quota BEFORE INSERT ON wb_agent_meta BEGIN SELECT RAISE(ABORT,'injected'); END"
        )
        db.execute("BEGIN")
        db.execute("INSERT INTO wb_runtime_meta VALUES('caller-work','retained')")
        with pytest.raises(sqlite3.IntegrityError):
            seed_default_agent_quotas(db)
        assert db.in_transaction
        assert (
            db.execute("SELECT value FROM wb_runtime_meta WHERE key='caller-work'").fetchone()[0]
            == "retained"
        )
        assert db.execute("SELECT count(*) FROM wb_agent_meta").fetchone()[0] == 0
        db.execute("DROP TRIGGER reject_quota")
        assert seed_default_agent_quotas(db)["seeded"] == 2
        assert db.in_transaction
        db.rollback()
        assert db.execute("SELECT count(*) FROM wb_agent_meta").fetchone()[0] == 0


def test_concurrent_seeders_never_overwrite_each_other(control):
    barrier = Barrier(2)

    def seed():
        barrier.wait(timeout=5)
        return seed_default_agent_quotas(control.database_path)

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: seed(), range(2)))
    assert sorted(row["seeded"] for row in results) == [0, 2]
    assert sorted(row["skipped"] for row in results) == [0, 2]


def test_quota_defaults_complete_and_caller_rollback(control):
    with control.connection() as db:
        db.execute("BEGIN")
        assert seed_default_agent_quotas(db) == {"seeded": 2, "skipped": 0, "total_active": 2}
        db.rollback()
        assert db.execute("SELECT count(*) FROM wb_agent_meta").fetchone()[0] == 0
    assert (
        seed_default_agent_quotas(control.database_path, asdict(DEFAULT_AGENT_QUOTAS))["seeded"]
        == 2
    )
    with control.transaction() as db:
        db.execute(
            "UPDATE wb_agent_meta SET state='blocked',daily_token_limit=0 WHERE owner_user_id=?",
            (OWNER,),
        )
    assert seed_default_agent_quotas(control.database_path)["skipped"] == 2
    with control.connection() as db:
        assert tuple(
            db.execute(
                "SELECT state,daily_token_limit FROM wb_agent_meta WHERE owner_user_id=?", (OWNER,)
            ).fetchone()
        ) == ("blocked", 0)
    for values in (
        {},
        {**asdict(DEFAULT_AGENT_QUOTAS), "extra": 1},
        {**asdict(DEFAULT_AGENT_QUOTAS), "daily_token_limit": True},
        {**asdict(DEFAULT_AGENT_QUOTAS), "stream_limit": 0},
        {**asdict(DEFAULT_AGENT_QUOTAS), "daily_cost_nusd_limit": 2**63},
    ):
        with pytest.raises(ValueError):
            seed_default_agent_quotas(control.database_path, values)
    assert AgentQuotaDefaults(**asdict(DEFAULT_AGENT_QUOTAS)) == DEFAULT_AGENT_QUOTAS
