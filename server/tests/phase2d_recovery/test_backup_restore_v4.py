"""Portable multi-DB WAL snapshots, hostile bundles and a complete anti-ghost restore."""

import hashlib
import json
import os
import sqlite3
import stat
from contextlib import ExitStack, closing
from pathlib import Path
from uuid import uuid4

import pytest
from test_agent_v4_storage_and_kb import ADMIN, NOW, OWNER, REPORT, cold_path, prepare_archive

from research_workbench.agent_storage import (
    ControlPlaneStore,
    ControlStoreError,
    SourceDeletedError,
    UserKBStore,
    archive_inactive_sessions,
    record_revocation,
    recovery_ready,
    replay_revocations,
)
from research_workbench.agent_storage import recovery as ops
from research_workbench.agent_storage.cold_retention import _append_private_journal
from research_workbench.archive_backup import backup_v4
from research_workbench.research.journal import frame as legacy_frame
from research_workbench.restore import restore_v4
from research_workbench.runtime import InstanceLock

from ._support import (
    COMMIT,
    DISABLED,
    ORPHAN,
    PROJECT,
    add_member,
    add_report,
    canonical,
    cli,
    source_snapshot,
)


@pytest.fixture
def bundle(enrolled, tmp_path):
    path = tmp_path / "bundle"
    receipt = backup_v4(enrolled.database_path.parent, path, source_commit=COMMIT, dry_run=False)
    return enrolled, path, receipt["result"]["manifest_sha256"]


def test_backup_captures_committed_wal_for_all_owners_and_every_referenced_file(
    enrolled, private, tmp_path
):
    root = enrolled.database_path.parent
    with enrolled.transaction() as db:
        add_member(db, DISABLED, status="disabled", github_id=5)
    artifact = add_report(enrolled)
    archived = prepare_archive(private, report=False)
    assert archive_inactive_sessions(private, OWNER) == 1
    cold = cold_path(private, archived)
    sessions = {owner: private.create_session(owner) for owner in (OWNER, DISABLED, ORPHAN)}
    legacy_target = str(uuid4())
    _append_private_journal(private, OWNER, legacy_target, NOW)
    journal = root / "workbench.deletions.jsonl"
    journal.write_bytes(
        legacy_frame(
            dict(
                kind="report",
                objectId=legacy_target,
                ownerUserId=OWNER,
                studyId=PROJECT,
                at=NOW,
                reason="deleted",
            )
        )
    )
    journal.chmod(0o600)
    assert replay_revocations(root)["ready"]
    paths = [(None, enrolled.database_path)] + [
        (owner, root / "private-agents" / owner / "agent_kb.sqlite3") for owner in sessions
    ]
    with ExitStack() as stack:
        for owner, path in paths:
            db = stack.enter_context(closing(sqlite3.connect(path, isolation_level=None)))
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            if owner is None:
                db.execute("INSERT INTO wb_runtime_meta VALUES('wal-only','durable-control')")
            else:
                db.execute(
                    "UPDATE agent_sessions SET title='wal-only-private' WHERE session_id=?",
                    (sessions[owner],),
                )
            assert path.with_name(path.name + "-wal").stat().st_size > 0
        output = tmp_path / "backup"
        receipt = backup_v4(root, output, source_commit=COMMIT, dry_run=False)
    assert receipt["ok"] and receipt["recovery_ready"]
    manifest = json.loads((output / "manifest.json").read_text())
    assert (output / "manifest.json").read_text() == canonical(manifest)
    digest = hashlib.sha256((output / "manifest.json").read_bytes()).hexdigest()
    assert (
        (output / "manifest.sha256").read_text()
        == digest + "\n"
        == receipt["result"]["manifest_sha256"] + "\n"
    )
    assert manifest["owners"] == sorted(sessions)
    assert [entry["path"] for entry in manifest["files"]] == sorted(
        entry["path"] for entry in manifest["files"]
    )
    assert {entry["kind"] for entry in manifest["files"]} >= {
        "control_db",
        "private_db",
        "cold_archive",
        "report_artifact",
        "revocation_log",
        "revocation_head",
        "legacy_journal",
        "deployment_metadata",
    }
    assert (output / artifact.relative_to(root)).read_bytes() == artifact.read_bytes()
    assert (output / cold.relative_to(root)).read_bytes() == cold.read_bytes()
    for path in output.rglob("*"):
        assert not path.name.endswith(("-wal", "-shm", "-journal"))
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    for owner, path in paths:
        with closing(sqlite3.connect(output / path.relative_to(root))) as db:
            if owner is None:
                assert db.execute(
                    "SELECT value FROM wb_runtime_meta WHERE key='wal-only'"
                ).fetchone() == ("durable-control",)
            else:
                assert db.execute(
                    "SELECT title FROM agent_sessions WHERE session_id=?", (sessions[owner],)
                ).fetchone() == ("wal-only-private",)
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


