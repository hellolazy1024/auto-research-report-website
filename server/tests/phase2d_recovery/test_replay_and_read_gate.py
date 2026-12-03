"""Phase 2D recovery acceptance and fault injection."""

import gzip
import json
import os
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest
from test_agent_v4_storage_and_kb import ADMIN, NOW, OWNER, REPORT, cold_path

from research_workbench.agent_storage import (
    ControlStoreError,
    RecoveryRequiredError,
    RevocationConflictError,
    RevocationIntegrityError,
    SourceDeletedError,
    UserKBStore,
    archive_inactive_sessions,
    load_cold_session,
    note_revocation_identity,
    record_revocation,
    recovery_ready,
    replay_revocations,
)
from research_workbench.agent_storage.revocation_log import (
    initialize_revocation_root,
    write_recovery_layout,
)
from research_workbench.auth import AuthStore
from research_workbench.auth.models import AuthError
from research_workbench.research import ResearchStore

from ._support import OTHER, add_member


def make_private_target(store, kind, *, present=True):
    store.upsert_kb_source(OWNER, REPORT, readable_until=NOW + 1000)
    session = store.create_session(OWNER)
    alias = note_revocation_identity("app", "external")
    if kind == "note":
        target = (
            store.upsert_highlight_note(
                OWNER,
                source_app="app",
                external_note_id="external",
                source_id=REPORT,
                version=1,
                note_markdown="ghostcontent",
            )["note_id"]
            if present
            else str(uuid4())
        )
    elif kind == "memory":
        target = store.propose_memory(OWNER, session, "ghostcontent") if present else str(uuid4())
        if present:
            store.confirm_memory(OWNER, target)
    elif kind == "kb_node":
        target = "opaque-node"
        if present:
            store.upsert_kb_node(OWNER, target, REPORT, source_version=1, body="ghostcontent")
    elif kind == "session":
        target = session if present else str(uuid4())
        if present:
            store.append_message(OWNER, session, "ghostcontent", source_ids=(REPORT,))
    else:
        target = REPORT if present else str(uuid4())
    return target, session, (alias,) if kind == "note" else ()


def assert_private_denied(db, kind, target):
    assert db.execute(
        "SELECT 1 FROM kb_tombstones WHERE source_type=? AND permanently_blocked=1", (kind,)
    ).fetchone()
    if kind == "note":
        assert not db.execute(
            "SELECT 1 FROM highlight_notes WHERE note_id=? AND (deleted_at IS NULL OR note_markdown!='' OR highlight_text!='')",
            (target,),
        ).fetchone()
    elif kind == "memory":
        assert not db.execute(
            "SELECT 1 FROM agent_memories WHERE memory_id=? AND (state!='retracted' OR body!='')",
            (target,),
        ).fetchone()
    elif kind == "session":
        assert not db.execute(
            "SELECT 1 FROM agent_sessions WHERE session_id=? AND (deleted_at IS NULL OR title!='' OR summary!='')",
            (target,),
        ).fetchone()
        assert not db.execute(
            "SELECT 1 FROM agent_messages WHERE session_id=?", (target,)
        ).fetchone()
    elif kind == "kb_node":
        assert not db.execute("SELECT 1 FROM kb_nodes WHERE node_id=?", (target,)).fetchone()
    else:
        assert not db.execute(
            "SELECT 1 FROM kb_sources WHERE source_id=? AND state!='deleted'", (target,)
        ).fetchone()
    assert not db.execute(
        "SELECT 1 FROM kb_nodes_fts WHERE kb_nodes_fts MATCH 'ghostcontent'"
    ).fetchone()
    db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts,rank) VALUES('integrity-check',1)")


