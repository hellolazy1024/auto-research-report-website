"""R2 executable probes: CLI epochs, enrollment rollback, typed erasure and SQL taint."""

import gzip
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tracemalloc
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest
from test_agent_v4_storage_and_kb import ADMIN, NOW, OTHER, OWNER, cold_path

from research_workbench.agent_storage import (
    ControlPlaneStore,
    ControlStoreError,
    RecoveryRequiredError,
    RevocationIntegrityError,
    SourceDeletedError,
    UserKBConnectionPool,
    archive_inactive_sessions,
    record_revocation,
    recovery_ready,
    replay_revocations,
)
from research_workbench.agent_storage import cold_retention as cold
from research_workbench.agent_storage import recovery as ops
from research_workbench.agent_storage import revocation_log as log
from research_workbench.archive_backup import backup_v4
from research_workbench.auth import AuthStore
from research_workbench.auth.models import AuthError
from research_workbench.local_admin import bootstrap
from research_workbench.restore import restore_v4

from ._support import COMMIT
from .test_r1_audit_regressions import backup, facts


def test_c1_legacy_cli_rotation_witnesses_epoch_and_survives_old_backup(control, tmp_path):
    data, authority = control.database_path.parent, tmp_path / "retained-authority"
    log.write_recovery_layout(data, revocation_dir=authority)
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
    pat = control.issue_notes_pat(OWNER, {"notes:read"}, expires_at=NOW + 1000)
    auth = AuthStore(control.database_path, clock=lambda: NOW)
    token = auth.create_session_for_user(OWNER, 1000)
    bundle = tmp_path / "t1"
    digest = backup(control, bundle)
    before = len(facts(authority))
    result = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::ResourceWarning",
            "-m",
            "research_workbench.local_admin",
            "bootstrap",
            "--database",
            str(control.database_path),
            "--username",
            "local-owner",
            "--password-file",
            str(tmp_path / "password"),
            "--rotate",
        ],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["rotated"]
    assert len(facts(authority)) == before + 1
    assert {k: facts(authority)[-1][k] for k in ("kind", "min_epoch", "role", "status")} == {
        "kind": "role_epoch",
        "min_epoch": 3,
        "role": "admin",
        "status": "active",
    }
    assert control.get_member_authz(OWNER)["authz_version"] == 3
    with pytest.raises(ControlStoreError, match="authz_stale"):
        control.verify_notes_pat(pat)
    with pytest.raises(AuthError) as stale:
        auth.authenticate(token, 1000)
    assert stale.value.detail["code"] == "authz_stale"
    target = tmp_path / "restored"
    restored = restore_v4(
        bundle, target, manifest_sha256=digest, revocation_dir=authority, dry_run=False
    )
    assert restored["ok"], restored
    store = ControlPlaneStore(target / "workbench.sqlite3", clock=lambda: NOW)
    assert store.get_member_authz(OWNER)["authz_version"] == 3
    with pytest.raises(ControlStoreError, match="authz_stale"):
        store.verify_notes_pat(pat)
    assert recovery_ready(target)["ready"]


def test_c1_bootstrap_keeps_v3_schema_and_credentials_compatible(tmp_path):
    data = tmp_path / "legacy"
    data.mkdir(mode=0o700)
    path, password = data / "workbench.sqlite3", tmp_path / "password"
    created = bootstrap(database=path, password_file=password, username="LegacyAdmin")
    auth = AuthStore(path)
    token = auth.create_session_for_user(created["user_id"], 1000)
    first = password.read_bytes()
    assert bootstrap(database=path, password_file=password, username="LegacyAdmin", rotate=True)[
        "rotated"
    ]
    assert password.read_bytes() != first
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT version FROM wb_auth_schema").fetchone() == (3,)
        assert "authz_version" not in {
            r[1] for r in db.execute("PRAGMA table_info(wb_auth_members)")
        }
        assert db.execute("SELECT revoke_reason FROM wb_auth_sessions").fetchone() == (
            "password_rotated",
        )
    assert token and not (data / "revocations").exists()


ENROLLMENT_FILES = ("streams.json", "streams.jsonl", "streams.head.json")