@pytest.mark.parametrize("authority_source", ["preserve", "current", "explicit"])
def test_t1_backup_t2_deletion_restore_never_revives_any_of_the_seven_kinds(
    enrolled, private, tmp_path, authority_source
):
    root = enrolled.database_path.parent
    artifact = add_report(enrolled)
    private.upsert_kb_source(OWNER, REPORT, readable_until=NOW + 10000, study_id=PROJECT)
    private.upsert_kb_source(OWNER, "independent-note-source", source_type="url")
    # Use independent objects so every kind must be replayed even after report erasure.
    note = private.upsert_highlight_note(
        OWNER,
        source_app="app",
        external_note_id="external-private-id",
        source_id="independent-note-source",
        version=1,
        note_markdown="note-ghost-content",
    )["note_id"]
    live_session = private.create_session(OWNER)
    memory = private.propose_memory(OWNER, live_session, "memory-ghost-content")
    private.confirm_memory(OWNER, memory)
    private.upsert_kb_source(OWNER, "independent-source", source_type="memory")
    node = "revoked-private-node"
    private.upsert_kb_node(
        OWNER, node, "independent-source", source_version=1, body="node-ghost-content"
    )
    session = prepare_archive(private, report=False)
    assert archive_inactive_sessions(private, OWNER) == 1
    cold = cold_path(private, session)
    pat = enrolled.issue_notes_pat(OWNER, {"notes:read"}, expires_at=NOW + 1000)
    pat_id = enrolled.verify_notes_pat(pat)["token_id"]
    with enrolled.transaction() as db:
        add_member(db, DISABLED, role="admin", github_id=5)
        db.execute(
            "INSERT INTO wb_auth_sessions VALUES('restored-browser',?,?,?, ?,NULL,NULL,1)",
            (OWNER, NOW, NOW, NOW + 100),
        )
        db.execute(
            "INSERT INTO wb_auth_local_credentials VALUES(?,?,?,?,?,?,?,NULL,0,NULL)",
            (OWNER, "local-owner", "local-owner", "credential-t1", NOW, NOW, NOW),
        )
    backup = tmp_path / "backup"
    saved = backup_v4(root, backup, source_commit=COMMIT, dry_run=False)
    private.delete_highlight_note(OWNER, note, version=2)
    private.undo_memory(OWNER, memory)
    private.delete_kb_node(OWNER, node)
    record_revocation(root, kind="session", owner_user_id=OWNER, target_id=session)
    enrolled.revoke_notes_pat(OWNER, pat_id)
    enrolled.set_member_role(DISABLED, "viewer", actor_user_id=ADMIN)
    enrolled.set_member_status(DISABLED, "disabled", actor_user_id=ADMIN)
    record_revocation(root, kind="report", owner_user_id=OWNER, target_id=REPORT)
    assert replay_revocations(root)["ready"]
    assert not artifact.exists() and not cold.exists()
    with enrolled.transaction() as db:
        db.execute(
            "UPDATE wb_auth_local_credentials SET password_hash='credential-t2',disabled_at=?",
            (NOW,),
        )
    private.pool.close_all()
    target = tmp_path / "target"
    authority = tmp_path / "authoritative-revocations"
    args = [
        "restore-v4",
        "--backup-dir",
        backup,
        "--target-dir",
        target,
        "--manifest-sha256",
        saved["result"]["manifest_sha256"],
        "--revocation-dir",
        authority,
        "--execute",
    ]
    if authority_source == "current":
        args += ["--current-data-dir", root]
    elif authority_source == "preserve":
        args += ["--preserve-revocations-from", root / "revocations"]
    else:
        ops.copy_tree(root / "revocations", authority)
    process = cli(*args)
    assert process.returncode == 0, process.stdout + process.stderr
    value = json.loads(process.stdout)
    assert value["recovery_ready"] and value["result"]["generation_blocked"]
    assert value["result"]["credential_policy"] == (
        "reconciled_from_current"
        if authority_source == "current"
        else "disabled_without_current_state"
    )
    assert not (target / "restore-pending.json").exists()
    assert (target / "restore-complete.json").exists()
    assert recovery_ready(target)["ready"]
    restored_control = ControlPlaneStore(target / "workbench.sqlite3", clock=lambda: NOW)
    assert restored_control.get_member_authz(DISABLED) == dict(
        user_id=DISABLED, role="viewer", status="disabled", authz_version=3
    )
    with pytest.raises(ControlStoreError):
        restored_control.verify_notes_pat(pat)
    with restored_control.connection() as db:
        assert not db.execute("SELECT 1 FROM wb_auth_sessions WHERE revoked_at IS NULL").fetchone()
        assert not db.execute(
            "SELECT 1 FROM wb_research_reports WHERE report_id=?", (REPORT,)
        ).fetchone()
        credential = db.execute(
            "SELECT password_hash,disabled_at FROM wb_auth_local_credentials WHERE user_id=?",
            (OWNER,),
        ).fetchone()
        assert credential[1] is not None
        assert credential[0] == (
            "credential-t2" if authority_source == "current" else "credential-t1"
        )
        assert (
            db.execute(
                "SELECT value FROM wb_runtime_meta WHERE key='generation_blocked'"
            ).fetchone()[0]
            == "1"
        )
    restored = UserKBStore(target, clock=lambda: NOW)
    try:
        with restored.connection(OWNER) as db:
            assert not db.execute(
                "SELECT 1 FROM highlight_notes WHERE note_id=? AND deleted_at IS NULL", (note,)
            ).fetchone()
            assert tuple(
                db.execute(
                    "SELECT body,state FROM agent_memories WHERE memory_id=?", (memory,)
                ).fetchone()
            ) == ("", "retracted")
            assert not db.execute("SELECT 1 FROM kb_nodes WHERE node_id=?", (node,)).fetchone()
            assert (
                db.execute(
                    "SELECT deleted_at FROM agent_sessions WHERE session_id=?", (session,)
                ).fetchone()[0]
                is not None
            )
            assert (
                db.execute("SELECT state FROM kb_sources WHERE source_id=?", (REPORT,)).fetchone()[
                    0
                ]
                == "deleted"
            )
            assert not db.execute(
                "SELECT 1 FROM kb_nodes_fts WHERE kb_nodes_fts MATCH 'ghost'"
            ).fetchone()
        assert restored.verify_fts_integrity(OWNER)
        for kind in ("note", "memory", "node", "report", "session"):
            with pytest.raises((SourceDeletedError, sqlite3.IntegrityError)):
                if kind == "note":
                    restored.upsert_highlight_note(
                        OWNER,
                        source_app="app",
                        external_note_id="external-private-id",
                        source_id="independent-note-source",
                        version=999,
                        note_markdown="ghost",
                    )
                elif kind == "memory":
                    restored.propose_memory(OWNER, live_session, "ghost", memory_id=memory)
                elif kind == "node":
                    restored.upsert_kb_node(
                        OWNER, node, "independent-source", source_version=1, body="ghost"
                    )
                elif kind == "report":
                    restored.upsert_kb_source(
                        OWNER, REPORT, source_version=999, readable_until=NOW + 10000
                    )
                else:
                    restored.create_session(OWNER, session)
        assert replay_revocations(target)["applications_applied"] == 0
    finally:
        restored.pool.close_all()
    assert (
        not (target / artifact.relative_to(root)).exists()
        and not (target / cold.relative_to(root)).exists()
    )
    assert not list(tmp_path.glob(".restore-v4-*"))


