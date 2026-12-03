"""Phase 2D recovery acceptance and fault injection."""

import sqlite3
from contextlib import closing

import pytest
from test_agent_v4_storage_and_kb import ADMIN, NOW, baseline

from research_workbench.agent_storage import (
    ControlSchemaError,
    control_schema,
    migrate_control_plane_to_v4,
)

from ._support import make_baseline


@pytest.mark.parametrize("workspace", [False, True], ids=["20-table", "24-table"])
@pytest.mark.parametrize("legacy", [False, True], ids=["fresh", "catalog-upgraded"])
@pytest.mark.parametrize("user_version", [0, 42, 73])
def test_real_baselines_preserve_rows_constraints_and_versions(
    tmp_path, workspace, legacy, user_version
):
    path = make_baseline(
        tmp_path / "workbench.sqlite3",
        workspace=workspace,
        legacy=legacy,
        user_version=user_version,
    )
    with closing(sqlite3.connect(path)) as db:
        before = {
            table: db.execute(f"SELECT * FROM {table}").fetchall()
            for table in (
                "wb_auth_local_credentials",
                "wb_auth_audit",
                "wb_research_studies",
                "wb_research_jobs",
            )
        }
        assert db.execute(
            "SELECT count(*) FROM wb_auth_members WHERE is_admin=1 AND status='active'"
        ).fetchone() == (4,)
        assert len(before["wb_auth_local_credentials"]) == 1
        assert {r[1] for r in db.execute("PRAGMA table_info(wb_auth_local_credentials)")} >= {
            "failed_attempts",
            "locked_until",
        }
    result = migrate_control_plane_to_v4(path, clock=lambda: NOW)
    assert result.upgraded and result.baseline_table_count == (24 if workspace else 20)
    assert len(result.status.tables) == 36
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (user_version,)
        assert db.execute("SELECT version FROM wb_auth_schema").fetchall() == [(3,)]
        assert db.execute("SELECT version FROM wb_research_meta").fetchall() == [(3,)]
        assert db.execute("SELECT version FROM wb_workspace_meta").fetchall() == [(1,)]
        assert db.execute(
            "SELECT value FROM wb_runtime_meta WHERE key='workbench_schema_version'"
        ).fetchone() == ("4",)
        for table, rows in before.items():
            assert db.execute(f"SELECT * FROM {table}").fetchall() == rows
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert any(len(fk) == 2 for fk in control_schema._foreign_keys(db, "wb_research_jobs"))
    before_bytes = path.read_bytes()
    again = migrate_control_plane_to_v4(path)
    assert not again.upgraded
    assert again.sessions_invalidated == again.session_epochs_reset == 0
    assert path.read_bytes() == before_bytes


@pytest.mark.parametrize("auth_version", [1, 2])
@pytest.mark.parametrize("workspace", [False, True])
def test_pre_v3_auth_baselines(tmp_path, auth_version, workspace):
    path = make_baseline(
        tmp_path / "workbench.sqlite3",
        auth_version=auth_version,
        workspace=workspace,
        user_version=42,
    )
    result = migrate_control_plane_to_v4(path)
    assert result.upgraded and len(result.status.tables) == 36
    assert result.baseline_table_count == (24 if workspace else 20) - int(auth_version == 1)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (42,)


