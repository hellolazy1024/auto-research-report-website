"""Phase 2D recovery acceptance and fault injection."""

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest
from test_agent_v4_storage_and_kb import ADMIN, NOW, OWNER, REPORT

from research_workbench.agent_storage import (
    RevocationConflictError,
    RevocationIntegrityError,
    note_revocation_identity,
    record_revocation,
    replay_revocations,
)
from research_workbench.agent_storage import revocation_log as log
from research_workbench.agent_storage.cold_retention import _append_private_journal
from research_workbench.agent_storage.revocation_log import (
    initialize_revocation_root,
    write_recovery_layout,
)
from research_workbench.research.journal import frame as legacy_frame

from ._support import PROJECT, add_report, canonical


@pytest.mark.parametrize("kind", sorted(log.KINDS))
def test_every_kind_has_canonical_bounded_private_frames(tmp_path, kind):
    target = OWNER if kind == "role_epoch" else "external-note-secret-content-token"
    options = (
        {"min_epoch": 2, "role": "viewer", "status": "disabled"} if kind == "role_epoch" else {}
    )
    if kind == "note":
        options["identity_aliases"] = (note_revocation_identity("app", "raw-external-note-secret"),)
    if kind == "memory_suppression":
        target = "memory_suppression:" + "a" * 64
        options.update(
            min_version=30 * 86400,
            identity_aliases=("memory_scope:" + "b" * 64, "memory_condition:" + "c" * 64),
        )
    receipt = record_revocation(
        tmp_path, kind=kind, owner_user_id=OWNER, target_id=target, now_ns=10, **options
    )
    stream = (
        tmp_path / "revocations" / ("control" if kind in log.CONTROL_KINDS else f"owners/{OWNER}")
    )
    raw = (stream / "revocations.jsonl").read_bytes()
    value = json.loads(raw)
    assert raw == canonical(value).encode() and len(raw) <= 16 * 1024
    assert set(value) == {
        "schema_version",
        "stream_id",
        "seq",
        "previous_sha256",
        "payload_bytes",
        "event",
        "sha256",
    }
    assert value["previous_sha256"] == "0" * 64 and value["seq"] == 1
    assert value["event"]["kind"] == kind and value["event"]["owner_user_id"] == OWNER
    assert value["payload_bytes"] == len(canonical(value["event"]).encode()) - 1
    unsigned = {key: item for key, item in value.items() if key != "sha256"}
    assert value["sha256"] == hashlib.sha256(canonical(unsigned).encode()[:-1]).hexdigest()
    head = json.loads((stream / "head.json").read_text())
    assert receipt["cursor"] == {k: v for k, v in head.items() if k != "enrollment"}
    if kind in log.CONTROL_KINDS:
        assert head["enrollment"] == json.loads(
            (tmp_path / "revocations/streams.head.json").read_text()
        )
    assert (
        b"raw-external-note-secret" not in raw and b"external-note-secret-content-token" not in raw
    )
    assert os.stat(stream / "revocations.jsonl").st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "damage",
    [
        "checksum",
        "chain",
        "complete-line",
        "truncated-tail",
        "oversized",
        "duplicate-key",
        "nan",
        "owner",
    ],
)
def test_corrupt_complete_frames_and_crash_tails_fail_closed(tmp_path, damage):
    options = dict(kind="memory", owner_user_id=OWNER, target_id=str(uuid4()))
    record_revocation(tmp_path, **options)
    record_revocation(tmp_path, **{**options, "target_id": str(uuid4())})
    path = tmp_path / "revocations" / "owners" / OWNER / "revocations.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    value = json.loads(lines[1])
    if damage == "checksum":
        value["sha256"] = "f" * 64
        lines[1] = canonical(value).encode()
    elif damage == "chain":
        value["previous_sha256"] = "0" * 64
        value["sha256"] = hashlib.sha256(
            canonical({k: v for k, v in value.items() if k != "sha256"}).encode()[:-1]
        ).hexdigest()
        lines[1] = canonical(value).encode()
    elif damage == "complete-line":
        lines.insert(1, b"complete-corrupt-private-line\n")
    elif damage == "truncated-tail":
        lines[1] = lines[1][:-1]
    elif damage == "oversized":
        lines.append(b"x" * (16 * 1024 + 1) + b"\n")
    elif damage == "duplicate-key":
        lines[1] = lines[1].replace(b'{"event":', b'{"seq":2,"event":', 1)
    elif damage == "nan":
        lines[1] = lines[1].replace(b'"min_epoch":null', b'"min_epoch":NaN')
    else:
        value["event"]["owner_user_id"] = ADMIN
        lines[1] = canonical(value).encode()
    path.write_bytes(b"".join(lines))
    with pytest.raises(RevocationIntegrityError) as error:
        record_revocation(tmp_path, **options)
    assert error.value.code in {"revocation_corrupt", "checkpoint_mismatch"}
    assert "private-line" not in str(error.value)


