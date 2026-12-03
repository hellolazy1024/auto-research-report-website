"""Concrete R1 anti-resurrection, exact-provenance and bounded-replay probes."""

import gzip
import json
import os
import shutil
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest
from test_agent_v4_storage_and_kb import ADMIN, NOW, OTHER, OWNER, cold_path

from research_workbench.agent_storage import (
    ControlPlaneStore,
    ControlStoreError,
    RecoveryRequiredError,
    RevocationIntegrityError,
    RevocationReplayError,
    UserKBConnectionPool,
    archive_inactive_sessions,
    record_revocation,
    recovery_ready,
    replay_revocations,
)
from research_workbench.agent_storage import recovery as ops
from research_workbench.agent_storage import replay_scan as scan
from research_workbench.agent_storage import revocation_log as log
from research_workbench.archive_backup import backup_v4
from research_workbench.auth import AuthStore
from research_workbench.auth.local_admin import manage_local_admin
from research_workbench.auth.models import AuthError
from research_workbench.research import ResearchStore
from research_workbench.restore import restore_v4

from ._support import COMMIT


def facts(root):
    return [
        json.loads(line)["event"]
        for line in (root / "control/revocations.jsonl").read_bytes().splitlines()
    ]


def backup(control, target):
    result = backup_v4(control.database_path.parent, target, source_commit=COMMIT, dry_run=False)
    assert result["ok"], result
    return result["result"]["manifest_sha256"]


@pytest.mark.parametrize("action", ["logout-all", "disable", "rotate-password", "provision-rotate"])
def test_c1_auth_mutations_survive_t1_restore_without_current_state(
    control, tmp_path, monkeypatch, action
):
    data, authority = control.database_path.parent, tmp_path / "authority"
    log.write_recovery_layout(data, revocation_dir=authority)
    # A previous witnessed epoch reproduces the audit's checkpoint_mismatch branch.
    control.set_member_role(OWNER, "admin", actor_user_id=ADMIN)
    with control.transaction() as db:
        db.execute(
            "UPDATE wb_auth_members SET auth_provider='local',github_id=NULL,github_login='',username='local-owner' WHERE user_id=?",
            (OWNER,),
        )
        db.execute(
            "INSERT INTO wb_auth_local_credentials VALUES(?,?,?,?,?,?,?,NULL,0,NULL)",
            (OWNER, "local-owner", "local-owner", "old-hash", NOW, NOW, NOW),
        )
    auth = AuthStore(control.database_path, clock=lambda: NOW)
    token = auth.create_session_for_user(OWNER, 1000)
    pat = control.issue_notes_pat(OWNER, {"notes:read"}, expires_at=NOW + 1000)
    bundle = tmp_path / "bundle"
    digest = backup(control, bundle)
    before = len(facts(authority))
    if action == "logout-all":
        auth.revoke(token, all_sessions=True)
    else:
        monkeypatch.setattr(
            "research_workbench.auth.local_admin.hash_password", lambda _: "new-hash"
        )
        manage_local_admin(
            data,
            "local-owner",
            action="provision" if action == "provision-rotate" else action,
            rotate=action == "provision-rotate",
            password_out=tmp_path / "password",
        )
    events = facts(authority)
    assert len(events) == before + 1
    assert {k: events[-1][k] for k in ("kind", "min_epoch", "role", "status")} == {
        "kind": "role_epoch",
        "min_epoch": 3,
        "role": "admin",
        "status": "disabled" if action == "disable" else "active",
    }
    assert control.get_member_authz(OWNER)["authz_version"] == 3
    target = tmp_path / "restored"
    result = restore_v4(
        bundle, target, manifest_sha256=digest, revocation_dir=authority, dry_run=False
    )
    assert result["ok"], result
    restored = ControlPlaneStore(target / "workbench.sqlite3", clock=lambda: NOW)
    assert restored.get_member_authz(OWNER)["authz_version"] == 3
    with pytest.raises(ControlStoreError):
        restored.verify_notes_pat(pat)
    assert recovery_ready(target)["ready"]


