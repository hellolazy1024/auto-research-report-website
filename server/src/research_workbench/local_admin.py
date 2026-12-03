"""Offline local administrator provisioning; plaintext is written only to a private file."""

import argparse
import json
import os
import secrets
import sqlite3
import stat
import string
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

from .auth import AuthStore
from .auth.passwords import display_name, hash_password, validate_username
from .auth.store import _has_member_authz
from .runtime import InstanceLock, open_private_directory


def generate_password():
    groups = (
        string.ascii_uppercase,
        string.ascii_lowercase,
        string.digits,
        "!@#$%^&*()-_=+[]{}:,.?",
    )
    values = [secrets.choice(group) for group in groups]
    alphabet = "".join(groups)
    values.extend(secrets.choice(alphabet) for _ in range(32 - len(values)))
    for index in range(len(values) - 1, 0, -1):
        other = secrets.randbelow(index + 1)
        values[index], values[other] = values[other], values[index]
    return "".join(values)


def _path(value):
    path = Path(value or "")
    if not path.is_absolute() or path == Path(path.anchor) or ".." in path.parts:
        raise ValueError("an absolute file path is required")
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("symbolic links are not allowed")
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError("a regular file is required")
    return path


def _parent_fd(path):
    return open_private_directory(path.parent)


class _AdminStore(AuthStore):
    """Check every SQLite reopen against the database inode held by bootstrap."""

    def __init__(self, database, directory, expected_inode):
        super().__init__(database)
        self.directory = directory
        self.expected_inode = expected_inode

    def check_database(self, connection=None):
        metadata = os.stat(self.database_path.name, dir_fd=self.directory, follow_symlinks=False)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or (metadata.st_dev, metadata.st_ino) != self.expected_inode
        ):
            raise ValueError("database inode changed")
        # SQLite opens by absolute path. Verify that its parent still names the
        # pinned directory, including rechecking all ancestor permissions/links.
        current = _parent_fd(self.database_path)
        try:
            pinned, named = os.fstat(self.directory), os.fstat(current)
            if (pinned.st_dev, pinned.st_ino) != (named.st_dev, named.st_ino):
                raise ValueError("database directory changed")
        finally:
            os.close(current)
        if connection is not None:
            main = [
                row[2] for row in connection.execute("PRAGMA database_list") if row[1] == "main"
            ]
            if main != [str(self.database_path)]:
                raise ValueError("SQLite database path changed")

    @contextmanager
    def connection(self):
        self.check_database()
        with super().connection() as connection:
            self.check_database(connection)
            yield connection
            self.check_database(connection)


def _check_target(directory, name):
    try:
        metadata = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise ValueError("password destination must be a regular file")


