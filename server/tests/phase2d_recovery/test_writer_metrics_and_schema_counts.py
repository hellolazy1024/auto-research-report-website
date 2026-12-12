"""Phase 2D recovery acceptance and fault injection."""

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
from test_agent_v4_storage_and_kb import NOW, OWNER

from research_workbench.agent_storage import (
    EXPECTED_WEBSITE_V4_TABLES,
    get_writer_metrics_snapshot,
    reset_writer_metrics,
    writer_metrics,
)
from research_workbench.auth import AuthStore
from research_workbench.research import ResearchStore

METRIC_KEYS = {"count", "busy_count", "busy_rate", "wait_ms_p50", "wait_ms_p95", "wait_ms_max"}
CONTROL_TABLES = set(
    """
wb_runtime_meta wb_auth_schema wb_auth_members wb_auth_sessions wb_auth_oauth
wb_auth_invitations wb_auth_notices wb_auth_audit wb_auth_local_credentials
wb_research_meta wb_research_studies wb_research_jobs wb_research_keys
wb_research_usage wb_research_tombstones wb_research_audit wb_research_deliveries
wb_research_reports wb_research_artifacts wb_artifact_operations
wb_workspace_meta wb_research_independent_roots wb_research_conversations wb_research_conversation_jobs
wb_agent_meta wb_project_settings wb_agent_usage_ledger wb_agent_calls
wb_agent_stream_leases wb_agent_stream_attempts wb_agent_outbox
wb_external_integrations wb_integration_bindings wb_notes_tokens
wb_integration_nonces wb_integration_receipts
""".split()
)
PRIVATE_BUSINESS_TABLES = set(
    """
agent_kb_meta agent_sessions agent_turns agent_messages agent_turn_events
agent_tool_calls agent_memories agent_memory_schema agent_memory_meta
agent_memory_runs agent_memory_suppressions kb_sources kb_nodes highlight_notes
agent_source_refs kb_ingest_outbox kb_tombstones note_sync_cursors note_write_receipts
local_files local_file_bindings local_file_uploads local_file_jobs local_file_locations local_file_versions
local_file_pages local_file_storage_schema
""".split()
)
PRIVATE_FTS_TABLES = {
    "kb_nodes_fts",
    "kb_nodes_fts_data",
    "kb_nodes_fts_idx",
    "kb_nodes_fts_docsize",
    "kb_nodes_fts_config",
}
RESEARCH_TABLES = {
    "agent_research_schema",
    "agent_skill_stage_attempts",
    "agent_skill_run_events",
    "agent_project_evidence",
    "agent_material_manifests",
    "agent_skill_runs",
    "agent_skill_artifacts",
    "agent_research_judgments",
    "agent_mechanism_entries",
    "agent_research_dependencies",
}


def test_real_multithreaded_sqlite_busy_contention_has_exact_metrics(tmp_path):
    path = tmp_path / "writers.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None)) as holder:
        holder.execute("CREATE TABLE private_rows(value TEXT)")
        barrier = threading.Barrier(2)

        def contend():
            with closing(sqlite3.connect(path, isolation_level=None, timeout=0)) as db:
                barrier.wait(timeout=5)
                with pytest.raises(sqlite3.OperationalError) as error:
                    with writer_metrics.writer_transaction(db):
                        pytest.fail("contender acquired a held writer")
                return error.value.sqlite_errorcode & 0xFF

        reset_writer_metrics()
        with writer_metrics.writer_transaction(holder):
            holder.execute("INSERT INTO private_rows VALUES('sensitive-content-and-sql')")
            with ThreadPoolExecutor(max_workers=2) as workers:
                futures = [workers.submit(contend) for _ in range(2)]
                assert [future.result(timeout=5) for future in futures] == [sqlite3.SQLITE_BUSY] * 2
        snapshot = get_writer_metrics_snapshot()
    assert set(snapshot) == METRIC_KEYS
    assert snapshot["count"] == 3 and snapshot["busy_count"] == 2
    assert snapshot["busy_rate"] == 2 / 3
    assert 0 <= snapshot["wait_ms_p50"] <= snapshot["wait_ms_p95"] <= snapshot["wait_ms_max"]
    assert "sensitive" not in json.dumps(snapshot) and "private_rows" not in json.dumps(snapshot)


def test_real_sqlite_locked_and_busy_during_commit_are_counted_once(tmp_path):
    uri = "file:phase2d-metrics-shared?mode=memory&cache=shared"
    with (
        closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as holder,
        closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as blocked,
    ):
        holder.execute("CREATE TABLE test(value TEXT)")
        holder.execute("BEGIN IMMEDIATE")
        reset_writer_metrics()
        with pytest.raises(sqlite3.OperationalError) as error:
            with writer_metrics.writer_transaction(blocked):
                pass
        assert error.value.sqlite_errorcode & 0xFF == sqlite3.SQLITE_LOCKED
        assert get_writer_metrics_snapshot()["busy_count"] == 1
        holder.rollback()
    path = tmp_path / "commit.sqlite3"
    with (
        closing(sqlite3.connect(path, isolation_level=None, timeout=0)) as writer,
        closing(sqlite3.connect(path, isolation_level=None, timeout=0)) as reader,
    ):
        writer.execute("CREATE TABLE test(value TEXT)")
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM test").fetchall()
        reset_writer_metrics()
        with pytest.raises(sqlite3.OperationalError):
            with writer_metrics.writer_transaction(writer):
                writer.execute("INSERT INTO test VALUES('private')")
        assert (
            get_writer_metrics_snapshot()["count"]
            == get_writer_metrics_snapshot()["busy_count"]
            == 1
        )
        reader.rollback()