def test_c1_failed_and_unauthorized_auth_mutations_append_nothing(enrolled, tmp_path):
    root = enrolled.database_path.parent / "revocations"
    auth = AuthStore(enrolled.database_path)
    before = (root / "control/revocations.jsonl").read_bytes()
    for run in (
        lambda: auth.update_member(OWNER, ADMIN, {"status": "disabled"}),
        lambda: auth.update_member(ADMIN, str(uuid4()), {"role": "viewer"}),
        lambda: auth.update_member(ADMIN, ADMIN, {"status": "disabled"}),
        lambda: enrolled.set_member_role(ADMIN, "viewer", actor_user_id=ADMIN),
        lambda: enrolled.set_member_status(str(uuid4()), "disabled", actor_user_id=ADMIN),
        lambda: enrolled.bump_authz_version(ADMIN, actor_user_id=OWNER),
        lambda: manage_local_admin(enrolled.database_path.parent, "absent", action="disable"),
    ):
        with pytest.raises((AuthError, ControlStoreError, ValueError)):
            run()
        assert (root / "control/revocations.jsonl").read_bytes() == before
    auth.revoke("nonexistent", all_sessions=True)
    assert (root / "control/revocations.jsonl").read_bytes() == before
    # The offline last-admin guard also precedes any irreversible fact.
    with enrolled.transaction() as db:
        db.execute(
            "UPDATE wb_auth_members SET auth_provider='local',github_id=NULL,github_login='',username='only-admin' WHERE user_id=?",
            (ADMIN,),
        )
        db.execute(
            "INSERT INTO wb_auth_local_credentials VALUES(?,?,?,?,?,?,?,NULL,0,NULL)",
            (ADMIN, "only-admin", "only-admin", "hash", NOW, NOW, NOW),
        )
    with pytest.raises(ValueError, match="last active"):
        manage_local_admin(enrolled.database_path.parent, "only-admin", action="disable")
    assert (root / "control/revocations.jsonl").read_bytes() == before


@pytest.mark.parametrize("missing", ["directory", "revocations.jsonl", "head.json"])
def test_c2_lost_owner_stream_fails_every_gate_before_ghost_restore(
    enrolled, private, tmp_path, missing
):
    data = enrolled.database_path.parent
    private.upsert_kb_source(OWNER, "url", source_type="url")
    note = private.upsert_highlight_note(
        OWNER,
        source_app="app",
        external_note_id="note",
        source_id="url",
        version=1,
        note_markdown="never resurrect",
    )["note_id"]
    bundle = tmp_path / "bundle"
    digest = backup(enrolled, bundle)
    private.delete_highlight_note(OWNER, note, version=2)
    assert replay_revocations(data)["ready"]
    stream = data / "revocations/owners" / OWNER
    if missing == "directory":
        shutil.rmtree(stream)
    else:
        (stream / missing).unlink()
    status = recovery_ready(data)
    assert not status["ready"] and status["code"] in {"revocation_missing", "revocation_corrupt"}
    for run in (
        lambda: replay_revocations(data),
        lambda: log.initialize_revocation_root(data / "revocations"),
        lambda: record_revocation(data, kind="memory", owner_user_id=OTHER, target_id="a"),
    ):
        with pytest.raises((RevocationIntegrityError, RecoveryRequiredError)):
            run()
    # An unrelated owner's gate must also notice loss of any enrolled stream.
    for owner in (OWNER, OTHER):
        with pytest.raises((RevocationIntegrityError, RecoveryRequiredError)):
            with private.connection(owner):
                pytest.fail("owner connection exposed")
    with pytest.raises(ops.OperationError):
        ops.verify_v4(data)
    with pytest.raises(ops.OperationError):
        backup_v4(data, tmp_path / "bad-backup", source_commit=COMMIT)
    target = tmp_path / "restored"
    with pytest.raises(ops.OperationError):
        restore_v4(
            bundle,
            target,
            manifest_sha256=digest,
            revocation_dir=data / "revocations",
            dry_run=False,
        )
    assert not (target / "workbench.sqlite3").exists()
    assert not (target / "private-agents" / OWNER / "agent_kb.sqlite3").exists()


