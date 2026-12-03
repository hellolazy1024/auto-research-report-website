"""Offline, explicit-path cutover preparation. Mutations require --execute."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from .archive_contract import ONLINE_REPORT_DAYS

LEGACY_PATHS = (
    ("POST", "/api/research/jobs"),
    ("GET", "/api/research/jobs"),
    ("GET", "/api/research/jobs/{job_id}"),
    ("GET", "/api/research/jobs/{job_id}/report.html"),
    ("GET", "/api/research/jobs/{job_id}/report.pdf"),
    ("GET", "/api/research/jobs/{job_id}/report.json"),
    ("GET", "/api/research/jobs/{job_id}/report.html?download=1"),
    ("GET", "/api/research/jobs/{job_id}/report.pdf?download=1"),
    ("GET", "/api/research/jobs/{job_id}/report.json?download=1"),
)


def explicit_path(value, *, exists=False):
    path = Path(value)
    if not path.is_absolute() or path in {Path(path.anchor), Path.home()}:
        raise ValueError("an explicit dedicated absolute path is required")
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("symlink paths are not supported for offline operations")
    if exists and not path.exists():
        raise ValueError("explicit source path does not exist")
    return path.resolve()


def private_directory(path):
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    if not path.is_dir() or stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("operation directory must be private (mode 0700)")


@contextmanager
def read_only_database(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)) as connection:
        yield connection


def file_sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def schema_role(connection):
    tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "jobs" in tables:
        if any(name.startswith("wb_") for name in tables):
            raise ValueError("mixed legacy and workbench database is forbidden")
        marker = None
        if "service_metadata" in tables:
            marker = connection.execute(
                "SELECT value FROM service_metadata WHERE key='audience'"
            ).fetchone()
        if marker is None or marker[0] != "public":
            raise ValueError("legacy archive requires an explicitly public anonymous database")
        return "legacy-anonymous"
    if any(name.startswith("wb_auth_") for name in tables) and any(
        name.startswith("wb_research_") for name in tables
    ):
        return "workbench"
    raise ValueError("database role is unknown")


def consistent_backup(source_db, output_dir, *, role, source_commit, execute=False):
    source = explicit_path(source_db, exists=True)
    output = explicit_path(output_dir)
    if not source.is_file() or output == source.parent or output.is_relative_to(source.parent):
        raise ValueError("backup directory must be separate from the live data directory")
    if role not in {"legacy-anonymous", "workbench"}:
        raise ValueError("explicit database role is required")
    if not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise ValueError("source commit must be a full reviewed Git SHA")
    with read_only_database(source) as connection:
        if schema_role(connection) != role:
            raise ValueError("database role does not match the requested operation")
        if (
            role == "workbench"
            and connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='wb_research_reports'"
            ).fetchone()
        ):
            raise ValueError(
                "file-backed reports require a complete archive backup, not SQLite alone"
            )
    plan = {
        "operation": "archive-legacy" if role == "legacy-anonymous" else "backup",
        "dryRun": not execute,
        "sourceDatabase": str(source),
        "outputDirectory": str(output),
        "role": role,
        "sourceCommit": source_commit,
        "sourceChanged": False,
        "oldEntrypointsClosed": False,
    }
    if not execute:
        return plan
    os.umask(0o077)
    private_directory(output)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    artifact = output / f"{role}-{stamp}-{uuid4().hex[:8]}.sqlite3"
    descriptor = os.open(artifact, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(descriptor)
    try:
        with (
            read_only_database(source) as live,
            closing(sqlite3.connect(artifact)) as backup,
            backup,
        ):
            live.backup(backup, pages=256, sleep=0.05)
            if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("backup integrity check failed")
            if schema_role(backup) != role:
                raise ValueError("backup database role changed")
        receipt = {
            "format": "workbench-backup-v1",
            "database": artifact.name,
            "role": role,
            "sourceCommit": source_commit,
            "createdAt": datetime.now(timezone.utc).isoformat(),
            "sha256": file_sha256(artifact),
            "integrity": "ok",
            "restorableWithoutCurrentRevocations": False,
        }
        receipt_file = artifact.with_suffix(".json")
        with receipt_file.open("x", encoding="utf-8") as stream:
            json.dump(receipt, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        return {**plan, "database": str(artifact), "receipt": str(receipt_file)}
    except Exception:
        # Only this call's exclusively-created incomplete file may be removed.
        artifact.unlink(missing_ok=True)
        raise


def inventory(manifest_path):
    manifest = explicit_path(manifest_path, exists=True)
    entries = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(entries, list) or not entries:
        raise ValueError("entry inventory must be a non-empty list")
    result = []
    for row in entries:
        if (
            not isinstance(row, dict)
            or set(row)
            != {"name", "baseUrl", "service", "tunnel", "publisher", "directPort", "dataDirectory"}
            or any(not isinstance(v, str) for v in row.values())
        ):
            raise ValueError("inventory entries require explicit documented string fields")
        parsed = urlsplit(row["baseUrl"])
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ValueError("inventory requires a credential-free base URL")
        result.append(
            {
                **row,
                "paths": [{"method": method, "path": path} for method, path in LEGACY_PATHS],
                "verifiedClosed": False,
                "requiredChecks": [
                    "stop new anonymous submissions and drain or record interrupted work",
                    "consistent SQLite archive with source version, private access and checksum",
                    "disable legacy service, direct port, tunnel, publisher and frontend fallback",
                    "verify every listed path at every entry after reviewed cutover",
                    "keep new member data; rollback must not reopen anonymous access",
                ],
            }
        )
    return {"operation": "inventory", "dryRun": True, "entries": result}


def _add_v4_commands(commands):
    """V4 has its own parser boundary; legacy argparse behavior stays unchanged."""
    for name in ("migrate-v4", "backup-v4", "restore-v4", "verify-v4"):
        command = commands.add_parser(name, add_help=False, allow_abbrev=False)
        if name == "restore-v4":
            command.add_argument("--backup-dir", type=Path, required=True)
            command.add_argument("--target-dir", type=Path, required=True)
            command.add_argument("--manifest-sha256", required=True)
            command.add_argument(
                "--preserve-revocations-from", type=Path, action="append", default=[]
            )
            command.add_argument("--current-data-dir", type=Path)
        else:
            command.add_argument("--data-dir", type=Path, required=True)
            command.add_argument("--artifact-root", type=Path)
        command.add_argument("--revocation-dir", type=Path, required=name == "restore-v4")
        if name == "migrate-v4":
            command.add_argument("--seed-default-quotas", action="store_true")
            command.add_argument("--quota-defaults", type=Path)
        elif name == "backup-v4":
            command.add_argument("--output-dir", type=Path, required=True)
            command.add_argument("--source-commit", required=True)
        elif name == "verify-v4":
            command.add_argument("--replay", action="store_true")
        mode = command.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true")
        mode.add_argument("--execute", action="store_true")


def _run_v4(argv):
    from .agent_storage import recovery as ops

    class V4Parser(argparse.ArgumentParser):
        def error(self, message):
            raise ops.OperationError("invalid_arguments", 2)

    operation = argv[0]
    dry_run = "--execute" not in argv
    status = 0
    try:
        parser = V4Parser(add_help=False, allow_abbrev=False)
        _add_v4_commands(parser.add_subparsers(dest="operation", required=True))
        args = parser.parse_args(argv)
        options = vars(args).copy()
        options.pop("operation")
        options.pop("execute")
        options["dry_run"] = dry_run
        if operation == "migrate-v4":
            from .migration import migrate_v4

            defaults_path = options.pop("quota_defaults")
            if defaults_path is not None:
                if not args.seed_default_quotas:
                    raise ops.OperationError("invalid_defaults", 2)
                try:
                    options["defaults"] = ops.strict_json(
                        ops.read_bytes(defaults_path, limit=4096, private=False)
                    )
                except (OSError, ValueError):
                    raise ops.OperationError("invalid_defaults", 2) from None
            result = migrate_v4(**options)
        elif operation == "backup-v4":
            from .archive_backup import backup_v4

            result = backup_v4(**options)
        elif operation == "restore-v4":
            from .restore import restore_v4

            result = restore_v4(**options)
        else:
            result = ops.verify_v4(**options)
        if not result["ok"] or (
            operation == "restore-v4" and not dry_run and not result["recovery_ready"]
        ):
            raise ops.OperationError("recovery_pending", 7)
        encoded = ops.canonical_json(result)
    except Exception as exc:
        error = ops.operation_error(exc)
        status = error.exit_code
        encoded = ops.canonical_json(ops.receipt(operation, dry_run=dry_run, error=error))
    # One write boundary, no argparse diagnostics or potentially private exception text.
    print(encoded.decode("utf-8"), end="")
    return status


def main():
    if len(sys.argv) > 1 and sys.argv[1] in {"migrate-v4", "backup-v4", "restore-v4", "verify-v4"}:
        raise SystemExit(_run_v4(sys.argv[1:]))
    from .auth.local_admin import add_commands, run_command

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    add_commands(commands)
    _add_v4_commands(commands)
    listing = commands.add_parser("inventory")
    listing.add_argument("--manifest", type=Path, required=True)
    for name, role in (("backup", "workbench"), ("archive-legacy", "legacy-anonymous")):
        command = commands.add_parser(name)
        command.set_defaults(role=role)
        command.add_argument("--source-db", type=Path, required=True)
        command.add_argument("--output-dir", type=Path, required=True)
        command.add_argument("--source-commit", required=True)
        command.add_argument("--execute", action="store_true")
    restore = commands.add_parser("restore-stage")
    restore.add_argument("--receipt", type=Path, required=True)
    restore.add_argument("--current-db", type=Path, required=True)
    restore.add_argument("--deletion-journal", type=Path, required=True)
    restore.add_argument("--target-dir", type=Path, required=True)
    restore.add_argument("--report-days", type=int, default=ONLINE_REPORT_DAYS)
    restore.add_argument("--study-days", type=int, default=180)
    restore.add_argument("--execute", action="store_true")
    archive = commands.add_parser("backup-archive")
    archive.add_argument("--data-dir", type=Path, required=True)
    archive.add_argument("--output-dir", type=Path, required=True)
    archive.add_argument("--source-commit", required=True)
    archive.add_argument("--artifact-root", type=Path)
    archive.add_argument("--deletion-journal", type=Path)
    archive.add_argument("--execute", action="store_true")
    archive_restore = commands.add_parser("restore-archive")
    archive_restore.add_argument("--receipt", type=Path, required=True)
    archive_restore.add_argument("--current-db", type=Path, required=True)
    archive_restore.add_argument("--deletion-journal", type=Path, required=True)
    archive_restore.add_argument("--target-dir", type=Path, required=True)
    archive_restore.add_argument("--artifact-root", type=Path)
    archive_restore.add_argument("--execute", action="store_true")
    retirement = commands.add_parser("retire-archive-backup")
    retirement.add_argument("--receipt", type=Path, required=True)
    retirement.add_argument("--replacement-receipt", type=Path, required=True)
    retirement.add_argument("--current-db", type=Path, required=True)
    retirement.add_argument("--deletion-journal", type=Path, required=True)
    retirement.add_argument("--execute", action="store_true")
    recovery = commands.add_parser("reconcile-archive-recovery")
    recovery.add_argument("--data-dir", type=Path, required=True)
    recovery.add_argument("--config", type=Path, required=True)
    recovery.add_argument("--execute", action="store_true")
    inspect = commands.add_parser("journal-inspect")
    inspect.add_argument("--deletion-journal", type=Path, required=True)
    repair = commands.add_parser("journal-recover")
    repair.add_argument("--current-db", type=Path, required=True)
    repair.add_argument("--deletion-journal", type=Path, required=True)
    repair.add_argument("--replacement-journal", type=Path, required=True)
    repair.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    try:
        if args.operation == "local-admin":
            result = run_command(args)
        elif args.operation == "journal-inspect":
            from .research.journal import inspect_journal

            result = inspect_journal(explicit_path(args.deletion_journal, exists=True))
        elif args.operation == "journal-recover":
            from .restore import recover_deletion_journal

            result = recover_deletion_journal(
                args.current_db,
                args.deletion_journal,
                args.replacement_journal,
                execute=args.execute,
            )
        elif args.operation == "inventory":
            result = inventory(args.manifest)
        elif args.operation == "reconcile-archive-recovery":
            from .archive_backup import reconcile_archive_recovery
            from .config import WorkbenchConfig
            from .research.artifact_client import EngineClient
            from .runner import load_configuration

            configuration = WorkbenchConfig.from_env(load_configuration(args.config))
            if configuration.data_dir != explicit_path(args.data_dir, exists=True):
                raise ValueError("recovery configuration belongs to another data directory")
            with read_only_database(configuration.database) as conn:
                if conn.execute(
                    "SELECT value FROM wb_runtime_meta WHERE key='origin'"
                ).fetchone() != (configuration.origin,):
                    raise ValueError("recovery configuration belongs to another origin")
            client = EngineClient(configuration.engine)
            try:
                result = reconcile_archive_recovery(args.data_dir, client, execute=args.execute)
            finally:
                client.close()
        elif args.operation == "backup-archive":
            from .archive_backup import backup_archive

            result = backup_archive(
                args.data_dir,
                args.output_dir,
                source_commit=args.source_commit,
                artifact_root=args.artifact_root,
                deletion_journal=args.deletion_journal,
                execute=args.execute,
            )
        elif args.operation == "retire-archive-backup":
            from .archive_retirement import retire_archive_backup

            result = retire_archive_backup(
                args.receipt,
                args.replacement_receipt,
                args.current_db,
                args.deletion_journal,
                execute=args.execute,
            )
        elif args.operation == "restore-archive":
            from .archive_backup import restore_archive

            result = restore_archive(
                args.receipt,
                args.current_db,
                args.deletion_journal,
                args.target_dir,
                artifact_root=args.artifact_root,
                execute=args.execute,
            )
        elif args.operation == "restore-stage":
            from .restore import stage_restore

            result = stage_restore(
                args.receipt,
                args.current_db,
                args.deletion_journal,
                args.target_dir,
                execute=args.execute,
                report_days=args.report_days,
                study_days=args.study_days,
            )
        else:
            result = consistent_backup(
                args.source_db,
                args.output_dir,
                role=args.role,
                source_commit=args.source_commit,
                execute=args.execute,
            )
    except (ValueError, OSError, RuntimeError, sqlite3.Error, ImportError):
        # Do not print database content or an exception's potentially private text.
        parser.exit(
            2, "Operation refused: verify explicit paths, role, permissions and integrity.\n"
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
