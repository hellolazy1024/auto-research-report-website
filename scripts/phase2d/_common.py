"""Private filesystem, SQLite and content-free receipt primitives (stdlib only).

These are offline operator tools. Stop ALL writers before live multi-DB operations;
a recovery-generation marker alone does not stop authentication/agent writes.
"""

import argparse
import hashlib
import importlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import time
from types import SimpleNamespace
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

BLOCK = "recovery-block-generations.json"
PENDING = (
    BLOCK,
    "archive-migration-pending.json",
    "backup-pending.json",
    "restore-pending.json",
)
QUOTAS = {
    "daily_turn_limit": 100,
    "daily_token_limit": 1_000_000,
    "daily_cost_nusd_limit": 5_000_000_000,
    "execution_limit": 1,
    "stream_limit": 2,
    "burst_60s_limit": 30,
}
V4_OPERATIONS = frozenset({"migrate-v4", "backup-v4", "restore-v4", "verify-v4"})
V4_ENVELOPE = frozenset(
    {
        "schema_version",
        "operation",
        "ok",
        "dry_run",
        "changed",
        "code",
        "recovery_ready",
        "result",
    }
)
# Reviewed operator defaults, not a new key/value schema. Each owner gets six columns.
V4_TABLES = frozenset(
    """
wb_runtime_meta wb_auth_schema wb_auth_members wb_auth_sessions wb_auth_oauth
wb_auth_invitations wb_auth_notices wb_auth_audit wb_auth_local_credentials
wb_research_meta wb_research_studies wb_research_jobs wb_research_keys
wb_research_usage wb_research_tombstones wb_research_audit wb_research_deliveries
wb_research_reports wb_research_artifacts wb_artifact_operations
wb_workspace_meta wb_research_independent_roots wb_research_conversations
wb_research_conversation_jobs wb_agent_meta wb_project_settings wb_agent_usage_ledger
wb_agent_calls wb_agent_stream_leases wb_agent_stream_attempts wb_agent_outbox
wb_external_integrations wb_integration_bindings wb_notes_tokens wb_integration_nonces
wb_integration_receipts
""".split()
)


class Refused(Exception):
    """Only fixed, developer-authored codes may cross the receipt boundary."""

    def __init__(self, code, exit_code=1):
        super().__init__(code)
        self.exit_code = exit_code


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused("arguments_invalid")


def require(condition, code):
    if not condition:
        raise Refused(code)


def optional_module(module_name):
    try:
        return importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if not exc.name or not (
            exc.name == module_name or module_name.startswith(exc.name + ".")
        ):
            raise
        return None


def failed(receipt, exc):
    receipt["errors"].append(failure(exc))
    if isinstance(exc, Refused) and exc.exit_code != 1:
        receipt["exit_code"] = exc.exit_code


def target_process(args, argv):
    environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    if getattr(args, "release_dir", None):
        release = path(args.release_dir, exists=True)
        source = release / "server/src"
        if source.is_dir():
            environment["PYTHONPATH"] = str(path(source, exists=True))
        else:
            environment.pop("PYTHONPATH", None)
    else:
        # Direct Python callers may have selected the package through sys.path.
        import sys

        package = sys.modules.get("research_workbench")
        if package is not None and getattr(package, "__file__", None):
            source = str(Path(package.__file__).parent.parent)
            prefixes = environment.get("PYTHONPATH", "").split(os.pathsep)
            environment["PYTHONPATH"] = os.pathsep.join(
                p for p in [*prefixes, source] if p
            )
    import sys

    return subprocess.run(
        [getattr(args, "python", None) or sys.executable, *argv],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=600,
        check=False,
    )


def target_command(args, argv):
    result = target_process(args, argv)
    if result.returncode:
        # Child text, including exception/config text, never crosses this boundary.
        fingerprint = hashlib.sha256(result.stderr).hexdigest()[:16]
        raise Refused(
            f"candidate_command_status_{result.returncode}_sha256_{fingerprint}",
            result.returncode if result.returncode in range(2, 9) else 1,
        )
    return result.stdout