@pytest.mark.parametrize("kind", ["note", "memory", "session", "kb_node", "report"])
@pytest.mark.parametrize("gate", ["open", "pooled"])
def test_new_inode_restore_is_replayed_before_any_private_handle_is_exposed(
    private, tmp_path, kind, gate
):
    target, _, aliases = make_private_target(private, kind)
    data = private.data_dir
    path = data / "private-agents" / OWNER / "agent_kb.sqlite3"
    snapshot = tmp_path / "old.sqlite3"
    with closing(sqlite3.connect(snapshot)) as backup, private.connection(OWNER) as db:
        db.backup(backup)
    snapshot.chmod(0o600)
    inode = path.stat().st_ino
    record_revocation(
        data, kind=kind, owner_user_id=OWNER, target_id=target, identity_aliases=aliases
    )
    private.pool.close_all()
    os.replace(snapshot, path)
    assert path.stat().st_ino != inode
    store = UserKBStore(data, clock=lambda: NOW)
    try:
        if gate == "open":
            entry = store.pool._open(OWNER)
            try:
                assert_private_denied(entry.connection, kind, target)
            finally:
                entry.close()
        else:
            with store.pool.acquire(OWNER) as db:
                assert_private_denied(db, kind, target)
        assert replay_revocations(data)["ready"]
    finally:
        store.pool.close_all()


@pytest.mark.parametrize("kind", ["note", "memory", "session", "kb_node", "report"])
def test_absent_targets_acquire_permanent_denials_before_late_higher_version_writes(private, kind):
    target, session, aliases = make_private_target(private, kind, present=False)
    record_revocation(
        private.data_dir,
        kind=kind,
        owner_user_id=OWNER,
        target_id=target,
        identity_aliases=aliases,
        min_version=2,
    )
    assert replay_revocations(private.data_dir)["ready"]
    with private.connection(OWNER) as db:
        assert_private_denied(db, kind, target)
    with pytest.raises(SourceDeletedError):
        if kind == "note":
            private.upsert_highlight_note(
                OWNER,
                source_app="app",
                external_note_id="external",
                source_id=REPORT,
                version=999,
                note_markdown="ghostcontent",
            )
        elif kind == "memory":
            private.propose_memory(OWNER, session, "ghostcontent", memory_id=target)
        elif kind == "session":
            private.create_session(OWNER, target)
        elif kind == "kb_node":
            private.upsert_kb_node(OWNER, target, REPORT, source_version=1, body="ghostcontent")
        else:
            private.upsert_kb_source(OWNER, target, source_version=999, readable_until=NOW + 1000)
    assert replay_revocations(private.data_dir)["applications_applied"] == 0


@pytest.mark.parametrize("gate", ["open", "pooled"])
@pytest.mark.parametrize("damage", ["corrupt", "missing"])
def test_failed_private_gate_never_returns_or_retains_a_handle(private, gate, damage):
    private.create_session(OWNER)
    write_recovery_layout(private.data_dir)
    record_revocation(private.data_dir, kind="memory", owner_user_id=OWNER, target_id=str(uuid4()))
    if gate == "open":
        private.pool.close_all()
        store = UserKBStore(private.data_dir, clock=lambda: NOW)
    else:
        store = private
    if damage == "corrupt":
        path = private.data_dir / "revocations" / "owners" / OWNER / "revocations.jsonl"
        path.write_bytes(b"complete corrupt line\n")
        expected = RevocationIntegrityError
    else:
        (private.data_dir / "revocations").rename(private.data_dir / "retained-authority")
        expected = RecoveryRequiredError
    try:
        with pytest.raises(expected):
            with store.pool.acquire(OWNER):
                pytest.fail("failed read gate exposed a connection")
        assert OWNER not in store.pool._entries
    finally:
        if store is not private:
            store.pool.close_all()


@pytest.mark.parametrize("entrypoint", ["control", "auth", "research"])
@pytest.mark.parametrize(
    "mutation", ["pat", "demote", "disable", "epoch", "auth-demote", "auth-disable"]
)
def test_every_control_read_gate_enforces_authorization_after_database_rollback(
    control, entrypoint, mutation
):
    auth = AuthStore(control.database_path, clock=lambda: NOW)
    research = ResearchStore(control.database_path, clock=lambda: NOW)
    token = control.issue_notes_pat(OWNER, {"notes:read"}, expires_at=NOW + 100)
    token_id = control.verify_notes_pat(token)["token_id"]
    with closing(sqlite3.connect(":memory:")) as backup:
        with control.connection() as db:
            db.backup(backup)
        if mutation == "pat":
            control.revoke_notes_pat(OWNER, token_id)
        elif mutation == "demote":
            control.set_member_role(OWNER, "viewer", actor_user_id=ADMIN)
        elif mutation == "disable":
            control.set_member_status(OWNER, "disabled", actor_user_id=ADMIN)
        elif mutation == "epoch":
            control.bump_authz_version(OWNER, actor_user_id=ADMIN)
        else:
            auth.update_member(
                ADMIN,
                OWNER,
                {"role": "viewer"} if mutation == "auth-demote" else {"status": "disabled"},
            )
        with closing(sqlite3.connect(control.database_path)) as db:
            backup.backup(db)
    gate = {
        "control": control.connection,
        "auth": auth.connection,
        "research": research._connection,
    }[entrypoint]
    with gate() as db:
        if mutation == "pat":
            assert (
                db.execute(
                    "SELECT revoked_at FROM wb_notes_tokens WHERE token_id=?", (token_id,)
                ).fetchone()[0]
                is not None
            )
        else:
            row = db.execute(
                "SELECT role,status,authz_version FROM wb_auth_members WHERE user_id=?", (OWNER,)
            ).fetchone()
            assert row[2] == 2
            if "demote" in mutation:
                assert row[0] == "viewer"
            if "disable" in mutation:
                assert row[1] == "disabled"
    with pytest.raises(ControlStoreError):
        control.verify_notes_pat(token)


