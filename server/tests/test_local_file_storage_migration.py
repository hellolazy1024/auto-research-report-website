"""Compact storage preserves legacy values, FTS, IDs, and transactional retry."""

import json
import sqlite3
from contextlib import closing

import pytest
import test_local_files as harness

from research_workbench.agent_storage.recovery import OperationError, _verify_private
from research_workbench.agent_storage.user_kb_store import _execute_schema, build_search_text
from research_workbench.local_files import schema
from research_workbench.local_files.service import json_text

OWNER = harness.OWNER
env, files, no_network = harness.env, harness.files, harness.no_network


def remove_local_schema(db):
    for view in ("local_files_read", "local_file_locations_read"):
        db.execute("DROP VIEW " + view)
    for table in (
        "local_file_storage_schema",
        "local_file_pages",
        "local_file_locations",
        "local_file_versions",
        "local_file_jobs",
        "local_file_uploads",
        "local_file_bindings",
        "local_files",
    ):
        db.execute("DROP TABLE " + table)


@pytest.fixture
def legacy():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        _execute_schema(db)
        db.execute("INSERT INTO agent_kb_meta VALUES(1,?,1,1,0)", (OWNER,))
        remove_local_schema(db)
        for statement in schema.LEGACY_DDL:
            db.execute(statement)
        v1 = dict(totalPages=1, usablePages=[1], missing=[dict(page=1, code="gap")], issues=[])
        v2 = dict(totalPages=2, usablePages=[1, 2], missing=[], issues=[], metrics=dict(ocrCalls=1))
        db.execute(
            "INSERT INTO local_files VALUES('f','paper.pdf','pdf',123,'sha','ready','complete','v2',NULL,?,1,2,NULL)",
            (json_text(v2),),
        )
        db.executemany(
            "INSERT INTO local_file_versions VALUES('f',?,?)",
            [("v1", json_text(v1)), ("v2", json_text(v2))],
        )
        db.execute(
            "INSERT INTO kb_sources(source_key,source_id,source_type,source_version,state,created_at,updated_at) VALUES('local_file:f','f','local_file','v2','ready',1,2)"
        )
        geometry = dict(
            kind="pdf", page=1, bbox=[1, 2, 3, 4], pageWidth=595, pageHeight=842, rotation=0
        )
        locations = [
            ("v1", geometry),
            ("v1", {k: v for k, v in geometry.items() if k != "rotation"}),
            ("v1", dict(geometry, pageWidth=600, pageHeight=None, charStart=4, charEnd=10)),
            ("v1", dict(kind="text", lineStart=4, lineEnd=5, paragraph=2, charStart=8, charEnd=19)),
            ("v2", dict(geometry, pageWidth=595.0, pageHeight=842.0, rotation=90)),
            ("v2", dict(geometry, page=2, pageWidth=None, extra=dict(unknown="preserve"))),
        ]
        for index, (version, location) in enumerate(locations):
            text = f"needle full body {index} 汉字 AI description"
            title = f"paper.pdf · segment {index}"
            node_id, location_id = f"stable-node-{index}", f"stable-location-{index}"
            db.execute(
                "INSERT INTO kb_nodes(node_id,source_id,level,kind,retention_class,title,body,search_text,created_at,updated_at) VALUES(?,'local_file:f',3,'local_file_segment','source_excerpt',?,?,?,1,2)",
                (node_id, title, text, build_search_text(title + " " + text)),
            )
            db.execute(
                "INSERT INTO local_file_locations VALUES(?,'f',?,?,?,?,'vision',0,?,?)",
                (location_id, version, node_id, index, json_text(location), text, title),
            )
        db.execute(
            "INSERT INTO agent_source_refs VALUES('local_file:f','message','historical-answer')"
        )
        db.execute("INSERT INTO agent_source_refs VALUES('local_file:f','note','historical-note')")
        yield db


