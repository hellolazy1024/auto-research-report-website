"""Complete private archive backup and latest-state-preserving offline file recovery."""

import os
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from time import time
from uuid import uuid4

from .agent_storage.recovery import OperationReceipt, operation_boundary
from .archive_contract import (
    ARCHIVE_MIGRATION_PENDING,
    ARTIFACT_DIRECTORY,
    RECOVERY_GENERATION_BLOCK,
    artifact_operation_lock,
    private_artifact_root,
    require_archive_schema,
)
from .archive_transition import _copy_database, _private_json, _read_private_json
from .archive_validation import catalog_file
from .operations import explicit_path, file_sha256, private_directory, read_only_database
from .restore import TRANSIENT_TABLES, _validate_current_journal
from .runtime import InstanceLock

BACKUP_RECEIPT = "archive-backup.json"


def _origin(connection):
    row = connection.execute("SELECT value FROM wb_runtime_meta WHERE key='origin'").fetchone()
    if row is None:
        raise ValueError("backup requires a fixed website deployment identity")
    return row[0]


def _manifest(connection, *, include_unavailable=False):
    connection.row_factory = sqlite3.Row
    return [
        dict(row)
        for row in connection.execute(
            "SELECT a.report_id AS reportId,a.format,a.storage_key AS key,a.byte_length AS bytes,"
            "a.sha256,a.artifact_version AS version,a.content_type AS contentType "
            "FROM wb_research_artifacts a JOIN wb_research_reports r USING(report_id) "
            "WHERE r.delete_requested_at IS NULL AND r.content_state!='deleting' "
            "AND a.state IN ('ready',?) ORDER BY a.report_id,a.format",
            ("unavailable" if include_unavailable else "ready",),
        )
    ]


def _copy_format(root, entry, destination_root):
    source = catalog_file(root, entry["key"])
    if source.stat().st_size != entry["bytes"] or file_sha256(source) != entry["sha256"]:
        raise ValueError("a referenced immutable report format is missing or corrupt")
    destination = destination_root / entry["key"]
    # parents=True applies mode only to the final directory; protect every
    # private catalog component even in a fresh process with umask022.
    folder = destination_root
    for component in destination.relative_to(destination_root).parts[:-1]:
        folder = explicit_path(folder / component)
        private_directory(folder)
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with source.open("rb") as original, os.fdopen(descriptor, "wb") as copied:
        shutil.copyfileobj(original, copied, length=1024 * 1024)
        copied.flush()
        os.fsync(copied.fileno())
    if destination.stat().st_size != entry["bytes"] or file_sha256(destination) != entry["sha256"]:
        raise ValueError("copied report format failed integrity")


def _copy_journal(source, destination):
    with destination.open("xb") as stream:
        stream.write(source.read_bytes())
        stream.flush()
        os.fsync(stream.fileno())
    destination.chmod(0o600)


def _apply_latest_deletions(database, root, journal, *, clock):
    """Only a NEW offline backup/recovery copy is passed here, never the live DB."""
    from .auth.store import _RecoveryAuthStore as AuthStore
    from .research import ResearchConfig
    from .research.storage import _RecoveryResearchStore as ResearchStore

    auth = AuthStore(database, clock=clock)
    auth.initialize()
    store = ResearchStore(
        database,
        member_resolver=auth.require_active_member,
        config=ResearchConfig(artifact_root=root, deletion_journal=journal),
        clock=clock,
    )
    store.replay_deletions()
    # A source worker cannot hold a lease on this separate offline copy. Only purge is reset;
    # remote publication/execution identities are never reset or replayed by this operation.
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute(
            "UPDATE wb_artifact_operations SET state='pending',lease_token=NULL,lease_until=NULL,next_at=0 "
            "WHERE kind='purge' AND state!='complete'"
        )
    for _ in range(100):
        with read_only_database(database) as conn:
            pending = conn.execute(
                "SELECT COUNT(*) FROM wb_artifact_operations WHERE kind='purge' AND state!='complete'"
            ).fetchone()[0]
        if not pending:
            break
        store.process_artifact_operations(limit=100)
        with read_only_database(database) as conn:
            after = conn.execute(
                "SELECT COUNT(*) FROM wb_artifact_operations WHERE kind='purge' AND state!='complete'"
            ).fetchone()[0]
        if after >= pending:
            raise ValueError("offline deletion purge did not complete; receipt stays blocked")
    else:
        raise ValueError("offline deletion purge requires another bounded reconciliation")
    with read_only_database(database) as conn:
        if conn.execute(
            "SELECT COUNT(*) FROM wb_research_reports WHERE delete_requested_at IS NOT NULL"
        ).fetchone()[0]:
            raise ValueError("deleted private catalog snapshots remain in the offline copy")