def test_wrong_deployment_binding_is_rejected(tmp_path):
    initialize_revocation_root(tmp_path / "revocations")
    write_recovery_layout(tmp_path)
    path = tmp_path / "revocations" / "deployment.json"
    deployment = json.loads(path.read_text())
    deployment["deployment_id"] = str(uuid4())
    path.write_text(canonical(deployment))
    with pytest.raises(RevocationIntegrityError) as error:
        record_revocation(tmp_path, kind="pat", owner_user_id=OWNER, target_id=str(uuid4()))
    assert error.value.code == "checkpoint_mismatch"


def test_short_writes_and_failure_after_log_fsync_adopt_the_valid_tail(tmp_path, monkeypatch):
    root = tmp_path / "revocations"
    initialize_revocation_root(root)
    first = record_revocation(
        tmp_path, kind="memory", owner_user_id=OWNER, target_id=str(uuid4()), now_ns=10
    )
    original_write, original_atomic = log.os.write, log._atomic

    def short_write(fd, data):
        return original_write(fd, data[:7])

    def fail_head(directory, name, value):
        if name == "head.json" and value["seq"] == 2:
            raise OSError("injected after journal fsync")
        return original_atomic(directory, name, value)

    options = dict(
        kind="memory",
        owner_user_id=OWNER,
        target_id=str(uuid4()),
        event_id="retry-after-head-fault",
        now_ns=1,
    )
    with monkeypatch.context() as patch:
        patch.setattr(log.os, "write", short_write)
        patch.setattr(log, "_atomic", fail_head)
        with pytest.raises(RevocationIntegrityError):
            record_revocation(tmp_path, **options)
    stream = root / "owners" / OWNER
    assert json.loads((stream / "head.json").read_text()) == first["cursor"]
    assert len((stream / "revocations.jsonl").read_bytes().splitlines()) == 2
    result = record_revocation(tmp_path, **options)
    assert result["appended"] is False and result["cursor"]["seq"] == 2
    assert json.loads((stream / "head.json").read_text()) == result["cursor"]
    assert all(
        json.loads(line)["event"]["at_ns"] == 10
        for line in (stream / "revocations.jsonl").read_bytes().splitlines()
    )
    assert not list(root.rglob("*.tmp"))


def test_legacy_private_v1_import_and_replay_are_stable(private):
    private.upsert_kb_source(OWNER, REPORT, readable_until=NOW + 100)
    _append_private_journal(private, OWNER, REPORT, NOW)
    journal = private.data_dir / "private-agents" / OWNER / "private-deletions.jsonl"
    assert json.loads(journal.read_text())["privateJournalVersion"] == 1
    assert log.import_legacy_journals(private.data_dir) == 1
    assert log.import_legacy_journals(private.data_dir) == 0
    first = replay_revocations(private.data_dir)
    assert first["ready"] and replay_revocations(private.data_dir)["applications_applied"] == 0
    with private.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT state,title FROM kb_sources WHERE source_id=?", (REPORT,)
            ).fetchone()[0]
            == "deleted"
        )


@pytest.mark.parametrize("kind", ["study", "job", "report", "conversation"])
@pytest.mark.parametrize("framed", [False, True], ids=["raw-jsonl", "framed-v1"])
def test_legacy_research_facts_import_replay_and_purge_artifacts(control, kind, framed):
    artifact = add_report(control)
    target = PROJECT if kind == "study" else REPORT
    if kind == "conversation":
        target = str(uuid4())
        with control.transaction() as db:
            db.execute(
                "INSERT INTO wb_research_conversations VALUES(?,?,?,?,?,?,?)",
                (target, OWNER, PROJECT, PROJECT, "Conversation", NOW, NOW),
            )
            db.execute("INSERT INTO wb_research_conversation_jobs VALUES(?,?)", (REPORT, target))
    fact = dict(
        kind=kind, objectId=target, ownerUserId=OWNER, studyId=PROJECT, at=NOW, reason="deleted"
    )
    journal = control.database_path.with_suffix(".deletions.jsonl")
    journal.write_bytes(legacy_frame(fact) if framed else canonical(fact).encode())
    journal.chmod(0o600)
    result = replay_revocations(control.database_path.parent)
    assert result["ready"] and not artifact.exists()
    with control.connection() as db:
        assert not db.execute(
            "SELECT 1 FROM wb_research_reports WHERE report_id=? AND delete_requested_at IS NULL",
            (REPORT,),
        ).fetchone()
        assert db.execute(
            "SELECT 1 FROM wb_research_tombstones WHERE kind=? AND object_id=?", (kind, target)
        ).fetchone()
    assert replay_revocations(control.database_path.parent)["applications_applied"] == 0


def test_legacy_expiry_does_not_become_permanent_deletion_and_middle_corruption_is_rejected(
    control,
):
    journal = control.database_path.with_suffix(".deletions.jsonl")
    fact = dict(
        kind="report", objectId=REPORT, ownerUserId=OWNER, studyId=PROJECT, at=NOW, reason="expired"
    )
    journal.write_bytes(legacy_frame(fact))
    journal.chmod(0o600)
    assert log.import_legacy_journals(control.database_path.parent) == 0
    journal.write_bytes(legacy_frame(fact) + b"broken-middle\n" + legacy_frame(fact))
    with pytest.raises(RevocationIntegrityError):
        replay_revocations(control.database_path.parent)