@pytest.mark.parametrize("kind", ["pat", "role_epoch"])
def test_absent_control_targets_retain_permanent_facts(control, kind):
    target = str(uuid4())
    options = (
        {"min_epoch": 5, "role": "viewer", "status": "disabled"} if kind == "role_epoch" else {}
    )
    record_revocation(
        control.database_path.parent,
        kind=kind,
        owner_user_id=target if kind == "role_epoch" else OWNER,
        target_id=target,
        **options,
    )
    assert replay_revocations(control.database_path.parent)["ready"]
    if kind == "role_epoch":
        with closing(sqlite3.connect(control.database_path)) as db, db:
            add_member(db, target, role="admin", github_id=100)
        assert control.get_member_authz(target) == {
            "user_id": target,
            "role": "viewer",
            "status": "disabled",
            "authz_version": 5,
        }
    else:
        from research_workbench.agent_storage.revocation_log import control_denial_key

        with control.connection() as db:
            assert db.execute(
                "SELECT 1 FROM wb_runtime_meta WHERE key=?", (control_denial_key(kind, target),)
            ).fetchone()
    assert replay_revocations(control.database_path.parent)["applications_applied"] == 0


def test_same_epoch_role_conflict_and_unauthorized_mutations_append_nothing(control):
    root = control.database_path.parent
    write_recovery_layout(root)
    before = (root / "revocations" / "control" / "revocations.jsonl").read_bytes()
    with pytest.raises(ControlStoreError):
        control.set_member_role(ADMIN, "viewer", actor_user_id=OWNER)
    with pytest.raises(AuthError):
        AuthStore(control.database_path).update_member(OWNER, ADMIN, {"status": "disabled"})
    assert not control.revoke_notes_pat(OTHER, str(uuid4()))
    assert (root / "revocations" / "control" / "revocations.jsonl").read_bytes() == before
    args = dict(
        kind="role_epoch",
        owner_user_id=OWNER,
        target_id=OWNER,
        min_epoch=2,
        role="viewer",
        status="active",
    )
    record_revocation(root, **args)
    with pytest.raises(RevocationConflictError):
        record_revocation(root, **{**args, "role": "admin"})
    assert control.get_member_authz(OWNER)["role"] == "viewer"


@pytest.mark.parametrize("kind", ["note", "memory", "kb_node", "report"])
def test_replay_rewrites_raw_cold_copies_for_each_private_identity(private, kind):
    target, _, aliases = make_private_target(private, kind)
    at = NOW - 181 * 86400
    archived = private.create_session(OWNER, now=at)
    message = private.append_message(OWNER, archived, f"coldghostsecret:{target}", now=at)
    # A copy carries explicit provenance. Merely mentioning an ID is not provenance.
    with private.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_messages SET source_refs_json=? WHERE message_id=?",
            (json.dumps([{("node_id" if kind == "kb_node" else kind + "_id"): target}]), message),
        )
    assert archive_inactive_sessions(private, OWNER) == 1
    path = cold_path(private, archived)
    assert b"coldghostsecret" in gzip.decompress(path.read_bytes())
    record_revocation(
        private.data_dir, kind=kind, owner_user_id=OWNER, target_id=target, identity_aliases=aliases
    )
    assert replay_revocations(private.data_dir)["ready"]
    with load_cold_session(private, OWNER, archived) as rows:
        assert "coldghostsecret" not in json.dumps(rows)
    assert b"coldghostsecret" not in gzip.decompress(path.read_bytes())
    assert replay_revocations(private.data_dir)["applications_applied"] == 0
    assert private.verify_fts_integrity(OWNER)


