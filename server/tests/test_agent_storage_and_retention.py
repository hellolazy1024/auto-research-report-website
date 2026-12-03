"""Physical report-location and FTS erasure checks against real owner stores."""

import json
import os

import pytest
import test_notes_memory_and_rbac_api as harness
from test_notes_hardening_regressions import (
    POSITION,
    SECRET,
    export,
    service,
)
from test_notes_hardening_regressions import (
    location_vectors as shared_location_vectors,
)
from test_notes_memory_and_rbac_api import NOW, OWNER, REPORT, item_path, note_event

from research_workbench.agent_notes.validation import json_bytes
from research_workbench.agent_storage.cold_retention import apply_report_cold_archive
from research_workbench.agent_storage.control_schema import ControlSchemaError, _check_sidecars

api = harness.api
api_factory = harness.api_factory
database_factory = harness.database_factory
database_templates = harness.database_templates
python_signer = harness.python_signer
location_vectors = shared_location_vectors


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
@pytest.mark.parametrize(
    "replacement", ["absent", "safe", "symlink", "hardlink", "loose", "fifo", "unlinked"]
)
def test_sidecar_unlink_retry_revalidates_replacement(tmp_path, monkeypatch, suffix, replacement):
    target = tmp_path / "target"
    target.write_bytes(b"")
    target.chmod(0o600)
    snapshot = list(target.stat())
    snapshot[3] = 0
    name = "workbench.sqlite3" + suffix
    sidecar = tmp_path / name
    if replacement in {"safe", "loose"}:
        sidecar.write_bytes(b"")
        sidecar.chmod(0o600 if replacement == "safe" else 0o666)
    elif replacement == "symlink":
        sidecar.symlink_to(target)
    elif replacement == "hardlink":
        os.link(target, sidecar)
    elif replacement == "fifo":
        os.mkfifo(sidecar, 0o600)

    stat = os.stat
    observed = []

    def unlinked(path, *args, **kwargs):
        if path == name:
            assert kwargs["follow_symlinks"] is False
            observed.append(path)
            if len(observed) == 1 or replacement == "unlinked":
                return os.stat_result(snapshot)
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", unlinked)
    directory = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if replacement in {"absent", "safe"}:
            _check_sidecars(directory, "workbench.sqlite3")
        else:
            with pytest.raises(ControlSchemaError):
                _check_sidecars(directory, "workbench.sqlite3")
    finally:
        os.close(directory)
    assert len(observed) == (3 if replacement == "unlinked" else 2)


@pytest.mark.parametrize("transport", ["put", "batch"])
def test_shared_report_location_vectors_through_ingestion_archive_and_export(
    api, location_vectors, transport
):
    cutoff = NOW + 1
    api.report(cutoff=cutoff)
    for index, vector in enumerate(location_vectors):
        target = {"reportId": REPORT, **vector["input"]}
        event = note_event(f"location-{index}", target=target)
        response = api.put(event) if transport == "put" else api.batch([event])
        assert response.status_code == 200
        stored = api.request("GET", item_path(event["externalNoteId"])).json()
        assert stored["target"] == {"reportId": REPORT, **vector["expected"]}
    # Model a DB written by the vulnerable server as well as fresh ingestion.
    with api.kb.transaction(OWNER) as db:
        for row in db.execute(
            "SELECT node_id,body FROM kb_nodes WHERE kind='notes_wire_metadata'"
        ).fetchall():
            wire = json.loads(row["body"])
            wire["target"].update(
                sectionId=SECRET + "原文", anchor="wb-sel:v1?ptr=%2F" + SECRET + "%20body&s=0&e=1"
            )
            db.execute(
                "UPDATE kb_nodes SET body=? WHERE node_id=?", (json_bytes(wire).decode(), row[0])
            )
    assert apply_report_cold_archive(api.kb, OWNER, REPORT, now=cutoff)
    page = export(api, service(api, cutoff))
    assert len(page["events"]) == len(location_vectors)
    for event in page["events"]:
        assert event["target"] == {"reportId": REPORT, "sectionId": "/", "anchor": "/"}
        assert event["highlightText"] == ""
        assert SECRET not in json.dumps(event)
    with api.kb.connection(OWNER) as db:
        assert SECRET not in json.dumps([dict(row) for row in db.execute("SELECT * FROM kb_nodes")])


def test_wire_never_enters_fts_and_old_invisible_shadow_tokens_are_migrated_once(api):
    target = {**api.report(), "anchor": POSITION}
    assert api.put(note_event(target=target)).status_code == 200
    with api.kb.transaction(OWNER) as db:
        wire = db.execute("SELECT * FROM kb_nodes WHERE kind='notes_wire_metadata'").fetchone()
        # Exercise _node directly: service-level clearing cannot hide a failure.
        api.kb._node(
            db,
            wire["node_id"],
            wire["source_id"],
            level=3,
            kind="notes_wire_metadata",
            retention_class="user_note",
            title="",
            body=SECRET,
            note_id=wire["note_id"],
            now=NOW,
        )
        assert (
            db.execute(
                "SELECT search_text FROM kb_nodes WHERE node_id=?", (wire["node_id"],)
            ).fetchone()[0]
            == ""
        )
        assert all(
            SECRET.encode() not in bytes(row[0])
            for row in db.execute("SELECT block FROM kb_nodes_fts_data")
        )
        # Old writers indexed and then cleared it; even a clean visible body and
        # search_text leave obsolete FTS segments that require the migration.
        db.execute(
            "UPDATE kb_nodes SET body=?,search_text=? WHERE node_id=?",
            (wire["body"], SECRET, wire["node_id"]),
        )
        db.execute("UPDATE kb_nodes SET search_text='' WHERE node_id=?", (wire["node_id"],))
        db.execute(
            "DELETE FROM note_sync_cursors WHERE source_app='@notes-v1:migration:wire-fts-v2'"
        )
    with api.kb.connection(OWNER) as db:
        assert any(
            SECRET.encode() in bytes(row[0])
            for row in db.execute("SELECT block FROM kb_nodes_fts_data")
        )
    assert api.kb.pool.evict(OWNER)
    with api.kb.connection(OWNER) as db:
        assert db.execute("PRAGMA secure_delete").fetchone()[0] == 1
        assert all(
            SECRET.encode() not in bytes(row[0])
            for row in db.execute("SELECT block FROM kb_nodes_fts_data")
        )
        assert (
            db.execute(
                "SELECT cursor FROM note_sync_cursors WHERE source_app='@notes-v1:migration:wire-fts-v2'"
            ).fetchone()[0]
            == "true"
        )
        assert (
            db.execute("SELECT body FROM kb_nodes WHERE kind='notes_wire_metadata'").fetchone()[0]
            == wire["body"]
        )
    api.kb.verify_fts_integrity(OWNER)
