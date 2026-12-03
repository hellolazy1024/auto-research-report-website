"""Explicit offline local administrator management; secrets go only to a private file."""

import os
import secrets
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

from ..archive_contract import (
    ARCHIVE_MIGRATION_PENDING,
    EXPECTED_WEBSITE_TABLES,
    WORKSPACE_TABLES,
    require_archive_schema,
)
from ..local_admin import _AdminStore, _check_target
from ..operations import explicit_path, read_only_database
from ..runtime import InstanceLock, open_private_directory
from .passwords import (
    generate_local_password,
    hash_password,
    normalize_local_username,
    validate_local_username,
)
from .store import _has_member_authz


def add_commands(commands):
    local = commands.add_parser("local-admin")
    actions = local.add_subparsers(dest="local_action", required=True)
    for action in ("provision", "rotate-password", "disable"):
        command = actions.add_parser(action)
        source = command.add_mutually_exclusive_group(required=True)
        source.add_argument("--data-dir", type=Path)
        source.add_argument("--config", type=Path)
        command.add_argument("--username", required=True)
        command.add_argument("--revocation-dir", type=Path)
        if action != "disable":
            command.add_argument("--password-out", type=Path, required=True)
        if action == "provision":
            command.add_argument("--rotate", action="store_true")
            command.add_argument("--daily-limit", type=int, default=5)
            command.add_argument("--active-limit", type=int, default=1)


def _password_destination(value):
    raw = Path(value)
    if ".." in raw.parts:
        raise ValueError("password output requires an explicit dedicated absolute path")
    path = explicit_path(raw)
    parent = path.parent
    metadata = parent.stat()
    if not stat.S_ISDIR(metadata.st_mode) or (
        os.name == "posix"
        and (stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_uid != os.geteuid())
    ):
        raise ValueError("password output parent must be private and owned by the current user")
    if path.exists() and not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("password output must be a regular file")
    return path