def bootstrap(
    *,
    database,
    password_file,
    username="IntelliStream",
    rotate=False,
    display=None,
    daily_limit=5,
    active_limit=1,
    revocation_dir=None,
):
    validate_username(username)
    effective_name = display_name(display, username)
    if type(daily_limit) is not int or not 0 <= daily_limit <= 100000:
        raise ValueError("invalid daily limit")
    if type(active_limit) is not int or not 1 <= active_limit <= 100:
        raise ValueError("invalid active limit")
    database, target = _path(database), _path(password_file)
    if target in {
        database,
        Path(str(database) + "-wal"),
        Path(str(database) + "-shm"),
        Path(str(database) + "-journal"),
        database.parent / ".instance.lock",
    }:
        raise ValueError("password destination must be separate from database state")
    _path(database.parent / ".instance.lock")
    directory = _parent_fd(target)
    temporary = None
    try:
        _check_target(directory, target.name)
        with ExitStack() as resources:
            db_dir_fd = _parent_fd(database)
            resources.callback(os.close, db_dir_fd)
            resources.enter_context(InstanceLock(database.parent))
            db_fd = os.open(
                database.name,
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
                0o600,
                dir_fd=db_dir_fd,
            )
            # Keep the inode alive through initialization, commit and publication.
            resources.callback(os.close, db_fd)
            metadata = os.fstat(db_fd)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise ValueError("database must be a regular file")
            os.fchmod(db_fd, 0o600)
            store = _AdminStore(database, db_dir_fd, (metadata.st_dev, metadata.st_ino))
            store.revocation_dir = revocation_dir
            store.check_database()
            store.initialize()
            with store.transaction() as connection:
                store.check_database(connection)
                v4 = _has_member_authz(connection)
                # Existing local credentials identify the administrator even if a
                # same-named GitHub member was admitted after local provisioning.
                existing = connection.execute(
                    "SELECT m.user_id,m.auth_provider,m.is_admin "
                    "FROM wb_auth_local_credentials c JOIN wb_auth_members m USING(user_id) "
                    "WHERE c.username_norm=?",
                    (username.strip().casefold(),),
                ).fetchone()
                if existing:
                    if existing[1:] != ("local", 1):
                        raise ValueError("username is not an existing local administrator")
                    user_id = existing[0]
                    if not rotate:
                        store.check_database(connection)
                        return {
                            "status": "exists",
                            "user_id": user_id,
                            "username": username,
                            "rotated": False,
                        }
                else:
                    if connection.execute(
                        "SELECT 1 FROM wb_auth_members "
                        "WHERE username=? COLLATE NOCASE OR github_login=? COLLATE NOCASE",
                        (username, username),
                    ).fetchone():
                        raise ValueError("username is already occupied")
                    user_id = str(uuid4())
                password = generate_password()
                encoded = hash_password(password)
                candidate = ".local-admin-" + secrets.token_hex(16) + ".tmp"
                descriptor = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=directory,
                )
                temporary = candidate
                with os.fdopen(descriptor, "wb") as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    stream.write((password + "\n").encode("ascii"))
                    stream.flush()
                    os.fsync(stream.fileno())
                now = store.clock()
                revoked = 0
                if existing:
                    connection.execute(
                        "UPDATE wb_auth_local_credentials SET password_hash=?,updated_at=?,password_rotated_at=?,"
                        "failed_attempts=0,locked_until=NULL WHERE user_id=?",
                        (encoded, now, now, user_id),
                    )
                    revoked = connection.execute(
                        "UPDATE wb_auth_sessions SET revoked_at=?,revoke_reason='password_rotated' "
                        "WHERE user_id=? AND revoked_at IS NULL",
                        (now, user_id),
                    ).rowcount
                    if v4:
                        connection.execute(
                            "UPDATE wb_auth_members SET authz_version=authz_version+1 WHERE user_id=?",
                            (user_id,),
                        )
                    action = "local_admin.rotate_password"
                else:
                    connection.execute(
                        "INSERT INTO wb_auth_members "
                        "(user_id,auth_provider,github_id,github_login,username,display_name,is_admin,status,"
                        "daily_generation_limit,active_job_limit,created_at,last_login_at"
                        + (",role,authz_version" if v4 else "")
                        + ") VALUES (?,'local',NULL,'',?,?,1,'active',?,?,?,NULL"
                        + (",'admin',1" if v4 else "")
                        + ")",
                        (user_id, username, effective_name, daily_limit, active_limit, now),
                    )
                    connection.execute(
                        "INSERT INTO wb_auth_local_credentials VALUES (?,?,?,?,?,?,?,NULL,0,NULL)",
                        (user_id, username, username.strip().casefold(), encoded, now, now, now),
                    )
                    action = "local_admin.bootstrap"
                store._audit(connection, None, action, user_id)
                store.check_database(connection)
                if v4 and existing:
                    store._record_authz(connection, user_id)
            # The credential is durable before publishing its only plaintext copy.
            store.check_database()
            _check_target(directory, target.name)
            os.replace(temporary, target.name, src_dir_fd=directory, dst_dir_fd=directory)
            temporary = None
            os.fsync(directory)
            if (
                stat.S_IMODE(os.stat(target.name, dir_fd=directory, follow_symlinks=False).st_mode)
                != 0o600
            ):
                raise ValueError("password file permissions are invalid")
            return {
                "status": "rotated" if existing else "created",
                "user_id": user_id,
                "username": username,
                "rotated": bool(existing),
                "revoked_sessions": revoked,
            }
    finally:
        if temporary is not None:
            os.unlink(temporary, dir_fd=directory)
        os.close(directory)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("bootstrap")
    command.add_argument("--username", required=True)
    command.add_argument("--password-file", required=True)
    command.add_argument("--database")
    command.add_argument("--rotate", action="store_true")
    command.add_argument("--revocation-dir", type=Path)
    command.add_argument("--display-name")
    command.add_argument("--daily-limit", type=int, default=5)
    command.add_argument("--active-limit", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        database = args.database
        if database is None:
            data_dir = os.environ.get("WORKBENCH_DATA_DIR", "")
            if not data_dir or not Path(data_dir).is_absolute():
                raise ValueError("WORKBENCH_DATA_DIR must be an absolute directory")
            database = Path(data_dir) / "workbench.sqlite3"
        result = bootstrap(
            database=database,
            password_file=args.password_file,
            username=args.username,
            rotate=args.rotate,
            display=args.display_name,
            daily_limit=args.daily_limit,
            active_limit=args.active_limit,
            revocation_dir=args.revocation_dir,
        )
    except (ValueError, OSError, sqlite3.Error, RuntimeError):
        # Do not print exception arguments, credential material, or a traceback.
        print(
            json.dumps(
                {
                    "status": "error",
                    "message": "本地管理员操作失败，请检查路径、账号资格和数据库状态。",
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