def test_report_replay_scrubs_transitive_provenance_hot_fts_and_raw_cold(private):
    private.upsert_kb_source(OWNER, REPORT, readable_until=NOW + 1000)
    private.upsert_kb_source(OWNER, "derived-one", source_type="url", source_refs=(REPORT,))
    private.upsert_kb_source(OWNER, "derived-two", source_type="url", source_refs=("derived-one",))
    hot = private.create_session(OWNER)
    memory = private.propose_memory(
        OWNER, hot, "transitiveghostmemory", source_ids=("derived-two",)
    )
    private.confirm_memory(OWNER, memory)
    private.append_message(OWNER, hot, "transitiveghostmessage", source_ids=("derived-two",))
    note = private.upsert_highlight_note(
        OWNER,
        source_app="app",
        external_note_id="transitive",
        source_id="derived-two",
        version=1,
        note_markdown="transitiveghostnote",
    )["note_id"]
    private.upsert_kb_node(
        OWNER, "derived-node", "derived-two", source_version=1, body="transitiveghostnode"
    )
    at = NOW - 181 * 86400
    archived = private.create_session(
        OWNER, source_ids=("derived-two",), title="transitiveghosttitle", now=at
    )
    private.append_message(
        OWNER, archived, "transitiveghostcold", source_ids=("derived-two",), now=at
    )
    assert archive_inactive_sessions(private, OWNER) == 1
    path = cold_path(private, archived)
    assert b"transitiveghostcold" in gzip.decompress(path.read_bytes())
    record_revocation(private.data_dir, kind="report", owner_user_id=OWNER, target_id=REPORT)
    assert replay_revocations(private.data_dir)["ready"]
    with private.connection(OWNER) as db:
        assert tuple(
            db.execute(
                "SELECT body,state FROM agent_memories WHERE memory_id=?", (memory,)
            ).fetchone()
        ) == ("", "retracted")
        assert not db.execute(
            "SELECT 1 FROM agent_messages WHERE session_id=? AND body!=''", (hot,)
        ).fetchone()
        assert (
            db.execute(
                "SELECT deleted_at FROM highlight_notes WHERE note_id=?", (note,)
            ).fetchone()[0]
            is not None
        )
        assert not db.execute("SELECT 1 FROM kb_nodes WHERE node_id='derived-node'").fetchone()
        assert not db.execute(
            "SELECT 1 FROM kb_nodes_fts WHERE kb_nodes_fts MATCH 'transitiveghostnode'"
        ).fetchone()
        assert {
            tuple(row)
            for row in db.execute(
                "SELECT source_key,state FROM kb_sources WHERE source_key IN ('derived-one','derived-two')"
            )
        } == {("derived-one", "deleted"), ("derived-two", "deleted")}
    assert b"transitiveghost" not in gzip.decompress(path.read_bytes())
    with load_cold_session(private, OWNER, archived) as rows:
        assert "transitiveghost" not in json.dumps(rows)
    assert private.verify_fts_integrity(OWNER)
    with pytest.raises(SourceDeletedError):
        private.upsert_kb_source(OWNER, "derived-two", source_type="url", source_version=999)