def enrollment_snapshot(root):
    return {name: (root / name).read_bytes() for name in ENROLLMENT_FILES}


def rollback_enrollment(root, snapshot):
    for name, raw in snapshot.items():
        (root / name).write_bytes(raw)
    shutil.rmtree(root / "owners" / OWNER)


def test_c2_registry_rollback_and_erased_owner_fail_every_gate(enrolled, private, tmp_path):
    data, root = private.data_dir, private.data_dir / "revocations"
    private.create_session(OWNER)
    bundle = tmp_path / "t1"
    digest = backup(enrolled, bundle)
    before = enrollment_snapshot(root)
    record_revocation(data, kind="note", owner_user_id=OWNER, target_id="deleted-note")
    # No replay and no DB cursor for the new owner: only the independent anchor
    # can catch exactly the R2 attack against an older backup.
    rollback_enrollment(root, before)
    with pytest.raises((RevocationIntegrityError, RecoveryRequiredError)):
        replay_revocations(data)
    assert recovery_ready(data)["ready"] is False
    pool = UserKBConnectionPool(data)
    try:
        with pytest.raises((RevocationIntegrityError, RecoveryRequiredError)):
            with pool.acquire(OWNER):
                pytest.fail("pool opened after enrollment rollback")
    finally:
        pool.close_all()
    for action in (
        lambda: ops.verify_v4(data),
        lambda: backup_v4(data, tmp_path / "bad-backup", source_commit=COMMIT),
        lambda: restore_v4(
            bundle,
            tmp_path / "restored",
            manifest_sha256=digest,
            revocation_dir=root,
            dry_run=False,
        ),
    ):
        with pytest.raises(ops.OperationError):
            action()
    assert not (tmp_path / "restored/workbench.sqlite3").exists()


@pytest.mark.parametrize("private_cursor", [False, True])
def test_c2_database_enrollment_cursor_detects_joint_head_rollback(
    enrolled, private, private_cursor
):
    data, root = private.data_dir, private.data_dir / "revocations"
    private.create_session(OWNER)
    before = enrollment_snapshot(root)
    old_control_head = (root / "control/head.json").read_bytes()
    record_revocation(data, kind="note", owner_user_id=OWNER, target_id="deleted-note")
    assert replay_revocations(data)["ready"]
    enrollment = json.loads((root / "streams.head.json").read_text())
    key = log.PREFIX + "cursor:" + enrollment["stream_id"]
    with private.connection(OWNER) as db:
        assert (
            json.loads(
                db.execute(
                    "SELECT cursor FROM note_sync_cursors WHERE source_app=?", (key,)
                ).fetchone()[0]
            )
            == enrollment
        )
    with enrolled.connection() as db:
        assert (
            json.loads(
                db.execute("SELECT value FROM wb_runtime_meta WHERE key=?", (key,)).fetchone()[0]
            )
            == enrollment
        )
    rollback_enrollment(root, before)
    (root / "control/head.json").write_bytes(old_control_head)
    gate = (lambda: private.connection(OWNER)) if private_cursor else enrolled.connection
    with pytest.raises((RevocationIntegrityError, RecoveryRequiredError)) as error:
        with gate():
            pytest.fail("newer database accepted an older enrollment chain")
    assert error.value.code in {"checkpoint_mismatch", "revocation_missing"}
    assert not recovery_ready(data)["ready"]


@pytest.mark.parametrize("damage", ["truncate", "checksum", "gap", "missing-log", "missing-head"])
def test_c2_enrollment_chain_damage_is_rejected(enrolled, damage):
    data, root = enrolled.database_path.parent, enrolled.database_path.parent / "revocations"
    record_revocation(data, kind="note", owner_user_id=OWNER, target_id="deleted-note")
    path = root / "streams.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    if damage == "truncate":
        path.write_bytes(lines[0])
    elif damage == "missing-log":
        path.unlink()
    elif damage == "missing-head":
        (root / "streams.head.json").unlink()
    else:
        frame = json.loads(lines[-1])
        if damage == "gap":
            frame["seq"] += 1
        frame["sha256"] = (
            "f" * 64
            if damage == "checksum"
            else log.hashlib.sha256(
                log._json({k: v for k, v in frame.items() if k != "sha256"})
            ).hexdigest()
        )
        path.write_bytes(b"".join(lines[:-1]) + log._json(frame) + b"\n")
    with pytest.raises((RevocationIntegrityError, RecoveryRequiredError)):
        replay_revocations(data)
    assert not recovery_ready(data)["ready"]