@pytest.mark.parametrize(
    "damage,exit_code",
    [
        ("manifest-digest", 5),
        ("file-byte", 5),
        ("symlink", 3),
        ("hardlink", 3),
        ("escape", 3),
        ("absolute", 3),
        ("duplicate", 5),
        ("unlisted", 5),
        ("sidecar", 3),
        ("fifo", 3),
    ],
)
def test_hostile_bundles_are_refused_before_target_or_authority_changes(
    bundle, tmp_path, damage, exit_code
):
    control, backup, digest = bundle
    root = control.database_path.parent
    manifest_path = backup / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    database = backup / "workbench.sqlite3"
    if damage == "manifest-digest":
        digest = "0" * 64
    elif damage == "file-byte":
        raw = bytearray(database.read_bytes())
        raw[-1] ^= 1
        database.write_bytes(raw)
    elif damage in {"symlink", "hardlink"}:
        replacement = tmp_path / "original.sqlite3"
        database.rename(replacement)
        database.symlink_to(replacement) if damage == "symlink" else os.link(replacement, database)
    elif damage in {"escape", "absolute"}:
        manifest["files"][0]["path"] = "../escape" if damage == "escape" else "/tmp/escape"
    elif damage == "duplicate":
        manifest["files"].append(manifest["files"][0])
    elif damage in {"unlisted", "sidecar"}:
        extra = backup / ("workbench.sqlite3-wal" if damage == "sidecar" else "extra-unlisted")
        extra.write_bytes(b"unexpected")
        extra.chmod(0o600)
    else:
        os.mkfifo(backup / "fifo", 0o600)
    if damage in {"escape", "absolute", "duplicate"}:
        manifest_path.write_text(canonical(manifest))
        digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        (backup / "manifest.sha256").write_text(digest + "\n")
    before = source_snapshot(root / "revocations")
    target = tmp_path / "target"
    process = cli(
        "restore-v4",
        "--backup-dir",
        backup,
        "--target-dir",
        target,
        "--manifest-sha256",
        digest,
        "--revocation-dir",
        root / "revocations",
        "--execute",
    )
    assert process.returncode == exit_code, process.stdout + process.stderr
    assert json.loads(process.stdout)["result"] == {}
    assert not target.exists() and source_snapshot(root / "revocations") == before