@pytest.mark.parametrize("damage", ["missing", "checksum", "identity", "control"])
def test_c2_registry_is_required_and_authenticated(enrolled, damage):
    data, root = enrolled.database_path.parent, enrolled.database_path.parent / "revocations"
    registry = root / "streams.json"
    if damage == "missing":
        registry.unlink()
    elif damage == "control":
        shutil.rmtree(root / "control")
    else:
        value = json.loads(registry.read_text())
        if damage == "checksum":
            value["generation"] += 1
        else:
            value["streams"]["control"] = str(uuid4())
            unsigned = {k: v for k, v in value.items() if k != "sha256"}
            value["sha256"] = log.hashlib.sha256(log._json(unsigned)).hexdigest()
        registry.write_bytes(log._json(value) + b"\n")
    assert not recovery_ready(data)["ready"]
    with pytest.raises((RevocationIntegrityError, RecoveryRequiredError)):
        with enrolled.connection():
            pytest.fail("control connection exposed")


def test_c2_merge_monotonically_preserves_enrollment_including_empty_streams(tmp_path):
    first, second, destination = [
        tmp_path / name / "revocations" for name in ("one", "two", "merged")
    ]
    metadata = log.initialize_revocation_root(first)
    record_revocation(first.parent, kind="note", owner_user_id=OWNER, target_id="a")
    ops.copy_tree(first, second)
    # Empty enrolled streams must survive merging even without any event to import.
    with log._authority_lock(second):
        registry = log._registry_streams(second, metadata["deployment_id"])
        log._enroll_stream(second, metadata["deployment_id"], "owners/" + OTHER, registry)
    log.merge_revocation_roots(destination, [first, second])
    names = {"control", "owners/" + OWNER, "owners/" + OTHER}
    registry = json.loads((destination / "streams.json").read_text())
    assert set(registry["streams"]) == names
    log.merge_revocation_roots(destination, [first])
    assert set(json.loads((destination / "streams.json").read_text())["streams"]) == names
    shutil.rmtree(second / "owners" / OTHER)
    before = (destination / "streams.json").read_bytes()
    with pytest.raises((RevocationIntegrityError, RecoveryRequiredError)):
        log.merge_revocation_roots(destination, [second])
    assert (destination / "streams.json").read_bytes() == before


def test_c2_database_cursor_detects_stream_missing_from_registry(private):
    private.create_session(OWNER)
    record_revocation(private.data_dir, kind="note", owner_user_id=OWNER, target_id="a")
    assert replay_revocations(private.data_dir)["ready"]
    root = private.data_dir / "revocations"
    value = json.loads((root / "streams.json").read_text())
    del value["streams"]["owners/" + OWNER]
    value["sha256"] = log.hashlib.sha256(
        log._json({k: v for k, v in value.items() if k != "sha256"})
    ).hexdigest()
    (root / "streams.json").write_bytes(log._json(value) + b"\n")
    shutil.rmtree(root / "owners" / OWNER)
    with pytest.raises((RecoveryRequiredError, RevocationIntegrityError)) as exc:
        with private.connection(OWNER):
            pytest.fail("applied stream disappeared")
    assert exc.value.code in {"revocation_missing", "checkpoint_mismatch"}


def unrelated_content(private):
    private.upsert_kb_source(OWNER, "safe-source", source_type="url")
    session = private.create_session(OWNER, title="a draft 1")
    turn = private.create_turn(OWNER, session)
    message = private.append_message(
        OWNER, session, "Keep this unrelated draft unchanged. a 1", turn_id=turn
    )
    memory = private.propose_memory(OWNER, session, "a memory 1")
    note = private.upsert_highlight_note(
        OWNER,
        source_app="safe-app",
        external_note_id="safe-note",
        source_id="safe-source",
        version=1,
        note_markdown="a note 1",
        highlight_text="a highlight 1",
    )["note_id"]
    private.upsert_kb_node(
        OWNER, "safe-node", "safe-source", source_version=1, body="a node 1", title="a title 1"
    )
    with private.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_sessions SET summary='a summary 1',notepad_json=? WHERE session_id=?",
            (json.dumps({"text": "a 1", "choices": ["a", "1"], "id": "a"}), session),
        )
        db.execute(
            "INSERT INTO agent_tool_calls VALUES('safe-tool',?,'tool',?,?, '[]',?)",
            (
                turn,
                json.dumps({"query": "a", "choices": ["a", "1"]}),
                json.dumps({"text": "a result 1"}),
                NOW,
            ),
        )
        db.execute(
            "INSERT INTO agent_turn_events VALUES(?,1,'event',?,'[]',?)",
            (turn, json.dumps({"text": "a event 1"}), NOW),
        )
    return {
        "agent_sessions": ("session_id", session),
        "agent_messages": ("message_id", message),
        "agent_tool_calls": ("call_id", "safe-tool"),
        "agent_turn_events": ("turn_id", turn),
        "agent_memories": ("memory_id", memory),
        "highlight_notes": ("note_id", note),
        "kb_nodes": ("node_id", "safe-node"),
    }


