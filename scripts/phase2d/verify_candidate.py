"""Phase 2D candidate verification, optionally replaying recovery; no private output."""

import os
import sys
from pathlib import Path

if __package__:
    from . import _common as c
else:
    import _common as c


def verify(
    data_dir,
    config=None,
    revocation_dir=None,
    *,
    expected=None,
    require_v4=True,
    check_http_url=None,
    runner_check=False,
    dry_run=False,
    artifact_root=None,
    replay=False,
    expected_default_quota_owners=(),
):
    receipt = {"ok": False, "checks": [], "summary": {}, "errors": []}

    def check(name, fn):
        try:
            details = fn() or {}
            receipt["checks"].append({"name": name, "status": "ok", "details": details})
        except Exception as exc:
            receipt["checks"].append({"name": name, "status": "failed", "details": {}})
            c.failed(receipt, exc)

    def permissions():
        c.mode(data, 0o700)
        for item in c.tree(data):
            c.mode(item, 0o700 if item.is_dir() else 0o600)
        if require_v4:
            c.mode(data / "private-agents", 0o700)
        if config:
            c.mode(config, 0o600)
        if revocation_dir:
            c.mode(revocation_dir, 0o700)
            for item in c.tree(revocation_dir):
                c.mode(item, 0o700 if item.is_dir() else 0o600)
        if artifact_root:
            c.mode(artifact_root, 0o700)
            for item in c.tree(artifact_root):
                c.mode(item, 0o700 if item.is_dir() else 0o600)

    def native():
        operations = c.Operations()
        if operations.supports("verify-v4"):
            command = [
                "--data-dir",
                str(data),
                *c.root_arguments(revocation_dir, artifact_root),
            ]
            if replay:
                command += ["--replay"]
            operations.run("verify-v4", command, require_ready=True)
            return {"native_verification": "ready"}
        return c.native_recovery(data, revocation_dir, artifact_root, replay=replay)

    def schema():
        with c.db(data / "workbench.sqlite3") as conn:
            c.integrity(conn)
            if require_v4:
                module = c.optional_module(
                    "research_workbench.agent_storage.control_schema"
                )
                if module is None:
                    expected_tables = c.V4_TABLES
                else:
                    expected_tables = module.EXPECTED_WEBSITE_V4_TABLES
                    module.verify_control_plane_v4(data / "workbench.sqlite3")
                c.require(
                    c.tables(conn) == expected_tables and len(expected_tables) == 36,
                    "v4_table_set",
                )
                row = conn.execute(
                    "SELECT value FROM wb_runtime_meta WHERE key='workbench_schema_version'"
                ).fetchone()
                c.require(row is not None and row[0] == "4", "v4_marker")
                c.require(
                    not conn.execute(
                        "SELECT 1 FROM wb_auth_members m LEFT JOIN wb_agent_meta q ON m.user_id=q.owner_user_id WHERE m.status='active' AND q.owner_user_id IS NULL"
                    ).fetchone(),
                    "quota_owner_missing",
                )
                for row in conn.execute("SELECT * FROM wb_agent_meta"):
                    for key in c.QUOTAS:
                        c.require(
                            type(row[key]) is int
                            and row[key]
                            >= (
                                1
                                if key
                                in {
                                    "execution_limit",
                                    "stream_limit",
                                    "burst_60s_limit",
                                }
                                else 0
                            ),
                            "quota_invalid",
                        )
                for owner in expected_default_quota_owners:
                    row = conn.execute(
                        "SELECT * FROM wb_agent_meta WHERE owner_user_id=?", (owner,)
                    ).fetchone()
                    c.require(
                        row is not None
                        and all(row[key] == value for key, value in c.QUOTAS.items()),
                        "quota_defaults_mismatch",
                    )
        receipt["summary"] = c.inventory(data / "workbench.sqlite3")
        if require_v4:
            receipt["summary"]["quota_defaults"] = dict(c.QUOTAS)
        for key, count in (expected or {}).items():
            c.require(
                count is None or receipt["summary"][key] >= count,
                "baseline_count_regression",
            )
        return receipt["summary"]

    def configuration():
        settings = c.read_json(config)
        c.require(
            isinstance(settings, dict)
            and all(
                isinstance(k, str) and isinstance(v, str) and "\0" not in v
                for k, v in settings.items()
            ),
            "config_invalid",
        )
        module = c.optional_module("research_workbench.runner")
        if module is None:
            return {"key_count": len(settings), "runner": "unavailable"}
        module.load_configuration(config)
        if runner_check:
            c.command(
                [
                    sys.executable,
                    "-m",
                    "research_workbench.runner",
                    "--config",
                    str(config),
                    "--check",
                ]
            )
        return {
            "key_count": len(settings),
            "runner": "checked" if runner_check else "keys_validated",
        }

    try:
        data = c.path(data_dir, exists=True)
        config = c.path(config, exists=True) if config else None
        revocation_dir = c.path(revocation_dir, exists=True) if revocation_dir else None
        if artifact_root is None and config:
            artifact_root = c.artifact_path(None, config)
        artifact_root = c.path(artifact_root, exists=True) if artifact_root else None
        c.separate_runtime_roots(data, revocation_dir, artifact_root, config)
        c.tree(data)
        check("permissions", permissions)
        # Dry verification does not permit SQLite to create SHM in the source.
        if dry_run:
            stage, data, config, revocation_dir, artifact_root = c.isolated(
                data, config, revocation_dir, artifact_root
            )
            receipt["dry_run"] = True
        check("native_recovery", native)
        check("database_and_baseline", schema)
        if config:
            check("configuration", configuration)
        if check_http_url:
            if dry_run:
                raise c.Refused("http_disabled_in_dry_run")
            check("http", lambda: c.probe(check_http_url))
    except Exception as exc:
        c.failed(receipt, exc)
    receipt["ok"] = not receipt["errors"]
    return receipt


def main(argv=None):
    os.umask(0o077)
    args = None
    try:
        parser = c.Parser(description=__doc__)
        parser.add_argument("--data-dir", required=True, type=Path)
        parser.add_argument("--config", type=Path)
        parser.add_argument("--revocation-dir", type=Path)
        parser.add_argument("--artifact-root", type=Path)
        parser.add_argument("--replay", action="store_true")
        parser.add_argument(
            "--expected-default-quota-owner", action="append", default=[]
        )
        for key in ("members", "admins", "local-creds", "audit-rows"):
            parser.add_argument("--expected-" + key, type=int)
        parser.add_argument("--require-v4", action="store_true", default=True)
        parser.add_argument("--check-http-url")
        parser.add_argument("--runner-check", action="store_true")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--receipt", type=Path)
        args = parser.parse_args(argv)
        if args.receipt:
            c.path(args.receipt)
            for root in (
                args.data_dir,
                args.config,
                args.revocation_dir,
                args.artifact_root,
            ):
                c.separate(args.receipt, root)
        receipt = verify(
            args.data_dir,
            args.config,
            args.revocation_dir,
            expected={
                key: getattr(args, "expected_" + key)
                for key in ("members", "admins", "local_creds", "audit_rows")
            },
            check_http_url=args.check_http_url,
            runner_check=args.runner_check,
            dry_run=args.dry_run,
            artifact_root=args.artifact_root,
            replay=args.replay,
            expected_default_quota_owners=args.expected_default_quota_owner,
        )
        return c.emit(receipt, args.receipt)
    except Exception as exc:
        receipt = {"ok": False, "checks": [], "summary": {}, "errors": []}
        c.failed(receipt, exc)
        return c.emit(receipt)


if __name__ == "__main__":
    raise SystemExit(main())