@contextmanager
def _password_file(destination, password):
    """Pin the directory for private preparation and atomic publication."""
    path = _password_destination(destination)
    directory = open_private_directory(path.parent)
    temporary = None
    try:
        _check_target(directory, path.name)
        candidate = ".local-admin-" + secrets.token_hex(16) + ".tmp"
        descriptor = os.open(
            candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
        )
        temporary = candidate
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(password + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        yield
        _password_destination(path)
        current = open_private_directory(path.parent)
        try:
            pinned, named = os.fstat(directory), os.fstat(current)
            if (pinned.st_dev, pinned.st_ino) != (named.st_dev, named.st_ino):
                raise ValueError("password output parent changed")
        finally:
            os.close(current)
        _check_target(directory, path.name)
        os.replace(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        temporary = None
        os.fsync(directory)
    finally:
        if temporary is not None:
            os.unlink(temporary, dir_fd=directory)
        os.close(directory)


@contextmanager
def _store(data_dir, *, revocation_dir=None):
    directory = explicit_path(data_dir)
    for name in (ARCHIVE_MIGRATION_PENDING, "restore-pending.json"):
        marker = directory / name
        if marker.exists() or marker.is_symlink():
            raise ValueError("pending offline migration or restore")
    database = explicit_path(directory / "workbench.sqlite3")
    if database.exists():
        require_archive_schema(database, website=True)
        with read_only_database(database) as connection:
            tables = {
                r[0]
                for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            expected = EXPECTED_WEBSITE_TABLES
            if "wb_runtime_meta" in tables and "key" in {
                r[1] for r in connection.execute("PRAGMA table_info(wb_runtime_meta)")
            }:
                versions = connection.execute(
                    "SELECT value FROM wb_runtime_meta WHERE key='workbench_schema_version'"
                ).fetchall()
                if versions == [("4",)]:
                    from ..agent_storage.control_schema import EXPECTED_WEBSITE_V4_TABLES

                    expected = EXPECTED_WEBSITE_V4_TABLES
            actual = {name for name in tables if not name.startswith("sqlite_")}
            expected = expected - WORKSPACE_TABLES
            if actual & WORKSPACE_TABLES:
                expected |= WORKSPACE_TABLES
            if actual - expected or ("wb_agent_meta" in expected and actual != expected):
                raise ValueError("legacy or unknown database cannot be adopted")
    with ExitStack() as resources:
        directory_fd = open_private_directory(directory, create=True)
        resources.callback(os.close, directory_fd)
        metadata = os.fstat(directory_fd)
        if stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_uid != os.geteuid():
            raise ValueError("local administrator database directory must be private")
        resources.enter_context(InstanceLock(directory))
        database_fd = os.open(
            database.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd
        )
        resources.callback(os.close, database_fd)
        metadata = os.fstat(database_fd)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise ValueError("database must be a regular file with one link")
        os.fchmod(database_fd, 0o600)
        store = _AdminStore(database, directory_fd, (metadata.st_dev, metadata.st_ino))
        store.revocation_dir = revocation_dir
        store.initialize()
        yield store
        store.check_database()


def manage_local_admin(
    data_dir,
    username,
    *,
    action="provision",
    password_out=None,
    rotate=False,
    daily_limit=5,
    active_limit=1,
    revocation_dir=None,
):
    username = validate_local_username(username)
    username_norm = normalize_local_username(username)
    if action not in {"provision", "rotate-password", "disable"}:
        raise ValueError("invalid local administrator operation")
    if type(daily_limit) is not int or not 0 <= daily_limit <= 100000:
        raise ValueError("invalid daily limit")
    if type(active_limit) is not int or not 1 <= active_limit <= 100:
        raise ValueError("invalid active limit")
    destination = _password_destination(password_out) if action != "disable" else None
    directory = explicit_path(data_dir)
    if (
        destination
        and destination.parent == directory
        and destination.name
        in {
            "workbench.sqlite3",
            "workbench.sqlite3-wal",
            "workbench.sqlite3-shm",
            ARCHIVE_MIGRATION_PENDING,
            "restore-pending.json",
            ".workbench-initialized",
            ".instance.lock",
            "workbench.sqlite3-journal",
        }
    ):
        raise ValueError("password output conflicts with database state")
    with _store(directory, revocation_dir=revocation_dir) as store:
        # Offline admin uses the same enrolled authority and replay gate as online auth.
        with store.connection() as connection:
            from ..agent_storage.revocation_log import ensure_control_revocations_replayed

            ensure_control_revocations_replayed(
                directory, connection=connection, revocation_dir=revocation_dir
            )

        def change(encoded=None):
            with store.transaction() as connection:
                v4 = _has_member_authz(connection)
                epoch_update = ", authz_version=authz_version+1" if v4 else ""
                row = store._local_credential(connection, username_norm)
                if row and (row[1] is not None or row[3] != 1 or row[7] != "local"):
                    raise ValueError("existing credential is not a local administrator")
                if row is None and action != "provision":
                    raise ValueError("local administrator does not exist")
                if row and action == "provision" and not rotate:
                    raise ValueError("local administrator already exists")
                if (
                    row is None
                    and connection.execute(
                        "SELECT 1 FROM wb_auth_members WHERE github_login=? COLLATE NOCASE OR username=? COLLATE NOCASE",
                        (username, username),
                    ).fetchone()
                ):
                    raise ValueError("username is already occupied")
                now = store.clock()
                user_id = row[0] if row else str(uuid4())
                if action == "disable":
                    if (
                        row[4] == "active"
                        and connection.execute(
                            "SELECT count(*) FROM wb_auth_members WHERE is_admin=1 AND status='active'"
                        ).fetchone()[0]
                        <= 1
                    ):
                        raise ValueError("cannot disable the last active administrator")
                    connection.execute(
                        f"UPDATE wb_auth_members SET status='disabled'{epoch_update} WHERE user_id=?",
                        (user_id,),
                    )
                    connection.execute(
                        "UPDATE wb_auth_local_credentials SET disabled_at=?,updated_at=? WHERE user_id=?",
                        (now, now, user_id),
                    )
                    event, reason = "local_admin.disable", "disabled"
                elif row:
                    connection.execute(
                        "UPDATE wb_auth_local_credentials SET password_hash=?,updated_at=?,password_rotated_at=?,disabled_at=NULL,failed_attempts=0,locked_until=NULL WHERE user_id=?",
                        (encoded, now, now, user_id),
                    )
                    connection.execute(
                        f"UPDATE wb_auth_members SET status='active'{epoch_update} WHERE user_id=?",
                        (user_id,),
                    )
                    event, reason = "local_admin.rotate_password", "password_rotated"
                else:
                    connection.execute(
                        "INSERT INTO wb_auth_members(user_id,github_id,github_login,username,display_name,is_admin,status,daily_generation_limit,active_job_limit,created_at,last_login_at,auth_provider"
                        + (",role,authz_version" if v4 else "")
                        + ") VALUES(?,NULL,'',?,?,1,'active',?,?,?,NULL,'local'"
                        + (",'admin',1" if v4 else "")
                        + ")",
                        (user_id, username, username, daily_limit, active_limit, now),
                    )
                    connection.execute(
                        "INSERT INTO wb_auth_local_credentials VALUES(?,?,?,?,?,?,?,NULL,0,NULL)",
                        (user_id, username, username_norm, encoded, now, now, now),
                    )
                    event, reason = "local_admin.provision", None
                if reason:
                    connection.execute(
                        "UPDATE wb_auth_sessions SET revoked_at=?,revoke_reason=? WHERE user_id=? AND revoked_at IS NULL",
                        (now, reason, user_id),
                    )
                store._audit(connection, None, event, user_id)
                store.check_database(connection)
                if v4 and row:
                    from ..agent_storage.revocation_log import record_member_authz

                    record_member_authz(
                        connection, directory, user_id, revocation_dir=revocation_dir
                    )
                return {
                    "operation": event.replace("_", "-", 1).replace(
                        "rotate_password", "rotate-password"
                    ),
                    "username": row[8] if row else username,
                    "userId": user_id,
                    "authKind": "local",
                    "isAdmin": True,
                    "status": "disabled" if action == "disable" else "active",
                    "rotated": bool(row) and action != "disable",
                }

        if action == "disable":
            return change()
        password = generate_local_password()
        encoded = hash_password(password)
        with _password_file(destination, password):
            receipt = change(encoded)
            store.check_database()
        return {**receipt, "passwordOut": str(destination), "passwordOutMode": "0600"}


def run_command(args):
    if args.config:
        from ..config import WorkbenchConfig
        from ..runner import load_configuration

        config_path = explicit_path(args.config, exists=True)
        config = WorkbenchConfig.from_env(load_configuration(config_path))
        data_dir = config.data_dir
        if args.local_action != "disable" and explicit_path(args.password_out) == config_path:
            raise ValueError("password output conflicts with configuration")
    else:
        data_dir = args.data_dir
    revocation_dir = getattr(args, "revocation_dir", None)
    if revocation_dir is None and args.config and config.revocation_dir != data_dir / "revocations":
        revocation_dir = config.revocation_dir
    # An unspecified conventional root must defer to an enrolled layout binding.
    return manage_local_admin(
        data_dir,
        args.username,
        action=args.local_action,
        password_out=getattr(args, "password_out", None),
        rotate=getattr(args, "rotate", False),
        daily_limit=getattr(args, "daily_limit", 5),
        active_limit=getattr(args, "active_limit", 1),
        revocation_dir=revocation_dir,
    )