def rows_at(db, identities):
    return {
        table: tuple(db.execute(f"SELECT * FROM {table} WHERE {column}=?", (identity,)).fetchone())
        for table, (column, identity) in identities.items()
    }


@pytest.mark.parametrize("kind", ["kb_node", "note", "memory", "session", "report"])
@pytest.mark.parametrize("target", ["a", "1"])
def test_c3_short_ids_never_scrub_unrelated_prose(private, kind, target):
    unrelated = unrelated_content(private)
    linked_session = private.create_session(OWNER)
    linked_turn = private.create_turn(OWNER, linked_session)
    private.upsert_kb_source(
        OWNER,
        target,
        source_type="report" if kind == "report" else "url",
        readable_until=NOW + 1000,
    )
    with private.transaction(OWNER) as db:
        if kind == "kb_node":
            db.execute(
                "INSERT INTO kb_nodes(node_id,source_id,level,kind,retention_class,body,created_at,updated_at) VALUES(?,?,1,'document','user_note','erase',?,?)",
                (target, "safe-source", NOW, NOW),
            )
        elif kind == "note":
            db.execute(
                "INSERT INTO highlight_notes(note_id,source_app,external_note_id,source_id,version,content_digest,created_at,updated_at,note_markdown) VALUES(?,'target-app',?,'safe-source',1,'digest',?,?,'erase')",
                (target, target, NOW, NOW),
            )
        elif kind == "memory":
            db.execute(
                "INSERT INTO agent_memories(memory_id,session_id,body,state,created_at,updated_at) VALUES(?,?,'erase','proposed',?,?)",
                (target, linked_session, NOW, NOW),
            )
        elif kind == "session":
            db.execute(
                "INSERT INTO agent_sessions(session_id,title,created_at,last_active_at) VALUES(?,'erase',?,?)",
                (target, NOW, NOW),
            )
        field = "node_id" if kind == "kb_node" else kind + "_id"
        db.execute(
            "INSERT INTO agent_messages VALUES('linked-message',?,?,'assistant','erase',?,?)",
            (linked_session, linked_turn, json.dumps([{field: target}]), NOW),
        )
        db.execute(
            "INSERT INTO agent_tool_calls VALUES('linked-tool',?,'tool',?,'{}','[]',?)",
            (linked_turn, json.dumps({"provenance": {field: target}, "text": "erase"}), NOW),
        )
        db.execute(
            "INSERT INTO agent_turn_events VALUES(?,1,'event',?,'[]',?)",
            (linked_turn, json.dumps({"provenance": {field: target}}), NOW),
        )
        before = rows_at(db, unrelated)
    record_revocation(private.data_dir, kind=kind, owner_user_id=OWNER, target_id=target)
    assert replay_revocations(private.data_dir)["ready"]
    with private.connection(OWNER) as db:
        assert rows_at(db, unrelated) == before
        assert db.execute(
            "SELECT body,source_refs_json FROM agent_messages WHERE message_id='linked-message'"
        ).fetchone()[:] == ("", "[]")
        assert db.execute(
            "SELECT input_json,output_json FROM agent_tool_calls WHERE call_id='linked-tool'"
        ).fetchone()[:] == ("{}", "{}")
        assert (
            db.execute(
                "SELECT payload_json FROM agent_turn_events WHERE turn_id=?", (linked_turn,)
            ).fetchone()[0]
            == "{}"
        )
        assert log.private_identity_denied(db, kind, target)
        if kind == "kb_node":
            assert not db.execute("SELECT 1 FROM kb_nodes WHERE node_id=?", (target,)).fetchone()