def backup_archive(
    data_dir,
    output_dir,
    *,
    source_commit,
    artifact_root=None,
    deletion_journal=None,
    execute=False,
    clock=time,
):
    source = explicit_path(data_dir, exists=True)
    database = explicit_path(source / "workbench.sqlite3", exists=True)
    root = private_artifact_root(artifact_root or source / ARTIFACT_DIRECTORY)
    journal = explicit_path(
        deletion_journal or source / "revocations/research-deletions.jsonl", exists=True
    )
    output = explicit_path(output_dir)
    require_archive_schema(database, website=True)
    if not journal.is_file() or journal.stat().st_mode & 0o077:
        raise ValueError("latest archive deletion journal must be private")
    if (source / ARCHIVE_MIGRATION_PENDING).exists() or (source / "restore-pending.json").exists():
        raise ValueError("a pending candidate is not a reviewed backup source")
    if (
        not re.fullmatch("[0-9a-f]{40}", source_commit or "")
        or output == source
        or output.is_relative_to(source)
        or source.is_relative_to(output)
        or output == root
        or output.is_relative_to(root)
        or root.is_relative_to(output)
    ):
        raise ValueError(
            "a complete backup requires a separate private root and reviewed source SHA"
        )
    with read_only_database(database) as conn:
        _validate_current_journal(conn, journal)
        origin = _origin(conn)
    plan = {
        "operation": "backup-archive",
        "dryRun": not execute,
        "sourceDirectory": str(source),
        "outputDirectory": str(output),
        "schema": 3,
        "sourceCommit": source_commit,
        "includesReferencedFormats": True,
        "requiresLatestFactsOnRestore": True,
    }
    if not execute:
        return plan
    private_directory(output)
    target = output / ("archive-" + uuid4().hex)
    private_directory(target)
    _private_json(target / "backup-pending.json", {"ready": False})
    target_root = target / ARTIFACT_DIRECTORY
    private_directory(target_root)
    private_directory(target / "revocations")
    copied_db = target / "workbench.sqlite3"
    copied_journal = target / "revocations/research-deletions.jsonl"
    with artifact_operation_lock(root):
        _copy_database(database, copied_db)
        with read_only_database(copied_db) as conn:
            entries = _manifest(conn)
        for entry in entries:
            _copy_format(root, entry, target_root)
        # Deletion facts can commit while backup protects file references. Their denial is
        # immediate; the latest complete journal must scrub this copy before a receipt exists.
        with read_only_database(database) as conn:
            _validate_current_journal(conn, journal)
        _copy_journal(journal, copied_journal)
        _apply_latest_deletions(copied_db, target_root, copied_journal, clock=clock)
        require_archive_schema(copied_db, website=True)
        with read_only_database(copied_db) as conn:
            final_entries = _manifest(conn)
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("backup metadata integrity failed")
        kept = {item["key"] for item in final_entries}
        for entry in entries:
            if entry["key"] not in kept:
                (target_root / entry["key"]).unlink(missing_ok=True)
        for entry in final_entries:
            saved = catalog_file(target_root, entry["key"])
            if saved.stat().st_size != entry["bytes"] or file_sha256(saved) != entry["sha256"]:
                raise ValueError("final backup reference is incomplete")
        receipt = {
            "format": "workbench-backup-v3",
            "backupId": target.name,
            "schema": 3,
            "origin": origin,
            "sourceCommit": source_commit,
            "database": "workbench.sqlite3",
            "databaseSha256": file_sha256(copied_db),
            "artifactsRoot": ARTIFACT_DIRECTORY,
            "artifacts": final_entries,
            "deletionJournal": "revocations/research-deletions.jsonl",
            "deletionJournalSha256": file_sha256(copied_journal),
            "createdAt": datetime.fromtimestamp(clock(), timezone.utc).isoformat(),
            "restorableWithoutLatestFacts": False,
        }
        _private_json(target / BACKUP_RECEIPT, receipt)
        (target / "backup-pending.json").unlink()
    return {
        **plan,
        "dryRun": False,
        "receipt": str(target / BACKUP_RECEIPT),
        "files": len(final_entries),
        "bytes": sum(e["bytes"] for e in final_entries),
    }