def records(db, table):
    return [
        (*row[:5], json.loads(row[5]), *row[6:])
        for row in db.execute(
            f"SELECT location_id,file_id,parse_version,node_id,ordinal,location_json,representation,ai_reviewed,text,title FROM {table} ORDER BY ordinal"
        )
    ]


def test_legacy_migration_is_lossless_reentrant_and_backup_verifiable(legacy):
    before = records(legacy, "local_file_locations")
    nodes = legacy.execute("SELECT * FROM kb_nodes ORDER BY id").fetchall()
    versions = legacy.execute("SELECT * FROM local_file_versions ORDER BY parse_version").fetchall()
    refs = legacy.execute("SELECT * FROM agent_source_refs").fetchall()
    _verify_private(legacy, OWNER)  # Complete pre-scope legacy backup, untouched.
    schema.install_schema(legacy)
    assert schema.schema_current(legacy)
    assert records(legacy, "local_file_locations_read") == before
    assert legacy.execute("SELECT * FROM kb_nodes ORDER BY id").fetchall() == nodes
    assert (
        legacy.execute("SELECT * FROM local_file_versions ORDER BY parse_version").fetchall()
        == versions
    )
    assert legacy.execute("SELECT * FROM agent_source_refs").fetchall() == refs
    assert "coverage_json" not in schema._columns(legacy, "local_files")
    assert not {"text", "title"} & schema._columns(legacy, "local_file_locations")
    assert legacy.execute("SELECT count(*) FROM local_file_pages").fetchone()[0] == 3
    # Exact JSON types, absent keys, explicit nulls, and exceptional geometry survive.
    assert (
        "595.0"
        in legacy.execute(
            "SELECT location_json FROM local_file_locations_read WHERE ordinal=4"
        ).fetchone()[0]
    )
    assert legacy.execute("PRAGMA foreign_key_check").fetchall() == []
    assert legacy.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert legacy.execute(
        "SELECT count(*) FROM kb_nodes_fts WHERE kb_nodes_fts MATCH 'needle'"
    ).fetchone()[0] == len(before)
    legacy.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts,rank) VALUES('integrity-check',1)")
    snapshot = list(legacy.iterdump())
    schema.install_schema(legacy)
    _verify_private(legacy, OWNER)
    assert list(legacy.iterdump()) == snapshot


@pytest.mark.parametrize("fault", ["body", "title", "missing_node", "coverage"])
def test_ambiguous_old_copies_fail_without_losing_either_value(legacy, fault):
    if fault in {"body", "title"}:
        legacy.execute(f"UPDATE kb_nodes SET {fault}='different' WHERE node_id='stable-node-0'")
    elif fault == "missing_node":
        legacy.execute("DELETE FROM kb_nodes WHERE node_id='stable-node-0'")
    else:
        legacy.execute("UPDATE local_files SET coverage_json='{}'")
    snapshot = list(legacy.iterdump())
    with pytest.raises(ValueError, match="local file migration"):
        schema.install_schema(legacy)
    assert list(legacy.iterdump()) == snapshot
    assert not schema.schema_current(legacy)


def test_mid_migration_write_failure_rolls_back_and_retry_succeeds(legacy, monkeypatch):
    snapshot = list(legacy.iterdump())
    original = schema.write_pages

    def fail_after_write(*args):
        original(*args)
        raise sqlite3.OperationalError("injected page write failure")

    monkeypatch.setattr(schema, "write_pages", fail_after_write)
    with pytest.raises(sqlite3.OperationalError, match="injected"):
        schema.install_schema(legacy)
    assert list(legacy.iterdump()) == snapshot
    monkeypatch.setattr(schema, "write_pages", original)
    schema.install_schema(legacy)
    assert schema.schema_current(legacy)
    assert len(records(legacy, "local_file_locations_read")) == 6