@pytest.mark.parametrize("entrypoint", ["control", "auth", "research"])
@pytest.mark.parametrize("damage", ["missing", "corrupt", "role-conflict"])
def test_failed_control_gates_never_yield_a_connection(control, entrypoint, damage):
    import hashlib

    from research_workbench.agent_storage import revocation_log as log

    from ._support import canonical

    auth = AuthStore(control.database_path, clock=lambda: NOW)
    research = ResearchStore(control.database_path, clock=lambda: NOW)
    root = control.database_path.parent
    write_recovery_layout(root)
    record_revocation(
        root,
        kind="role_epoch",
        owner_user_id=OWNER,
        target_id=OWNER,
        min_epoch=2,
        role="viewer",
        status="active",
    )
    path = root / "revocations" / "control" / "revocations.jsonl"
    if damage == "missing":
        path.unlink()
        error = RecoveryRequiredError
    elif damage == "corrupt":
        path.write_bytes(b"corrupt control frame\n")
        error = RevocationIntegrityError
    else:
        record_revocation(
            root,
            kind="role_epoch",
            owner_user_id=OWNER,
            target_id=OWNER,
            min_epoch=3,
            role="admin",
            status="active",
        )
        frames = [json.loads(line) for line in path.read_text().splitlines()]
        frame = frames[-1]
        frame["event"]["min_epoch"] = 2
        frame["payload_bytes"] = len(log._json(frame["event"]))
        frame["sha256"] = hashlib.sha256(
            log._json({k: v for k, v in frame.items() if k != "sha256"})
        ).hexdigest()
        path.write_text("".join(canonical(value) for value in frames))
        head = json.loads(path.with_name("head.json").read_text())
        head.update(stream_id=frame["stream_id"], seq=frame["seq"], sha256=frame["sha256"])
        path.with_name("head.json").write_text(canonical(head))
        error = RevocationConflictError
    gate = {
        "control": control.connection,
        "auth": auth.connection,
        "research": research._connection,
    }[entrypoint]
    with pytest.raises(error):
        with gate():
            pytest.fail("failed control recovery exposed a connection")


def test_absent_pat_fact_blocks_late_token_reinsertion(control):
    token = control.issue_notes_pat(OWNER, {"notes:read"}, expires_at=NOW + 100)
    token_id = control.verify_notes_pat(token)["token_id"]
    with control.transaction() as db:
        row = tuple(
            db.execute("SELECT * FROM wb_notes_tokens WHERE token_id=?", (token_id,)).fetchone()
        )
        db.execute("DELETE FROM wb_notes_tokens WHERE token_id=?", (token_id,))
    record_revocation(
        control.database_path.parent, kind="pat", owner_user_id=OWNER, target_id=token_id
    )
    assert replay_revocations(control.database_path.parent)["ready"]
    with closing(sqlite3.connect(control.database_path)) as db, db:
        db.execute("INSERT INTO wb_notes_tokens VALUES(" + ",".join("?" for _ in row) + ")", row)
    with pytest.raises(ControlStoreError):
        control.verify_notes_pat(token)


def test_unwitnessed_higher_member_epoch_fails_closed(control):
    root = control.database_path.parent
    control.set_member_role(OWNER, "viewer", actor_user_id=ADMIN)
    with closing(sqlite3.connect(control.database_path)) as db, db:
        db.execute(
            "UPDATE wb_auth_members SET role='admin',is_admin=1,authz_version=999 WHERE user_id=?",
            (OWNER,),
        )
    with pytest.raises(RecoveryRequiredError) as error:
        with control.connection():
            pytest.fail("unwitnessed authorization epoch exposed a connection")
    assert error.value.code == "checkpoint_mismatch" and not recovery_ready(root)["ready"]


def test_control_gate_refreshes_a_snapshot_when_a_new_authorized_epoch_commits(
    control, monkeypatch
):
    from research_workbench.agent_storage import revocation_log as log

    root = control.database_path.parent
    control.set_member_role(OWNER, "viewer", actor_user_id=ADMIN)
    original, advanced = log._applied, []

    def raced(db, cursors, spool, *, private=False):
        if not private and not advanced:
            advanced.append(True)
            # Precisely place another real writer after the gate's log snapshot
            # and before it compares the database epoch; no timing sleep needed.
            with closing(sqlite3.connect(control.database_path)) as writer, writer:
                writer.execute("BEGIN IMMEDIATE")
                writer.execute(
                    "UPDATE wb_auth_members SET role='maintainer',is_admin=0,authz_version=3 WHERE user_id=?",
                    (OWNER,),
                )
                record_revocation(
                    root,
                    kind="role_epoch",
                    owner_user_id=OWNER,
                    target_id=OWNER,
                    min_epoch=3,
                    role="maintainer",
                    status="active",
                )
        return original(db, cursors, spool, private=private)

    monkeypatch.setattr(log, "_applied", raced)
    assert control.get_member_authz(OWNER) == dict(
        user_id=OWNER, role="maintainer", status="active", authz_version=3
    )
    assert advanced and recovery_ready(root)["ready"]