def _verified_backup(receipt_file):
    receipt_path = explicit_path(receipt_file, exists=True)
    receipt = _read_private_json(receipt_path)
    if (
        receipt.get("format") != "workbench-backup-v3"
        or receipt.get("schema") != 3
        or receipt.get("database") != "workbench.sqlite3"
        or receipt.get("artifactsRoot") != ARTIFACT_DIRECTORY
        or receipt.get("deletionJournal") != "revocations/research-deletions.jsonl"
        or receipt.get("restorableWithoutLatestFacts") is not False
        or (receipt_path.parent / "backup-pending.json").exists()
    ):
        raise ValueError("only complete v3 archive backups can restore private files")
    database = explicit_path(receipt_path.parent / receipt["database"], exists=True)
    if file_sha256(database) != receipt.get("databaseSha256"):
        raise ValueError("archive backup database checksum mismatch")
    require_archive_schema(database, website=True)
    root = private_artifact_root(receipt_path.parent / ARTIFACT_DIRECTORY)
    with read_only_database(database) as conn:
        if _origin(conn) != receipt.get("origin") or _manifest(conn) != receipt.get("artifacts"):
            raise ValueError("backup manifest and database directory disagree")
    return receipt_path, receipt, database, root


def restore_archive(
    receipt_file,
    current_db,
    deletion_journal,
    target_dir,
    *,
    artifact_root=None,
    execute=False,
    clock=time,
):
    receipt_path, receipt, backup_db, backup_root = _verified_backup(receipt_file)
    current = explicit_path(current_db, exists=True)
    source = current.parent
    root = private_artifact_root(artifact_root or source / ARTIFACT_DIRECTORY)
    journal = explicit_path(deletion_journal, exists=True)
    target = explicit_path(target_dir)
    require_archive_schema(current, website=True)
    if (
        target.exists()
        or target.is_relative_to(source)
        or source.is_relative_to(target)
        or target.is_relative_to(receipt_path.parent)
        or receipt_path.parent.is_relative_to(target)
    ):
        raise ValueError("restore requires a new separate offline candidate")
    with read_only_database(current) as conn:
        _validate_current_journal(conn, journal)
        if _origin(conn) != receipt["origin"]:
            raise ValueError("backup belongs to a different stable deployment")
    plan = {
        "operation": "restore-archive",
        "dryRun": not execute,
        "targetDirectory": str(target),
        "usesLatestMetadataLedgerAndExecutionFacts": True,
        "revokesOldSessions": True,
        "promotedToLive": False,
        "requiresEngineReconciliationBeforeGeneration": True,
    }
    if not execute:
        return plan
    # The current metadata is mandatory. We recover matching immutable backup BYTES while
    # preserving ALL newer jobs/catalog/ledger/keys/executions/membership facts. We never
    # roll these facts back to a backup. A corrupt/missing current DB requires a separate
    # reviewed latest-facts reconstruction; this tool safely refuses that uncertain case.
    with InstanceLock(source), artifact_operation_lock(root):
        private_directory(target)
        _private_json(target / "restore-pending.json", {"ready": False})
        _private_json(target / RECOVERY_GENERATION_BLOCK, {"requiresEngineReconciliation": True})
        restored_db = target / "workbench.sqlite3"
        _copy_database(current, restored_db)
        private_directory(target / "revocations")
        restored_journal = target / "revocations/research-deletions.jsonl"
        _copy_journal(journal, restored_journal)
        restored_root = target / ARTIFACT_DIRECTORY
        private_directory(restored_root)
        # Denial is replayed before selecting any content for recovery.
        _apply_latest_deletions(restored_db, restored_root, restored_journal, clock=clock)
        require_archive_schema(restored_db, website=True)
        with closing(sqlite3.connect(restored_db)) as conn, conn:
            for table in TRANSIENT_TABLES:
                conn.execute(f"DELETE FROM {table}")
        with read_only_database(restored_db) as conn:
            entries = _manifest(conn, include_unavailable=True)
        available = {(e["reportId"], e["format"]): e for e in receipt["artifacts"]}
        recovered = kept_current = 0
        for entry in entries:
            try:
                path = catalog_file(root, entry["key"])
                good = (
                    path.stat().st_size == entry["bytes"] and file_sha256(path) == entry["sha256"]
                )
            except (OSError, ValueError):
                good = False
            if good:
                _copy_format(root, entry, restored_root)
                kept_current += 1
                continue
            previous = available.get((entry["reportId"], entry["format"]))
            if previous != entry:
                raise ValueError(
                    "a current immutable format is not in this backup; do not lose newer data"
                )
            _copy_format(backup_root, entry, restored_root)
            recovered += 1
        with closing(sqlite3.connect(restored_db)) as conn, conn:
            conn.executemany(
                "UPDATE wb_research_artifacts SET state='ready' WHERE report_id=? AND format=? AND state!='deleting'",
                [(e["reportId"], e["format"]) for e in entries],
            )
            conn.execute(
                "UPDATE wb_research_reports SET content_state='ready' WHERE delete_requested_at IS NULL "
                "AND content_state!='deleting' AND EXISTS (SELECT 1 FROM wb_research_artifacts a "
                "WHERE a.report_id=wb_research_reports.report_id AND a.state='ready')"
            )
        with read_only_database(restored_db) as conn:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("restored current metadata integrity failed")
            if conn.execute("SELECT COUNT(*) FROM wb_auth_sessions").fetchone()[0]:
                raise ValueError("disaster recovery sessions were not revoked")
        result = {
            **plan,
            "dryRun": False,
            "schema": 3,
            "filesRecoveredFromBackup": recovered,
            "newerFilesKept": kept_current,
            "latestDeletionsReplayed": True,
            "readyForReviewedReadOnlyStartup": True,
            "generationStillBlocked": True,
        }
        _private_json(target / "restore-complete.json", result)
        (target / ".workbench-initialized").touch(mode=0o600, exist_ok=True)
        (target / "restore-pending.json").unlink()
        return result