def test_installer_never_commits_its_callers_transaction_and_backfills_current_version(legacy):
    legacy.execute("DELETE FROM local_file_versions WHERE parse_version='v2'")
    before = list(legacy.iterdump())
    legacy.execute("BEGIN IMMEDIATE")
    schema.install_schema(legacy)
    assert legacy.in_transaction
    assert legacy.execute("SELECT coverage_json FROM local_files_read").fetchone()[0] != "{}"
    assert legacy.execute("SELECT count(*) FROM local_file_versions").fetchone()[0] == 2
    legacy.rollback()
    assert list(legacy.iterdump()) == before
    schema.install_schema(legacy)
    assert schema.schema_current(legacy)


def legacy_storage_fixture(db):
    """Recreate pre-compaction tables only in an isolated test database."""
    names = (
        "local_files",
        "local_file_versions",
        "local_file_bindings",
        "local_file_uploads",
        "local_file_jobs",
        "local_file_locations",
    )
    saved = {}
    for name in names:
        view = name + "_read" if name in {"local_files", "local_file_locations"} else name
        cursor = db.execute("SELECT * FROM " + view)
        saved[name] = ([d[0] for d in cursor.description], [tuple(r) for r in cursor])
    remove_local_schema(db)
    for statement in schema.LEGACY_DDL:
        db.execute(statement)
    db.execute("ALTER TABLE local_file_jobs ADD COLUMN retry_plan_json TEXT NOT NULL DEFAULT '{}'")
    for name in names:
        columns, rows = saved[name]
        db.executemany(
            f"INSERT INTO {name}({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",
            rows,
        )


def test_owner_open_migrates_old_owner_and_preserves_live_content(files, env):
    import test_local_file_original_notes as notes
    import test_local_files_joint_repair as answers

    text = "标题😀\n\n  保留缩进\n\n尾段"
    file = harness.ready(files, text=text)
    client = notes.notes_client(files, env)
    event = notes.event_for(files, file, text)
    wrote, note_path = notes.put(client, event)
    assert wrote.status_code == 200, wrote.text
    old_note = client.get(note_path).json()
    turn, events, status = answers.ask(files, file)
    assert status["state"] == "completed", events.text
    old_answer = answers.assistant(files, turn)
    assert old_answer["citations"]
    old_sources = client.get("/api/agent/turns/" + turn["turnId"] + "/sources").json()
    file_id = file["fileId"]
    before = files[1].content(OWNER, file_id, session_id=files[4])
    # Re-create the exact old local-file tables inside this isolated fixture.
    with env.kb.transaction(OWNER) as db:
        legacy_storage_fixture(db)
    assert env.kb.pool.evict(OWNER)
    after = files[1].content(OWNER, file_id, session_id=files[4])
    assert after == before
    assert answers.assistant(files, turn) == old_answer
    assert client.get(note_path).json() == old_note
    assert client.get("/api/agent/turns/" + turn["turnId"] + "/sources").json() == old_sources
    with env.kb.connection(OWNER) as db:
        assert schema.schema_current(db)
        assert db.execute("SELECT schema_version FROM agent_kb_meta").fetchone()[0] == 1


def test_shared_pages_are_erased_with_all_file_versions(files):
    import pymupdf

    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((40, 60), "Complete scientific text with stable native PDF geometry. " * 3)
        raw = document.tobytes()
    file = harness.ready(files, text=raw, filename="shared-page.pdf")
    file_id = file["fileId"]
    with files[1].kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM local_file_pages WHERE file_id=?", (file_id,)
            ).fetchone()[0]
            == 1
        )
    files[1].delete(OWNER, file_id)
    with files[1].kb.connection(OWNER) as db:
        for table in ("local_file_pages", "local_file_locations", "local_file_versions"):
            assert (
                db.execute(f"SELECT count(*) FROM {table} WHERE file_id=?", (file_id,)).fetchone()[
                    0
                ]
                == 0
            )
        assert (
            db.execute(
                "SELECT count(*) FROM kb_nodes WHERE source_id=?", ("local_file:" + file_id,)
            ).fetchone()[0]
            == 0
        )
        db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts,rank) VALUES('integrity-check',1)")