@pytest.mark.parametrize("damage", ["duplicate", "nan", "tail", "checksum"])
def test_corrupt_authority_never_yields_private_connection(private, damage):
    private.create_session(OWNER)
    record_revocation(private.data_dir, kind="memory", owner_user_id=OWNER, target_id=str(uuid4()))
    path = private.data_dir / "revocations" / "owners" / OWNER / "revocations.jsonl"
    raw = path.read_bytes()
    if damage == "duplicate":
        raw = raw.replace(b'{"event":', b'{"schema_version":1,"event":', 1)
    elif damage == "nan":
        raw = raw.replace(b'"min_epoch":null', b'"min_epoch":NaN')
    elif damage == "tail":
        raw = raw[:-1]
    else:
        raw = raw.replace(b'"min_version":1', b'"min_version":2')
    path.write_bytes(raw)
    with pytest.raises(RevocationIntegrityError):
        with private.connection(OWNER):
            pytest.fail("corrupt authority yielded a handle")


def test_enrollment_missing_and_mismatched_authority(tmp_path):
    initialize_revocation_root(tmp_path / "revocations")
    write_recovery_layout(tmp_path)
    root = tmp_path / "revocations"
    root.rename(tmp_path / "saved")
    with pytest.raises(RecoveryRequiredError):
        record_revocation(tmp_path, kind="memory", owner_user_id=OWNER, target_id=str(uuid4()))
    initialize_revocation_root(root)
    assert recovery_ready(tmp_path)["code"] == "checkpoint_mismatch"


@pytest.mark.parametrize("kind", ["note", "memory", "session", "kb_node", "report"])
def test_same_inode_rollback_replays_and_blocks_recreation(private, kind):
    private.upsert_kb_source(OWNER, REPORT, readable_until=NOW + 1000)
    session = private.create_session(OWNER)
    if kind == "note":
        target = private.upsert_highlight_note(
            OWNER,
            source_app="app",
            external_note_id="external",
            source_id=REPORT,
            version=1,
            note_markdown="sensitive",
        )["note_id"]
    elif kind == "memory":
        target = private.propose_memory(OWNER, session, "sensitive")
        private.confirm_memory(OWNER, target)
    elif kind == "kb_node":
        target = "opaque-node"
        private.upsert_kb_node(OWNER, target, REPORT, source_version=1, body="sensitive")
        private.upsert_kb_node(
            OWNER,
            "descendant",
            REPORT,
            source_version=1,
            body="sensitive-child",
            parent_node_id=target,
        )
    else:
        target = session if kind == "session" else REPORT
        private.append_message(OWNER, session, "sensitive", source_ids=(REPORT,))
    with closing(sqlite3.connect(":memory:")) as backup:
        with private.connection(OWNER) as db:
            db.backup(backup)
        aliases = (note_revocation_identity("app", "external"),) if kind == "note" else ()
        record_revocation(
            private.data_dir,
            kind=kind,
            owner_user_id=OWNER,
            target_id=target,
            identity_aliases=aliases,
        )
        with private.connection(OWNER) as db:
            assert db.execute("SELECT count(*) FROM kb_tombstones").fetchone()[0]
        backup.backup(private.pool._entries[OWNER].connection)  # same inode and pooled handle
        with private.connection(OWNER) as db:
            assert db.execute("SELECT count(*) FROM kb_tombstones").fetchone()[0]
            if kind == "session":
                assert (
                    db.execute(
                        "SELECT title,summary,deleted_at FROM agent_sessions WHERE session_id=?",
                        (target,),
                    ).fetchone()[2]
                    is not None
                )
            if kind == "kb_node":
                assert db.execute("SELECT count(*) FROM kb_nodes").fetchone()[0] == 0
        with pytest.raises(
            (SourceDeletedError, sqlite3.IntegrityError) if kind == "memory" else SourceDeletedError
        ):
            if kind == "note":
                private.upsert_highlight_note(
                    OWNER,
                    source_app="app",
                    external_note_id="external",
                    source_id=REPORT,
                    version=999,
                    note_markdown="resurrection",
                )
            elif kind == "memory":
                private.propose_memory(OWNER, session, "resurrection", memory_id=target)
            elif kind == "session":
                private.create_session(OWNER, target)
            elif kind == "kb_node":
                private.upsert_kb_node(
                    OWNER, "descendant", REPORT, source_version=1, body="resurrection"
                )
            else:
                private.upsert_kb_source(
                    OWNER, REPORT, source_version=999, readable_until=NOW + 1000
                )
    assert replay_revocations(private.data_dir)["ready"]