def test_c3_cold_streaming_keeps_prose_and_scrubs_exact_provenance(private):
    at = NOW - 181 * 86400
    safe = private.create_session(OWNER, title="a title", now=at)
    private.append_message(OWNER, safe, "a unrelated cold draft", now=at)
    linked = private.create_session(OWNER, now=at)
    message = private.append_message(OWNER, linked, "erase cold copy", now=at)
    with private.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_messages SET source_refs_json=? WHERE message_id=?",
            ('[{"node_id":"a"}]', message),
        )
    assert archive_inactive_sessions(private, OWNER) == 2
    path = cold_path(private, safe)
    original = path.read_bytes()
    record_revocation(private.data_dir, kind="kb_node", owner_user_id=OWNER, target_id="a")
    assert replay_revocations(private.data_dir)["ready"]
    assert path.read_bytes() == original
    assert b"erase cold copy" not in gzip.decompress(cold_path(private, linked).read_bytes())


@pytest.mark.parametrize(
    "attack", ["before-copy", "during-copy", "after-copy", "directory-symlink"]
)
def test_h1_restore_authenticates_staged_bytes_before_any_sqlite_open(
    enrolled, tmp_path, monkeypatch, capsys, attack
):
    bundle = tmp_path / "bundle"
    digest = backup(enrolled, bundle)
    target = tmp_path / "target"
    original_copy, original_read = ops.copy_file, os.read
    attacked = False

    def copy(source, dest, **kwargs):
        nonlocal attacked
        if source == bundle / "workbench.sqlite3" and not attacked and attack != "during-copy":
            attacked = True
            if attack == "before-copy":
                with closing(sqlite3.connect(source)) as db, db:
                    db.execute("INSERT INTO wb_runtime_meta VALUES('tamper','valid-but-untrusted')")
            elif attack == "directory-symlink":
                replacement = tmp_path / "replacement"
                bundle.rename(replacement)
                bundle.symlink_to(replacement, target_is_directory=True)
            if attack == "after-copy":
                original_copy(source, dest, **kwargs)
                with dest.open("r+b") as stream:
                    stream.seek(128)
                    stream.write(b"changed")
                return
        return original_copy(source, dest, **kwargs)

    def read(fd, size):
        nonlocal attacked
        if (
            attack == "during-copy"
            and not attacked
            and os.readlink(f"/proc/self/fd/{fd}") == str(bundle / "workbench.sqlite3")
            and os.lseek(fd, 0, os.SEEK_CUR) >= 65536
        ):
            attacked = True
            # Alter a not-yet-copied byte while the pinned source descriptor is open.
            with (bundle / "workbench.sqlite3").open("r+b") as stream:
                stream.seek(65536)
                prior = stream.read(1)
                stream.seek(65536)
                stream.write(bytes([prior[0] ^ 1]))
        return original_read(fd, size)

    original_candidate = ops.bundle_candidate

    def candidate(*args, **kwargs):
        # Initial manifest verification is complete; attack only the actual copy.
        monkeypatch.setattr(ops, "copy_file", copy)
        if attack == "during-copy":
            monkeypatch.setattr(os, "read", read)
        return original_candidate(*args, **kwargs)

    monkeypatch.setattr(ops, "bundle_candidate", candidate)
    monkeypatch.setattr(
        ops,
        "verify_candidate",
        lambda *a, **k: pytest.fail("tampered staging reached SQLite verification"),
    )
    from research_workbench.operations import _run_v4

    code = _run_v4(
        [
            "restore-v4",
            "--backup-dir",
            str(bundle),
            "--target-dir",
            str(target),
            "--manifest-sha256",
            digest,
            "--revocation-dir",
            str(enrolled.database_path.parent / "revocations"),
            "--execute",
        ]
    )
    result = json.loads(capsys.readouterr().out)
    assert attacked and not result["ok"]
    assert code == (3 if attack == "directory-symlink" else 5), result
    assert not target.exists()


