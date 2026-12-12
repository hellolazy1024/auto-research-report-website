"""Offline v4 recovery, private filesystem operations, and portable manifests.

Live SQLite files are never opened for a rehearsal. Under the instance fence we
copy the complete main/WAL set, check that the source stayed stable, and use the
SQLite backup API on that isolated set. In particular, immutable=1 is not safe
for a database with committed WAL pages.
"""

import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from contextlib import ExitStack, closing, contextmanager
from functools import wraps
from pathlib import Path, PurePosixPath
from typing import Any, Literal, TypedDict
from uuid import UUID, uuid4

from ..runtime import InstanceLock
from . import revocation_log as revocations
from .control_schema import ControlSchemaError, _open_control, verify_control_plane_v4

Pathish = str | os.PathLike[str]
Operation = Literal["migrate-v4", "backup-v4", "restore-v4", "verify-v4"]
SIDECARS = ("-wal", "-shm", "-journal")
CHECKS = (
    "control_schema",
    "private_schemas",
    "sqlite_integrity",
    "foreign_keys",
    "fts",
    "cold_files",
    "artifacts",
    "revocations",
    "permissions",
)
FILE_KINDS = {
    "control_db",
    "private_db",
    "cold_archive",
    "local_file_original",
    "report_artifact",
    "revocation_log",
    "revocation_head",
    "legacy_journal",
    "deployment_metadata",
}
RESULT_KEYS = {
    "migrate-v4": {
        "baseline_table_count",
        "table_count",
        "upgraded",
        "versions",
        "sessions_total",
        "sessions_invalidated",
        "session_epochs_reset",
        "quota_seed",
        "revocations_initialized",
        "candidate_ready",
    },
    "backup-v4": {
        "manifest",
        "manifest_sha256",
        "source_commit",
        "owners",
        "files",
        "bytes",
        "versions",
        "revocation_cursors",
        "candidate_ready",
    },
    "restore-v4": {
        "manifest_sha256",
        "owners",
        "files",
        "bytes",
        "versions",
        "revocations_merged",
        "replay",
        "sessions_invalidated",
        "credential_policy",
        "generation_blocked",
        "candidate_ready",
    },
    "verify-v4": {"versions", "owners", "checks", "replay", "recovery", "candidate_ready"},
}


class OperationReceipt(TypedDict):
    schema_version: Literal[1]
    operation: Operation
    ok: bool
    dry_run: bool
    changed: bool
    code: str
    recovery_ready: bool
    result: dict[str, Any]


class OperationError(ValueError):
    """A content-free, stable public error and its frozen process exit status."""

    def __init__(self, code: str, exit_code: int):
        if not re.fullmatch(r"[a-z][a-z0-9_]*", code) or exit_code not in range(2, 9):
            raise ValueError("invalid operation error")
        self.code, self.exit_code = code, exit_code
        super().__init__(code)


def canonical_json(value) -> bytes:
    return (
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
        + "\n"
    ).encode("utf-8")


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise OperationError("invalid_json", 2)
            result[key] = value
        return result

    def constant(_):
        raise OperationError("invalid_json", 2)

    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (UnicodeError, ValueError, RecursionError):
        raise OperationError("invalid_json", 2) from None


def receipt(operation, *, dry_run=False, changed=False, ready=False, result=None, error=None):
    result = {} if result is None else result
    if error is None and set(result) != RESULT_KEYS[operation]:
        raise OperationError("receipt_invalid", 2)
    value = OperationReceipt(
        schema_version=1,
        operation=operation,
        ok=error is None,
        dry_run=bool(dry_run),
        changed=bool(changed) and not dry_run,
        code="ok" if error is None else error.code,
        recovery_ready=bool(ready),
        result=result if error is None else {},
    )
    canonical_json(value)
    return value


def operation_error(exc):
    if isinstance(exc, OperationError):
        return exc
    if isinstance(exc, revocations.RevocationError):
        code = exc.code
        if isinstance(exc, revocations.RecoveryRequiredError) and code != "schema_invalid":
            return OperationError(code, 7)
        status = {
            "unsafe_path": 3,
            "checkpoint_mismatch": 5,
            "schema_invalid": 4,
            "replay_failed": 7,
            "recovery_pending": 7,
            "revocation_missing": 7,
        }.get(code, 5)
        return OperationError(code, status)
    if isinstance(exc, ControlSchemaError):
        cause = exc.__cause__
        if isinstance(cause, sqlite3.Error):
            return operation_error(cause)
        return OperationError("schema_invalid", 4)
    if isinstance(exc, sqlite3.Error):
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return OperationError("writer_not_quiescent", 6)
        if code in (sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_NOMEM):
            return OperationError("io_error", 8)
        return OperationError("schema_invalid", 4)
    if isinstance(exc, OSError):
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EACCES, errno.EPERM):
            return OperationError("unsafe_path", 3)
        if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
            return OperationError("lock_unavailable", 6)
        return OperationError("io_error", 8)
    if isinstance(exc, (ValueError, TypeError)):
        return OperationError("invalid_arguments", 2)
    return OperationError("resource_failure", 8)