def test_control_rollback_pat_and_full_role_snapshot(control):
    token = control.issue_notes_pat(OWNER, {"notes:read"}, expires_at=NOW + 100)
    token_id = control.verify_notes_pat(token)["token_id"]
    with closing(sqlite3.connect(":memory:")) as backup:
        with control.connection() as db:
            db.backup(backup)
        control.revoke_notes_pat(OWNER, token_id)
        control.set_member_role(OWNER, "viewer", actor_user_id=ADMIN)
        control.set_member_status(OWNER, "disabled", actor_user_id=ADMIN)
        with closing(sqlite3.connect(control.database_path)) as db:
            backup.backup(db)
        assert control.get_member_authz(OWNER) == dict(
            user_id=OWNER, role="viewer", status="disabled", authz_version=3
        )
        with pytest.raises(ControlStoreError):
            control.verify_notes_pat(token)
        with control.connection() as db:
            assert (
                db.execute(
                    "SELECT revoked_at FROM wb_notes_tokens WHERE token_id=?", (token_id,)
                ).fetchone()[0]
                is not None
            )


def test_copied_cursor_does_not_certify_old_private_content(private):
    private.upsert_kb_source(OWNER, REPORT, readable_until=NOW + 100)
    target = private.upsert_highlight_note(
        OWNER,
        source_app="app",
        external_note_id="external",
        source_id=REPORT,
        version=1,
        note_markdown="private",
    )["note_id"]
    with closing(sqlite3.connect(":memory:")) as backup:
        with private.connection(OWNER) as db:
            db.backup(backup)
        private.delete_highlight_note(OWNER, target, version=2)
        with private.connection(OWNER) as db:
            markers = list(
                db.execute(
                    "SELECT * FROM note_sync_cursors WHERE source_app GLOB '@revocation-v1:*'"
                )
            )
        db = private.pool._entries[OWNER].connection
        backup.backup(db)
        db.executemany("INSERT OR REPLACE INTO note_sync_cursors VALUES(?,?,?)", markers)
        with private.connection(OWNER) as db:
            assert tuple(
                db.execute(
                    "SELECT note_markdown,deleted_at IS NOT NULL FROM highlight_notes WHERE note_id=?",
                    (target,),
                ).fetchone()
            ) == ("", 1)


def test_missing_previously_witnessed_unenrolled_authority(private):
    memory = private.propose_memory(OWNER, private.create_session(OWNER), "private")
    private.undo_memory(OWNER, memory)
    with private.connection(OWNER):
        pass
    (private.data_dir / "revocations").rename(private.data_dir / "retained-authority")
    with pytest.raises(RecoveryRequiredError):
        with private.connection(OWNER):
            pytest.fail("lost authority yielded a connection")


def test_session_control_effects_preserve_uncertain_accounting(control):
    session, unstarted, running = str(uuid4()), str(uuid4()), str(uuid4())
    with control.transaction() as db:
        for turn, state, started in ((unstarted, "reserved", 0), (running, "running", 1)):
            db.execute(
                "INSERT INTO wb_agent_usage_ledger(turn_id,owner_user_id,session_id,idempotency_digest,request_digest,authz_version,utc_day,state,started,reserved_tokens,reserved_cost_nusd,price_version,created_at) VALUES(?,?,?,?,?,1,'2026-12-02',?,?,100,200,'v1',?)",
                (turn, OWNER, session, turn, "digest", state, started, NOW),
            )
            db.execute(
                "INSERT INTO wb_agent_stream_leases VALUES(?,?,?, ?,1,1,?)",
                (turn, OWNER, "opaque", turn, NOW + 100),
            )
    record_revocation(
        control.database_path.parent, kind="session", owner_user_id=OWNER, target_id=session
    )
    assert not recovery_ready(control.database_path.parent)["ready"]
    result = replay_revocations(control.database_path.parent, batch_size=1)
    assert result["ready"]
    with control.connection() as db:
        assert not db.execute("SELECT 1 FROM wb_agent_stream_leases").fetchone()
        assert tuple(
            db.execute(
                "SELECT state,reserved_tokens,charged_turn FROM wb_agent_usage_ledger WHERE turn_id=?",
                (unstarted,),
            ).fetchone()
        ) == ("released", 0, 0)
        assert tuple(
            db.execute(
                "SELECT state,reserved_tokens,charged_turn FROM wb_agent_usage_ledger WHERE turn_id=?",
                (running,),
            ).fetchone()
        ) == ("running", 100, 1)