@pytest.mark.parametrize(
    "damage", ["study-unique", "job-fk", "owner-mismatch", "partial-workspace", "missing-catalog"]
)
def test_malformed_baseline_rejected_before_writable_open(tmp_path, monkeypatch, damage):
    path = make_baseline(tmp_path / "workbench.sqlite3", legacy=True)
    with closing(sqlite3.connect(path)) as db, db:
        if damage == "study-unique":
            db.execute(
                "CREATE UNIQUE INDEX malformed_study_owner ON wb_research_studies(owner_user_id,id)"
            )
        elif damage == "job-fk":
            db.execute("CREATE UNIQUE INDEX study_owner ON wb_research_studies(id,owner_user_id)")
            sql = db.execute(
                "SELECT sql FROM sqlite_master WHERE name='wb_research_jobs'"
            ).fetchone()[0]
            sql = (
                sql[:-1]
                + ", FOREIGN KEY(study_id,owner_user_id) REFERENCES wb_research_studies(owner_user_id,id))"
            )
            db.execute("PRAGMA writable_schema=ON")
            db.execute("UPDATE sqlite_master SET sql=? WHERE name='wb_research_jobs'", (sql,))
            db.execute("PRAGMA writable_schema=OFF")
        elif damage == "owner-mismatch":
            db.execute("UPDATE wb_research_jobs SET owner_user_id=?", (ADMIN,))
        elif damage == "partial-workspace":
            db.execute("CREATE TABLE wb_workspace_meta(version INTEGER NOT NULL)")
            db.execute("INSERT INTO wb_workspace_meta VALUES(1)")
        else:
            db.execute("DROP TABLE wb_artifact_operations")
    before = path.read_bytes()
    original = control_schema._open_control
    from contextlib import contextmanager

    @contextmanager
    def read_only(database_path, *, readonly=False):
        assert readonly, "invalid baseline reached repair"
        with original(database_path, readonly=True) as db:
            yield db

    monkeypatch.setattr(control_schema, "_open_control", read_only)
    with pytest.raises(ControlSchemaError):
        migrate_control_plane_to_v4(path)
    assert path.read_bytes() == before


def test_migration_fault_rolls_back_rows_indexes_and_triggers(tmp_path, monkeypatch):
    path = make_baseline(tmp_path / "workbench.sqlite3", legacy=True)
    with closing(sqlite3.connect(path)) as db:
        before = list(db.iterdump())
    original = control_schema._upgrade_research_constraints

    def interrupted(db):
        original(db)
        raise sqlite3.OperationalError("injected migration failure")

    monkeypatch.setattr(control_schema, "_upgrade_research_constraints", interrupted)
    with pytest.raises(ControlSchemaError):
        migrate_control_plane_to_v4(path)
    with closing(sqlite3.connect(path)) as db:
        assert list(db.iterdump()) == before


@pytest.mark.parametrize("workspace", [False, True])
def test_catalog_upgraded_baseline_and_existing_session_epoch(tmp_path, workspace):
    from research_workbench.research.schema import SCHEMA, WORKSPACE_SCHEMA

    path = tmp_path / "workbench.sqlite3"
    baseline(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("ALTER TABLE wb_research_jobs ADD COLUMN report_id TEXT")
        db.execute(
            "ALTER TABLE wb_research_jobs ADD COLUMN study_name_snapshot TEXT NOT NULL DEFAULT ''"
        )
        db.executescript(SCHEMA)
        if workspace:
            db.executescript(WORKSPACE_SCHEMA)
        db.execute(
            "ALTER TABLE wb_auth_sessions ADD COLUMN authz_version INTEGER NOT NULL DEFAULT 0 CHECK(authz_version>=0)"
        )
        db.execute("UPDATE wb_auth_sessions SET authz_version=1")
        db.execute("PRAGMA user_version=0")
        db.commit()
        count = db.execute("SELECT count(*) FROM wb_auth_sessions").fetchone()[0]
    result = migrate_control_plane_to_v4(path, clock=lambda: NOW)
    assert result.baseline_table_count == (24 if workspace else 20)
    assert result.sessions_total == result.session_epochs_reset == count
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT count(*) FROM wb_auth_sessions WHERE authz_version!=0 OR revoked_at IS NULL"
            ).fetchone()[0]
            == 0
        )
    before = path.read_bytes()
    rerun = migrate_control_plane_to_v4(path)
    assert not rerun.upgraded and rerun.sessions_invalidated == rerun.session_epochs_reset == 0
    assert path.read_bytes() == before