def strict_json(raw):
    def object_pairs(pairs):
        value = {}
        for key, item in pairs:
            require(key not in value, "json_duplicate_key")
            value[key] = item
        return value

    def invalid_constant(value):
        raise Refused("json_nonfinite")

    return json.loads(
        raw, object_pairs_hook=object_pairs, parse_constant=invalid_constant
    )


class Operations:
    """Adapter for the frozen Track 1 CLI; absence alone permits a fallback."""

    def __init__(self, args=None):
        self.args = args or SimpleNamespace()
        self.help = None

    def supports(self, operation):
        require(operation in V4_OPERATIONS, "operation_unknown")
        if self.help is None:
            help_text = target_command(
                self.args, ["-m", "research_workbench.operations", "--help"]
            )
            advertised = {
                name
                for name in V4_OPERATIONS
                if re.search(rb"(?<![\w-])" + name.encode() + rb"(?![\w-])", help_text)
            }
            require(
                not advertised or advertised == V4_OPERATIONS,
                "v4_cli_contract_incomplete",
            )
            if not advertised:
                # operations predates v4. Its legacy CLI is permitted only while
                # the optional Track 1 module is genuinely absent in this release.
                probe = """
import importlib
import json
name = 'research_workbench.agent_storage.revocation_log'
try:
    importlib.import_module(name)
except ModuleNotFoundError as exc:
    if not exc.name or not (exc.name == name or name.startswith(exc.name + '.')):
        raise
    available = False
else:
    available = True
print(json.dumps(available))
"""
                available = strict_json(target_command(self.args, ["-c", probe]))
                require(available is False, "v4_cli_contract_missing")
            self.help = help_text
        return (
            re.search(rb"(?<![\w-])" + operation.encode() + rb"(?![\w-])", self.help)
            is not None
        )

    def run(self, operation, arguments, *, dry_run=False, require_ready=False):
        require(self.supports(operation), "operation_unavailable")
        mode_flag = "--dry-run" if dry_run else "--execute"
        argv = ["-m", "research_workbench.operations", operation]
        # Flags are the frozen v4 protocol. Native operations intentionally does
        # not expose subcommand --help (it returns an invalid_arguments receipt).
        result = target_process(self.args, [*argv, *map(str, arguments), mode_flag])
        try:
            require(
                len(result.stdout.decode("utf-8").splitlines()) == 1,
                "v4_envelope_lines",
            )
            envelope = strict_json(result.stdout)
            require(
                isinstance(envelope, dict)
                and set(envelope) == V4_ENVELOPE
                and type(envelope["schema_version"]) is int
                and envelope["schema_version"] == 1
                and envelope["operation"] == operation
                and all(
                    type(envelope[key]) is bool
                    for key in ("ok", "dry_run", "changed", "recovery_ready")
                )
                and envelope["dry_run"] == dry_run
                and (not dry_run or not envelope["changed"])
                and isinstance(envelope["code"], str)
                and isinstance(envelope["result"], dict)
                and result.returncode in {0, *range(2, 9)}
                and envelope["ok"] == (result.returncode == 0)
                and (envelope["code"] == "ok") == envelope["ok"],
                "v4_envelope_invalid",
            )
        except (ValueError, UnicodeError, Refused, TypeError):
            # Even malformed failures retain the documented process status.
            raise Refused(
                "v4_envelope_invalid",
                result.returncode if result.returncode in range(2, 9) else 8,
            ) from None
        if not envelope["ok"]:
            raise Refused(
                f"native_{operation}_status_{result.returncode}", result.returncode
            )
        ready = (
            envelope["result"].get("candidate_ready")
            if dry_run
            else envelope["recovery_ready"]
        )
        if require_ready and ready is not True:
            raise Refused("native_recovery_pending", 7)
        return envelope