class ObservedDB:
    def __init__(self, db):
        self.db, self.queries, self.batches = db, [], []

    def execute(self, sql, params=()):
        self.queries.append(sql)
        cursor = self.db.execute(sql, params)
        owner = self

        class Cursor:
            def fetchall(self):
                rows = cursor.fetchall()
                owner.batches.append(
                    (
                        len(rows),
                        sum(
                            len(v.encode()) if isinstance(v, str) else 0
                            for row in rows
                            for v in row
                        ),
                    )
                )
                return rows

            def __getattr__(self, name):
                return getattr(cursor, name)

            def __iter__(self):
                return iter(cursor)

        return Cursor()

    def __getattr__(self, name):
        return getattr(self.db, name)


def test_h2_replay_scans_all_keyset_pages_with_cell_and_batch_byte_limits(private):
    session = private.create_session(OWNER)
    turn = private.create_turn(OWNER, session)
    private.upsert_kb_source(OWNER, "safe", source_type="url")
    private.upsert_kb_source(OWNER, "a", source_type="kb_node")
    with private.transaction(OWNER) as db:
        for index in range(317):
            db.execute(
                "INSERT INTO agent_messages VALUES(?,?,?,'assistant','erase','[\"a\"]',?)",
                (f"message-{index}", session, turn, NOW),
            )
            payload = json.dumps({"node_id": "a", "padding": "x" * (48 * 1024)})
            db.execute(
                "INSERT INTO agent_turn_events VALUES(?,?,'event',?,'[]',?)",
                (turn, index + 1, payload, NOW),
            )
            db.execute(
                "INSERT INTO agent_tool_calls VALUES(?,?,'tool',?,'{}','[]',?)",
                (f"tool-{index}", turn, payload, NOW),
            )
            db.execute(
                "INSERT INTO kb_nodes(node_id,source_id,level,kind,retention_class,body,created_at,updated_at) VALUES(?,'safe',1,'document','user_note','a prose',?,?)",
                (f"node-{index}", NOW, NOW),
            )
            db.execute(
                "INSERT INTO kb_nodes(node_id,source_id,level,kind,retention_class,body,created_at,updated_at) VALUES(?,'a',1,'document','user_note','linked',?,?)",
                (f"linked-node-{index}", NOW, NOW),
            )
        # Include the minimum rowid: keyset scans must not assume positive keys.
        db.execute(
            "INSERT INTO agent_messages(rowid,message_id,session_id,turn_id,role,body,source_refs_json,created_at) VALUES(?, 'negative',?,?,'assistant','erase','[\"a\"]',?)",
            (-(2**63), session, turn, NOW),
        )
        # Huge unrelated prose must never cross the replay boundary.
        db.execute(
            "UPDATE agent_messages SET body=? WHERE message_id='message-0'",
            ("a" * (2 * scan.CELL_BYTES),),
        )
        observed = ObservedDB(db)
        log._scrub_identity_copies(
            log._bound_kb(private.data_dir, db), observed, {"a"}, NOW, kind="kb_node"
        )
        assert (
            db.execute(
                "SELECT count(*) FROM agent_messages WHERE body='' AND source_refs_json='[]'"
            ).fetchone()[0]
            == 318
        )
        assert (
            db.execute("SELECT count(*) FROM agent_turn_events WHERE payload_json='{}'").fetchone()[
                0
            ]
            == 317
        )
        assert (
            db.execute("SELECT count(*) FROM agent_tool_calls WHERE input_json='{}'").fetchone()[0]
            == 317
        )
        assert db.execute("SELECT count(*) FROM kb_nodes WHERE body='a prose'").fetchone()[0] == 317
        assert max(rows for rows, _ in observed.batches) <= scan.PAGE_ROWS
        assert max(size for _, size in observed.batches) <= scan.BATCH_BYTES
        assert db.execute("SELECT count(*) FROM kb_nodes WHERE source_id='a'").fetchone()[0] == 0
        keysets = [
            q for q in observed.queries if "ORDER BY rowid ASC LIMIT ?" in q and "length(CAST(" in q
        ]
        assert sum("FROM agent_messages" in q for q in keysets) >= 5
        assert sum("FROM agent_turn_events" in q for q in keysets) >= 5
        assert sum("FROM kb_nodes" in q for q in keysets) >= 5
        assert all("SELECT *" not in q for q in observed.queries)


