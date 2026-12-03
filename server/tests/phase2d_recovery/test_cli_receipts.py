"""Canonical v4 CLI receipts, real rehearsals, exit codes and legacy commands."""

import importlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

import pytest
from test_agent_v4_storage_and_kb import OWNER

from research_workbench import operations
from research_workbench.agent_storage import DEFAULT_AGENT_QUOTAS, verify_v4
from research_workbench.agent_storage import recovery as ops
from research_workbench.archive_backup import backup_v4
from research_workbench.migration import migrate_v4
from research_workbench.restore import restore_v4
from research_workbench.runtime import InstanceLock

from ._support import COMMIT, QUOTA_FIELDS, canonical, cli, make_baseline, source_snapshot

ENVELOPE = {
    "schema_version",
    "operation",
    "ok",
    "dry_run",
    "changed",
    "code",
    "recovery_ready",
    "result",
}


def assert_receipt(raw, operation, *, ok, dry_run):
    value = json.loads(raw)
    assert raw == canonical(value) and len(raw.splitlines()) == 1
    assert set(value) == ENVELOPE
    assert value["schema_version"] == 1 and value["operation"] == operation
    assert value["ok"] is ok and value["dry_run"] is dry_run
    assert type(value["changed"]) is bool and type(value["recovery_ready"]) is bool
    if dry_run:
        assert value["changed"] is False
    if ok:
        assert value["code"] == "ok"
        assert set(value["result"]) == ops.RESULT_KEYS[operation]
    else:
        assert value["result"] == {}
    return value


@pytest.mark.parametrize("operation", ["migrate-v4", "backup-v4", "restore-v4", "verify-v4"])
@pytest.mark.parametrize("subprocess_mode", [False, True], ids=["direct", "subprocess"])
def test_all_commands_emit_canonical_success(
    enrolled, tmp_path, capsys, operation, subprocess_mode
):
    root = enrolled.database_path.parent
    if operation == "migrate-v4":
        data = tmp_path / "legacy"
        data.mkdir(mode=0o700)
        make_baseline(data / "workbench.sqlite3", legacy=True)
        args = [operation, "--data-dir", str(data), "--execute"]
    elif operation == "backup-v4":
        args = [
            operation,
            "--data-dir",
            str(root),
            "--output-dir",
            str(tmp_path / "bundle"),
            "--source-commit",
            COMMIT,
            "--execute",
        ]
    elif operation == "restore-v4":
        bundle = tmp_path / "bundle"
        saved = backup_v4(root, bundle, source_commit=COMMIT, dry_run=False)
        args = [
            operation,
            "--backup-dir",
            str(bundle),
            "--target-dir",
            str(tmp_path / "restored"),
            "--manifest-sha256",
            saved["result"]["manifest_sha256"],
            "--revocation-dir",
            str(root / "revocations"),
            "--execute",
        ]
    else:
        args = [operation, "--data-dir", str(root)]
    if subprocess_mode:
        process = cli(*args)
        assert process.returncode == 0, process.stdout + process.stderr
        assert process.stderr == ""
        raw = process.stdout
    else:
        assert operations._run_v4(args) == 0
        captured = capsys.readouterr()
        assert captured.err == ""
        raw = captured.out
    value = assert_receipt(raw, operation, ok=True, dry_run="--execute" not in args)
    assert value["recovery_ready"] and value["result"]["candidate_ready"]


@pytest.mark.parametrize("operation", ["migrate-v4", "backup-v4", "restore-v4", "verify-v4"])
@pytest.mark.parametrize("subprocess_mode", [False, True])
def test_all_commands_emit_canonical_argument_failures(capsys, operation, subprocess_mode):
    if subprocess_mode:
        process = cli(operation)
        assert process.returncode == 2 and process.stderr == ""
        raw = process.stdout
    else:
        assert operations._run_v4([operation]) == 2
        captured = capsys.readouterr()
        assert captured.err == ""
        raw = captured.out
    assert_receipt(raw, operation, ok=False, dry_run=True)


@pytest.mark.parametrize(
    "case,expected",
    [("arguments", 2), ("unsafe", 3), ("schema", 4), ("manifest", 5), ("busy", 6), ("pending", 7)],
)
def test_frozen_exit_codes_and_content_free_failure_receipts(enrolled, tmp_path, case, expected):
    root = enrolled.database_path.parent
    args = ["verify-v4", "--data-dir", root]
    lock = None
    if case == "arguments":
        args += ["--unknown-private-secret"]
    elif case == "unsafe":
        args = ["verify-v4", "--data-dir", "relative-private-secret"]
    elif case == "schema":
        with closing(sqlite3.connect(enrolled.database_path)) as db, db:
            db.execute("UPDATE wb_auth_schema SET version=99")
    elif case == "manifest":
        bundle = tmp_path / "bundle"
        backup_v4(root, bundle, source_commit=COMMIT, dry_run=False)
        args = [
            "restore-v4",
            "--backup-dir",
            bundle,
            "--target-dir",
            tmp_path / "restored",
            "--manifest-sha256",
            "0" * 64,
            "--revocation-dir",
            root / "revocations",
        ]
    elif case == "busy":
        lock = InstanceLock(root)
        lock.__enter__()
    else:
        (root / "recovery-layout.json").unlink()
    try:
        process = cli(*args)
    finally:
        if lock is not None:
            lock.__exit__(None, None, None)
    assert process.returncode == expected, process.stdout + process.stderr
    assert process.stderr == "" and "private-secret" not in process.stdout
    assert_receipt(process.stdout, str(args[0]), ok=False, dry_run=True)