def test_c2_complete_enrollment_crash_tail_is_adopted_without_rewriting_history(
    enrolled, monkeypatch
):
    data, root = enrolled.database_path.parent, enrolled.database_path.parent / "revocations"
    original, before = log._atomic, (root / "streams.jsonl").read_bytes()

    def fail_head(directory, name, value):
        if name == "streams.head.json" and value["seq"] == 2:
            raise OSError("crash after enrollment fsync")
        return original(directory, name, value)

    with monkeypatch.context() as patch:
        patch.setattr(log, "_atomic", fail_head)
        with pytest.raises(RevocationIntegrityError):
            record_revocation(data, kind="note", owner_user_id=OWNER, target_id="deleted-note")
    appended = (root / "streams.jsonl").read_bytes()
    assert appended.startswith(before) and len(appended.splitlines()) == 2
    assert not recovery_ready(data)["ready"]
    record_revocation(data, kind="note", owner_user_id=OWNER, target_id="deleted-note")
    assert (root / "streams.jsonl").read_bytes() == appended
    assert replay_revocations(data)["ready"]
    head = json.loads((root / "streams.head.json").read_text())
    assert head["seq"] == 2
    assert json.loads((root / "control/head.json").read_text())["enrollment"] == head


def test_c2_merge_rejects_forked_enrollment_before_mutating_destination(tmp_path):
    first, second, target = [
        tmp_path / name / "revocations" for name in ("first", "second", "target")
    ]
    log.initialize_revocation_root(first)
    ops.copy_tree(first, second)
    ops.copy_tree(first, target)
    record_revocation(first.parent, kind="note", owner_user_id=OWNER, target_id="a")
    record_revocation(second.parent, kind="note", owner_user_id=OTHER, target_id="b")
    before = enrollment_snapshot(target)
    with pytest.raises(log.RevocationConflictError):
        log.merge_revocation_roots(target, [first, second])
    assert enrollment_snapshot(target) == before


@pytest.mark.parametrize("operation", ["purge", "replay", "replay-key", "retention"])
def test_c3_equal_report_and_url_ids_preserve_unrelated_hot_and_cold_content(private, operation):
    at = NOW - 181 * 86400
    private.upsert_kb_source(
        OWNER, "a", source_key="report:a", source_type="report", readable_until=NOW + 1000
    )
    private.upsert_kb_source(OWNER, "a", source_type="url")
    hot, archived, memories, messages = {}, {}, {}, {}
    for kind, source in (("url", "a"), ("report", "report:a")):
        hot[kind] = private.create_session(OWNER, title="keep " + kind)
        memories[kind] = private.propose_memory(
            OWNER, hot[kind], "memory " + kind, source_ids=[source]
        )
        archived[kind] = private.create_session(OWNER, title="cold " + kind, now=at)
        messages[kind] = private.append_message(
            OWNER, archived[kind], "cold body " + kind, source_ids=[source], now=at
        )
    assert archive_inactive_sessions(private, OWNER) == 2
    safe_path = cold_path(private, archived["url"])
    safe_archive = safe_path.read_bytes()
    with private.connection(OWNER) as db:
        before = tuple(
            db.execute(
                "SELECT * FROM agent_memories WHERE memory_id=?", (memories["url"],)
            ).fetchone()
        )
    if operation == "purge":
        cold.purge_deleted_report(private, OWNER, "a", now=NOW)
    elif operation == "retention":
        assert cold.apply_report_cold_archive(private, OWNER, "a", now=NOW + 1001)
    else:
        record_revocation(
            private.data_dir,
            kind="report",
            owner_user_id=OWNER,
            target_id="report:a" if operation == "replay-key" else "a",
        )
        assert replay_revocations(private.data_dir)["ready"]
    with private.connection(OWNER) as db:
        assert (
            tuple(
                db.execute(
                    "SELECT * FROM agent_memories WHERE memory_id=?", (memories["url"],)
                ).fetchone()
            )
            == before
        )
        assert db.execute(
            "SELECT state,body FROM agent_memories WHERE memory_id=?", (memories["report"],)
        ).fetchone()[:] == ("retracted", "")
        assert (
            db.execute("SELECT state FROM kb_sources WHERE source_key='a'").fetchone()[0] == "ready"
        )
    assert safe_path.read_bytes() == safe_archive
    assert b"cold body url" in gzip.decompress(safe_archive)
    assert b"cold body report" not in gzip.decompress(
        cold_path(private, archived["report"]).read_bytes()
    )


