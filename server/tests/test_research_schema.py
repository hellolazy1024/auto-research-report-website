"""Atomic additive research migration and exact, non-mutating backup verification."""

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from research_workbench.agent_storage import research_schema as schema
from research_workbench.agent_storage.recovery import OperationError, _verify_private
from research_workbench.agent_storage.user_kb_store import UserKBStore, _execute_schema

OWNER = "11111111-1111-4111-8111-111111111111"
TABLES = {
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


def legacy(db):
    _execute_schema(db)
    db.execute("INSERT INTO agent_kb_meta VALUES(1,?,1,1,0)", (OWNER,))
    db.execute("INSERT INTO agent_sessions(session_id,created_at,last_active_at) VALUES('s',1,1)")
    db.execute(
        "INSERT INTO kb_sources(source_key,source_id,source_type,state,created_at,updated_at) "
        "VALUES('source','source','report','ready',1,1)"
    )
    db.execute(
        "INSERT INTO agent_memories(memory_id,session_id,body,state,created_at,updated_at) "
        "VALUES('memory','s','user note','proposed',1,1)"
    )


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as conn:
        legacy(conn)
        yield conn


def installed_tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def insert(db, table, **patch):
    rows = {
        "agent_project_evidence": dict(
            evidence_id="e",
            study_id="p",
            source_key="source",
            pinned_revision="v1",
            locator_key="page:1",
            projection_json="{}",
            revision=1,
            created_at=1,
        ),
        "agent_material_manifests": dict(
            manifest_id="m",
            study_id="p",
            session_id="s",
            revision=1,
            digest="hash",
            authz_version=1,
            body_json="{}",
            state="confirmed",
            created_at=1,
        ),
        "agent_skill_runs": dict(
            run_id="r",
            study_id="p",
            session_id="s",
            manifest_id="m",
            skill_key="paper_reading",
            workflow_version="v1",
            state="queued",
            phase=None,
            heartbeat_at=None,
            revision=1,
            request_key="request",
            checkpoint_json="{}",
            created_at=1,
            updated_at=1,
        ),
        "agent_skill_artifacts": dict(
            artifact_id="a",
            run_id="r",
            revision=1,
            kind="reading_note",
            body_json="{}",
            retention_class="user_note",
            readable_until=None,
            state="partial",
        ),
        "agent_research_judgments": dict(
            judgment_id="j",
            revision=1,
            study_id="p",
            memory_id="memory",
            body_json="{}",
            lifecycle="active",
        ),
        "agent_mechanism_entries": dict(
            judgment_id="j",
            judgment_revision=1,
            evidence_id="e",
            relation="unknown",
            body_json="{}",
        ),
        "agent_research_dependencies": dict(
            source_key="source",
            target_kind="judgment",
            target_id="j",
            target_revision=1,
        ),
    }
    values = rows[table] | patch
    db.execute(
        f"INSERT INTO {table} ({','.join(values)}) VALUES ({','.join('?' for _ in values)})",
        tuple(values.values()),
    )


def seed_research(db):
    schema.ensure_research_schema(db)
    for table in (
        "agent_project_evidence",
        "agent_material_manifests",
        "agent_skill_runs",
        "agent_skill_artifacts",
        "agent_research_judgments",
        "agent_mechanism_entries",
        "agent_research_dependencies",
    ):
        insert(db, table)


def test_legacy_upgrade_preserves_every_old_schema_object_and_data(db):
    before = list(db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name"))
    marker = db.execute("SELECT * FROM agent_kb_meta").fetchall()
    local_marker = db.execute("SELECT * FROM local_file_storage_schema").fetchall()
    old_dump = list(db.iterdump())
    schema.ensure_research_schema(db)
    assert installed_tables(db) & TABLES == TABLES
    assert db.execute("SELECT * FROM agent_research_schema").fetchall() == [(1, 2)]
    for kind, name, sql in before:
        assert db.execute(
            "SELECT type,sql FROM sqlite_master WHERE name=?", (name,)
        ).fetchone() == (
            kind,
            sql,
        )
    assert db.execute("SELECT * FROM agent_kb_meta").fetchall() == marker
    assert db.execute("SELECT * FROM local_file_storage_schema").fetchall() == local_marker
    assert db.execute("SELECT body FROM agent_memories").fetchone() == ("user note",)
    after = list(db.iterdump())
    assert len(after) > len(old_dump)
    trace = []
    db.set_trace_callback(trace.append)
    schema.ensure_research_schema(db)
    assert not any(sql.startswith(("BEGIN", "INSERT", "CREATE", "UPDATE")) for sql in trace)
    assert list(db.iterdump()) == after
    assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert "wb_auth_members" not in installed_tables(db)


def test_new_owner_and_repeated_open_use_the_minimal_hook(tmp_path):
    for _ in range(3):
        store = UserKBStore(tmp_path)
        try:
            with store.connection(OWNER) as conn:
                assert installed_tables(conn) & TABLES == TABLES
                assert tuple(conn.execute("SELECT * FROM agent_research_schema").fetchone()) == (
                    1,
                    2,
                )
                assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        finally:
            store.pool.close_all()


class FailingConnection(sqlite3.Connection):
    fail_after = None
    writes = 0

    def execute(self, sql, parameters=()):
        result = super().execute(sql, parameters)
        if self.fail_after and sql.lstrip().startswith(
            ("CREATE", "INSERT INTO agent_research_schema")
        ):
            self.writes += 1
            if self.writes == self.fail_after:
                raise sqlite3.OperationalError("injected research migration failure")
        return result


@pytest.mark.parametrize("fail_after", range(1, len(schema.DDL) + 2))
def test_failure_after_each_ddl_or_marker_write_rolls_back_everything(fail_after):
    with closing(
        sqlite3.connect(":memory:", isolation_level=None, factory=FailingConnection)
    ) as conn:
        legacy(conn)
        before = list(conn.iterdump())
        trace = []
        conn.set_trace_callback(trace.append)
        conn.fail_after = fail_after
        with pytest.raises(sqlite3.OperationalError, match="injected"):
            schema.ensure_research_schema(conn)
        assert not conn.in_transaction
        assert installed_tables(conn).isdisjoint(TABLES)
        assert list(conn.iterdump()) == before
        assert "BEGIN IMMEDIATE" in trace and "ROLLBACK" in trace and "COMMIT" not in trace
        conn.fail_after = None
        schema.ensure_research_schema(conn)
        assert installed_tables(conn) & TABLES == TABLES


def test_nested_transaction_is_refused_without_touching_callers_work(db):
    db.execute("BEGIN")
    db.execute("UPDATE agent_sessions SET title='pending'")
    with pytest.raises(ValueError, match="without a transaction"):
        schema.ensure_research_schema(db)
    assert db.in_transaction
    assert db.execute("SELECT title FROM agent_sessions").fetchone() == ("pending",)
    db.rollback()
    assert db.execute("SELECT title FROM agent_sessions").fetchone() == ("",)


def test_concurrent_first_migrations_and_reopens(tmp_path):
    path = tmp_path / "research.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        legacy(conn)
        conn.execute("PRAGMA journal_mode=WAL")
    barrier = threading.Barrier(8)

    def migrate(_):
        with closing(sqlite3.connect(path, isolation_level=None, timeout=10)) as conn:
            barrier.wait(timeout=10)
            for _ in range(3):
                schema.ensure_research_schema(conn)
            return conn.execute("SELECT * FROM agent_research_schema").fetchall()

    with ThreadPoolExecutor(max_workers=8) as workers:
        assert list(workers.map(migrate, range(8))) == [[(1, 2)]] * 8
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_initialized_reopen_does_not_wait_for_a_reserved_writer(db, tmp_path):
    schema.ensure_research_schema(db)
    path = tmp_path / "research.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        db.backup(writer)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("BEGIN IMMEDIATE")
        with closing(sqlite3.connect(path, isolation_level=None, timeout=0)) as reader:
            schema.ensure_research_schema(reader)
        writer.rollback()


@pytest.mark.parametrize(
    "table,patch",
    [
        ("agent_project_evidence", {"evidence_id": "new", "source_key": "absent"}),
        ("agent_material_manifests", {"manifest_id": "new", "session_id": "absent"}),
        ("agent_skill_runs", {"run_id": "new", "request_key": "new", "session_id": "absent"}),
        ("agent_skill_runs", {"run_id": "new", "request_key": "new", "manifest_id": "absent"}),
        ("agent_skill_artifacts", {"artifact_id": "new", "run_id": "absent"}),
        ("agent_research_judgments", {"judgment_id": "new", "memory_id": "absent"}),
        ("agent_mechanism_entries", {"judgment_revision": 2}),
        ("agent_mechanism_entries", {"evidence_id": "absent"}),
        ("agent_research_dependencies", {"source_key": "absent"}),
    ],
)
def test_every_foreign_key_is_enforced(db, table, patch):
    seed_research(db)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        insert(db, table, **patch)


@pytest.mark.parametrize(
    "table,field",
    [
        ("agent_material_manifests", "state"),
        ("agent_skill_runs", "state"),
        ("agent_skill_artifacts", "state"),
        ("agent_skill_artifacts", "retention_class"),
        ("agent_research_judgments", "lifecycle"),
        ("agent_mechanism_entries", "relation"),
        ("agent_research_dependencies", "target_kind"),
        ("agent_project_evidence", "projection_json"),
        ("agent_material_manifests", "body_json"),
        ("agent_skill_runs", "checkpoint_json"),
        ("agent_skill_artifacts", "body_json"),
        ("agent_research_judgments", "body_json"),
        ("agent_mechanism_entries", "body_json"),
    ],
)
def test_illegal_enums_and_invalid_json_are_rejected(db, table, field):
    seed_research(db)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        db.execute(f"UPDATE {table} SET {field}=?", ("invalid",))


@pytest.mark.parametrize(
    "table,field",
    [
        ("agent_project_evidence", "revision"),
        ("agent_material_manifests", "revision"),
        ("agent_skill_runs", "revision"),
        ("agent_skill_artifacts", "revision"),
        ("agent_research_judgments", "revision"),
        ("agent_mechanism_entries", "judgment_revision"),
        ("agent_research_dependencies", "target_revision"),
    ],
)
def test_revisions_must_be_positive(db, table, field):
    seed_research(db)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(f"UPDATE {table} SET {field}=0")


def test_unique_idempotency_keys_and_revision_index(db):
    seed_research(db)
    for table, patch in [
        ("agent_project_evidence", dict(evidence_id="duplicate")),
        ("agent_skill_runs", dict(run_id="duplicate")),
        ("agent_skill_artifacts", dict(artifact_id="duplicate")),
        ("agent_research_judgments", dict(revision=2)),
    ]:
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            insert(db, table, **patch)
    for revision, lifecycle in [
        (2, "superseded"),
        (3, "superseded"),
        (4, "retracted"),
        (5, "retracted"),
    ]:
        insert(db, "agent_research_judgments", revision=revision, lifecycle=lifecycle)
    assert db.execute("SELECT count(*) FROM agent_research_judgments").fetchone() == (5,)
    # The scientific revision operation can be one transaction with no lost history.
    db.execute("BEGIN IMMEDIATE")
    db.execute("UPDATE agent_research_judgments SET lifecycle='superseded' WHERE revision=1")
    insert(db, "agent_research_judgments", revision=6)
    db.commit()
    assert db.execute(
        "SELECT revision FROM agent_research_judgments WHERE lifecycle='active'"
    ).fetchall() == [(6,)]


@pytest.mark.parametrize("research", [False, True])
def test_backup_restore_accepts_complete_old_and_new_schemas_without_mutation(
    db, tmp_path, research
):
    if research:
        seed_research(db)
    path = tmp_path / "backup.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None)) as restored:
        db.backup(restored)
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
    ) as readonly:
        before = list(readonly.iterdump())
        _verify_private(readonly, OWNER)
        assert list(readonly.iterdump()) == before
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as reopened:
        with closing(sqlite3.connect(path, isolation_level=None)) as backup:
            backup.backup(reopened)
        schema.ensure_research_schema(reopened)
        _verify_private(reopened, OWNER)
        assert installed_tables(reopened) & TABLES == TABLES
        assert reopened.execute("PRAGMA foreign_key_check").fetchall() == []
        if research:
            assert reopened.execute("SELECT relation FROM agent_mechanism_entries").fetchall() == [
                ("unknown",)
            ]


@pytest.mark.parametrize("missing", sorted(TABLES))
def test_recovery_rejects_partial_new_tables_including_missing_marker(db, missing):
    schema.ensure_research_schema(db)
    db.execute(f"DROP TABLE {missing}")
    before = list(db.iterdump())
    with pytest.raises(OperationError, match="private_schema_invalid"):
        _verify_private(db, OWNER)
    assert list(db.iterdump()) == before


@pytest.mark.parametrize("marker", [[], [(1, 3)], [(2, 1)], [(1, 1), (2, 1)]])
def test_recovery_rejects_missing_illegal_or_duplicate_version_marker(db, marker):
    schema.ensure_research_schema(db)
    db.execute("DROP TABLE agent_research_schema")
    db.execute("CREATE TABLE agent_research_schema(singleton INTEGER,version INTEGER)")
    db.executemany("INSERT INTO agent_research_schema VALUES(?,?)", marker)
    before = list(db.iterdump())
    with pytest.raises(OperationError, match="private_schema_invalid"):
        _verify_private(db, OWNER)
    assert list(db.iterdump()) == before
    with pytest.raises(ValueError, match="unsupported or incomplete"):
        schema.ensure_research_schema(db)