@pytest.mark.parametrize("column", ["source_refs_json", "input_json", "notepad_json"])
def test_h2_oversized_structured_cell_fails_before_payload_fetch(private, column):
    session = private.create_session(OWNER)
    turn = private.create_turn(OWNER, session)
    table = {
        "source_refs_json": "agent_messages",
        "input_json": "agent_tool_calls",
        "notepad_json": "agent_sessions",
    }[column]
    with private.transaction(OWNER) as db:
        db.execute(
            "INSERT INTO agent_messages VALUES('m',?,?,'assistant','keep','[]',?)",
            (session, turn, NOW),
        )
        db.execute(
            "INSERT INTO agent_tool_calls VALUES('c',?,'tool','{}','{}','[]',?)", (turn, NOW)
        )
        db.execute(
            f"UPDATE {table} SET {column}=?",
            (json.dumps({"node_id": "a", "padding": "x" * scan.CELL_BYTES}),),
        )
        observed = ObservedDB(db)
        with pytest.raises(RevocationReplayError):
            log._scrub_identity_copies(
                log._bound_kb(private.data_dir, db), observed, {"a"}, NOW, kind="kb_node"
            )
        assert not any(
            q.startswith("SELECT rowid,") and f"FROM {table} WHERE (rowid=" in q
            for q in observed.queries
        )
    record_revocation(private.data_dir, kind="kb_node", owner_user_id=OWNER, target_id="a")
    with pytest.raises(RevocationReplayError):
        with private.connection(OWNER):
            pytest.fail("oversized replay exposed a connection")


@pytest.mark.parametrize("marker", ["regular", "symlink"])
@pytest.mark.parametrize(
    "entrypoint",
    ["control", "auth", "research-read", "research-write", "pool-open", "pool-pooled", "store"],
)
def test_m1_pending_restore_blocks_every_storage_gate(
    enrolled, private, tmp_path, marker, entrypoint
):
    data = enrolled.database_path.parent
    research = ResearchStore(enrolled.database_path, clock=lambda: NOW)
    pool = UserKBConnectionPool(data)
    with pool.acquire(OWNER):
        pass
    pending = data / "restore-pending.json"
    if marker == "regular":
        pending.write_text("{}")
        pending.chmod(0o600)
    else:
        pending.symlink_to(tmp_path / "absent-marker-target")
    gate = {
        "control": enrolled.connection,
        "auth": AuthStore(enrolled.database_path).connection,
        "research-read": lambda: research._connection(),
        "research-write": lambda: research._connection(write=True),
        "pool-open": lambda: pool.acquire(OTHER),
        "pool-pooled": lambda: pool.acquire(OWNER),
        "store": lambda: private.connection(OWNER),
    }[entrypoint]
    try:
        with pytest.raises(RecoveryRequiredError) as exc:
            with gate():
                pytest.fail("pending restore exposed a connection")
        assert exc.value.code == "recovery_pending"
        assert not recovery_ready(data)["ready"]
    finally:
        pool.close_all()


def test_m1_offline_verify_replay_can_complete_pending_restore(enrolled, private):
    data = enrolled.database_path.parent
    private.create_session(OWNER)
    record_revocation(data, kind="note", owner_user_id=OWNER, target_id="a")
    pending = data / "restore-pending.json"
    pending.write_text("{}")
    pending.chmod(0o600)
    private.pool.close_all()
    result = ops.verify_v4(data, replay=True, dry_run=False)
    assert result["ok"], result
    assert not pending.exists() and recovery_ready(data)["ready"]


def test_c1_role_fact_is_durable_before_sqlite_commit(enrolled, monkeypatch):
    original = log.record_revocation
    observations = []

    def record(data, **kwargs):
        receipt = original(data, **kwargs)
        with closing(sqlite3.connect(enrolled.database_path)) as other:
            # A separate reader still sees the committed pre-mutation epoch.
            observations.append(
                other.execute(
                    "SELECT authz_version FROM wb_auth_members WHERE user_id=?", (OWNER,)
                ).fetchone()[0]
            )
        assert facts(enrolled.database_path.parent / "revocations")[-1]["min_epoch"] == 2
        return receipt

    monkeypatch.setattr(log, "record_revocation", record)
    assert enrolled.bump_authz_version(OWNER) == 2
    assert observations == [1]


