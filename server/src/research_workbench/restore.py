"""Restore into a new offline staging directory, never over a live database."""

import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .agent_storage.recovery import OperationReceipt, operation_boundary
from .archive_contract import ONLINE_REPORT_DAYS, require_archive_schema
from .operations import (
    explicit_path,
    file_sha256,
    private_directory,
    read_only_database,
    schema_role,
)
from .runtime import InstanceLock

TRANSIENT_TABLES = ("wb_auth_sessions", "wb_auth_oauth", "wb_auth_invitations", "wb_auth_notices")
MEMBER_COLUMNS = (
    "user_id",
    "auth_provider",
    "username",
    "display_name",
    "github_id",
    "github_login",
    "is_admin",
    "status",
    "daily_generation_limit",
    "active_job_limit",
    "created_at",
    "last_login_at",
)


def _receipt(path):
    path = explicit_path(path, exists=True)
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if (
        receipt.get("format") != "workbench-backup-v1"
        or receipt.get("role") != "workbench"
        or receipt.get("integrity") != "ok"
        or not isinstance(receipt.get("database"), str)
        or Path(receipt["database"]).name != receipt["database"]
    ):
        raise ValueError("only verified workbench backups can be restored")
    database = explicit_path(path.parent / receipt["database"], exists=True)
    if file_sha256(database) != receipt.get("sha256"):
        raise ValueError("backup checksum mismatch")
    return database


def _rows(connection, table):
    connection.row_factory = sqlite3.Row
    return [dict(row) for row in connection.execute(f"SELECT * FROM {table}")]


def _private_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def _validate_current_journal(current, journal):
    from .research.journal import records

    facts = set()
    with journal.open("rb") as stream:
        for _, fact in records(stream):
            facts.add(
                (
                    fact["kind"],
                    fact["objectId"],
                    fact["ownerUserId"],
                    fact["studyId"],
                    fact["at"],
                    fact["reason"],
                )
            )
    for row in current.execute(
        "SELECT kind,object_id,owner_user_id,study_id,deleted_at,reason FROM wb_research_tombstones"
    ):
        if tuple(row) not in facts:
            raise ValueError("deletion journal is stale or incomplete")


def _remote_dispatch_changed(current, restored):
    """An old snapshot must not roll back execution attempts, revisions or cancellations."""
    name = "wb_research_deliveries"

    def rows(connection):
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        if not exists:
            return set(), []
        columns = [
            row[1] for row in connection.execute("PRAGMA table_info(wb_research_deliveries)")
        ]
        return {
            tuple(row) for row in connection.execute("SELECT * FROM wb_research_deliveries")
        }, columns

    latest, latest_columns = rows(current)
    backup, backup_columns = rows(restored)
    if not latest and not backup:
        return False
    return latest_columns != backup_columns or latest != backup


def recover_deletion_journal(current_db, deletion_journal, replacement_journal, *, execute=False):
    """Explicit offline recovery; the active service's InstanceLock must be released."""
    from .research.journal import recover_journal

    database = explicit_path(current_db, exists=True)
    journal = explicit_path(deletion_journal, exists=True)
    replacement = explicit_path(replacement_journal, exists=True)
    require_archive_schema(database, website=True)
    if journal == replacement or any(stat_mode(p) & 0o077 for p in (journal, replacement)):
        raise ValueError("recovery requires separate private original and replacement journals")
    with InstanceLock(database.parent):
        with read_only_database(database) as conn:
            _validate_current_journal(conn, replacement)
        return recover_journal(journal, replacement, execute=execute)


def _newer_research_exists(current, restored):
    current.row_factory = sqlite3.Row
    restored.row_factory = sqlite3.Row
    for table in ("wb_research_studies", "wb_research_jobs"):
        for record in current.execute(f"SELECT * FROM {table}"):
            row = dict(record)
            original = restored.execute(
                f"SELECT * FROM {table} WHERE id=?", (row["id"],)
            ).fetchone()
            if original is None:
                return True
            original = dict(original)
            if row == original:
                continue
            if table == "wb_research_jobs" and row["report_json"] is None:
                fact = current.execute(
                    "SELECT 1 FROM wb_research_tombstones WHERE kind='report' AND object_id=?",
                    (row["id"],),
                ).fetchone()
                removed_fields = {
                    "report_json",
                    "html",
                    "pdf",
                    "report_expires_at",
                    "status",
                    "stage",
                    "error_code",
                    "retryable",
                }
                if fact and all(row[k] == original[k] for k in row if k not in removed_fields):
                    continue
            return True
    return False


