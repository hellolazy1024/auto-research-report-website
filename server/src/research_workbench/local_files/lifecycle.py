"""Idempotent erasure called by the mandatory revocation replay gate."""

import json
import os
import shutil


def purge_file(store, db, owner, file_id, now):
    from ..agent_storage.revocation_log import _scrub_identity_copies, _tombstone
    from .service import LocalFileService

    with store.transaction(owner):
        _tombstone(db, "local_file", file_id, now, 1)
        _tombstone(db, "local_file", "local_file:" + file_id, now, 1)
        source = "local_file:" + file_id
        # Record dependencies before deleting index nodes and their refs.
        from ..agent_storage.user_kb_store import _derived_sources

        derived = _derived_sources(db, source)
        notes = [
            r[0]
            for r in db.execute(
                "SELECT target_id FROM agent_source_refs WHERE source_id=? AND target_type='note'",
                (source,),
            )
        ]
        notes = list(
            set(notes)
            | {
                r[0]
                for key in derived
                for r in db.execute("SELECT note_id FROM highlight_notes WHERE source_id=?", (key,))
            }
        )
        turns = {
            r[0]
            for r in db.execute(
                "SELECT target_id FROM agent_source_refs WHERE source_id=? AND target_type='turn'",
                (source,),
            )
        }
        citations = []
        for row in db.execute(
            "SELECT turn_id,seq,payload_json FROM agent_turn_events WHERE event_type='citation.attached' AND json_extract(payload_json,'$.fileId')=?",
            (file_id,),
        ):
            old = json.loads(row["payload_json"])
            marker = {
                key: value
                for key, value in old.items()
                if key
                in {"citationId", "messageId", "resourceId", "fileId", "parseVersion", "locationId"}
            }
            marker.update(sourceState="deleted", sourceMessage="来源已删除", label="来源已删除")
            citations.append((row["turn_id"], row["seq"], marker))
            turns.add(row["turn_id"])
        for turn in turns:
            notice = dict(fileId=file_id, sourceState="deleted", message="来源已删除")
            db.execute(
                "INSERT OR REPLACE INTO note_sync_cursors VALUES(?,?,?)",
                (
                    "@local-files:deleted:" + turn + ":" + file_id,
                    json.dumps(notice, ensure_ascii=False),
                    now,
                ),
            )
        _scrub_identity_copies(store, db, {file_id}, now, kind="local_file")
        for turn, seq, marker in citations:
            db.execute(
                "UPDATE agent_turn_events SET payload_json=?,source_refs_json='[]' WHERE turn_id=? AND seq=?",
                (json.dumps(marker, ensure_ascii=False), turn, seq),
            )
            db.execute(
                "DELETE FROM agent_source_refs WHERE target_type='event' AND target_id=?",
                (f"{turn}:{seq}",),
            )
        for note_id in notes:
            db.execute(
                "UPDATE highlight_notes SET highlight_text='',source_archived=1,updated_at=? WHERE note_id=?",
                (now, note_id),
            )
            store._delete_nodes(
                db,
                [
                    r[0]
                    for r in db.execute(
                        "SELECT node_id FROM kb_nodes WHERE note_id=? AND retention_class='source_excerpt'",
                        (note_id,),
                    )
                ],
            )
            wire = db.execute(
                "SELECT node_id,body FROM kb_nodes WHERE note_id=? AND kind='notes_wire_metadata'",
                (note_id,),
            ).fetchone()
            if wire:
                event = json.loads(wire["body"])
                event["target"] = {
                    k: v
                    for k, v in event.get("target", {}).items()
                    if k in {"fileId", "parseVersion", "locationId", "sessionId"}
                }
                db.execute(
                    "UPDATE kb_nodes SET body=?,search_text=? WHERE node_id=?",
                    (json.dumps(event), "", wire["node_id"]),
                )
        db.execute(
            "UPDATE kb_sources SET state='deleted',title='',updated_at=? WHERE source_key=?",
            (now, source),
        )
        store._delete_nodes(
            db,
            [r[0] for r in db.execute("SELECT node_id FROM kb_nodes WHERE source_id=?", (source,))],
        )
        db.execute("DELETE FROM local_file_locations WHERE file_id=?", (file_id,))
        db.execute("DELETE FROM local_file_pages WHERE file_id=?", (file_id,))
        db.execute("DELETE FROM local_file_versions WHERE file_id=?", (file_id,))
        db.execute("DELETE FROM local_file_bindings WHERE file_id=?", (file_id,))
        db.execute(
            "UPDATE local_file_jobs SET state='cancelled',claim_token=NULL,lease_until=0 WHERE file_id=?",
            (file_id,),
        )
        db.execute(
            "UPDATE local_file_uploads SET descriptor='[]',reserved_bytes=0,reserved_files=0 WHERE file_id=?",
            (file_id,),
        )
        db.execute(
            "UPDATE local_files SET state='deleted',phase='deleted',filename='',error_json=NULL,deleted_at=COALESCE(deleted_at,?),updated_at=? WHERE file_id=?",
            (now, now, file_id),
        )
        store._bump(db, generation=True)
        db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts,rank) VALUES('integrity-check',1)")
    # Only a validated generated UUID is used as a relative name in this directory.
    service = object.__new__(LocalFileService)
    service.root = store.data_dir
    with service.directory(owner) as fd:
        for name in os.listdir(fd):
            if name.startswith("parse-" + file_id + "-"):
                try:
                    shutil.rmtree(name, dir_fd=fd)
                except FileNotFoundError:
                    pass
        try:
            os.unlink(file_id + ".raw", dir_fd=fd)
            os.fsync(fd)
        except FileNotFoundError:
            pass