@pytest.mark.parametrize("missing", ["local_file_pages", "local_file_storage_schema"])
def test_backup_verifier_rejects_partial_compact_schema_without_repair(legacy, missing):
    schema.install_schema(legacy)
    legacy.execute("DROP TABLE " + missing)
    before = list(legacy.iterdump())
    with pytest.raises(OperationError):
        _verify_private(legacy, OWNER)
    assert list(legacy.iterdump()) == before


def test_unpublished_coverage_is_never_silently_discarded(legacy):
    legacy.execute("UPDATE local_files SET parse_version=NULL")
    before = list(legacy.iterdump())
    with pytest.raises(ValueError, match="coverage without published version"):
        schema.install_schema(legacy)
    assert list(legacy.iterdump()) == before


def test_backup_verifier_preserves_case_of_json_location_fields(legacy):
    schema.install_schema(legacy)
    sql = legacy.execute(
        "SELECT sql FROM sqlite_master WHERE name='local_file_locations_read'"
    ).fetchone()[0]
    legacy.execute("DROP VIEW local_file_locations_read")
    legacy.execute(sql.replace("$.pageWidth", "$.pagewidth"))
    with pytest.raises(OperationError):
        _verify_private(legacy, OWNER)


def test_old_database_copy_drop_columns_backup_and_restore_are_lossless(legacy, tmp_path):
    import hashlib

    source, candidate, backup, restored = [
        tmp_path / (name + ".sqlite3") for name in ("source", "candidate", "backup", "restored")
    ]
    before = records(legacy, "local_file_locations")
    versions = legacy.execute("SELECT * FROM local_file_versions ORDER BY parse_version").fetchall()
    with closing(sqlite3.connect(source)) as original:
        legacy.backup(original)
    original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
        _verify_private(original, OWNER)
        with closing(sqlite3.connect(candidate, isolation_level=None)) as db:
            original.backup(db)
            schema.install_schema(db)
            assert "coverage_json" not in schema._columns(db, "local_files")
            assert not {"text", "title"} & schema._columns(db, "local_file_locations")
            assert records(db, "local_file_locations_read") == before
            with closing(sqlite3.connect(backup)) as saved:
                db.backup(saved)
    with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as saved:
        _verify_private(saved, OWNER)
        with closing(sqlite3.connect(restored, isolation_level=None)) as db:
            saved.backup(db)
            schema.install_schema(db)
            _verify_private(db, OWNER)
            assert records(db, "local_file_locations_read") == before
            assert (
                db.execute("SELECT * FROM local_file_versions ORDER BY parse_version").fetchall()
                == versions
            )
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts,rank) VALUES('integrity-check',1)")
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_hash


def test_disk_copy_drop_column_failure_rolls_back_then_retries(legacy, tmp_path):
    class FailingDrop(sqlite3.Connection):
        fail_drop = True

        def execute(self, sql, *args):
            if self.fail_drop and sql == "ALTER TABLE local_file_locations DROP COLUMN text":
                raise sqlite3.OperationalError("injected DROP COLUMN failure")
            return super().execute(sql, *args)

    before = list(legacy.iterdump())
    with closing(
        sqlite3.connect(tmp_path / "candidate.sqlite3", isolation_level=None, factory=FailingDrop)
    ) as db:
        legacy.backup(db)
        with pytest.raises(sqlite3.OperationalError, match="DROP COLUMN"):
            schema.install_schema(db)
        assert list(db.iterdump()) == before
        assert {"text", "title"} <= schema._columns(db, "local_file_locations")
        assert "coverage_json" in schema._columns(db, "local_files")
        assert not schema.schema_current(db)
        db.fail_drop = False
        schema.install_schema(db)
        assert schema.schema_current(db)
        assert records(db, "local_file_locations_read") == records(legacy, "local_file_locations")