@pytest.mark.parametrize("entrypoint", ["control", "private", "auth", "research"])
def test_every_owned_store_instruments_outermost_writers_only(control, private, entrypoint):
    private.create_session(OWNER)
    auth = AuthStore(control.database_path, clock=lambda: NOW)
    research = ResearchStore(control.database_path, clock=lambda: NOW)
    reset_writer_metrics()
    if entrypoint == "private":
        with private.transaction(OWNER) as db:
            with private.transaction(OWNER) as nested:
                assert db is nested
                nested.execute("SELECT 1")
    elif entrypoint == "research":
        with research._connection(write=True) as db:
            db.execute("SELECT 1")
    else:
        with (control if entrypoint == "control" else auth).transaction() as db:
            db.execute("SELECT 1")
    assert get_writer_metrics_snapshot()["count"] == 1


def test_reset_generation_excludes_a_real_pre_reset_transaction(tmp_path):
    path = tmp_path / "reset.sqlite3"
    acquired, finish = threading.Event(), threading.Event()

    def transaction():
        with closing(sqlite3.connect(path, isolation_level=None)) as db:
            with writer_metrics.writer_transaction(db):
                acquired.set()
                assert finish.wait(timeout=5)
                db.execute("CREATE TABLE private_content(value TEXT)")

    reset_writer_metrics()
    with ThreadPoolExecutor(max_workers=1) as worker:
        future = worker.submit(transaction)
        try:
            assert acquired.wait(timeout=5)
            assert get_writer_metrics_snapshot()["count"] == 1
            reset_writer_metrics()
        finally:
            finish.set()
        future.result(timeout=5)
    assert get_writer_metrics_snapshot() == dict(
        count=0, busy_count=0, busy_rate=0.0, wait_ms_p50=0.0, wait_ms_p95=0.0, wait_ms_max=0.0
    )


def test_exact_control_private_and_fts_tables_match_documented_contract(control, private):
    private.create_session(OWNER)
    assert len(CONTROL_TABLES) == 36 and len(PRIVATE_BUSINESS_TABLES) == 27
    assert set(EXPECTED_WEBSITE_V4_TABLES) == CONTROL_TABLES
    with control.connection() as db:
        assert {
            row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        } == CONTROL_TABLES
        assert db.execute("SELECT version FROM wb_auth_schema").fetchone()[0] == 3
        assert db.execute("SELECT version FROM wb_research_meta").fetchone()[0] == 3
        assert db.execute("SELECT version FROM wb_workspace_meta").fetchone()[0] == 1
        assert (
            db.execute(
                "SELECT value FROM wb_runtime_meta WHERE key='workbench_schema_version'"
            ).fetchone()[0]
            == "4"
        )
        assert db.execute("PRAGMA user_version").fetchone()[0] == 73
    with private.connection(OWNER) as db:
        assert {
            row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        } == PRIVATE_BUSINESS_TABLES | PRIVATE_FTS_TABLES | RESEARCH_TABLES
        assert len(RESEARCH_TABLES) == 10
        assert tuple(db.execute("SELECT * FROM agent_research_schema").fetchone()) == (1, 2)
        assert tuple(
            db.execute("SELECT owner_user_id,schema_version FROM agent_kb_meta").fetchone()
        ) == (OWNER, 1)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert {
            row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
        } >= {"kb_nodes_ai", "kb_nodes_ad", "kb_nodes_au"}
    contract = Path(__file__).resolve().parents[3] / "docs/contracts/personal-agent-v5-addendum.md"
    text = contract.read_text()
    assert all(
        f"`{table}`" in text or table in text.split()
        for table in CONTROL_TABLES | PRIVATE_BUSINESS_TABLES | PRIVATE_FTS_TABLES
    )
    assert "36" in text and "19" in text and "kb_nodes_fts_content" in text


def test_writer_generation_busy_and_quantiles(monkeypatch):
    ticks = iter([value for i in range(4100) for value in (0, (i + 1) * 1_000_000)])
    monkeypatch.setattr(writer_metrics, "perf_counter_ns", lambda: next(ticks))
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        reset_writer_metrics()
        for _ in range(4100):
            with writer_metrics.writer_transaction(db):
                pass
        result = get_writer_metrics_snapshot()
        assert result == dict(
            count=4100,
            busy_count=0,
            busy_rate=0.0,
            wait_ms_p50=2052.0,
            wait_ms_p95=3896.0,
            wait_ms_max=4100.0,
        )
        monkeypatch.setattr(writer_metrics, "perf_counter_ns", lambda: 0)
        with pytest.raises(sqlite3.OperationalError):
            with writer_metrics.writer_transaction(db):
                reset_writer_metrics()
                exc = sqlite3.OperationalError("private SQL must never enter telemetry")
                exc.sqlite_errorcode = 517  # extended SQLITE_BUSY
                raise exc
        assert get_writer_metrics_snapshot()["count"] == 0
        with pytest.raises(sqlite3.OperationalError):
            with writer_metrics.writer_transaction(db):
                raise exc
        assert get_writer_metrics_snapshot()["busy_count"] == 1
        assert get_writer_metrics_snapshot()["busy_rate"] == 1.0
