"""Explicit offline v3 to v4 cutover. --dry-run mutates only a retained private clone."""

import json
import os
import shutil
import stat
import time
from pathlib import Path

if __package__:
    from . import _common as c
else:
    import _common as c


def migrate(args, database, revocations=None, artifacts=None, *, operations=None):
    # Inspect the installed CLI contract; no guessed command flags are executed.
    operations = operations or c.Operations(args)
    if operations.supports("migrate-v4"):
        operations.run(
            "migrate-v4",
            [
                "--data-dir",
                str(database.parent),
                *c.root_arguments(revocations, artifacts),
                "--seed-default-quotas",
            ],
        )
        c.private_dir(database.parent / "private-agents")
        return {"migration": "native", "quota_columns": list(c.QUOTAS)}
    else:
        c.target_command(
            args,
            [
                "-c",
                "from research_workbench.agent_storage.control_schema import migrate_control_plane_to_v4; import sys; migrate_control_plane_to_v4(sys.argv[1])",
                str(database),
            ],
        )
    with c.db(database, readonly=False) as conn, conn:
        keys = ",".join(c.QUOTAS)
        placeholders = ",".join("?" for _ in c.QUOTAS)
        conn.execute(
            f"INSERT OR IGNORE INTO wb_agent_meta(owner_user_id,{keys},state,updated_at) SELECT user_id,{placeholders},'ready',? FROM wb_auth_members WHERE status='active'",
            (*c.QUOTAS.values(), time.time()),
        )
        count = conn.execute(
            "SELECT count(*) FROM wb_auth_sessions WHERE authz_version=0 AND revoked_at IS NULL"
        ).fetchone()[0]
        conn.execute(
            "UPDATE wb_auth_sessions SET revoked_at=COALESCE(revoked_at,?),revoke_reason='phase2d_legacy_session' WHERE authz_version=0",
            (time.time(),),
        )
    c.private_dir(database.parent / "private-agents")
    return {"legacy_sessions_invalidated": count, "quota_columns": list(c.QUOTAS)}