def stage_restore(
    receipt_file,
    current_db,
    deletion_journal,
    target_dir,
    *,
    execute=False,
    report_days=ONLINE_REPORT_DAYS,
    study_days=180,
    clock=None,
):
    from .config import integer

    report_days = integer(report_days, "report_days", 1, 3650)
    study_days = integer(study_days, "study_days", 1, 3650)
    if report_days != ONLINE_REPORT_DAYS:
        raise ValueError("archive schema3 requires exactly 30 report days")
    backup = _receipt(receipt_file)
    current = explicit_path(current_db, exists=True)
    require_archive_schema(current, website=True)
    require_archive_schema(backup, website=True)
    journal = explicit_path(deletion_journal, exists=True)
    target = explicit_path(target_dir)
    if (
        backup == current
        or not current.is_file()
        or not journal.is_file()
        or target.exists()
        or target.is_relative_to(current.parent)
        or target.is_relative_to(backup.parent)
    ):
        raise ValueError(
            "restore requires separate current state and a new offline staging directory"
        )
    if stat_mode(journal) & 0o077:
        raise ValueError("latest deletion journal must be private")
    with read_only_database(backup) as old, read_only_database(current) as latest:
        if schema_role(old) != "workbench" or schema_role(latest) != "workbench":
            raise ValueError("anonymous data cannot be restored into a member workbench")
        old_origin = old.execute("SELECT value FROM wb_runtime_meta WHERE key='origin'").fetchone()
        current_origin = latest.execute(
            "SELECT value FROM wb_runtime_meta WHERE key='origin'"
        ).fetchone()
        _validate_current_journal(latest, journal)
        if not old_origin or old_origin != current_origin:
            raise ValueError("restore identities must belong to the same deployment")
    plan = {
        "operation": "restore-stage",
        "dryRun": not execute,
        "targetDirectory": str(target),
        "requiresCurrentMembershipState": True,
        "requiresLatestDeletionJournal": True,
        "revokeAllSessions": True,
        "promotedToLive": False,
    }
    if not execute:
        return plan
    from time import time

    from .auth.store import _RecoveryAuthStore as AuthStore
    from .research import ResearchConfig
    from .research.storage import _RecoveryResearchStore as ResearchStore

    clock = clock or time
    os.umask(0o077)
    # The current service must be stopped first. Never modify its DB or journal.
    with InstanceLock(current.parent):
        target.mkdir(mode=0o700, parents=True, exist_ok=False)
        _private_json(
            target / "restore-pending.json",
            {
                "operation": "restore-stage",
                "readyForStartup": False,
            },
        )
        destination = target / "workbench.sqlite3"
        descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(descriptor)
        with (
            read_only_database(backup) as source,
            closing(sqlite3.connect(destination)) as restored,
            restored,
        ):
            source.backup(restored)
        # Upgrade only the disposable destination before reconciling current identities.
        AuthStore(destination, clock=clock).initialize()
        with (
            read_only_database(current) as latest,
            closing(sqlite3.connect(destination)) as restored,
            restored,
        ):
            _validate_current_journal(latest, journal)
            if _newer_research_exists(latest, restored):
                raise ValueError("newer research exists; reconcile it before any restore promotion")
            if _remote_dispatch_changed(latest, restored):
                raise ValueError(
                    "remote execution mappings changed; reconcile before restore promotion"
                )
            members = _rows(latest, "wb_auth_members")
            credentials = (
                _rows(latest, "wb_auth_local_credentials")
                if latest.execute("PRAGMA table_info(wb_auth_local_credentials)").fetchone()
                else []
            )
            credential_names = {row["user_id"]: row["username"] for row in credentials}
            for row in members:
                row.setdefault("auth_provider", row.get("auth_kind", "github"))
                name = row["github_login"]
                if row["auth_provider"] == "local":
                    name = credential_names.get(row["user_id"], name)
                    row.update(github_id=None, github_login="")
                row.setdefault("username", name)
                row.setdefault("display_name", name)
            old_members = _rows(restored, "wb_auth_members")
            by_user = {row["user_id"]: row for row in members}
            by_github = {row["github_id"]: row for row in members if row["github_id"] is not None}
            for row in old_members:
                known = by_user.get(row["user_id"])
                if known and (
                    known["github_id"] != row["github_id"]
                    or known["auth_provider"] != row["auth_provider"]
                    or (
                        row["auth_provider"] == "local"
                        and known["username"].lower() != row["username"].lower()
                    )
                ):
                    raise ValueError("stable identity mismatch in restore state")
                github = by_github.get(row["github_id"])
                if github and github["user_id"] != row["user_id"]:
                    raise ValueError(
                        "internal identity changed; explicit reconciliation is required"
                    )
                if known is None:
                    restored.execute(
                        "UPDATE wb_auth_members SET status='disabled',is_admin=0 WHERE user_id=?",
                        (row["user_id"],),
                    )
            # Preserve current qualification and limits, including disable/re-enable decisions.
            columns = ",".join(MEMBER_COLUMNS)
            placeholders = ",".join("?" for _ in MEMBER_COLUMNS)
            for row in members:
                existing = restored.execute(
                    "SELECT 1 FROM wb_auth_members WHERE user_id=?", (row["user_id"],)
                ).fetchone()
                values = [row[name] for name in MEMBER_COLUMNS]
                if existing:
                    assignments = ",".join(name + "=?" for name in MEMBER_COLUMNS[1:])
                    restored.execute(
                        f"UPDATE wb_auth_members SET {assignments} WHERE user_id=?",
                        values[1:] + [row["user_id"]],
                    )
                else:
                    restored.execute(
                        f"INSERT INTO wb_auth_members ({columns}) VALUES ({placeholders})", values
                    )
            # Never resurrect a password, old lockout state or a removed credential.
            # Latest credentials are authoritative; absent old users stay disabled.
            restored.execute("DELETE FROM wb_auth_local_credentials")
            if latest.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='wb_auth_local_credentials'"
            ).fetchone():
                for credential in credentials:
                    credential.setdefault("failed_attempts", 0)
                    credential.setdefault("locked_until", None)
                    columns = ",".join(credential)
                    restored.execute(
                        f"INSERT INTO wb_auth_local_credentials ({columns}) VALUES ({','.join('?' for _ in credential)})",
                        list(credential.values()),
                    )
            for table in TRANSIENT_TABLES:
                restored.execute(f"DELETE FROM {table}")
            # A restore cannot reset the member's accepted generation ledger.
            usage = latest.execute("SELECT * FROM wb_research_usage")
            restored.execute("DELETE FROM wb_research_usage")
            for record in usage:
                row = dict(record)
                columns = ",".join(row)
                restored.execute(
                    f"INSERT INTO wb_research_usage ({columns}) VALUES ({','.join('?' for _ in row)})",
                    list(row.values()),
                )
        private_directory(target / "revocations")
        staged_journal = target / "revocations/research-deletions.jsonl"
        # Read latest facts only while the current directory's process lock is held.
        with staged_journal.open("xb") as stream:
            stream.write(journal.read_bytes())
            stream.flush()
            os.fsync(stream.fileno())
        auth = AuthStore(destination, clock=clock)
        auth.initialize()
        research = ResearchStore(
            destination,
            member_resolver=auth.require_active_member,
            clock=clock,
            config=ResearchConfig(
                report_retention_seconds=report_days * 86400,
                study_retention_seconds=study_days * 86400,
                deletion_journal=staged_journal,
            ),
        )
        research.replay_deletions()
        research.prune()
        research.recover_interrupted()
        with closing(sqlite3.connect(destination)) as restored, restored:
            if restored.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("restored database integrity failed")
            if restored.execute("SELECT count(*) FROM wb_auth_sessions").fetchone()[0]:
                raise ValueError("restored sessions must all be invalid")
        result = {
            **plan,
            "dryRun": False,
            "readyForReviewedStartup": True,
            "restoredAt": datetime.now(timezone.utc).isoformat(),
            "allSessionsRevoked": True,
            "latestMembershipsApplied": True,
            "deletionFactsReplayed": True,
            "expiryApplied": True,
            "stagedDeletionJournal": str(staged_journal),
        }
        _private_json(target / "restore-complete.json", result)
        (target / "restore-pending.json").unlink()
        return result


