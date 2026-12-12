"""Upgrade real v1 rows without loss; inject failure after every v2 mutation."""

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
import test_research_schema as v1

from research_workbench.agent_storage import research_schema as schema
from research_workbench.agent_storage.recovery import _verify_private


class FaultConnection(sqlite3.Connection):
    fail_at = None
    writes = 0

    def execute(self, sql, parameters=()):
        result = super().execute(sql, parameters)
        if self.fail_at is not None and sql.lstrip().startswith(
            ("ALTER", "CREATE", "INSERT", "DROP")
        ):
            self.writes += 1
            if self.writes == self.fail_at:
                raise sqlite3.OperationalError("injected v2 failure")
        return result


def seed(conn):
    v1.legacy(conn)
    schema.ensure_research_schema(conn, version=1)
    for table in (
        "agent_project_evidence",
        "agent_material_manifests",
        "agent_skill_runs",
        "agent_skill_artifacts",
        "agent_research_judgments",
        "agent_mechanism_entries",
        "agent_research_dependencies",
    ):
        v1.insert(conn, table)


@pytest.mark.parametrize("fail_at", range(1, len(schema.V2_DDL) + 1))
def test_every_v2_statement_failure_atomically_restores_v1(fail_at):
    with closing(
        sqlite3.connect(":memory:", isolation_level=None, factory=FaultConnection)
    ) as conn:
        seed(conn)
        before = list(conn.iterdump())
        trace = []
        conn.set_trace_callback(trace.append)
        conn.fail_at = fail_at
        with pytest.raises(sqlite3.OperationalError, match="injected v2"):
            schema.ensure_research_schema(conn)
        assert list(conn.iterdump()) == before and not conn.in_transaction
        assert "BEGIN IMMEDIATE" in trace and "ROLLBACK" in trace and "COMMIT" not in trace
        conn.fail_at = None
        schema.ensure_research_schema(conn)
        assert conn.execute("SELECT * FROM agent_research_schema").fetchall() == [(1, 2)]


def test_v1_upgrade_preserves_all_rows_other_versions_and_restores_backup(tmp_path):
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as conn:
        seed(conn)
        tables = v1.TABLES - {
            "agent_research_schema",
            "agent_skill_stage_attempts",
            "agent_skill_run_events",
            "agent_skill_runs",
        }
        before = {t: conn.execute("SELECT * FROM " + t).fetchall() for t in tables}
        old_run = conn.execute("SELECT * FROM agent_skill_runs").fetchone()
        old_meta = conn.execute("SELECT * FROM agent_kb_meta").fetchall()
        local_meta = conn.execute("SELECT * FROM local_file_storage_schema").fetchall()
        _verify_private(conn, v1.OWNER)
        schema.ensure_research_schema(conn)
        for table in tables:
            assert conn.execute("SELECT * FROM " + table).fetchall() == before[table]
        assert conn.execute("SELECT * FROM agent_skill_runs").fetchone() == old_run + (
            None,
            0,
            None,
            0,
        )
        assert conn.execute("SELECT * FROM agent_kb_meta").fetchall() == old_meta
        assert conn.execute("SELECT * FROM local_file_storage_schema").fetchall() == local_meta
        with closing(
            sqlite3.connect(tmp_path / "restored.sqlite3", isolation_level=None)
        ) as restored:
            conn.backup(restored)
            before_restore = list(restored.iterdump())
            _verify_private(restored, v1.OWNER)
            schema.ensure_research_schema(restored)
            assert list(restored.iterdump()) == before_restore


def test_concurrent_v1_upgrades_share_single_atomic_migration(tmp_path):
    path = tmp_path / "v1.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        seed(conn)
        conn.execute("PRAGMA journal_mode=WAL")
    barrier = threading.Barrier(8)

    def upgrade(_):
        with closing(sqlite3.connect(path, isolation_level=None, timeout=10)) as conn:
            barrier.wait(timeout=10)
            schema.ensure_research_schema(conn)
            assert conn.execute("SELECT count(*) FROM agent_skill_runs").fetchone()[0] == 1
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            return conn.execute("SELECT version FROM agent_research_schema").fetchone()[0]

    with ThreadPoolExecutor(8) as workers:
        assert list(workers.map(upgrade, range(8))) == [2] * 8