def run(args):
    receipt = {
        "operation": "upgrade",
        "ok": False,
        "dry_run": args.dry_run,
        "steps": [],
        "errors": [],
    }
    data = config = revocations = None
    operations = c.Operations(args)
    try:
        with c.step(receipt, "preflight") as details:
            data = c.path(args.data_dir, exists=True)
            config = c.path(args.config, exists=True)
            backup = c.path(args.backup_dir)
            revocations = (
                c.path(args.revocation_dir, exists=True)
                if args.revocation_dir
                else None
            )
            artifacts = c.artifact_path(args, config)
            binding = data / "recovery-layout.json"
            if binding.exists():
                layout = c.read_json(binding)
                revocations = revocations or c.path(
                    layout["revocation_dir"], exists=True
                )
                artifacts = artifacts or c.path(layout["artifact_root"])
            c.separate_runtime_roots(
                data, revocations, artifacts, backup, config, args.receipt
            )
            c.require(args.dry_run or not backup.exists(), "backup_already_exists")
            c.tree(data)
            if revocations:
                c.tree(revocations)
            if artifacts:
                c.tree(artifacts)
            c.mode(data, 0o700)
            c.mode(data / "workbench.sqlite3", 0o600)
            c.mode(config, 0o600)
            c.require(isinstance(c.read_json(config), dict), "config_invalid")
            c.require(
                not any((data / name).exists() for name in c.PENDING),
                "pending_recovery",
            )
            size = sum(p.stat().st_size for p in c.tree(data) if p.is_file())
            ancestor = backup.parent
            while not ancestor.exists():
                ancestor = ancestor.parent
            c.require(
                shutil.disk_usage(ancestor).free > size * 3 + 1048576,
                "insufficient_free_space",
            )
            if args.receipt:
                c.path(args.receipt)
            if args.dry_run:
                stage, data, config, revocations, artifacts = c.isolated(
                    data, config, revocations, artifacts
                )
                backup = stage / "backup"
                receipt["staging_directory"] = str(stage)
            data_info = data.stat(follow_symlinks=False)
            c.require(stat.S_ISDIR(data_info.st_mode), "directory_required")
            runtime_roots = []
            for root in dict.fromkeys(
                (
                    data,
                    revocations or data / "revocations",
                    artifacts or data / "report-artifacts",
                    data / "revocations",
                    data / "report-artifacts",
                )
            ):
                root = c.path(root)
                try:
                    info = (
                        data_info if root == data else root.stat(follow_symlinks=False)
                    )
                except FileNotFoundError:
                    c.require(root.parent == data, "runtime_root_missing")
                    runtime_roots.append(
                        (root, data_info.st_uid, data_info.st_gid, None)
                    )
                else:
                    c.require(stat.S_ISDIR(info.st_mode), "directory_required")
                    runtime_roots.append(
                        (root, info.st_uid, info.st_gid, (info.st_dev, info.st_ino))
                    )
            baseline = c.inventory(data / "workbench.sqlite3")
            details.update(baseline)
        with c.step(receipt, "quiesce_writes") as details:
            c.write_json(
                data / c.BLOCK,
                {"requiresEngineReconciliation": True, "status": "upgrade"},
                exclusive=True,
            )
            details.update(c.service(args, "stop"))
            # Capture the authoritative baseline after all writers have stopped.
            baseline = c.inventory(data / "workbench.sqlite3")
            with c.db(data / "workbench.sqlite3") as conn:
                existing = (
                    {
                        row[0]
                        for row in conn.execute(
                            "SELECT owner_user_id FROM wb_agent_meta"
                        )
                    }
                    if "wb_agent_meta" in c.tables(conn)
                    else set()
                )
                seeded_owners = [
                    row[0]
                    for row in conn.execute(
                        "SELECT user_id FROM wb_auth_members WHERE status='active'"
                    )
                    if row[0] not in existing
                ]
        with c.step(receipt, "consistent_multidb_backup") as details:
            details.update(
                c.backup(data, config, revocations, backup, artifact_root=artifacts)
            )
            if (
                operations.supports("backup-v4")
                and (data / "recovery-layout.json").exists()
            ):
                c.write_json(
                    backup / "backup-pending.json",
                    {"status": "native_backup"},
                    exclusive=True,
                )
                native = backup / "native-v4"
                command = [
                    "--data-dir",
                    str(data),
                    "--output-dir",
                    str(native),
                    *c.root_arguments(revocations, artifacts),
                ]
                source_commit = args.source_commit
                if source_commit is None:
                    source_commit = c.source_commit(args)
                command += ["--source-commit", source_commit]
                result = operations.run("backup-v4", command)
                sha256 = c.manifest_digest(native, result)
                details.update(
                    c.seal_backup(
                        backup,
                        native_backup={"path": "native-v4", "manifest_sha256": sha256},
                    )
                )
                (backup / "backup-pending.json").unlink()
                c.sync_dir(backup)
                details["native_backup"] = "completed"
        with c.step(receipt, "migrate_v4_and_seed_quotas") as details:
            details.update(
                migrate(
                    args,
                    data / "workbench.sqlite3",
                    revocations,
                    artifacts,
                    operations=operations,
                )
            )
            details.update(
                c.native_recovery(data, revocations, artifacts, replay=True, args=args)
            )
        with c.step(receipt, "verify_candidate") as details:
            cmd = [
                str(Path(__file__).with_name("verify_candidate.py")),
                "--data-dir",
                str(data),
                "--config",
                str(config),
            ]
            for key in ("members", "admins", "local_creds", "audit_rows"):
                cmd += ["--expected-" + key.replace("_", "-"), str(baseline[key])]
            for owner in seeded_owners:
                cmd += ["--expected-default-quota-owner", owner]
            cmd += c.root_arguments(revocations, artifacts)
            cmd += ["--replay"]
            verified = json.loads(c.target_command(args, cmd))
            c.require(verified["ok"], "candidate_verification_failed")
            details.update(verified["summary"])
        with c.step(receipt, "release_quiesce") as details:
            # Verification replays recovery and may create new root-owned files.
            # Repair under the block, before any service can acquire the trees.
            c.inherit_runtime_ownership(runtime_roots)
            details["runtime_ownership"] = "inherited"
            # Start under the block. A failed service start leaves it in place.
            details.update(c.service(args, "start"))
        receipt["ok"] = True
        if args.receipt:
            c.write_json(args.receipt, receipt)
        (data / c.BLOCK).unlink()
        c.sync_dir(data)
    except Exception as exc:
        receipt["ok"] = False
        c.failed(receipt, exc)
    return receipt


def main(argv=None):
    os.umask(0o077)
    try:
        parser = c.Parser(description=__doc__)
        for key in ("data-dir", "config", "backup-dir"):
            parser.add_argument("--" + key, required=True, type=Path)
        for key in ("release-dir", "revocation-dir", "artifact-root", "receipt"):
            parser.add_argument("--" + key, type=Path)
        parser.add_argument("--python")
        parser.add_argument("--source-commit")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--skip-service-control", action="store_true")
        parser.add_argument(
            "--service-cmd",
            help="Supervisorctl argv prefix; stop/start/status and workbenchapi are appended",
        )
        args = parser.parse_args(argv)
        if args.receipt:
            c.path(args.receipt)
            for root in (
                args.data_dir,
                args.config,
                args.backup_dir,
                args.revocation_dir,
                args.artifact_root,
            ):
                c.separate(args.receipt, root)
        receipt = run(args)
        if not receipt["ok"] and args.receipt:
            c.write_json(args.receipt, receipt)
        return c.emit(receipt)
    except Exception as exc:
        receipt = {"ok": False, "steps": [], "errors": []}
        c.failed(receipt, exc)
        return c.emit(receipt)


if __name__ == "__main__":
    raise SystemExit(main())