def stat_mode(path):
    import stat

    return stat.S_IMODE(path.stat().st_mode)


@operation_boundary
def restore_v4(
    backup_dir,
    target_dir,
    *,
    manifest_sha256,
    revocation_dir,
    preserve_revocations_from=(),
    current_data_dir=None,
    dry_run=True,
) -> OperationReceipt:
    """Restore under a durable pending marker; preserve authority even on failure.

    The pending marker belongs to the final target, while replay and readiness
    checks operate on a separate candidate. Thus recovery_ready can certify the
    candidate before the marker that blocks the final target is removed.
    """
    import shutil
    import tempfile
    from contextlib import ExitStack
    from time import time

    from .agent_storage import recovery as ops
    from .agent_storage import revocation_log as revocations

    backup = ops.safe_path(backup_dir)
    manifest = ops.validate_manifest(backup, manifest_sha256)
    target = ops.safe_path(target_dir)
    authority = ops.safe_path(revocation_dir)
    if (
        target.is_relative_to(backup)
        or backup.is_relative_to(target)
        or authority.is_relative_to(backup)
        or backup.is_relative_to(authority)
    ):
        raise ops.OperationError("unsafe_path", 3)
    if authority == target or any(
        authority.is_relative_to(target / name) for name in ("private-agents", "report-artifacts")
    ):
        raise ops.OperationError("unsafe_path", 3)
    current = ops.safe_path(current_data_dir) if current_data_dir is not None else None
    if current is not None and (target.is_relative_to(current) or current.is_relative_to(target)):
        raise ops.OperationError("unsafe_path", 3)

    def target_preflight():
        if not target.exists():
            return
        for path in ops.tree_files(target):
            relative = path.relative_to(target)
            if path.name.endswith(ops.SIDECARS):
                raise ops.OperationError("sqlite_sidecar", 3)
            if path.name.endswith((".sqlite3", ".sqlite", ".db")):
                raise ops.OperationError("target_conflict", 3)
            allowed = (
                path.is_relative_to(authority)
                or relative.parts[0] == "revocations"
                or str(relative) in {"recovery-layout.json", ".instance.lock", ".storage-v4.lock"}
            )
            if not allowed:
                raise ops.OperationError(
                    "recovery_pending"
                    if path.name == "restore-pending.json"
                    else "target_conflict",
                    7 if path.name == "restore-pending.json" else 3,
                )

    target_preflight()
    with ExitStack() as stack:
        original = stack.enter_context(ops.bundle_candidate(backup, manifest))
        current_copy = None
        roots = [ops.safe_path(path) for path in preserve_revocations_from]
        if authority.exists():
            roots.append(authority)
        if (target / "revocations").exists() and target / "revocations" != authority:
            roots.append(target / "revocations")
        if (target / "recovery-layout.json").exists():
            roots.append(ops.resolve_layout(target)["revocation_dir"])
        if current is not None:
            stack.enter_context(ops.offline_fence(current))
            current_layout = ops.resolve_layout(current)
            if current_layout["deployment_id"] != manifest["deployment_id"]:
                raise ops.OperationError("deployment_mismatch", 3)
            roots.append(current_layout["revocation_dir"])
            with ops.publication_fences(current, current_layout):
                current_copy, current_logs, current_artifacts = stack.enter_context(
                    ops.isolated_snapshot(
                        current,
                        check_unchanged=dry_run or authority != current_layout["revocation_dir"],
                    )
                )
            revocations.replay_revocations(
                current_copy, revocation_dir=current_logs, artifact_root=current_artifacts
            )
            ops.verify_candidate(
                current_copy, revocation_dir=current_logs, artifact_root=current_artifacts
            )
            with (
                ops._open_control(original / "workbench.sqlite3", readonly=True) as old,
                ops._open_control(current_copy / "workbench.sqlite3", readonly=True) as latest,
            ):
                origin_sql = "SELECT value FROM wb_runtime_meta WHERE key='origin'"
                if old.execute(origin_sql).fetchone() != latest.execute(origin_sql).fetchone():
                    raise ops.OperationError("deployment_mismatch", 3)
        # A trusted manifest authenticates the old snapshot, not current denial
        # state. At least one independent, explicitly retained authority is needed.
        roots = sorted(set(roots), key=str)
        if not roots or not any(not root.is_relative_to(backup) for root in roots):
            raise ops.OperationError("authoritative_facts_missing", 7)
        base = Path(
            stack.enter_context(tempfile.TemporaryDirectory(prefix="restore-v4-preflight-"))
        )
        frozen_roots = []
        destination_copy = None
        for index, root in enumerate(roots):
            if not root.exists():
                raise ops.OperationError("authoritative_facts_missing", 7)
            before = ops.fingerprint(root)
            frozen = base / f"source-{index}" / "revocations"
            ops.copy_tree(root, frozen)
            if before != ops.fingerprint(root):
                raise ops.OperationError("writer_not_quiescent", 6)
            layout = ops.resolve_layout(frozen.parent, revocation_dir=frozen)
            if layout["deployment_id"] != manifest["deployment_id"]:
                raise ops.OperationError("deployment_mismatch", 3)
            with revocations._snapshot(layout, all_owners=True, adopt=False):
                pass
            for journal in ops.tree_files(frozen):
                if journal.name.endswith("deletions.jsonl"):
                    with revocations._legacy_snapshot(journal):
                        pass
            frozen_roots.append(frozen)
            if root == authority:
                destination_copy = frozen
        # Validate all cross-source conflicts on a private root before touching
        # the requested target or adding anything to its durable authority.
        preview_authority = base / "merged" / "revocations"
        ops.copy_tree(destination_copy or frozen_roots[0], preview_authority)
        sources = [*frozen_roots, original / "revocations"]
        if current_copy is not None:
            # The isolated current-state replay may have enrolled previously
            # unimported legacy facts. Those facts are authoritative too.
            sources.append(current_logs)
        merged = revocations.merge_revocation_roots(preview_authority, sources)
        ops.fsync_tree(preview_authority)

        if dry_run:
            destination = base / "target"
            with ops.directory(destination, create=True):
                pass
            retained = preview_authority
        else:
            with ops.directory(target, create=True):
                pass
            stack.enter_context(ops.offline_fence(target, has_database=False))
            target_preflight()
            if not authority.exists():
                ops.copy_tree(destination_copy or frozen_roots[0], authority)
            merged = revocations.merge_revocation_roots(authority, sources)
            ops.fsync_tree(authority)
            destination, retained = target, authority
        ops.write_json(
            destination / "restore-pending.json",
            dict(
                schema_version=1,
                manifest_sha256=manifest_sha256,
                deployment_id=manifest["deployment_id"],
                ready=False,
            ),
        )

        # Staging is on the target filesystem so publication consists of renames.
        stage_parent = base if dry_run else target.parent
        stage_container = Path(
            stack.enter_context(
                tempfile.TemporaryDirectory(prefix=".restore-v4-", dir=stage_parent)
            )
        )
        stage = stage_container / "data"
        ops.copy_tree(original, stage)
        # Retain legacy sources independently. The authoritative new log merge
        # does not replace legacy parent tombstones or their replay semantics.
        journal_sources = [*sources]
        if current_copy is not None:
            journal_sources.append(current_copy)
        for root in journal_sources:
            for journal in ops.tree_files(root):
                if (
                    not journal.name.endswith("deletions.jsonl")
                    or journal.name == "private-deletions.jsonl"
                ):
                    continue
                digest = ops.digest_file(journal)
                name = "retained-" + digest + ".deletions.jsonl"
                if not (retained / name).exists():
                    ops.copy_file(journal, retained / name)
                if not (stage / name).exists():
                    ops.copy_file(journal, stage / name)
        shutil.rmtree(stage / "revocations")  # Only our freshly created scratch copy.
        # Wave 1 discovers the conventional research journal relative to data.
        # Mirror its retained bytes in staging so the same legacy cursor is
        # established before publication; the durable authority is never moved.
        conventional = destination / "revocations" / "research-deletions.jsonl"
        legacy_source = (
            conventional if conventional.exists() else retained / "research-deletions.jsonl"
        )
        if legacy_source.exists():
            ops.copy_file(legacy_source, stage / "revocations" / "research-deletions.jsonl")
        ops.rebind(stage, retained, stage / "report-artifacts", manifest["deployment_id"])

        # Current control state includes membership, credentials, research usage,
        # all provider calls/reservations, and remote execution identities. Keeping
        # that entire coherent image also preserves their relational dependencies.
        floors = {}
        with ops._open_control(stage / "workbench.sqlite3", readonly=True) as db:
            floors = dict(db.execute("SELECT user_id,authz_version FROM wb_auth_members"))
        credential_policy = "disabled_without_current_state"
        if current_copy is not None:
            ops.unlink_file(stage / "workbench.sqlite3")
            ops.online_backup(current_copy / "workbench.sqlite3", stage / "workbench.sqlite3")
            credential_policy = "reconciled_from_current"
            for source, relative, kind, _, size, digest in ops.referenced_files(
                current_copy, current_artifacts
            ):
                if kind != "report_artifact":
                    continue
                dest = stage / relative
                if dest.exists():
                    if ops.digest_file(dest) == digest and dest.stat().st_size == size:
                        continue
                    ops.unlink_file(dest)
                ops.check_reference(source, size, digest)
                ops.copy_file(source, dest)
            # Preserve newer private owners absent from the snapshot as well.
            for owner in ops.owners(current_copy):
                dest = stage / "private-agents" / owner
                if not (dest / "agent_kb.sqlite3").exists():
                    retained_journal = stage_container / (owner + ".legacy.jsonl")
                    if (dest / "private-deletions.jsonl").exists():
                        ops.copy_file(dest / "private-deletions.jsonl", retained_journal)
                    if dest.exists():
                        shutil.rmtree(dest)
                    ops.copy_tree(current_copy / "private-agents" / owner, dest)
                    if retained_journal.exists():
                        combined = dest / "private-deletions.jsonl"
                        if not combined.exists():
                            ops.copy_file(retained_journal, combined)
                        elif ops.digest_file(retained_journal) != ops.digest_file(combined):
                            ops.append_file(retained_journal, combined)
                    continue
                latest_journal = current_copy / "private-agents" / owner / "private-deletions.jsonl"
                staged_journal = dest / "private-deletions.jsonl"
                if latest_journal.exists():
                    with revocations._legacy_snapshot(latest_journal, owner=owner):
                        pass
                    if not staged_journal.exists():
                        ops.copy_file(latest_journal, staged_journal)
                    elif ops.digest_file(latest_journal) != ops.digest_file(staged_journal):
                        # Legacy private frames have individual checksums, not a
                        # sequence chain. Concatenation preserves both histories;
                        # their stable imported event IDs deduplicate on replay.
                        ops.append_file(latest_journal, staged_journal)
        with ops._open_control(stage / "workbench.sqlite3") as db, db:
            sessions = db.execute("SELECT count(*) FROM wb_auth_sessions").fetchone()[0]
            for table in TRANSIENT_TABLES:
                db.execute(f"DELETE FROM {table}")
            db.execute("DELETE FROM wb_agent_stream_leases")
            db.execute("DELETE FROM wb_integration_nonces")
            if current_copy is None:
                db.execute(
                    "UPDATE wb_auth_local_credentials SET disabled_at=COALESCE(disabled_at,?)",
                    (time(),),
                )
            db.execute(
                "INSERT INTO wb_runtime_meta(key,value) VALUES('generation_blocked','1') ON CONFLICT(key) DO UPDATE SET value='1'"
            )
            db.execute(
                "INSERT INTO wb_runtime_meta(key,value) VALUES('recovery_requires_engine_reconciliation','1') ON CONFLICT(key) DO UPDATE SET value='1'"
            )
        ops.write_json(
            stage / "recovery-block-generations.json",
            {"requiresEngineReconciliation": True},
            replace=True,
        )
        # Merging may route events into a different retained stream. Remove only
        # applied evidence from the staged databases; never remove denial facts.
        for owner, path in ops.databases(stage):
            with ops._open_control(path) as db, db:
                table, column = (
                    ("note_sync_cursors", "source_app") if owner else ("wb_runtime_meta", "key")
                )
                for prefix in (
                    "@revocation-v1:cursor:*",
                    "@revocation-v1:session-applied:*",
                    "@revocation-v1:legacy:*",
                ):
                    db.execute(f"DELETE FROM {table} WHERE {column} GLOB ?", (prefix,))
        replayed = revocations.replay_revocations(
            stage, revocation_dir=retained, artifact_root=stage / "report-artifacts"
        )
        if not replayed["ready"]:
            raise ops.OperationError("replay_incomplete", 7)
        ops.prune_unreferenced_files(stage, stage / "report-artifacts")
        with ops._open_control(stage / "workbench.sqlite3", readonly=True) as db:
            for owner, epoch in db.execute("SELECT user_id,authz_version FROM wb_auth_members"):
                if epoch < floors.get(owner, 0):
                    raise ops.OperationError("authoritative_facts_missing", 7)
        with ops.isolated_snapshot(
            stage, revocation_dir=retained, artifact_root=stage / "report-artifacts"
        ) as (check, check_logs, check_artifacts):
            verified = ops.verify_candidate(
                check, revocation_dir=check_logs, artifact_root=check_artifacts
            )
        # The exact candidate that will be published must be recovery-ready while
        # the final target still carries its pending marker.
        ready = revocations.recovery_ready(
            stage, revocation_dir=retained, artifact_root=stage / "report-artifacts"
        )
        if not ready["ready"]:
            raise ops.OperationError("recovery_pending", 7)
        result = dict(
            manifest_sha256=manifest_sha256,
            owners=verified["owners"],
            files=len(manifest["files"]),
            bytes=sum(item["size"] for item in manifest["files"]),
            versions=verified["versions"],
            revocations_merged=merged,
            replay=replayed,
            sessions_invalidated=sessions,
            credential_policy=credential_policy,
            generation_blocked=True,
            candidate_ready=True,
        )
        answer = ops.receipt(
            "restore-v4", dry_run=dry_run, changed=not dry_run, ready=not dry_run, result=result
        )
        if dry_run:
            return answer
        # No destination payload may already exist; authority is deliberately
        # outside this rename set and survives every failure after preservation.
        ops.rebind(stage, authority, target / "report-artifacts", manifest["deployment_id"])
        ops.fsync_tree(stage)
        ops.fsync_tree(authority)
        names = sorted(os.listdir(stage), key=lambda name: (name == "workbench.sqlite3", name))
        with ops.directory(stage) as src, ops.directory(target) as dst:
            for name in names:
                if name in {".instance.lock", ".storage-v4.lock"} or (
                    name == "revocations" and (target / name).exists()
                ):
                    continue
                if os.path.lexists(target / name):
                    if name == "recovery-layout.json":
                        ops.unlink_file(target / name)
                    else:
                        raise ops.OperationError("target_conflict", 3)
                os.rename(name, name, src_dir_fd=src, dst_dir_fd=dst)
            os.fsync(dst)
        ops.write_json(target / "restore-complete.json", answer)
        ops.fsync_tree(target)
        ops.unlink_file(target / "restore-pending.json")
        final = revocations.recovery_ready(target, revocation_dir=authority)
        if not final["ready"]:
            ops.write_json(target / "restore-pending.json", {"schema_version": 1, "ready": False})
            raise ops.OperationError("recovery_pending", 7)
        return answer