@pytest.mark.parametrize("existing", ["database", "wal", "shm"])
def test_restore_refuses_preexisting_database_or_mismatched_sidecars(bundle, tmp_path, existing):
    control, backup, digest = bundle
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    path = target / ("workbench.sqlite3" + {"database": "", "wal": "-wal", "shm": "-shm"}[existing])
    path.write_bytes(b"foreign-target-bytes")
    path.chmod(0o600)
    before = source_snapshot(target)
    process = cli(
        "restore-v4",
        "--backup-dir",
        backup,
        "--target-dir",
        target,
        "--manifest-sha256",
        digest,
        "--revocation-dir",
        control.database_path.parent / "revocations",
        "--execute",
    )
    assert process.returncode == 3 and source_snapshot(target) == before


def test_backup_and_restore_respect_instance_lock_busy(bundle, tmp_path):
    control, backup, digest = bundle
    root = control.database_path.parent
    with InstanceLock(root):
        process = cli(
            "backup-v4",
            "--data-dir",
            root,
            "--output-dir",
            tmp_path / "other-backup",
            "--source-commit",
            COMMIT,
            "--execute",
        )
        assert process.returncode == 6
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    with InstanceLock(target):
        process = cli(
            "restore-v4",
            "--backup-dir",
            backup,
            "--target-dir",
            target,
            "--manifest-sha256",
            digest,
            "--revocation-dir",
            root / "revocations",
            "--execute",
        )
        assert process.returncode == 6


def test_mid_restore_failure_keeps_authoritative_t2_facts_intact(bundle, tmp_path, monkeypatch):
    control, backup, digest = bundle
    root = control.database_path.parent
    record_revocation(root, kind="memory", owner_user_id=OWNER, target_id=str(uuid4()))
    before = source_snapshot(root / "revocations")
    original = ops.copy_tree

    def interrupted(source, target):
        if Path(target).parent.name.startswith(".restore-v4-"):
            raise OSError("injected mid-restore fault")
        return original(source, target)

    monkeypatch.setattr(ops, "copy_tree", interrupted)
    target = tmp_path / "target"
    with pytest.raises(ops.OperationError) as error:
        restore_v4(
            backup,
            target,
            manifest_sha256=digest,
            revocation_dir=root / "revocations",
            dry_run=False,
        )
    assert error.value.exit_code == 8
    assert source_snapshot(root / "revocations") == before
    assert (target / "restore-pending.json").exists() and not (
        target / "workbench.sqlite3"
    ).exists()
    assert not list(tmp_path.glob(".restore-v4-*"))


def test_restore_requires_an_independent_current_authority(bundle, tmp_path):
    _, backup, digest = bundle
    with pytest.raises(ops.OperationError) as error:
        restore_v4(
            backup, tmp_path / "target", manifest_sha256=digest, revocation_dir=tmp_path / "missing"
        )
    assert error.value.exit_code == 7


def test_restore_receipt_publication_failure_keeps_target_blocked_and_authority_intact(
    bundle, tmp_path, monkeypatch
):
    control, backup, digest = bundle
    root = control.database_path.parent
    record_revocation(root, kind="pat", owner_user_id=OWNER, target_id=str(uuid4()))
    authority_before = source_snapshot(root / "revocations")
    original = ops.write_json

    def fail_receipt(path, value, **kwargs):
        if Path(path).name == "restore-complete.json":
            raise OSError("injected receipt publication failure")
        return original(path, value, **kwargs)

    monkeypatch.setattr(ops, "write_json", fail_receipt)
    target = tmp_path / "target"
    with pytest.raises(ops.OperationError) as error:
        restore_v4(
            backup,
            target,
            manifest_sha256=digest,
            revocation_dir=root / "revocations",
            dry_run=False,
        )
    assert error.value.exit_code == 8
    assert (target / "workbench.sqlite3").exists() and (target / "restore-pending.json").exists()
    assert not recovery_ready(target)["ready"]
    assert source_snapshot(root / "revocations") == authority_before
    assert not list(tmp_path.glob(".restore-v4-*"))