def operation_boundary(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (
            ValueError,
            TypeError,
            OSError,
            sqlite3.Error,
            RuntimeError,
            MemoryError,
            RecursionError,
        ) as exc:
            raise operation_error(exc) from None

    return wrapped


def validate_hex(value, length, *, optional=False):
    if optional and value is None:
        return
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{%d}" % length, value):
        raise OperationError("invalid_arguments", 2)


def owner_id(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def safe_path(value) -> Path:
    try:
        path = Path(value)
    except (ValueError, TypeError):
        raise OperationError("unsafe_path", 3) from None
    if (
        not path.is_absolute()
        or path == Path(path.anchor)
        or ".." in path.parts
        or "\0" in str(path)
    ):
        raise OperationError("unsafe_path", 3)
    # Pin and inspect every existing component, including ancestors of new paths.
    with directory(path.parent, private=False, missing=True, traverse=True):
        pass
    if path.is_symlink():
        raise OperationError("unsafe_path", 3)
    return path


def _fsync_dir(fd, *, is_opath=False):
    # O_PATH pins traversal, but cannot be fsynced. Reopen the pinned inode only
    # when a new entry needs durability; existing execute-only ancestors need no read access.
    if is_opath or hasattr(os, "O_PATH"):
        sync_fd = os.open(
            ".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd
        )
        try:
            os.fsync(sync_fd)
        finally:
            os.close(sync_fd)
    else:
        os.fsync(fd)


@contextmanager
def directory(path, *, create=False, private=True, missing=False, traverse=False):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise OperationError("unsafe_path", 3)
    ancestor_flags = (
        getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    )
    leaf_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(path.anchor, ancestor_flags if len(path.parts) > 1 or traverse else leaf_flags)
    try:
        for index, component in enumerate(path.parts[1:]):
            info = os.fstat(fd)
            if info.st_mode & 0o022 and not (info.st_mode & stat.S_ISVTX and info.st_uid == 0):
                raise OperationError("unsafe_path", 3)
            open_flags = (
                leaf_flags if index == len(path.parts) - 2 and not traverse else ancestor_flags
            )
            try:
                child = os.open(component, open_flags, dir_fd=fd)
            except FileNotFoundError:
                if create:
                    try:
                        os.mkdir(component, 0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                    else:
                        _fsync_dir(fd)
                    child = os.open(component, open_flags, dir_fd=fd)
                elif missing:
                    yield None
                    return
                else:
                    raise
            os.close(fd)
            fd = child
        if private and stat.S_IMODE(os.fstat(fd).st_mode) != 0o700:
            raise OperationError("permissions_invalid", 3)
        yield fd
    finally:
        os.close(fd)


def file_info(info, *, private=True):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OperationError("unsafe_path", 3)
    if (private and stat.S_IMODE(info.st_mode) != 0o600) or info.st_mode & 0o022:
        raise OperationError("permissions_invalid", 3)
    return info


@contextmanager
def private_file(path, flags=os.O_RDONLY, *, private=True):
    path = safe_path(path)
    with directory(path.parent, private=private, traverse=True) as parent:
        fd = os.open(
            path.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600, dir_fd=parent
        )
        try:
            file_info(os.fstat(fd), private=private)
            yield fd
        finally:
            os.close(fd)


def read_bytes(path, *, limit=16 * 1024 * 1024, private=True):
    with private_file(path, private=private) as fd, os.fdopen(os.dup(fd), "rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise OperationError("resource_limit", 8)
    return raw


def digest_file(path):
    with private_file(path) as fd, os.fdopen(os.dup(fd), "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_bytes(path, raw, *, replace=False):
    path = safe_path(path)
    with directory(path.parent, create=True) as parent:
        if replace:
            try:
                file_info(os.stat(path.name, dir_fd=parent, follow_symlinks=False))
            except FileNotFoundError:
                pass
        name = ".v4-" + uuid4().hex if replace else path.name
        fd = os.open(
            name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=parent,
        )
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            if replace:
                os.replace(name, path.name, src_dir_fd=parent, dst_dir_fd=parent)
            os.fsync(parent)
        except BaseException:
            os.unlink(name, dir_fd=parent)
            raise


def write_json(path, value, *, replace=False):
    write_bytes(path, canonical_json(value), replace=replace)


def unlink_file(path):
    with directory(path.parent) as parent:
        file_info(os.stat(path.name, dir_fd=parent, follow_symlinks=False))
        os.unlink(path.name, dir_fd=parent)
        os.fsync(parent)


def _descriptor_digest(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    digest, size = hashlib.sha256(), 0
    while block := os.read(fd, 65536):
        size += len(block)
        digest.update(block)
    return size, digest.hexdigest()


def copy_file(source, target, *, expected_size=None, expected_sha256=None):
    # Both parents are pinned component by component with O_DIRECTORY|O_NOFOLLOW.
    with private_file(source) as original, directory(target.parent, create=True) as parent:
        fd = os.open(
            target.name,
            os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=parent,
        )
        try:
            digest, size = hashlib.sha256(), 0
            while block := os.read(original, 65536):
                size += len(block)
                if expected_size is not None and size > expected_size:
                    raise OperationError("file_checksum", 5)
                pending = memoryview(block)
                while pending:
                    written = os.write(fd, pending)
                    if written <= 0:
                        raise OSError("copy failed")
                    digest.update(pending[:written])
                    pending = pending[written:]
            os.fsync(fd)
            info = file_info(os.fstat(fd))
            copied = (size, digest.hexdigest())
            if (
                info.st_size != size
                or _descriptor_digest(fd) != copied
                or expected_size is not None
                and size != expected_size
                or expected_sha256 is not None
                and copied[1] != expected_sha256
            ):
                raise OperationError("file_checksum", 5)
            named = file_info(os.stat(target.name, dir_fd=parent, follow_symlinks=False))
            if (named.st_dev, named.st_ino) != (info.st_dev, info.st_ino):
                raise OperationError("file_checksum", 5)
        finally:
            os.close(fd)
        os.fsync(parent)


def append_file(source, target):
    """Append a validated legacy journal to a private staging file and fsync it."""
    with private_file(source) as original, private_file(target, os.O_WRONLY | os.O_APPEND) as dest:
        with os.fdopen(os.dup(original), "rb") as stream, os.fdopen(os.dup(dest), "ab") as output:
            shutil.copyfileobj(stream, output, length=65536)
            output.flush()
            os.fsync(output.fileno())


def tree_files(root):
    """Validate even unreferenced entries; never follow directory or file links."""
    root = safe_path(root)
    files = []

    def visit(path):
        with directory(path) as parent:
            for name in sorted(os.listdir(parent)):
                info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    visit(path / name)
                else:
                    file_info(info)
                    files.append(path / name)

    visit(root)
    return files


def fingerprint(root, *, ignore_operation_locks=False):
    from ..archive_contract import ARTIFACT_LOCK

    operation_locks = {".instance.lock", ".storage-v4.lock", ".cold-operations.lock", ARTIFACT_LOCK}
    result = {
        str(path.relative_to(root)): (path.stat().st_size, digest_file(path))
        for path in tree_files(root)
        if not ignore_operation_locks or path.name not in operation_locks
    }
    # Owner inventory includes meaningful empty directories, not only databases.
    for parent, names, _ in os.walk(root, followlinks=False):
        for name in names:
            result[str((Path(parent) / name).relative_to(root)) + "/"] = (0o700, "directory")
    return result


def copy_tree(source, target):
    with directory(target, create=True):
        pass
    for path in tree_files(source):
        copy_file(path, target / path.relative_to(source))
    # Empty owner/log directories are meaningful, too.
    for parent, names, _ in os.walk(source, followlinks=False):
        for name in names:
            with directory(target / (Path(parent) / name).relative_to(source), create=True):
                pass


def fsync_tree(root):
    for path in tree_files(root):
        with private_file(path) as fd:
            os.fsync(fd)
    for parent, _, _ in os.walk(root, topdown=False):
        with directory(parent) as fd:
            os.fsync(fd)


def owners(data):
    root = data / "private-agents"
    if not root.exists():
        return []
    with directory(root) as fd:
        result = sorted(os.listdir(fd))
    for owner in result:
        if not owner_id(owner):
            raise OperationError("unsafe_owner", 3)
        with directory(root / owner):
            pass
    return result


def databases(data):
    result = [(None, data / "workbench.sqlite3")]
    for owner in owners(data):
        path = data / "private-agents" / owner / "agent_kb.sqlite3"
        if path.exists():
            result.append((owner, path))
    for _, path in result:
        with directory(path.parent) as fd:
            file_info(os.stat(path.name, dir_fd=fd, follow_symlinks=False))
    return result


_LOCK_PROBE = r"""
import ctypes, fcntl, json, os, stat, sys
class Lock(ctypes.Structure):
    _fields_ = [("type", ctypes.c_short), ("whence", ctypes.c_short),
                ("start", ctypes.c_longlong), ("length", ctypes.c_longlong),
                ("pid", ctypes.c_int)]
def probe(path, identity, checks):
    parts = path.split("/")
    flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    directory = os.open("/", flags)
    try:
        for name in parts[1:-1]:
            child = os.open(name, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600
                or [info.st_dev, info.st_ino] != identity):
                return 3
            for kind, start, length in checks:
                request = Lock(kind, os.SEEK_SET, start, length, 0)
                answer = Lock.from_buffer_copy(fcntl.fcntl(fd, fcntl.F_GETLK, bytes(request)))
                if answer.type != fcntl.F_UNLCK:
                    return 6
        finally:
            os.close(fd)
    finally:
        os.close(directory)
    return 0
try:
    result = 0
    for path, identity, checks in json.load(sys.stdin):
        result = probe(path, identity, checks)
        if result:
            break
    print(result)
except (OSError, ValueError):
    print(8)
"""


def _assert_no_writers(data):
    """Query SQLite record locks from a short-lived, separate process.

    F_GETLK in this process ignores our own SQLite locks, and opening/closing
    another DB fd would release them. /proc/locks also reports backing-device
    IDs on overlay mounts. A child query catches both local and remote callers,
    leaves DB/WAL/SHM bytes unchanged, and cannot release a parent's locks.
    """
    probes = []
    for _, path in databases(data):
        shm = path.with_name(path.name + "-shm")
        checks = [(fcntl.F_RDLCK, 0, 0)]
        if not shm.exists():
            checks.append((fcntl.F_WRLCK, 1073741826, 510))
        for source, ranges in (
            (path, checks),
            (shm, [(fcntl.F_RDLCK, 120, 3), (fcntl.F_WRLCK, 123, 5)]),
        ):
            if source == shm and not source.exists():
                continue
            info = file_info(source.stat(follow_symlinks=False))
            probes.append((str(source), (info.st_dev, info.st_ino), ranges))
    try:
        process = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", _LOCK_PROBE],
            input=canonical_json(probes),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise OperationError("writer_not_quiescent", 6) from None
    if process.returncode or process.stdout not in {b"0\n", b"3\n", b"6\n"}:
        raise OperationError("lock_probe_failed", 8)
    if process.stdout == b"3\n":
        raise OperationError("unsafe_path", 3)
    if process.stdout == b"6\n":
        raise OperationError("writer_not_quiescent", 6)


@contextmanager
def lock_file(path):
    created = False
    with directory(path.parent) as parent:
        try:
            fd = os.open(
                path.name,
                os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=parent,
            )
            created = True
        except FileExistsError:
            fd = os.open(
                path.name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent
            )
        try:
            file_info(os.fstat(fd))
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise OperationError("lock_unavailable", 6) from None
            try:
                yield
            finally:
                # Remove only our own transient lock, while still holding it.
                if created:
                    os.unlink(path.name, dir_fd=parent)
                    os.fsync(parent)
        finally:
            os.close(fd)


@contextmanager
def offline_fence(data, *, has_database=True):
    data = safe_path(data)
    with directory(data):
        pass
    lock_path = data / ".instance.lock"
    existed = lock_path.exists()
    if existed:
        with directory(data) as fd:
            file_info(os.stat(lock_path.name, dir_fd=fd, follow_symlinks=False))
    lock = InstanceLock(data)
    acquired = False
    try:
        try:
            lock.__enter__()
            acquired = True
        except RuntimeError:
            raise OperationError("lock_unavailable", 6) from None
        with lock_file(data / ".storage-v4.lock"):
            if has_database:
                _assert_no_writers(data)
            yield
    finally:
        try:
            if acquired and not existed and lock_path.exists():
                unlink_file(lock_path)
        finally:
            lock.__exit__(None, None, None)


@contextmanager
def authority_fence(root):
    # Match revocation_log._authority_lock on the authority root inode, including
    # when its parent grants the service only execute permission.
    with directory(root) as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise OperationError("lock_unavailable", 6) from None
        yield


@contextmanager
def publication_fences(data, layout):
    from ..archive_contract import ARTIFACT_LOCK

    with ExitStack() as stack:
        if layout["revocation_dir"].exists():
            stack.enter_context(authority_fence(layout["revocation_dir"]))
        if layout["artifact_root"].exists():
            stack.enter_context(lock_file(layout["artifact_root"] / ARTIFACT_LOCK))
        for owner in owners(data):
            stack.enter_context(
                lock_file(data / "private-agents" / owner / ".cold-operations.lock")
            )
        yield


def online_backup(source, target):
    """The source is a fenced scratch image, including its own copied WAL."""
    write_bytes(target, b"")
    with _open_control(source) as src, closing(sqlite3.connect(target)) as dst:
        # Bound lock retries; a frozen scratch database cannot legitimately be busy.
        def progress(status, _remaining, _total):
            if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise OperationError("writer_not_quiescent", 6)

        src.backup(dst, pages=256, progress=progress, sleep=0)
        dst.execute("PRAGMA journal_mode=DELETE")
        if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise OperationError("sqlite_integrity", 4)
    with private_file(target) as fd:
        os.fsync(fd)


def rebind(data, revocation_root, artifact_root, deployment_id):
    write_json(
        data / "recovery-layout.json",
        dict(
            schema_version=1,
            deployment_id=deployment_id,
            revocation_dir=str(revocation_root),
            artifact_root=str(artifact_root),
        ),
        replace=True,
    )


@contextmanager
def isolated_snapshot(
    data, *, revocation_dir=None, artifact_root=None, ignore_pending=False, check_unchanged=True
):
    """Capture bytes first; all SQLite work and any layout relocation is isolated."""
    data = safe_path(data)
    layout = resolve_layout(data, revocation_dir=revocation_dir, artifact_root=artifact_root)
    roots = [data]
    for path in (layout["revocation_dir"], layout["artifact_root"]):
        if path.exists() and not path.is_relative_to(data):
            if any(path.is_relative_to(root) or root.is_relative_to(path) for root in roots):
                raise OperationError("unsafe_path", 3)
            roots.append(path)
    before = {path: fingerprint(path, ignore_operation_locks=True) for path in roots}
    with tempfile.TemporaryDirectory(prefix="workbench-v4-") as temporary:
        base = Path(temporary)
        candidate = base / "data"
        copy_tree(data, candidate)
        relocated = []
        for name, path in (
            ("revocations", layout["revocation_dir"]),
            ("artifacts", layout["artifact_root"]),
        ):
            if path.is_relative_to(data):
                target = candidate / path.relative_to(data)
            else:
                target = base / name
                if path.exists():
                    copy_tree(path, target)
            relocated.append(target)
        if any(fingerprint(path, ignore_operation_locks=True) != before[path] for path in roots):
            raise OperationError("writer_not_quiescent", 6)
        # The copied main and WAL are a pair from the same fenced source. Rebuild
        # only the copied SHM, then flatten through SQLite's online backup API.
        for _, path in databases(candidate):
            shm = path.with_name(path.name + "-shm")
            if shm.exists():
                unlink_file(shm)
            flat = path.with_name(".snapshot-" + uuid4().hex + ".sqlite3")
            online_backup(path, flat)
            for suffix in SIDECARS:
                sidecar = path.with_name(path.name + suffix)
                if sidecar.exists():
                    unlink_file(sidecar)
            with directory(path.parent) as fd:
                os.replace(flat.name, path.name, src_dir_fd=fd, dst_dir_fd=fd)
                os.fsync(fd)
        if layout["enrolled"]:
            rebind(candidate, *relocated, layout["deployment_id"])
        if ignore_pending and (candidate / "restore-pending.json").exists():
            unlink_file(candidate / "restore-pending.json")
        try:
            yield candidate, relocated[0], relocated[1]
        finally:
            if check_unchanged and any(
                fingerprint(path, ignore_operation_locks=True) != before[path] for path in roots
            ):
                raise OperationError("writer_not_quiescent", 6)


def resolve_layout(data, *, revocation_dir=None, artifact_root=None):
    try:
        layout = revocations.resolve_recovery_layout(
            data, revocation_dir=revocation_dir, artifact_root=artifact_root
        )
    except revocations.RevocationIntegrityError as exc:
        if exc.code == "checkpoint_mismatch":
            raise OperationError("deployment_mismatch", 3) from None
        raise
    logs, artifacts = safe_path(layout["revocation_dir"]), safe_path(layout["artifact_root"])
    if (
        Path(data).is_relative_to(logs)
        or Path(data).is_relative_to(artifacts)
        or logs.is_relative_to(artifacts)
        or artifacts.is_relative_to(logs)
    ):
        raise OperationError("unsafe_path", 3)
    return layout


def version_inventory(data):
    with _open_control(data / "workbench.sqlite3", readonly=True) as db:
        value = dict(
            workbench=db.execute(
                "SELECT value FROM wb_runtime_meta WHERE key='workbench_schema_version'"
            ).fetchone()[0],
            auth=db.execute("SELECT version FROM wb_auth_schema").fetchone()[0],
            research=db.execute("SELECT version FROM wb_research_meta").fetchone()[0],
            workspace=db.execute("SELECT version FROM wb_workspace_meta").fetchone()[0],
            user_version=db.execute("PRAGMA user_version").fetchone()[0],
            private_kb={},
        )
    for owner, path in databases(data)[1:]:
        with _open_control(path, readonly=True) as db:
            row = db.execute(
                "SELECT owner_user_id,schema_version FROM agent_kb_meta WHERE singleton=1"
            ).fetchone()
            if row != (owner, 1):
                raise OperationError("private_schema_invalid", 4)
            value["private_kb"][owner] = row[1]
    return value


def relative_path(value):
    if not isinstance(value, str) or not value or "\\" in value or "\0" in value:
        raise OperationError("unsafe_path", 3)
    path = PurePosixPath(value)
    if path.is_absolute() or str(path) != value or any(p in (".", "..") for p in path.parts):
        raise OperationError("unsafe_path", 3)
    if value.endswith(SIDECARS):
        raise OperationError("sqlite_sidecar", 3)
    return path


def referenced_files(data, artifacts):
    from .cold_retention import _COLD_KEY

    result = []
    for owner, path in databases(data)[1:]:
        with _open_control(path, readonly=True) as db:
            for key, digest in db.execute(
                "SELECT cold_storage_key,cold_sha256 FROM agent_sessions WHERE cold_storage_key IS NOT NULL"
            ):
                if not isinstance(key, str) or not _COLD_KEY.fullmatch(key):
                    raise OperationError("unsafe_path", 3)
                if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                    raise OperationError("file_checksum", 5)
                rel = f"private-agents/{owner}/{key}"
                result.append((data / rel, rel, "cold_archive", owner, None, digest))
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='local_files'").fetchone():
                for identity, size, digest in db.execute(
                    "SELECT file_id,byte_length,sha256 FROM local_files WHERE deleted_at IS NULL"
                ):
                    if (
                        not owner_id(identity)
                        or type(size) is not int
                        or size < 1
                        or not re.fullmatch(r"[0-9a-f]{64}", digest)
                    ):
                        raise OperationError("file_checksum", 5)
                    rel = f"private-agents/{owner}/local-files/{identity}.raw"
                    result.append((data / rel, rel, "local_file_original", owner, size, digest))
    with _open_control(data / "workbench.sqlite3", readonly=True) as db:
        for key, size, digest in db.execute(
            "SELECT storage_key,byte_length,sha256 FROM wb_research_artifacts WHERE state IN ('ready','unavailable')"
        ):
            relative_path(key)
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise OperationError("file_checksum", 5)
            result.append(
                (artifacts / key, "report-artifacts/" + key, "report_artifact", None, size, digest)
            )
    return sorted(result, key=lambda row: row[1])


def check_reference(path, size, digest):
    try:
        with private_file(path) as fd:
            info = file_info(os.fstat(fd))
            actual_size, actual_digest = _descriptor_digest(fd)
            file_info(os.fstat(fd))
            if (
                info.st_size != actual_size
                or size is not None
                and actual_size != size
                or actual_digest != digest
            ):
                raise OperationError("file_checksum", 5)
    except FileNotFoundError:
        raise OperationError("file_missing", 5) from None


def _verify_private(db, owner):
    from .control_schema import _checks, _indexes, _sql_tokens
    from .user_kb_store import _check_owner, _execute_schema

    try:
        _check_owner(db, owner)
    except ValueError:
        raise OperationError("private_schema_invalid", 4) from None
    with closing(sqlite3.connect(":memory:")) as expected:
        _execute_schema(expected)
        # Title metadata is an additive live-store migration. Validate its exact
        # definition when present, while accepting complete pre-title backups.
        # Never migrate or repair the backup being verified.
        if "title_origin" in {row[1] for row in db.execute("PRAGMA table_info(agent_sessions)")}:
            from .session_titles import install_session_titles

            install_session_titles(expected)

        def tables(conn):
            return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

        research_tables = {
            "agent_research_schema",
            "agent_project_evidence",
            "agent_material_manifests",
            "agent_skill_runs",
            "agent_skill_artifacts",
            "agent_research_judgments",
            "agent_mechanism_entries",
            "agent_research_dependencies",
        }
        if tables(db) & research_tables:
            marker = (
                db.execute("SELECT singleton,version FROM agent_research_schema").fetchall()
                if "agent_research_schema" in tables(db)
                else []
            )
            if tables(db) & research_tables != research_tables or marker not in [
                [(1, 1)],
                [(1, 2)],
            ]:
                raise OperationError("private_schema_invalid", 4)
            from .research_schema import ensure_research_schema

            # Only the in-memory reference is migrated. The candidate remains
            # unchanged, including complete old backups without research tables.
            expected.commit()
            ensure_research_schema(expected, version=marker[0][1])

        memory_tables = {
            "agent_memory_schema",
            "agent_memory_meta",
            "agent_memory_runs",
            "agent_memory_suppressions",
        }
        if not tables(db) & memory_tables:
            # Accept only the complete, exact pre-v2 schema for older backups.
            # The live store installs v2 before replay or any content access.
            expected.execute("DROP TRIGGER agent_memory_erase_meta")
            for name in memory_tables:
                expected.execute(f"DROP TABLE {name}")
            expected.execute("ALTER TABLE agent_memories DROP COLUMN write_policy")
        local_tables = {
            "local_files",
            "local_file_bindings",
            "local_file_uploads",
            "local_file_jobs",
            "local_file_locations",
            "local_file_versions",
        }
        compact_tables = {"local_file_pages", "local_file_storage_schema"}
        if not tables(db) & compact_tables:
            # Validate exact old backups as old, without mutating their schema.
            # Opening a restored live owner runs the ordinary atomic migration.
            expected.execute("DROP VIEW local_files_read")
            expected.execute("DROP VIEW local_file_locations_read")
            for name in (*compact_tables, *local_tables):
                expected.execute(f"DROP TABLE {name}")
            if tables(db) & local_tables:
                from ..local_files.schema import LEGACY_DDL

                for statement in LEGACY_DDL:
                    expected.execute(statement)
                expected.execute(
                    "ALTER TABLE local_file_jobs ADD COLUMN retry_plan_json TEXT NOT NULL DEFAULT '{}'"
                )
        elif tables(db) & compact_tables != compact_tables:
            raise OperationError("private_schema_invalid", 4)
        elif db.execute("SELECT singleton,version FROM local_file_storage_schema").fetchall() != [
            (1, 2)
        ]:
            raise OperationError("private_schema_invalid", 4)
        if tables(db) & local_tables and "retry_plan_json" not in {
            row[1] for row in db.execute("PRAGMA table_info(local_file_jobs)")
        }:
            # Validate complete pre-scope #174 backups without modifying them.
            expected.execute("ALTER TABLE local_file_jobs DROP COLUMN retry_plan_json")
        if tables(db) != tables(expected):
            raise OperationError("private_schema_invalid", 4)
        for table in tables(expected):
            sql = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
            expected_sql = expected.execute(
                "SELECT sql FROM sqlite_master WHERE name=?", (table,)
            ).fetchone()[0]
            if _checks(sql) != _checks(expected_sql):
                raise OperationError("private_schema_invalid", 4)
            actual_indexes = _indexes(db, table)
            for name, definition in _indexes(expected, table).items():
                if actual_indexes.get(name) != definition:
                    raise OperationError("private_schema_invalid", 4)
            if table == "kb_nodes_fts" and _sql_tokens(sql) != _sql_tokens(expected_sql):
                raise OperationError("private_schema_invalid", 4)
            # Columns and FK actions are structural, independent of SQL formatting.
            if list(db.execute(f'PRAGMA table_info("{table}")')) != list(
                expected.execute(f'PRAGMA table_info("{table}")')
            ):
                raise OperationError("private_schema_invalid", 4)
            if list(db.execute(f'PRAGMA foreign_key_list("{table}")')) != list(
                expected.execute(f'PRAGMA foreign_key_list("{table}")')
            ):
                raise OperationError("private_schema_invalid", 4)
        for kind, name, sql in expected.execute(
            "SELECT type,name,sql FROM sqlite_master WHERE type IN ('trigger','view')"
        ):
            actual = db.execute(
                "SELECT sql FROM sqlite_master WHERE type=? AND name=?", (kind, name)
            ).fetchone()
            if actual is None:
                raise OperationError("private_schema_invalid", 4)
            # JSON path literals in the read views are case-sensitive. Keep the
            # pre-existing trigger comparison and tokenize only the new views.
            matches = (
                _sql_tokens(actual[0]) == _sql_tokens(sql)
                if kind == "view"
                else re.sub(r"\s+", "", actual[0]).lower() == re.sub(r"\s+", "", sql).lower()
            )
            if not matches:
                raise OperationError("private_schema_invalid", 4)


def verify_candidate(data, *, revocation_dir=None, artifact_root=None):
    """Full verification of an isolated image; never silently replay or repair it."""
    layout = resolve_layout(data, revocation_dir=revocation_dir, artifact_root=artifact_root)
    if not layout["enrolled"]:
        raise OperationError("revocation_missing", 7)
    for root in {data, layout["revocation_dir"], layout["artifact_root"]}:
        if root.exists():
            tree_files(root)
    verify_control_plane_v4(data / "workbench.sqlite3")
    with _open_control(data / "workbench.sqlite3", readonly=True) as control:
        if control.execute(
            "SELECT 1 FROM wb_artifact_operations WHERE kind='purge' AND state!='complete' LIMIT 1"
        ).fetchone():
            raise OperationError("recovery_pending", 7)
    for owner, path in databases(data):
        with _open_control(path) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise OperationError("sqlite_integrity", 4)
            if db.execute("PRAGMA foreign_key_check").fetchall():
                raise OperationError("foreign_keys", 4)
            if owner:
                _verify_private(db, owner)
                # Bound to the inspected DB: the ordinary pool gate would replay
                # or migrate, hiding the very defect this verifier must detect.
                store = revocations._bound_kb(data, db)
                try:
                    store.verify_fts_integrity(owner)
                except sqlite3.Error:
                    raise OperationError("fts_invalid", 4) from None
                intent = path.parent / "cold/.rewrite-intents"
                if intent.exists() and any(intent.iterdir()):
                    raise OperationError("recovery_pending", 7)
    for path, _, _, _, size, digest in referenced_files(data, layout["artifact_root"]):
        check_reference(path, size, digest)
    known_journals = {path for path, _ in revocations._legacy_paths(data)}
    for path in tree_files(layout["revocation_dir"]):
        if path.name.endswith("deletions.jsonl") and path not in known_journals:
            with revocations._legacy_snapshot(path):
                pass
            digest = digest_file(path)
            retained = data / ("retained-" + digest + ".deletions.jsonl")
            if not retained.exists() or digest_file(retained) != digest:
                raise OperationError("recovery_pending", 7)
    recovery = revocations.recovery_ready(
        data, revocation_dir=layout["revocation_dir"], artifact_root=layout["artifact_root"]
    )
    if not recovery["ready"]:
        raise operation_error(revocations.RecoveryRequiredError(recovery["code"]))
    owner_list = sorted(set(owners(data)) | set(os.listdir(layout["revocation_dir"] / "owners")))
    return dict(
        versions=version_inventory(data),
        owners=owner_list,
        checks=dict.fromkeys(CHECKS, True),
        replay=None,
        recovery=recovery,
        candidate_ready=True,
    )


def candidate_ready(data, **kwargs):
    try:
        verify_candidate(data, **kwargs)
        return True
    except (ValueError, OSError, sqlite3.Error):
        return False


@operation_boundary
def verify_v4(
    data_dir: Pathish,
    *,
    revocation_dir: Pathish | None = None,
    artifact_root: Pathish | None = None,
    replay: bool = False,
    dry_run: bool = True,
) -> OperationReceipt:
    data = safe_path(data_dir)
    with offline_fence(data):
        layout = resolve_layout(data, revocation_dir=revocation_dir, artifact_root=artifact_root)
        if replay and not dry_run:
            before = fingerprint(data)
            retain_legacy_journals(data, layout["revocation_dir"])
            replayed = revocations.replay_revocations(
                data, revocation_dir=revocation_dir, artifact_root=artifact_root
            )
            changed = before != fingerprint(data)
        else:
            replayed, changed = None, False
        with publication_fences(data, layout):
            with isolated_snapshot(
                data,
                revocation_dir=revocation_dir,
                artifact_root=artifact_root,
                ignore_pending=replay,
            ) as (scratch, logs, artifacts):
                original_ready = not os.path.lexists(
                    data / "restore-pending.json"
                ) and candidate_ready(scratch, revocation_dir=logs, artifact_root=artifacts)
                if replay and dry_run:
                    retain_legacy_journals(scratch, logs)
                    replayed = revocations.replay_revocations(
                        scratch, revocation_dir=logs, artifact_root=artifacts
                    )
                result = verify_candidate(scratch, revocation_dir=logs, artifact_root=artifacts)
                result["replay"] = replayed
            if replay and not dry_run and os.path.lexists(data / "restore-pending.json"):
                # Both validation and the unchanged-source check have completed.
                unlink_file(data / "restore-pending.json")
                changed = True
                if replayed is not None:
                    replayed.update(ready=True, pending=0)
            return receipt(
                "verify-v4",
                dry_run=dry_run,
                changed=changed,
                ready=original_ready if dry_run else True,
                result=result,
            )


def prune_unreferenced_files(data, artifacts):
    """Erase obsolete payloads only from a newly created restore candidate."""
    referenced = {row[0] for row in referenced_files(data, artifacts)}
    if artifacts.exists():
        for path in tree_files(artifacts):
            if path not in referenced:
                unlink_file(path)
    for owner in owners(data):
        local = data / "private-agents" / owner / "local-files"
        if local.exists():
            for path in tree_files(local):
                if path not in referenced:
                    unlink_file(path)
        cold = data / "private-agents" / owner / "cold"
        if cold.exists():
            for path in tree_files(cold):
                if path.name.endswith(".jsonl.gz") and path not in referenced:
                    unlink_file(path)


def retain_legacy_journals(data, logs):
    """Keep external/extra legacy authorities visible to Wave 1's replay paths."""
    known = {path for path, _ in revocations._legacy_paths(data)}
    if not logs.exists():
        return
    for path in tree_files(logs):
        if not path.name.endswith("deletions.jsonl") or path in known:
            continue
        with revocations._legacy_snapshot(path):
            pass
        target = data / ("retained-" + digest_file(path) + ".deletions.jsonl")
        if not target.exists():
            copy_file(path, target)


def flatten_databases(data):
    """Publish standalone SQLite images after all candidate replay has finished."""
    for _, path in databases(data):
        flat = path.with_name(".standalone-" + uuid4().hex + ".sqlite3")
        online_backup(path, flat)
        for suffix in SIDECARS:
            sidecar = path.with_name(path.name + suffix)
            if sidecar.exists():
                unlink_file(sidecar)
        with directory(path.parent) as fd:
            os.replace(flat.name, path.name, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)


def payload_inventory(data, logs, artifacts):
    """Only authoritative/required payloads enter the portable backup format."""
    entries = []
    for owner, path in databases(data):
        entries.append(
            (path, str(path.relative_to(data)), "private_db" if owner else "control_db", owner)
        )
    for path, rel, kind, owner, size, digest in referenced_files(data, artifacts):
        check_reference(path, size, digest)
        entries.append((path, rel, kind, owner))
    for path in tree_files(logs):
        rel = str(path.relative_to(logs))
        owner = path.parent.name if owner_id(path.parent.name) else None
        if path.name in {"revocations.jsonl", "streams.jsonl"}:
            kind = "revocation_log"
        elif path.name in {"head.json", "streams.head.json"}:
            kind = "revocation_head"
        elif path.name == "research-deletions.jsonl" or path.name.endswith(".deletions.jsonl"):
            kind = "legacy_journal"
        elif path.name in {
            "deployment.json",
            "streams.json",
            "append.lock",
            "initialize.lock",
            "memory-hmac-v2.key",
        }:
            kind = "deployment_metadata"
        elif path.name.endswith(".lock"):
            continue
        else:
            raise OperationError("revocation_inventory", 5)
        entries.append((path, "revocations/" + rel, kind, owner))
    legacy = revocations._legacy_paths(data) + revocations._private_legacy_paths(data)
    for path, owner in legacy:
        if path.is_relative_to(logs):
            continue
        with revocations._legacy_snapshot(path, owner=owner):
            pass
        relative = str(path.relative_to(data))
        if any(entry[1] == relative and entry[0] != path for entry in entries):
            relative = "retained-" + digest_file(path) + ".deletions.jsonl"
        entries.append((path, relative, "legacy_journal", owner))
    for name in (
        "recovery-layout.json",
        ".workbench-initialized",
        "recovery-block-generations.json",
    ):
        if (data / name).exists():
            entries.append((data / name, name, "deployment_metadata", None))
    unique = {}
    for entry in entries:
        if entry[1] in unique and unique[entry[1]] != entry:
            if entry[2:] != unique[entry[1]][2:] or digest_file(entry[0]) != digest_file(
                unique[entry[1]][0]
            ):
                raise OperationError("manifest_invalid", 5)
            continue
        unique[entry[1]] = entry
    return sorted(unique.values(), key=lambda row: row[1])


def manifest_file(path, relative, kind, owner):
    return dict(
        path=relative,
        kind=kind,
        owner_user_id=owner,
        size=path.stat().st_size,
        sha256=digest_file(path),
        mode="0600",
    )


def database_manifest(data, versions):
    result = []
    for owner, path in databases(data):
        version = (
            {"private_kb": versions["private_kb"][owner]}
            if owner
            else {
                key: int(versions[key])
                for key in ("workbench", "auth", "research", "workspace", "user_version")
            }
        )
        result.append(
            dict(
                path=str(path.relative_to(data)),
                kind="private" if owner else "control",
                owner_user_id=owner,
                versions=version,
            )
        )
    return sorted(result, key=lambda row: row["path"])


def _manifest_shape(value):
    def fail():
        return OperationError("manifest_invalid", 5)

    keys = {
        "schema_version",
        "format",
        "deployment_id",
        "source_commit",
        "created_at_ns",
        "owners",
        "databases",
        "revocation_cursors",
        "files",
    }
    if not isinstance(value, dict) or set(value) != keys:
        raise fail()
    if (
        type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or value["format"] != "workbench-backup-v4"
        or not owner_id(value["deployment_id"])
        or type(value["created_at_ns"]) is not int
        or value["created_at_ns"] < 0
    ):
        raise fail()
    try:
        validate_hex(value["source_commit"], 40)
    except OperationError:
        raise fail() from None
    owner_list = value["owners"]
    if (
        not isinstance(owner_list, list)
        or any(not owner_id(owner) for owner in owner_list)
        or owner_list != sorted(set(owner_list))
    ):
        raise fail()
    cursors = value["revocation_cursors"]
    if not isinstance(cursors, dict) or not cursors:
        raise fail()
    for stream, cursor in cursors.items():
        if (
            not owner_id(stream)
            or not isinstance(cursor, dict)
            or set(cursor) != {"stream_id", "seq", "sha256"}
            or cursor["stream_id"] != stream
            or type(cursor["seq"]) is not int
            or cursor["seq"] < 0
        ):
            raise fail()
        if not isinstance(cursor["sha256"], str) or not re.fullmatch(
            r"[0-9a-f]{64}", cursor["sha256"]
        ):
            raise fail()
    files, dbs = value["files"], value["databases"]
    if not isinstance(files, list) or not files or not isinstance(dbs, list) or not dbs:
        raise fail()
    paths = []
    for entry in files:
        if not isinstance(entry, dict) or set(entry) != {
            "path",
            "kind",
            "owner_user_id",
            "size",
            "sha256",
            "mode",
        }:
            raise fail()
        rel = relative_path(entry["path"])
        owner, kind = entry["owner_user_id"], entry["kind"]
        if (
            not isinstance(kind, str)
            or kind not in FILE_KINDS
            or entry["mode"] != "0600"
            or type(entry["size"]) is not int
            or entry["size"] < 0
            or owner is not None
            and owner not in owner_list
            or not isinstance(entry["sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
        ):
            raise fail()
        parts = rel.parts
        if kind == "control_db":
            valid = str(rel) == "workbench.sqlite3" and owner is None
        elif kind == "private_db":
            valid = owner is not None and str(rel) == f"private-agents/{owner}/agent_kb.sqlite3"
        elif kind == "cold_archive":
            from .cold_retention import _COLD_KEY

            valid = (
                len(parts) >= 3
                and parts[:2] == ("private-agents", owner)
                and bool(_COLD_KEY.fullmatch("/".join(parts[2:])))
            )
        elif kind == "local_file_original":
            valid = (
                owner is not None
                and len(parts) == 4
                and parts[:3] == ("private-agents", owner, "local-files")
                and parts[3].endswith(".raw")
                and bool(owner_id(parts[3][:-4]))
            )
        elif kind == "report_artifact":
            valid = len(parts) > 1 and parts[0] == "report-artifacts" and owner is None
        elif kind in {"revocation_log", "revocation_head"}:
            suffix = "revocations.jsonl" if kind == "revocation_log" else "head.json"
            valid = str(rel) == (
                f"revocations/owners/{owner}/{suffix}" if owner else f"revocations/control/{suffix}"
            ) or (
                owner is None
                and str(rel)
                == (
                    "revocations/streams.jsonl"
                    if kind == "revocation_log"
                    else "revocations/streams.head.json"
                )
            )
        elif kind == "legacy_journal":
            valid = (
                owner is not None and str(rel) == f"private-agents/{owner}/private-deletions.jsonl"
            ) or (
                owner is None
                and (
                    (
                        len(parts) == 1
                        and (
                            rel.name == "research-deletions.jsonl"
                            or rel.name.endswith(".deletions.jsonl")
                        )
                    )
                    or (
                        len(parts) == 2
                        and parts[0] == "revocations"
                        and rel.name.endswith("deletions.jsonl")
                    )
                )
            )
        else:
            valid = str(rel) in {
                "recovery-layout.json",
                ".workbench-initialized",
                "recovery-block-generations.json",
                "revocations/deployment.json",
                "revocations/streams.json",
                "revocations/initialize.lock",
                "revocations/memory-hmac-v2.key",
                "revocations/control/append.lock",
            } or (owner is not None and str(rel) == f"revocations/owners/{owner}/append.lock")
        if not valid:
            raise fail()
        paths.append(str(rel))
    if paths != sorted(set(paths)):
        raise fail()
    if not {
        "workbench.sqlite3",
        "recovery-layout.json",
        "revocations/deployment.json",
        "revocations/streams.json",
        "revocations/streams.jsonl",
        "revocations/streams.head.json",
        "revocations/control/revocations.jsonl",
        "revocations/control/head.json",
        "revocations/control/append.lock",
    } <= set(paths):
        raise fail()
    by_path = {entry["path"]: entry for entry in files}
    db_paths = []
    for entry in dbs:
        if not isinstance(entry, dict) or set(entry) != {
            "path",
            "kind",
            "owner_user_id",
            "versions",
        }:
            raise fail()
        rel = str(relative_path(entry["path"]))
        owner = entry["owner_user_id"]
        if rel not in by_path or by_path[rel]["owner_user_id"] != owner:
            raise fail()
        version = entry["versions"]
        if not isinstance(version, dict) or any(type(v) is not int for v in version.values()):
            raise fail()
        if owner is None:
            valid = (
                entry["kind"] == "control"
                and by_path[rel]["kind"] == "control_db"
                and set(version) == {"workbench", "auth", "research", "workspace", "user_version"}
                and all(
                    version[key] == val
                    for key, val in {
                        "workbench": 4,
                        "auth": 3,
                        "research": 3,
                        "workspace": 1,
                    }.items()
                )
            )
        else:
            valid = (
                entry["kind"] == "private"
                and by_path[rel]["kind"] == "private_db"
                and version == {"private_kb": 1}
            )
        if not valid:
            raise fail()
        db_paths.append(rel)
    if db_paths != sorted(set(db_paths)) or set(db_paths) != {
        entry["path"] for entry in files if entry["kind"] in {"control_db", "private_db"}
    }:
        raise fail()


def validate_manifest(backup_dir, manifest_sha256):
    """Validate the trusted digest and every payload before accessing a target."""
    validate_hex(manifest_sha256, 64)
    backup = safe_path(backup_dir)
    try:
        raw = read_bytes(backup / "manifest.json")
    except FileNotFoundError:
        raise OperationError("manifest_missing", 5) from None
    if hashlib.sha256(raw).hexdigest() != manifest_sha256:
        raise OperationError("manifest_checksum", 5)
    try:
        value = strict_json(raw)
        _manifest_shape(value)
    except OperationError as exc:
        if exc.exit_code == 2:
            raise OperationError("manifest_invalid", 5) from None
        raise
    if (
        raw != canonical_json(value)
        or read_bytes(backup / "manifest.sha256", limit=65) != (manifest_sha256 + "\n").encode()
    ):
        raise OperationError("manifest_invalid", 5)
    actual = {str(path.relative_to(backup)) for path in tree_files(backup)}
    expected = {entry["path"] for entry in value["files"]} | {"manifest.json", "manifest.sha256"}
    if any(name.endswith(SIDECARS) for name in actual):
        raise OperationError("sqlite_sidecar", 3)
    if actual != expected:
        raise OperationError("manifest_inventory", 5)
    for entry in value["files"]:
        check_reference(backup / entry["path"], entry["size"], entry["sha256"])
    try:
        deployment = strict_json(read_bytes(backup / "revocations/deployment.json"))
        binding = strict_json(read_bytes(backup / "recovery-layout.json"))
    except OperationError as exc:
        if exc.exit_code == 2:
            raise OperationError("manifest_invalid", 5) from None
        raise
    if not isinstance(deployment, dict) or not isinstance(binding, dict):
        raise OperationError("manifest_invalid", 5)
    if (
        deployment != {"schema_version": 1, "deployment_id": value["deployment_id"]}
        or binding.get("deployment_id") != value["deployment_id"]
    ):
        raise OperationError("deployment_mismatch", 3)
    if (
        set(binding) != {"schema_version", "deployment_id", "revocation_dir", "artifact_root"}
        or type(binding["schema_version"]) is not int
        or binding["schema_version"] != 1
        or type(deployment["schema_version"]) is not int
        or any(
            not isinstance(binding[key], str)
            or not Path(binding[key]).is_absolute()
            or ".." in Path(binding[key]).parts
            for key in ("revocation_dir", "artifact_root")
        )
    ):
        raise OperationError("manifest_invalid", 5)
    return value


@contextmanager
def bundle_candidate(backup, manifest):
    with tempfile.TemporaryDirectory(prefix="workbench-bundle-") as temporary:
        data = Path(temporary) / "data"
        with directory(data, create=True):
            pass
        for entry in manifest["files"]:
            copy_file(
                backup / entry["path"],
                data / entry["path"],
                expected_size=entry["size"],
                expected_sha256=entry["sha256"],
            )
        # Authenticate staged bytes again before any metadata rebind or SQLite open.
        for entry in manifest["files"]:
            check_reference(data / entry["path"], entry["size"], entry["sha256"])
        for name in ("revocations/owners", "report-artifacts"):
            with directory(data / name, create=True):
                pass
        for owner in manifest["owners"]:
            with directory(data / "private-agents" / owner, create=True):
                pass
        rebind(data, data / "revocations", data / "report-artifacts", manifest["deployment_id"])
        checked = verify_candidate(data)
        if (
            database_manifest(data, checked["versions"]) != manifest["databases"]
            or checked["recovery"]["cursors"] != manifest["revocation_cursors"]
        ):
            raise OperationError("manifest_inventory", 5)
        if checked["owners"] != manifest["owners"]:
            raise OperationError("manifest_inventory", 5)
        yield data