def reconcile_archive_recovery(data_dir, engine_client, *, execute=False):
    """Read the original execution IDs only; never submit/cancel/ack during proof."""
    from .research.engine_client import EngineError

    source = explicit_path(data_dir, exists=True)
    require_archive_schema(source / "workbench.sqlite3", website=True)
    _read_private_json(source / "restore-complete.json")
    marker = source / RECOVERY_GENERATION_BLOCK
    if not marker.exists():
        return {"operation": "reconcile-archive-recovery", "alreadyEnabled": True, "dryRun": True}
    _read_private_json(marker)
    with InstanceLock(source):
        with read_only_database(source / "workbench.sqlite3") as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT execution_id,request_digest,generation_config,attempted,remote_revision,"
                "remote_started,cancel_requested,finalized,remote_state FROM wb_research_deliveries"
            ).fetchall()
        if rows and engine_client is None:
            raise ValueError("execution reconciliation requires the configured trusted engine")
        checked = missing_unattempted = 0
        for row in rows:
            try:
                snapshot = engine_client.get(
                    row["execution_id"], row["request_digest"], row["generation_config"]
                )
            except EngineError:
                raise ValueError("trusted engine unavailable; generation remains blocked") from None
            if snapshot is None:
                if row["attempted"] or row["remote_revision"] or row["remote_started"]:
                    raise ValueError(
                        "engine has lost a known execution; generation remains blocked"
                    )
                missing_unattempted += 1
                continue
            if (
                snapshot.get("executionId") != row["execution_id"]
                or snapshot.get("requestDigest") != row["request_digest"]
                or type(snapshot.get("revision")) is not int
                or snapshot["revision"] < row["remote_revision"]
                or row["remote_started"] == 1
                and snapshot.get("started") is not True
                or row["cancel_requested"]
                and snapshot.get("cancelRequested") is not True
            ):
                raise ValueError("engine execution facts regressed; generation remains blocked")
            previous = row["remote_state"]
            if previous in {"complete", "failed", "cancelled", "cleared"} and snapshot.get(
                "status"
            ) not in {previous, "cleared"}:
                raise ValueError("engine terminal state regressed; generation remains blocked")
            if snapshot.get("status") == "cleared" and not row["finalized"]:
                raise ValueError(
                    "website must reconcile the cleared execution before new generation"
                )
            checked += 1
        result = {
            "operation": "reconcile-archive-recovery",
            "dryRun": not execute,
            "executionRecordsChecked": checked,
            "confirmedNeverAttempted": missing_unattempted,
            "onlyAuthenticatedStatusReads": True,
            "engineWrites": 0,
            "promotedToLive": False,
            "generationBlockRemoved": execute,
        }
        if execute:
            _private_json(source / "recovery-reconciled.json", result)
            marker.unlink()
        return result