@pytest.mark.parametrize("kind", ["report", "note", "memory", "session", "kb_node"])
def test_c3_replay_source_keys_never_alias_raw_ids_of_other_types(private, kind):
    private.upsert_kb_source(OWNER, "a", source_type="url")
    session = private.create_session(OWNER)
    memory = private.propose_memory(OWNER, session, "URL memory stays", source_ids=["a"])
    record_revocation(private.data_dir, kind=kind, owner_user_id=OWNER, target_id="a")
    assert replay_revocations(private.data_dir)["ready"]
    with private.connection(OWNER) as db:
        assert db.execute(
            "SELECT state,body FROM agent_memories WHERE memory_id=?", (memory,)
        ).fetchone()[:] == ("proposed", "URL memory stays")


@pytest.mark.parametrize("operation", ["purge", "replay", "replay-key"])
def test_r3_report_deletion_preserves_url_search_reads_and_writes(private, operation):
    private.upsert_kb_source(
        OWNER, "a", source_key="report:a", source_type="report", readable_until=NOW + 1000
    )
    private.upsert_kb_node(
        OWNER, "report-node", source_key="report:a", source_version=1, body="reportsecret"
    )
    private.upsert_kb_source(OWNER, "a", source_type="url")
    private.upsert_kb_node(
        OWNER, "url-node", source_key="a", source_version=1, body="urlsentinel original"
    )
    session = private.create_session(OWNER)
    memory = private.propose_memory(OWNER, session, "urlsentinel memory", source_ids=["a"])
    private.confirm_memory(OWNER, memory)
    expected = {"url-node", "memory:" + memory}
    assert {row["node_id"] for row in private.search_kb_nodes(OWNER, "urlsentinel")} == expected

    if operation == "purge":
        cold.purge_deleted_report(private, OWNER, "a", now=NOW)
    else:
        record_revocation(
            private.data_dir,
            kind="report",
            owner_user_id=OWNER,
            target_id="report:a" if operation == "replay-key" else "a",
        )
        assert replay_revocations(private.data_dir)["ready"]

    assert {row["node_id"] for row in private.search_kb_nodes(OWNER, "urlsentinel")} == expected
    with private.connection(OWNER) as db:
        source, archived = private._source(db, "a", NOW, excerpt=True)
        assert (source["source_type"], source["source_id"], source["state"]) == (
            "url",
            "a",
            "ready",
        )
        assert not archived
        assert db.execute(
            "SELECT state,body FROM agent_memories WHERE memory_id=?", (memory,)
        ).fetchone()[:] == ("committed", "urlsentinel memory")
        with pytest.raises(SourceDeletedError):
            private._source(db, "report:a", NOW, excerpt=True)
    assert private.upsert_kb_source(OWNER, "a", source_type="url", source_version=2) == "updated"
    private.upsert_kb_node(
        OWNER, "url-node", source_key="a", source_version=2, body="urlsentinel updated"
    )
    followup = private.propose_memory(OWNER, session, "urlsentinel followup", source_ids=["a"])
    private.confirm_memory(OWNER, followup)
    assert {row["node_id"] for row in private.search_kb_nodes(OWNER, "urlsentinel")} == expected | {
        "memory:" + followup
    }
    assert not private.search_kb_nodes(OWNER, "reportsecret")
    for key in ("report:a", "replacement-report-key"):
        with pytest.raises(SourceDeletedError):
            private.upsert_kb_source(
                OWNER, "a", source_key=key, source_type="report", readable_until=NOW + 2000
            )
    with pytest.raises(SourceDeletedError):
        private.upsert_kb_node(
            OWNER, "report-node", source_key="report:a", source_version=1, body="reportsecret"
        )