def test_custom_quota_file_requires_seed_flag_and_seeds_exact_policy(tmp_path):
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    make_baseline(data / "workbench.sqlite3", legacy=True)
    defaults = asdict(DEFAULT_AGENT_QUOTAS) | {
        "daily_turn_limit": 7,
        "daily_token_limit": 0,
        "execution_limit": 3,
    }
    policy = tmp_path / "quotas.json"
    policy.write_text(canonical(defaults))
    before = source_snapshot(data)
    args = ["migrate-v4", "--data-dir", data, "--quota-defaults", policy, "--execute"]
    rejected = cli(*args)
    assert rejected.returncode == 2
    assert source_snapshot(data) == before
    result = cli(*args, "--seed-default-quotas")
    assert result.returncode == 0, result.stdout
    value = assert_receipt(result.stdout, "migrate-v4", ok=True, dry_run=False)
    assert value["result"]["quota_seed"] == {"seeded": 4, "skipped": 0, "total_active": 4}
    with closing(sqlite3.connect(data / "workbench.sqlite3")) as db:
        assert set(db.execute(f"SELECT {','.join(QUOTA_FIELDS)} FROM wb_agent_meta")) == {
            tuple(defaults[key] for key in QUOTA_FIELDS)
        }


@pytest.mark.parametrize("operation", ["migrate-v4", "backup-v4", "verify-v4"])
def test_dry_run_is_a_real_isolated_rehearsal_with_wal_and_quotas(
    enrolled, private, tmp_path, operation
):
    from research_workbench.agent_storage import record_revocation

    root = enrolled.database_path.parent
    session = private.create_session(OWNER)
    record_revocation(root, kind="session", owner_user_id=OWNER, target_id=session)
    with closing(sqlite3.connect(enrolled.database_path)) as held:
        held.execute("PRAGMA journal_mode=WAL")
        held.execute("PRAGMA wal_autocheckpoint=0")
        held.execute("INSERT INTO wb_runtime_meta VALUES('wal-only','durable')")
        held.commit()
        before = source_snapshot(root)
        if operation == "migrate-v4":
            value = migrate_v4(root, seed_default_quotas=True)
            assert value["result"]["quota_seed"]["seeded"] == 2
        elif operation == "backup-v4":
            value = backup_v4(root, tmp_path / "output", source_commit=COMMIT)
            assert not (tmp_path / "output").exists()
        else:
            value = verify_v4(root, replay=True)
            assert value["result"]["replay"]["applications_applied"] > 0
        assert value["dry_run"] and not value["changed"]
        assert not value["recovery_ready"] and value["result"]["candidate_ready"]
        assert source_snapshot(root) == before


def test_restore_rehearsal_does_not_touch_source_authority_or_destination(enrolled, tmp_path):
    root, bundle = enrolled.database_path.parent, tmp_path / "bundle"
    saved = backup_v4(root, bundle, source_commit=COMMIT, dry_run=False)
    before, bundle_before = source_snapshot(root), source_snapshot(bundle)
    target = tmp_path / "destination"
    result = restore_v4(
        bundle,
        target,
        manifest_sha256=saved["result"]["manifest_sha256"],
        revocation_dir=root / "revocations",
    )
    assert result["dry_run"] and result["result"]["candidate_ready"]
    assert not result["changed"] and not result["recovery_ready"] and not target.exists()
    assert source_snapshot(root) == before and source_snapshot(bundle) == bundle_before


@pytest.mark.parametrize("mode", ["--execute", "--dry-run"])
def test_mutually_exclusive_modes_and_required_frozen_flags(tmp_path, mode):
    process = cli(
        "migrate-v4",
        "--data-dir",
        tmp_path,
        mode,
        "--execute" if mode == "--dry-run" else "--dry-run",
    )
    assert process.returncode == 2
    assert (
        cli("backup-v4", "--data-dir", tmp_path, "--output-dir", tmp_path / "out").returncode == 2
    )
    assert (
        cli(
            "restore-v4",
            "--backup-dir",
            tmp_path,
            "--target-dir",
            tmp_path / "out",
            "--manifest-sha256",
            "0" * 64,
        ).returncode
        == 2
    )