def test_role_replay_spans_batches_without_reapplying_earlier_privileges(control):
    for epoch in range(2, 106):
        record_revocation(
            control.database_path.parent,
            kind="role_epoch",
            owner_user_id=OWNER,
            target_id=OWNER,
            min_epoch=epoch,
            role="viewer" if epoch == 105 else "admin",
            status="disabled" if epoch == 105 else "active",
        )
    result = replay_revocations(control.database_path.parent, batch_size=7)
    assert result["ready"]
    assert control.get_member_authz(OWNER) == dict(
        user_id=OWNER, role="viewer", status="disabled", authz_version=105
    )


def test_control_gate_imports_legacy_private_report_facts(control, tmp_path):
    from research_workbench.agent_storage.cold_retention import _append_private_journal

    private = UserKBStore(control.database_path.parent, clock=lambda: NOW)
    try:
        private.create_session(OWNER)
        _append_private_journal(private, OWNER, REPORT, NOW)
        with control.connection() as db:
            assert db.execute(
                "SELECT 1 FROM wb_runtime_meta WHERE key GLOB '@revocation-v1:deny:report:*'"
            ).fetchone()
    finally:
        private.pool.close_all()


@pytest.mark.parametrize("private_marker", [False, True])
def test_unenrolled_readiness_rejects_orphaned_replay_markers(control, private, private_marker):
    from research_workbench.agent_storage.revocation_log import PREFIX

    data = control.database_path.parent
    private.create_session(OWNER)
    assert recovery_ready(data)["ready"]
    if private_marker:
        with private.transaction(OWNER) as db:
            db.execute(
                "INSERT INTO note_sync_cursors VALUES(?,?,?)",
                (PREFIX + "denied:memory:orphan", "true", NOW),
            )
    else:
        with control.transaction() as db:
            db.execute(
                "INSERT INTO wb_runtime_meta VALUES(?,?)", (PREFIX + "denied:pat:orphan", "true")
            )
    assert recovery_ready(data)["code"] == "revocation_missing"


def test_legacy_expiry_purge_failure_blocks_reads_and_retries_after_checkpoint(
    control, monkeypatch
):
    from research_workbench.agent_storage import RevocationReplayError
    from research_workbench.research.files import ReportFiles
    from research_workbench.research.journal import frame

    from ._support import PROJECT, add_report

    artifact = add_report(control)
    data = control.database_path.parent
    journal = data / "research-deletions.jsonl"
    journal.write_bytes(
        frame(
            dict(
                kind="report",
                objectId=REPORT,
                ownerUserId=OWNER,
                studyId=PROJECT,
                at=NOW,
                reason="expired",
            )
        )
    )
    journal.chmod(0o600)

    def fail_purge(self, report_id):
        raise OSError("injected unavailable filesystem")

    with monkeypatch.context() as patch:
        patch.setattr(ReportFiles, "purge", fail_purge)
        with pytest.raises(RevocationReplayError):
            with control.connection():
                pytest.fail("failed expiry purge exposed a connection")
    assert artifact.exists()
    with closing(sqlite3.connect(control.database_path)) as db:
        assert db.execute(
            "SELECT state FROM wb_artifact_operations WHERE kind='purge'"
        ).fetchone() == ("pending",)
    with control.connection() as db:
        assert tuple(
            db.execute(
                "SELECT content_state,archive_state,delete_requested_at FROM wb_research_reports"
            ).fetchone()
        ) == ("unavailable", "archived", None)
        assert (
            db.execute("SELECT state FROM wb_artifact_operations WHERE kind='purge'").fetchone()[0]
            == "complete"
        )
        assert not db.execute("SELECT 1 FROM wb_research_artifacts").fetchone()
        assert db.execute("SELECT reason FROM wb_research_tombstones").fetchone()[0] == "expired"
    assert not artifact.exists()