def test_framing_idempotency_crash_tail_and_privacy(tmp_path):
    alias = note_revocation_identity("private-app", "private-external-id")
    kwargs = dict(
        kind="note",
        owner_user_id=OWNER,
        target_id="private-note-id",
        identity_aliases=(alias,),
        event_id="retry-key",
    )
    first = record_revocation(tmp_path, **kwargs, now_ns=10)
    again = record_revocation(tmp_path, **kwargs, now_ns=1)
    assert not again["appended"] and first["cursor"] == again["cursor"]
    with pytest.raises(RevocationConflictError):
        record_revocation(tmp_path, **{**kwargs, "target_id": "another-note"})
    root = tmp_path / "revocations" / "owners" / OWNER
    head = (root / "head.json").read_bytes()
    record_revocation(
        tmp_path, kind="memory", owner_user_id=OWNER, target_id=str(uuid4()), now_ns=1
    )
    (root / "head.json").write_bytes(head)  # crash after durable append, before head publication
    third = record_revocation(
        tmp_path, kind="session", owner_user_id=OWNER, target_id=str(uuid4()), now_ns=2
    )
    assert third["cursor"]["seq"] == 3
    raw = (root / "revocations.jsonl").read_text()
    assert (
        "private-note-id" not in raw and "private-external-id" not in raw and "retry-key" not in raw
    )
    assert all(json.loads(line)["event"]["at_ns"] == 10 for line in raw.splitlines())
    (root / "revocations.jsonl").write_text(raw.splitlines(keepends=True)[0])
    with pytest.raises(RevocationIntegrityError):
        record_revocation(tmp_path, **kwargs)


def test_legacy_parent_fact_survives_control_rollback_without_legacy_file(control):
    from research_workbench.research.journal import frame

    project, job = str(uuid4()), str(uuid4())
    with control.transaction() as db:
        db.execute(
            "INSERT INTO wb_research_studies VALUES(?,?,?, '',?,?,1)",
            (project, OWNER, "private", NOW, NOW),
        )
        db.execute(
            "INSERT INTO wb_research_jobs(id,study_id,owner_user_id,number,query,days,fingerprint,model_json,status,created_at,updated_at) VALUES(?,?,?,1,'private',7,'fingerprint','{}','failed',?,?)",
            (job, project, OWNER, NOW, NOW),
        )
    with closing(sqlite3.connect(":memory:")) as backup:
        with control.connection() as db:
            db.backup(backup)
        journal = control.database_path.with_suffix(".deletions.jsonl")
        journal.write_bytes(
            frame(
                dict(
                    kind="study",
                    objectId=project,
                    ownerUserId=OWNER,
                    studyId=project,
                    at=NOW,
                    reason="deleted",
                )
            )
        )
        journal.chmod(0o600)
        assert replay_revocations(control.database_path.parent)["ready"]
        journal.rename(journal.with_suffix(".retained"))
        with closing(sqlite3.connect(control.database_path)) as db:
            backup.backup(db)
        assert replay_revocations(control.database_path.parent)["ready"]
        with control.connection() as db:
            assert not db.execute(
                "SELECT 1 FROM wb_research_studies WHERE id=?", (project,)
            ).fetchone()
            assert not db.execute("SELECT 1 FROM wb_research_jobs WHERE id=?", (job,)).fetchone()
            assert (
                db.execute(
                    "SELECT reason FROM wb_research_tombstones WHERE kind='study' AND object_id=?",
                    (project,),
                ).fetchone()[0]
                == "deleted"
            )


def test_merge_independent_authorities_preserves_private_facts(tmp_path):
    from research_workbench.agent_storage.revocation_log import merge_revocation_roots

    deployment = str(uuid4())
    sources = [tmp_path / "left", tmp_path / "right"]
    receipts = []
    for root in sources:
        initialize_revocation_root(root, deployment_id=deployment)
        receipts.append(
            record_revocation(
                tmp_path,
                revocation_dir=root,
                kind="memory",
                owner_user_id=OWNER,
                target_id=str(uuid4()),
            )
        )
    assert receipts[0]["cursor"]["stream_id"] != receipts[1]["cursor"]["stream_id"]
    target = tmp_path / "merged"
    assert merge_revocation_roots(target, sources) == 2
    assert merge_revocation_roots(target, sources) == 0
    assert len((target / "owners" / OWNER / "revocations.jsonl").read_text().splitlines()) == 2


def test_custom_authority_named_owners_can_be_reinitialized(tmp_path):
    root = tmp_path / "owners"
    receipt = record_revocation(
        tmp_path,
        revocation_dir=root,
        kind="pat",
        owner_user_id=OWNER,
        target_id=str(uuid4()),
    )
    metadata = initialize_revocation_root(root)
    binding = write_recovery_layout(tmp_path, revocation_dir=root)
    assert binding["deployment_id"] == metadata["deployment_id"]
    assert receipt["appended"]