def test_legacy_backup_inventory_and_local_admin_receipts_keep_their_contract(
    tmp_path, monkeypatch, capsys
):
    path = make_baseline(tmp_path / "workbench.sqlite3")
    with closing(sqlite3.connect(path)) as db, db:
        for table in ("wb_research_artifacts", "wb_artifact_operations", "wb_research_reports"):
            db.execute(f"DROP TABLE {table}")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "operations",
            "backup",
            "--source-db",
            str(path),
            "--output-dir",
            str(tmp_path.parent / (tmp_path.name + "-backup")),
            "--source-commit",
            COMMIT,
        ],
    )
    operations.main()
    value = json.loads(capsys.readouterr().out)
    assert value["operation"] == "backup" and value["dryRun"] is True
    assert "schema_version" not in value
    inventory = tmp_path / "entries.json"
    inventory.write_text(
        json.dumps(
            [
                dict(
                    name="controlled",
                    baseUrl="https://legacy.example.test",
                    service="review",
                    tunnel="review",
                    publisher="review",
                    directPort="review",
                    dataDirectory="review",
                )
            ]
        )
    )
    process = cli("inventory", "--manifest", inventory)
    assert process.returncode == 0 and process.stderr == ""
    listing = json.loads(process.stdout)
    assert listing["operation"] == "inventory" and listing["dryRun"] is True
    assert not listing["entries"][0]["verifiedClosed"] and "schema_version" not in listing
    assert {"method": "POST", "path": "/api/research/jobs"} in listing["entries"][0]["paths"]
    local = cli(
        "local-admin",
        "provision",
        "--data-dir",
        tmp_path / "local-admin-site",
        "--username",
        "Wave4Admin",
        "--password-out",
        tmp_path / "password.txt",
    )
    assert local.returncode == 0, local.stdout + local.stderr
    local_receipt = json.loads(local.stdout)
    assert local_receipt["username"] == "Wave4Admin" and local_receipt["passwordOutMode"] == "0600"
    assert (
        "schema_version" not in local_receipt
        and len((tmp_path / "password.txt").read_text().strip()) == 43
    )


def test_frozen_public_exports_and_import_orders_are_acyclic():
    symbols = {
        "AgentQuotaDefaults",
        "DEFAULT_AGENT_QUOTAS",
        "QuotaSeedResult",
        "seed_default_agent_quotas",
        "RevocationKind",
        "MemberRole",
        "MemberStatus",
        "RevocationCursor",
        "RevocationReceipt",
        "ReplayReceipt",
        "RecoveryStatus",
        "RevocationError",
        "RevocationIntegrityError",
        "RevocationConflictError",
        "RevocationReplayError",
        "RecoveryRequiredError",
        "record_revocation",
        "replay_revocations",
        "recovery_ready",
        "note_revocation_identity",
        "WriterMetricsSnapshot",
        "get_writer_metrics_snapshot",
        "reset_writer_metrics",
        "ColdArchiveError",
        "PrivateJournalError",
        "ColdSessionRecords",
        "iter_cold_session",
        "load_cold_session",
        "archive_inactive_sessions",
        "verify_v4",
        "OperationReceipt",
    }
    storage = importlib.import_module("research_workbench.agent_storage")
    assert symbols <= set(storage.__all__)
    assert all(hasattr(storage, name) for name in symbols)
    modules = [
        "agent_storage.revocation_log",
        "agent_storage.cold_retention",
        "agent_storage.recovery",
        "migration",
        "archive_backup",
        "restore",
        "operations",
    ]
    for name in modules:
        assert importlib.import_module("research_workbench." + name)


def test_backup_dry_run_reports_original_readiness_without_publishing(enrolled, tmp_path):
    root = enrolled.database_path.parent
    before = source_snapshot(root)
    result = backup_v4(root, tmp_path / "rehearsed", source_commit=COMMIT)
    assert result["dry_run"] and result["recovery_ready"] and not result["changed"]
    assert result["result"]["candidate_ready"] and not (tmp_path / "rehearsed").exists()
    assert source_snapshot(root) == before


@pytest.mark.parametrize(
    "first",
    [
        "agent_storage.revocation_log",
        "agent_storage.cold_retention",
        "agent_storage.recovery",
        "migration",
        "archive_backup",
        "restore",
        "operations",
    ],
)
def test_each_integration_module_can_be_the_first_import_in_a_fresh_interpreter(first):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    program = "import importlib,sys; importlib.import_module('research_workbench.'+sys.argv[1]); from research_workbench.agent_storage import verify_v4, OperationReceipt, ColdSessionRecords"
    process = subprocess.run(
        [sys.executable, "-W", "error::ResourceWarning", "-c", program, first],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert process.returncode == 0, process.stderr
    assert process.stdout == process.stderr == ""