def test_c1_local_admin_config_default_defers_to_enrolled_external_root(
    control, tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from research_workbench.auth.local_admin import run_command
    from research_workbench.config import WorkbenchConfig

    data, authority = control.database_path.parent, tmp_path / "external-authority"
    log.write_recovery_layout(data, revocation_dir=authority)
    control.set_member_role(OWNER, "admin")
    with control.transaction() as db:
        db.execute(
            "UPDATE wb_auth_members SET auth_provider='local',github_id=NULL,github_login='',username='local-owner' WHERE user_id=?",
            (OWNER,),
        )
        db.execute(
            "INSERT INTO wb_auth_local_credentials VALUES(?,?,?,?,?,?,?,NULL,0,NULL)",
            (OWNER, "local-owner", "local-owner", "hash", NOW, NOW, NOW),
        )
    config = tmp_path / "config.json"
    config.write_text("{}")
    monkeypatch.setattr("research_workbench.runner.load_configuration", lambda _: {})
    monkeypatch.setattr(
        WorkbenchConfig,
        "from_env",
        lambda _: SimpleNamespace(data_dir=data, revocation_dir=data / "revocations"),
    )
    result = run_command(
        SimpleNamespace(config=config, local_action="disable", username="local-owner")
    )
    assert result["status"] == "disabled"
    assert facts(authority)[-1]["min_epoch"] == 3
    assert control.get_member_authz(OWNER)["status"] == "disabled"


@pytest.mark.parametrize("kind", ["note", "memory", "session", "kb_node", "report"])
def test_c3_absent_original_opaque_id_still_scrubs_exact_hot_and_cold_references(private, kind):
    at = NOW - 181 * 86400
    hot, cold = private.create_session(OWNER), private.create_session(OWNER, now=at)
    field = "node_id" if kind == "kb_node" else kind + "_id"
    refs = json.dumps([{field: "a"}])
    for session, created in ((hot, NOW), (cold, at)):
        message = private.append_message(OWNER, session, "erase referenced copy", now=created)
        with private.transaction(OWNER) as db:
            db.execute(
                "UPDATE agent_messages SET source_refs_json=? WHERE message_id=?", (refs, message)
            )
    assert archive_inactive_sessions(private, OWNER) == 1
    record_revocation(private.data_dir, kind=kind, owner_user_id=OWNER, target_id="a")
    assert replay_revocations(private.data_dir)["ready"]
    with private.connection(OWNER) as db:
        assert (
            db.execute("SELECT body FROM agent_messages WHERE session_id=?", (hot,)).fetchone()[0]
            == ""
        )
    assert b"erase referenced copy" not in gzip.decompress(cold_path(private, cold).read_bytes())


def test_c3_equal_ids_in_different_typed_fields_do_not_taint_a_session(private):
    session = private.create_session(OWNER, title="unrelated draft")
    private.upsert_kb_source(OWNER, "report-a", source_type="report", readable_until=NOW + 1000)
    private.upsert_kb_source(OWNER, "url", source_type="url")
    private.upsert_kb_node(
        OWNER, "report-a", "url", source_version=1, session_id=session, body="unchanged"
    )
    with private.connection(OWNER) as db:
        before = tuple(
            db.execute("SELECT * FROM agent_sessions WHERE session_id=?", (session,)).fetchone()
        )
    record_revocation(private.data_dir, kind="report", owner_user_id=OWNER, target_id="report-a")
    assert replay_revocations(private.data_dir)["ready"]
    with private.connection(OWNER) as db:
        assert (
            tuple(
                db.execute("SELECT * FROM agent_sessions WHERE session_id=?", (session,)).fetchone()
            )
            == before
        )
        assert (
            db.execute("SELECT body FROM kb_nodes WHERE node_id='report-a'").fetchone()[0]
            == "unchanged"
        )