def test_h2_twenty_thousand_unrelated_turns_never_materialize_in_python(private, monkeypatch):
    safe = private.create_session(OWNER)
    affected = private.create_session(OWNER)
    turn = private.create_turn(OWNER, affected)
    message = private.append_message(OWNER, affected, "tainted", turn_id=turn)
    with private.transaction(OWNER) as db:
        db.executemany(
            "INSERT INTO agent_turns VALUES(?,?,'completed',?,?)",
            ((str(uuid4()), safe, NOW, NOW) for _ in range(25000)),
        )
        db.execute(
            "INSERT INTO agent_tool_calls VALUES('tool',?,'tool','{}','{}','[]',?)", (turn, NOW)
        )
        db.execute("INSERT INTO agent_turn_events VALUES(?,1,'event','{}','[]',?)", (turn, NOW))
        original = cold.bounded_rows

        def bounded(db, table, *args, **kwargs):
            assert table != "agent_turns", "unrelated turns fetched into Python"
            yield from original(db, table, *args, **kwargs)

        monkeypatch.setattr(cold, "bounded_rows", bounded)
        for refs in (
            set(),
            {("turn", turn)},
            {("message", message)},
            {("tool", "tool")},
            {("event", turn + ":1")},
        ):
            tracemalloc.start()
            try:
                sessions = cold._tainted_sessions(db, {"report": {"unrelated"}}, refs)
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            assert sessions == ({affected} if refs else set())
            assert peak < 256 * 1024, peak


def test_c2_merging_a_newer_prefix_preserves_enrollment_frames_and_is_repeatable(tmp_path):
    first, target = [tmp_path / name / "revocations" for name in ("first", "target")]
    log.initialize_revocation_root(first)
    ops.copy_tree(first, target)
    record_revocation(first.parent, kind="note", owner_user_id=OWNER, target_id="a")
    record_revocation(first.parent, kind="note", owner_user_id=OTHER, target_id="b")
    log.merge_revocation_roots(target, [first])
    assert (target / "streams.jsonl").read_bytes() == (first / "streams.jsonl").read_bytes()
    assert log.merge_revocation_roots(target, [first]) == 0
    for owner in (OWNER, OTHER):
        assert (target / "owners" / owner / "revocations.jsonl").read_bytes() == (
            first / "owners" / owner / "revocations.jsonl"
        ).read_bytes()


def test_c3_explicit_source_types_do_not_cross_match_in_structured_references(private):
    private.upsert_kb_source(
        OWNER, "a", source_key="report:a", source_type="report", readable_until=NOW + 1000
    )
    session = private.create_session(OWNER)
    memories = {
        kind: private.propose_memory(OWNER, session, kind + " body") for kind in ("url", "report")
    }
    with private.transaction(OWNER) as db:
        for kind, memory in memories.items():
            db.execute(
                "UPDATE agent_memories SET source_refs_json=? WHERE memory_id=?",
                (json.dumps([{"source_type": kind, "source_id": "a"}]), memory),
            )
    record_revocation(private.data_dir, kind="report", owner_user_id=OWNER, target_id="a")
    assert replay_revocations(private.data_dir)["ready"]
    with private.connection(OWNER) as db:
        assert db.execute(
            "SELECT state,body FROM agent_memories WHERE memory_id=?", (memories["url"],)
        ).fetchone()[:] == ("proposed", "url body")
        assert db.execute(
            "SELECT state,body FROM agent_memories WHERE memory_id=?", (memories["report"],)
        ).fetchone()[:] == ("retracted", "")