@operation_boundary
def backup_v4(
    data_dir,
    output_dir,
    *,
    source_commit: str,
    dry_run=True,
    revocation_dir=None,
    artifact_root=None,
) -> OperationReceipt:
    """Publish a quiesced, all-owner v4 bundle with a manifest written last."""
    import hashlib
    import tempfile
    from pathlib import Path
    from time import time_ns

    from .agent_storage import recovery as ops
    from .agent_storage import revocation_log as revocations

    ops.validate_hex(source_commit, 40)
    data, output = ops.safe_path(data_dir), ops.safe_path(output_dir)
    layout = ops.resolve_layout(data, revocation_dir=revocation_dir, artifact_root=artifact_root)
    for root in (data, layout["revocation_dir"], layout["artifact_root"]):
        if output.is_relative_to(root) or root.is_relative_to(output):
            raise ops.OperationError("unsafe_path", 3)
    if output.exists():
        with ops.directory(output) as fd:
            if os.listdir(fd):
                raise ops.OperationError("target_conflict", 3)
    with ops.offline_fence(data):
        if not dry_run:
            ops.retain_legacy_journals(data, layout["revocation_dir"])
            replayed = revocations.replay_revocations(
                data, revocation_dir=revocation_dir, artifact_root=artifact_root
            )
            if not replayed["ready"]:
                raise ops.OperationError("recovery_pending", 7)
        with (
            ops.publication_fences(data, layout),
            ops.isolated_snapshot(
                data, revocation_dir=revocation_dir, artifact_root=artifact_root
            ) as (scratch, logs, artifacts),
        ):
            original_ready = (
                ops.candidate_ready(scratch, revocation_dir=logs, artifact_root=artifacts)
                if dry_run
                else True
            )
            if dry_run:
                ops.retain_legacy_journals(scratch, logs)
                revocations.replay_revocations(
                    scratch, revocation_dir=logs, artifact_root=artifacts
                )
            checked = ops.verify_candidate(scratch, revocation_dir=logs, artifact_root=artifacts)
            # Create a sibling for an atomic final rename. A rehearsal's output
            # lives only inside its temporary directory, even if output is absent.
            if not dry_run:
                with ops.directory(output.parent, create=True):
                    pass
            with tempfile.TemporaryDirectory(
                prefix=".backup-v4-", dir=None if dry_run else output.parent
            ) as temporary:
                candidate = Path(temporary) / "bundle"
                with ops.directory(candidate, create=True):
                    pass
                entries = ops.payload_inventory(scratch, logs, artifacts)
                for source, relative, kind, _ in entries:
                    if kind in {"control_db", "private_db"}:
                        ops.online_backup(source, candidate / relative)
                    else:
                        ops.copy_file(source, candidate / relative)
                for name in ("revocations/owners", "report-artifacts"):
                    with ops.directory(candidate / name, create=True):
                        pass
                for owner in checked["owners"]:
                    with ops.directory(candidate / "private-agents" / owner, create=True):
                        pass
                ops.rebind(
                    candidate,
                    candidate / "revocations",
                    candidate / "report-artifacts",
                    layout["deployment_id"],
                )
                revocations.replay_revocations(candidate)
                checked = ops.verify_candidate(candidate)
                ops.flatten_databases(candidate)
                # Replay can retain additional legacy aliases. Include their
                # exact bytes and the resulting standalone database images.
                entries = ops.payload_inventory(
                    candidate, candidate / "revocations", candidate / "report-artifacts"
                )
                included = {relative for _, relative, _, _ in entries}
                for path in ops.tree_files(candidate):
                    if str(path.relative_to(candidate)) not in included:
                        if path.name.endswith(".lock"):
                            ops.unlink_file(path)
                        else:
                            raise ops.OperationError("recovery_pending", 7)
                ops.rebind(
                    candidate,
                    output / "revocations",
                    output / "report-artifacts",
                    layout["deployment_id"],
                )
                files = [
                    ops.manifest_file(candidate / rel, rel, kind, owner)
                    for _, rel, kind, owner in entries
                ]
                manifest = dict(
                    schema_version=1,
                    format="workbench-backup-v4",
                    deployment_id=layout["deployment_id"],
                    source_commit=source_commit,
                    created_at_ns=time_ns(),
                    owners=checked["owners"],
                    databases=ops.database_manifest(candidate, checked["versions"]),
                    revocation_cursors=checked["recovery"]["cursors"],
                    files=files,
                )
                ops._manifest_shape(manifest)
                raw = ops.canonical_json(manifest)
                digest = hashlib.sha256(raw).hexdigest()
                ops.fsync_tree(candidate)
                ops.write_bytes(candidate / "manifest.json", raw)
                ops.write_bytes(candidate / "manifest.sha256", (digest + "\n").encode())
                ops.fsync_tree(candidate)
                ops.validate_manifest(candidate, digest)
                if not dry_run:
                    with ops.directory(output.parent) as fd:
                        # rename refuses a nonempty destination, including a late
                        # arrival after preflight. Never remove existing contents.
                        if output.exists():
                            with ops.directory(output) as dest:
                                if os.listdir(dest):
                                    raise ops.OperationError("target_conflict", 3)
                        os.rename(candidate, output.name, dst_dir_fd=fd)
                        os.fsync(fd)
            result = dict(
                manifest=str(output / "manifest.json"),
                manifest_sha256=digest,
                source_commit=source_commit,
                owners=checked["owners"],
                files=len(files),
                bytes=sum(entry["size"] for entry in files),
                versions=checked["versions"],
                revocation_cursors=checked["recovery"]["cursors"],
                candidate_ready=True,
            )
            return ops.receipt(
                "backup-v4",
                dry_run=dry_run,
                changed=not dry_run,
                ready=original_ready,
                result=result,
            )