def source_commit(args):
    """Pin native backup provenance to the selected release, or require it explicitly."""
    release = getattr(args, "release_dir", None) or Path(__file__).resolve().parents[2]
    result = subprocess.run(
        ["git", "-C", str(release), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    value = result.stdout.strip()
    require(
        result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", value),
        "source_commit_required",
    )
    return value


def root_arguments(revocations=None, artifacts=None):
    result = []
    if revocations is not None:
        result += ["--revocation-dir", str(revocations)]
    if artifacts is not None:
        result += ["--artifact-root", str(artifacts)]
    return result


def artifact_path(args, config):
    value = getattr(args, "artifact_root", None) or read_json(config).get(
        "WORKBENCH_ARTIFACT_ROOT"
    )
    return path(value, exists=True) if value else None


def path(value, *, exists=False):
    p = Path(value)
    require(
        p.is_absolute() and ".." not in p.parts and p != Path(p.anchor), "path_invalid"
    )
    for item in reversed((p, *p.parents)):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        require(not stat.S_ISLNK(info.st_mode), "symlink_rejected")
        if item != p and stat.S_ISDIR(info.st_mode):
            require(
                not info.st_mode & 0o022
                or (info.st_uid == 0 and info.st_mode & stat.S_ISVTX),
                "unsafe_ancestor",
            )
        if stat.S_ISREG(info.st_mode):
            require(info.st_nlink == 1, "hardlink_rejected")
        else:
            require(stat.S_ISDIR(info.st_mode), "special_file_rejected")
    require(not exists or p.exists(), "path_missing")
    return p


def read_log_text(value, *, max_bytes=128 * 1024 * 1024):
    """Read logs through pinned, non-world-writable ancestors, allowing log ACLs.

    This read-only capability deliberately does not change path()'s stricter
    policy for configuration, databases, backups, canaries, or receipts.
    """
    directory = descriptor = None
    try:
        p = Path(value)
        require(
            p.is_absolute() and ".." not in p.parts and p != Path(p.anchor),
            "path_invalid",
        )
        flags = (
            getattr(os, "O_PATH", os.O_RDONLY)
            | os.O_DIRECTORY
            | os.O_NOFOLLOW
            | os.O_CLOEXEC
        )
        directory = os.open(p.anchor, flags)
        for index, component in enumerate(p.parts[1:]):
            info = os.fstat(directory)
            require(
                not info.st_mode & 0o002
                or (info.st_uid == 0 and info.st_mode & stat.S_ISVTX),
                "unsafe_ancestor",
            )
            if index == len(p.parts) - 2:
                break
            child = os.open(component, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(
            p.name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            dir_fd=directory,
        )
        info = os.fstat(descriptor)
        require(stat.S_ISREG(info.st_mode), "log_file_required")
        require(info.st_nlink == 1, "hardlink_rejected")
        require(not (info.st_mode & 0o002), "unsafe_log_permissions")
        require(info.st_size <= max_bytes, "log_too_large_rotate_first")
        raw = bytearray()
        while len(raw) <= max_bytes:
            chunk = os.read(descriptor, min(65536, max_bytes + 1 - len(raw)))
            if not chunk:
                break
            raw.extend(chunk)
        require(len(raw) <= max_bytes, "log_too_large_rotate_first")
        return raw.decode("utf-8", errors="replace")
    except (OSError, ValueError, TypeError):
        raise Refused("log_unreadable") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if directory is not None:
            os.close(directory)


def tree(root):
    root = path(root, exists=True)
    require(root.is_dir(), "directory_required")
    result = []
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in sorted(dirs + files):
            result.append(path(Path(parent) / name, exists=True))
    return result


def private_dir(p):
    p = path(p)
    if not p.exists():
        private_dir(p.parent) if not p.parent.exists() else None
        p.mkdir(mode=0o700)
        if os.geteuid() == 0:
            parent = p.parent.stat()
            os.chown(p, parent.st_uid, parent.st_gid, follow_symlinks=False)
    require(p.is_dir(), "directory_required")
    require(stat.S_IMODE(p.stat().st_mode) == 0o700, "directory_mode")
    return p


def inherit_runtime_ownership(roots):
    """Repair only pinned runtime trees, preserving separately owned nested roots."""
    if os.geteuid() != 0:
        return
    targets = {}
    for root, uid, gid, identity in roots:
        root = Path(root)
        require(
            root.is_absolute() and ".." not in root.parts and root != Path(root.anchor),
            "path_invalid",
        )
        rule = (uid, gid, identity)
        require(root not in targets or targets[root] == rule, "runtime_root_conflict")
        targets[root] = rule

    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC

    def validate(info, expected=None):
        require(
            stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode),
            "special_file_rejected",
        )
        require(
            not stat.S_ISREG(info.st_mode) or info.st_nlink == 1, "hardlink_rejected"
        )
        require(
            expected is None or (info.st_dev, info.st_ino) == expected,
            "runtime_root_replaced",
        )

    def visit(descriptor, current_path, uid, gid):
        info = os.fstat(descriptor)
        validate(info)
        expected_mode = 0o700 if stat.S_ISDIR(info.st_mode) else 0o600
        os.fchown(descriptor, uid, gid)
        os.fchmod(descriptor, expected_mode)
        current = os.fstat(descriptor)
        validate(current, (info.st_dev, info.st_ino))
        require(
            (current.st_uid, current.st_gid) == (uid, gid)
            and stat.S_IMODE(current.st_mode) == expected_mode,
            "runtime_ownership_mismatch",
        )
        if stat.S_ISDIR(info.st_mode):
            for name in os.listdir(descriptor):
                child_path = current_path / name
                if child_path in targets:
                    continue  # Its own recorded rule is applied separately, in any order.
                child_info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                validate(child_info)
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
                if stat.S_ISDIR(child_info.st_mode):
                    flags |= os.O_DIRECTORY
                child = os.open(name, flags, dir_fd=descriptor)
                try:
                    validate(os.fstat(child), (child_info.st_dev, child_info.st_ino))
                    visit(child, child_path, uid, gid)
                finally:
                    os.close(child)
        os.fsync(descriptor)

    for root, (uid, gid, identity) in targets.items():
        descriptor = os.open(root.anchor, directory_flags)
        try:
            missing = False
            current_path = Path(root.anchor)
            for index, component in enumerate(root.parts[1:]):
                try:
                    child = os.open(component, directory_flags, dir_fd=descriptor)
                except FileNotFoundError:
                    if identity is not None or index != len(root.parts) - 2:
                        raise
                    missing = True  # An unused default root need not have been created.
                    break
                os.close(descriptor)
                descriptor = child
                current_path /= component
                if current_path in targets:
                    validate(os.fstat(descriptor), targets[current_path][2])
            if not missing:
                info = os.fstat(descriptor)
                require(stat.S_ISDIR(info.st_mode), "directory_required")
                validate(info, identity)
                visit(descriptor, root, uid, gid)
        finally:
            os.close(descriptor)


def mode(p, expected):
    p = path(p, exists=True)
    require(stat.S_IMODE(p.stat().st_mode) == expected, "permission_mode")


def sync_dir(p):
    fd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic(p, raw, *, exclusive=False):
    p = path(p)
    if p.parent.exists():
        # Existing production config ancestors have execute-only service ACLs.
        require(
            not stat.S_IMODE(p.parent.stat().st_mode) & 0o066,
            "output_parent_not_private",
        )
    else:
        private_dir(p.parent)
    fd, name = tempfile.mkstemp(prefix=".phase2d-", dir=p.parent)
    tmp = Path(name)
    try:
        # A root operator must not replace API-owned databases/configs with
        # root-owned inodes. New files inherit the explicit destination owner.
        if os.geteuid() == 0:
            owner = p.stat() if p.exists() else p.parent.stat()
            os.fchown(fd, owner.st_uid, owner.st_gid)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        path(p)
        if exclusive:
            os.link(tmp, p, follow_symlinks=False)
            tmp.unlink()
        else:
            os.replace(tmp, p)
        sync_dir(p.parent)
    finally:
        tmp.unlink(missing_ok=True)


def write_json(p, value, *, exclusive=False):
    atomic(
        p,
        (json.dumps(value, sort_keys=True, indent=2) + "\n").encode(),
        exclusive=exclusive,
    )


def digest(p):
    with path(p, exists=True).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(p):
    with path(p, exists=True).open(encoding="utf-8") as stream:
        return json.load(stream)


@contextmanager
def db(p, *, readonly=True):
    p = path(p, exists=True)
    for suffix in ("-wal", "-shm", "-journal"):
        path(Path(str(p) + suffix))
    with closing(
        sqlite3.connect(
            p.as_uri() + ("?mode=ro" if readonly else "?mode=rw"), uri=True, timeout=30
        )
    ) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        if readonly:
            conn.execute("PRAGMA query_only=ON")
        yield conn


def tables(conn):
    return {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def ident(value):
    require(bool(re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", value)), "sql_identifier")
    return '"' + value + '"'


def columns(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({ident(table)})")}


def integrity(conn):
    require(
        [r[0] for r in conn.execute("PRAGMA integrity_check")] == ["ok"],
        "integrity_failed",
    )
    require(
        not conn.execute("PRAGMA foreign_key_check").fetchall(), "foreign_keys_failed"
    )


def inventory(p):
    with db(p) as conn:
        integrity(conn)
        names = tables(conn)
        row = conn.execute(
            "SELECT value FROM wb_runtime_meta WHERE key='workbench_schema_version'"
        ).fetchone()
        result = {
            "schema_version": 4 if row and row[0] == "4" else 3,
            "table_count": len(names),
        }
        for key, table, where in (
            ("members", "wb_auth_members", ""),
            ("admins", "wb_auth_members", " WHERE is_admin=1 AND status='active'"),
            ("local_creds", "wb_auth_local_credentials", ""),
            ("audit_rows", "wb_auth_audit", ""),
        ):
            result[key] = (
                conn.execute(f"SELECT count(*) FROM {table}{where}").fetchone()[0]
                if table in names
                else 0
            )
        return result


def copy_database(source, target):
    private_dir(target.parent)
    fd = os.open(
        path(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
    )
    os.close(fd)
    with db(source) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
        integrity(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
    with target.open("rb") as stream:
        os.fsync(stream.fileno())


def copy_tree(source, target, *, physical=False):
    """Physical clone is used ONLY for drills; WAL goes with its own main DB.

    No SHM is copied. Verify stable source bytes, then checkpoint only the clone.
    Live backups always use Connection.backup(), never copy WAL/SHM.
    """
    private_dir(target)
    entries = tree(source)
    for item in entries:
        rel = item.relative_to(source)
        out = target / rel
        if item.is_dir():
            private_dir(out)
        elif item.name.endswith(("-shm", "-journal")):
            require(
                not item.name.endswith("-journal") or item.stat().st_size == 0,
                "hot_journal",
            )
        elif item.name.endswith("-wal"):
            if physical:
                atomic(out, item.read_bytes())
        elif item.suffix == ".sqlite3" and not physical:
            copy_database(item, out)
        else:
            atomic(out, item.read_bytes())
    if physical:
        for item in entries:
            if item.is_file() and not item.name.endswith(("-shm", "-journal")):
                require(
                    digest(item) == digest(target / item.relative_to(source)),
                    "source_changed_during_clone",
                )
        for item in target.rglob("*.sqlite3"):
            with db(item, readonly=False) as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("PRAGMA journal_mode=DELETE")
                integrity(conn)


def relocate_layout(data, revocations, artifacts):
    """Rebind a copied image only after checking its copied deployment identity."""
    binding = data / "recovery-layout.json"
    if not binding.exists():
        return
    value = read_json(binding)
    encoded = (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode()
    require(binding.read_bytes() == encoded, "recovery_layout_noncanonical")
    require(
        set(value)
        == {"schema_version", "deployment_id", "revocation_dir", "artifact_root"},
        "recovery_layout_invalid",
    )
    authority = path(revocations or data / "revocations", exists=True)
    metadata = read_json(authority / "deployment.json")
    require(
        metadata.get("deployment_id") == value["deployment_id"], "deployment_mismatch"
    )
    value.update(
        revocation_dir=str(authority),
        artifact_root=str(path(artifacts or data / "report-artifacts")),
    )
    atomic(
        binding,
        (
            json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            + "\n"
        ).encode(),
    )


def isolated(data, config=None, revocations=None, artifacts=None):
    stage = Path(tempfile.mkdtemp(prefix="phase2d-drill-"))
    if (data / "recovery-layout.json").exists():
        binding = read_json(data / "recovery-layout.json")
        revocations = revocations or path(binding["revocation_dir"], exists=True)
        artifacts = artifacts or path(binding["artifact_root"])
    copy_tree(data, stage / "data", physical=True)
    if config:
        atomic(stage / "config" / "site.json", config.read_bytes())
    relocated = []
    for name, source in (("revocations", revocations), ("artifacts", artifacts)):
        target = None
        if source is not None:
            target = (
                stage / "data" / source.relative_to(data)
                if source.is_relative_to(data)
                else stage / name
            )
            if not source.is_relative_to(data) and source.exists():
                copy_tree(source, target, physical=True)
            elif not source.exists():
                private_dir(target)
        relocated.append(target)
    relocate_layout(stage / "data", *relocated)
    return (
        stage,
        stage / "data",
        stage / "config/site.json" if config else None,
        *relocated,
    )


def separate(*paths):
    values = [p for p in paths if p is not None]
    for i, first in enumerate(values):
        for second in values[i + 1 :]:
            require(
                not first.is_relative_to(second) and not second.is_relative_to(first),
                "overlapping_targets",
            )


def separate_runtime_roots(data, revocations, artifacts, *other_paths):
    """Only authority/artifact roots may be descendants of the data directory."""
    roots = [root for root in (revocations, artifacts) if root is not None]
    require(all(root != data for root in roots), "overlapping_targets")
    separate(*roots)
    separate(
        data,
        *other_paths,
        *[root for root in roots if not root.is_relative_to(data)],
    )


def backup(data, config, revocations, target, *, artifact_root=None):
    separate(data, target)
    require(not target.exists(), "backup_already_exists")
    private_dir(target)
    write_json(target / "backup-pending.json", {"status": "pending"})
    copy_tree(data, target / "data")
    (target / "data" / BLOCK).unlink(missing_ok=True)
    atomic(target / "config" / "site.json", config.read_bytes())
    if revocations:
        copy_tree(revocations, target / "revocations")
    if artifact_root:
        copy_tree(artifact_root, target / "artifacts")
    result = seal_backup(target)
    (target / "backup-pending.json").unlink()
    sync_dir(target)
    return result


def seal_backup(target, *, native_backup=None):
    entries = []
    for item in tree(target):
        if item.is_file() and item not in {
            target / "backup-pending.json",
            target / "manifest.json",
        }:
            entries.append(
                {"path": item.relative_to(target).as_posix(), "sha256": digest(item)}
            )
    manifest = {"format": "phase2d-multidb-v1", "files": entries}
    if native_backup is not None:
        manifest["native_backup"] = native_backup
    write_json(target / "manifest.json", manifest)
    return {
        "file_count": len(entries),
        "manifest_sha256": digest(target / "manifest.json"),
    }


def validate_backup(target):
    tree(target)
    require(not (target / "backup-pending.json").exists(), "backup_incomplete")
    manifest = read_json(target / "manifest.json")
    require(manifest.get("format") == "phase2d-multidb-v1", "manifest_format")
    seen = set()
    for entry in manifest["files"]:
        rel = Path(entry["path"])
        require(
            not rel.is_absolute()
            and ".." not in rel.parts
            and rel.parts
            and rel.parts[0]
            in {"data", "config", "revocations", "artifacts", "native-v4"},
            "manifest_path",
        )
        require(
            str(rel) not in seen
            and not str(rel).endswith(("-wal", "-shm", "-journal")),
            "manifest_duplicate_or_sidecar",
        )
        seen.add(str(rel))
        require(digest(target / rel) == entry["sha256"], "manifest_digest")
        if rel.suffix == ".sqlite3":
            with db(target / rel) as conn:
                integrity(conn)
    require(
        {"data/workbench.sqlite3", "config/site.json"} <= seen, "manifest_required_file"
    )
    actual = {
        p.relative_to(target).as_posix()
        for p in tree(target)
        if p.is_file() and p != target / "manifest.json"
    }
    require(actual == seen, "manifest_inventory")
    return manifest


def manifest_digest(backup_dir, receipt=None, *, expected=None):
    """Check the manifest bytes against a CLI receipt field or checksum sidecar.

    Track 1 hashes manifest.json itself; it never embeds a self-referential hash.
    Portable bundles additionally pin that native digest in their outer manifest.
    """
    actual = digest(backup_dir / "manifest.json")
    declared = []
    if expected is not None:
        declared.append(expected)
    if receipt is not None:
        declared.append(receipt["result"].get("manifest_sha256"))
    checksum = backup_dir / "manifest.sha256"
    if checksum.exists():
        fields = path(checksum, exists=True).read_text(encoding="ascii").split()
        require(bool(fields), "manifest_checksum_invalid")
        declared.append(fields[0])
    for value in declared:
        if (
            not isinstance(value, str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", value)
            or value.lower() != actual
        ):
            raise Refused("native_manifest_digest", 5)
    return actual


def native_backup_payload(backup_dir, manifest):
    native = manifest.get("native_backup")
    if native is None:
        return None
    require(
        isinstance(native, dict)
        and set(native) == {"path", "manifest_sha256"}
        and native["path"] == "native-v4",
        "native_backup_metadata",
    )
    root = path(backup_dir / native["path"], exists=True)
    return root, manifest_digest(root, expected=native["manifest_sha256"])


def merge_native_authorities(data, authority, sources, *, args=None):
    """Union validated opaque streams through Track 1, preserving sealed sources."""
    roots = []
    with tempfile.TemporaryDirectory(prefix="phase2d-authorities-") as temporary:
        for source in dict.fromkeys(sources):
            if not source.exists():
                continue
            files = tree(source)
            chained = any(
                p.name in {"revocations.jsonl", "streams.jsonl"} for p in files
            )
            if not (source / "deployment.json").exists():
                require(not chained, "native_authority_missing")
                continue
            target = Path(temporary) / str(len(roots)) / "revocations"
            copy_tree(source, target)
            roots.append(target)
        if not roots:
            return 0
        code = """
import json
import sys
from research_workbench.agent_storage.revocation_log import merge_revocation_roots
from research_workbench.agent_storage.recovery import operation_error
try:
    count = merge_revocation_roots(sys.argv[2], sys.argv[3:], data_dir=sys.argv[1])
except Exception as exc:
    raise SystemExit(operation_error(exc).exit_code)
print(json.dumps(count))
"""
        result = target_process(
            args, ["-c", code, str(data), str(authority), *map(str, roots)]
        )
        if result.returncode:
            raise Refused(
                "native_authority_merge_failed",
                result.returncode if result.returncode in range(2, 9) else 8,
            )
        count = strict_json(result.stdout)
        require(type(count) is int and count >= 0, "native_authority_merge_contract")
        return count


def native_recovery(
    data, revocations=None, artifacts=None, *, replay=False, backup_dir=None, args=None
):
    """Discover frozen recovery hooks, tolerating only absent pre-merge modules.

    Helpers run in the selected release interpreter. Their stdout and exception
    text remain private; only availability/readiness booleans cross the boundary.
    """
    code = """
import contextlib
import importlib
import inspect
import io
import json
import sys
from pathlib import Path

def optional_module(name):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if not exc.name or not (exc.name == name or name.startswith(exc.name + '.')):
            raise
        return None

def main():
    values = dict(data_dir=Path(sys.argv[1]), revocation_dir=Path(sys.argv[2]) if sys.argv[2] else None, artifact_root=Path(sys.argv[3]) if sys.argv[3] else None, backup_dir=Path(sys.argv[4]) if sys.argv[4] else None, execute=True)
    module = optional_module('research_workbench.agent_storage.revocation_log')
    native = module is not None
    modules = [module] if native else [optional_module(name) for name in ('research_workbench.agent_storage', 'research_workbench.operations', 'research_workbench.archive_backup')]
    available = False
    for name in (('replay_revocations', 'recovery_ready') if sys.argv[5] == '1' else ('recovery_ready',)):
        if native:
            helper = getattr(module, name)
        else:
            # Legacy aliases may omit hooks only after the canonical module is absent.
            owner = next((item for item in modules if item is not None and name in vars(item)), None)
            if owner is None:
                continue
            helper = getattr(owner, name)
        if not callable(helper):
            raise TypeError('invalid recovery contract')
        available = True
        signature = inspect.signature(helper)
        arguments = {key: value for key, value in values.items() if key in signature.parameters}
        signature.bind(**arguments)
        result = helper(**arguments)
        if name == 'recovery_ready' or result is not None:
            if not isinstance(result, dict) or type(result.get('ready')) is not bool:
                return dict(ok=False, exit_code=8)
            if not result['ready'] or result.get('pending', 0) != 0:
                return dict(ok=False, exit_code=7)
    return dict(ok=True, available=available)

try:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        result = main()
except Exception as exc:
    name = type(exc).__name__
    status = 5 if name in {'RevocationIntegrityError', 'RevocationConflictError'} else 7 if name in {'RevocationReplayError', 'RecoveryRequiredError'} else 8
    result = dict(ok=False, exit_code=status)
print(json.dumps(result))
"""
    raw = target_command(
        args or SimpleNamespace(),
        [
            "-c",
            code,
            str(data),
            str(revocations) if revocations else "",
            str(artifacts) if artifacts else "",
            str(backup_dir) if backup_dir else "",
            "1" if replay else "0",
        ],
    )
    try:
        result = strict_json(raw)
        require(
            isinstance(result, dict) and type(result.get("ok")) is bool,
            "native_recovery_contract",
        )
    except (ValueError, Refused):
        raise Refused("native_recovery_contract", 8) from None
    if not result["ok"]:
        status = result.get("exit_code")
        raise Refused(
            "native_recovery_failed",
            status if type(status) is int and status in range(2, 9) else 8,
        )
    if not result.get("available"):
        for root in (data, revocations):
            if root is not None and any(
                item.name == "revocations.jsonl" for item in tree(root)
            ):
                raise Refused("native_revocation_support_required", 7)
    return {"native_recovery": "ready" if result.get("available") else "unavailable"}


@contextmanager
def step(receipt, name):
    record = {"name": name, "status": "running", "elapsed_ms": 0, "details": {}}
    receipt["steps"].append(record)
    start = time.monotonic()
    try:
        yield record["details"]
        record["status"] = "ok"
    except Exception:
        record["status"] = "failed"
        raise
    finally:
        record["elapsed_ms"] = round((time.monotonic() - start) * 1000)


def failure(exc):
    return str(exc) if isinstance(exc, Refused) else "operation_failed"


def emit(receipt, destination=None, *, immutable=False):
    if destination:
        write_json(path(destination), receipt, exclusive=immutable)
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["ok"] else receipt.get("exit_code", 1)


def command(argv, *, accepted=(0,)):
    # Never forward subprocess output, including errors/help containing config values.
    result = subprocess.run(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600, check=False
    )
    require(result.returncode in accepted, "subprocess_failed")
    return result.stdout


def service(args, action):
    if args.dry_run or args.skip_service_control:
        return {"service_control": "offline"}
    if getattr(args, "service_cmd", None):
        import shlex

        argv = shlex.split(args.service_cmd)
    else:
        argv = [
            "/root/workbench/supervisor-venv/bin/python",
            "-I",
            "-m",
            "supervisor.supervisorctl",
            "-c",
            "/root/workbench/config/inner-supervisord.conf",
        ]
    command(argv + [action, "workbenchapi"])
    if action == "stop":
        output = command(argv + ["status", "workbenchapi"], accepted=(0, 3)).split()
        require(
            len(output) >= 2 and output[1] in {b"STOPPED", b"EXITED"},
            "service_not_quiesced",
        )
    return {"service_control": action}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise Refused("http_redirect")


def probe(url):
    parsed = urlsplit(url)
    require(
        parsed.scheme in {"https", "http"}
        and parsed.hostname
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment
        and parsed.path in {"", "/", "/healthz", "/readyz"},
        "http_url_invalid",
    )
    base = f"{parsed.scheme}://{parsed.netloc}"
    statuses = []
    for endpoint in ("/healthz", "/readyz"):
        with build_opener(ProxyHandler({}), NoRedirect()).open(
            base + endpoint, timeout=10
        ) as response:
            require(response.status == 200, "http_unhealthy")
            statuses.append(response.status)
    return {"http_statuses": statuses}