def test_legacy_research_journal_is_shared_by_research_and_control_gates(control):
    from test_agent_v4_storage_and_kb import REPORT

    from research_workbench.research.journal import frame

    from ._support import PROJECT, add_report

    add_report(control)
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
    for _ in range(2):
        with control.connection() as db:
            assert (
                db.execute(
                    "SELECT reason FROM wb_research_tombstones WHERE object_id=?", (REPORT,)
                ).fetchone()[0]
                == "expired"
            )
    journal.unlink()
    with pytest.raises(RecoveryRequiredError):
        with control.connection():
            pytest.fail("lost legacy journal must still fail closed")


def test_r3_conventional_research_journal_backup_verify_restore_roundtrip(
    enrolled, private, tmp_path
):
    from test_agent_v4_storage_and_kb import REPORT

    from research_workbench.research.journal import frame, records

    from ._support import PROJECT, add_report, cli

    artifact = add_report(enrolled)
    data = enrolled.database_path.parent
    private.upsert_kb_source(
        OWNER, REPORT, source_key="report:" + REPORT, readable_until=NOW + 86400
    )
    session = private.create_session(OWNER)
    memory = private.propose_memory(
        OWNER, session, "legacy report secret", source_ids=["report:" + REPORT]
    )
    private.confirm_memory(OWNER, memory)
    private.pool.close_all()
    fact = dict(
        kind="report",
        objectId=REPORT,
        ownerUserId=OWNER,
        studyId=PROJECT,
        at=NOW,
        reason="deleted",
    )
    raw = frame(fact)
    journal = data / "research-deletions.jsonl"
    journal.write_bytes(raw)
    journal.chmod(0o600)

    bundle = tmp_path / "bundle"
    saved = cli(
        "backup-v4",
        "--data-dir",
        data,
        "--output-dir",
        bundle,
        "--source-commit",
        COMMIT,
        "--execute",
    )
    assert saved.returncode == 0, (saved.stdout, saved.stderr)
    receipt = json.loads(saved.stdout)
    assert receipt["ok"] and receipt["recovery_ready"]
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert any(
        entry["path"] == "research-deletions.jsonl" and entry["kind"] == "legacy_journal"
        for entry in manifest["files"]
    )
    assert (bundle / "research-deletions.jsonl").read_bytes() == raw
    checked = cli("verify-v4", "--data-dir", bundle)
    assert checked.returncode == 0, (checked.stdout, checked.stderr)
    verified = json.loads(checked.stdout)
    assert verified["ok"] and verified["recovery_ready"]

    target = tmp_path / "restored"
    restored = cli(
        "restore-v4",
        "--backup-dir",
        bundle,
        "--target-dir",
        target,
        "--manifest-sha256",
        receipt["result"]["manifest_sha256"],
        "--revocation-dir",
        data / "revocations",
        "--execute",
    )
    assert restored.returncode == 0, (restored.stdout, restored.stderr)
    result = json.loads(restored.stdout)
    assert result["ok"] and result["recovery_ready"]
    restored_journal = target / "research-deletions.jsonl"
    assert restored_journal.read_bytes() == raw
    with restored_journal.open("rb") as stream:
        assert [value for _, value in records(stream)] == [fact]
    store = ControlPlaneStore(target / "workbench.sqlite3", clock=lambda: NOW)
    with store.connection() as db:
        assert (
            db.execute(
                "SELECT reason FROM wb_research_tombstones WHERE object_id=?", (REPORT,)
            ).fetchone()[0]
            == "deleted"
        )
        assert (
            db.execute("SELECT 1 FROM wb_research_reports WHERE report_id=?", (REPORT,)).fetchone()
            is None
        )
    with closing(sqlite3.connect(target / "private-agents" / OWNER / "agent_kb.sqlite3")) as db:
        assert db.execute(
            "SELECT state,body FROM agent_memories WHERE memory_id=?", (memory,)
        ).fetchone() == ("retracted", "")
        assert db.execute(
            "SELECT permanently_blocked FROM kb_tombstones WHERE source_type='report' AND source_id=?",
            (REPORT,),
        ).fetchone() == (1,)
    assert not (
        target / "report-artifacts" / artifact.relative_to(data / "report-artifacts")
    ).exists()
    assert replay_revocations(target)["ready"] and recovery_ready(target)["ready"]
