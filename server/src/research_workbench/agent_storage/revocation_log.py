"""Durable, content-free revocation authority and transactional read gates.

Append locks protect only files. Snapshots are validated into temporary streams,
then unlocked before any SQLite acquisition. Applied cursors live in the existing
metadata tables; restoring an older database therefore repeats erasure.
"""

import fcntl
import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import tempfile
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from time import time, time_ns
from typing import Literal, TypedDict
from uuid import UUID, uuid4

from ..research.engine_client import EngineError
from .cold_retention import PrivateJournalError
from .control_schema import ControlSchemaError
from .replay_scan import FIELD_KINDS, JSON_FIELDS, bounded_rows, references, replay_projection
from .writer_metrics import writer_transaction


def _flock(fd, operation):
    from .optional_work import checkpoint, deadline

    if operation != fcntl.LOCK_UN and deadline.get() is not None:
        checkpoint()
        operation |= fcntl.LOCK_NB
    return fcntl.flock(fd, operation)


Pathish = str | os.PathLike[str]
RevocationKind = Literal[
    "report",
    "note",
    "memory",
    "session",
    "kb_node",
    "pat",
    "role_epoch",
    "memory_suppression",
    "local_file",
    "judgment",
]
MemberRole = Literal["viewer", "researcher", "maintainer", "admin"]
MemberStatus = Literal["active", "disabled"]
KINDS = {
    "report",
    "note",
    "memory",
    "session",
    "kb_node",
    "local_file",
    "pat",
    "role_epoch",
    "memory_suppression",
    "judgment",
}
CONTROL_KINDS = {"report", "pat", "role_epoch"}
PREFIX = "@revocation-v1:"
ZERO = "0" * 64
MAX_FRAME = 16 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_SELECTOR = re.compile(
    r"(?:report|note|memory|session|kb_node|pat|role_epoch|memory_suppression|memory_scope|memory_condition|local_file|judgment):[0-9a-f]{64}\Z"
)
_EVENT_KEYS = {
    "event_id",
    "kind",
    "owner_user_id",
    "target_id",
    "at_ns",
    "min_epoch",
    "role",
    "status",
    "min_version",
    "identity_aliases",
}
_FRAME_KEYS = {
    "schema_version",
    "stream_id",
    "seq",
    "previous_sha256",
    "payload_bytes",
    "event",
    "sha256",
}


class RevocationCursor(TypedDict):
    stream_id: str
    seq: int
    sha256: str


class RevocationReceipt(TypedDict):
    schema_version: Literal[1]
    deployment_id: str
    event_id: str
    cursor: RevocationCursor
    appended: bool


class ReplayReceipt(TypedDict):
    schema_version: Literal[1]
    scope: str
    events_seen: int
    applications_applied: int
    applications_already_applied: int
    owners_replayed: list[str]
    cursors: dict[str, RevocationCursor]
    pending: int
    ready: bool


class RecoveryStatus(TypedDict):
    ready: bool
    code: str
    pending: int | None
    owners_checked: int
    cursors: dict[str, RevocationCursor]


class RevocationError(ValueError):
    def __init__(self, code="revocation_corrupt"):
        # Only stable codes may escape a storage boundary.
        if code not in {
            "revocation_corrupt",
            "revocation_missing",
            "revocation_conflict",
            "replay_failed",
            "recovery_pending",
            "checkpoint_mismatch",
            "unsafe_path",
            "schema_invalid",
        }:
            code = "revocation_corrupt"
        self.code = code
        super().__init__(code)


class RevocationIntegrityError(RevocationError, PrivateJournalError):
    pass


class RevocationConflictError(RevocationError):
    def __init__(self, code="revocation_conflict"):
        super().__init__(code)


class RevocationReplayError(RevocationError):
    def __init__(self, code="replay_failed"):
        super().__init__(code)


class RecoveryRequiredError(RevocationError):
    def __init__(self, message="revocation_missing", *, code=None):
        super().__init__(code or message)
        if code is not None:
            self.args = (message,)


def require_no_pending_restore(data_dir):
    """Do not follow the marker: any directory entry, including a dangling link, blocks."""
    try:
        os.lstat(Path(data_dir) / "restore-pending.json")
    except FileNotFoundError:
        return
    raise RecoveryRequiredError("restore pending", code="recovery_pending")


def record_member_authz(db, data_dir, owner, *, revocation_dir=None):
    """Witness the final authorized SQL snapshot before its writer transaction commits.

    Call only after validation and all fallible business mutations. A durable fact
    wins over a subsequent failed SQLite commit, as required for revocation safety.
    """
    if not db.in_transaction:
        raise RevocationReplayError()
    row = db.execute(
        "SELECT authz_version,role,status FROM wb_auth_members WHERE user_id=?", (owner,)
    ).fetchone()
    if row is None:
        raise RevocationReplayError()
    return record_revocation(
        Path(data_dir).absolute(),
        kind="role_epoch",
        owner_user_id=owner,
        target_id=owner,
        min_epoch=row[0],
        role=row[1],
        status=row[2],
        revocation_dir=revocation_dir,
    )


def _registry_value(deployment, streams, cursor):
    value = dict(
        schema_version=1,
        deployment_id=deployment,
        generation=cursor["seq"],
        previous_sha256=cursor["sha256"],
        streams=dict(streams),
    )
    value["sha256"] = hashlib.sha256(_json(value)).hexdigest()
    return value


def _check_cursor(value, stream_id):
    if (
        not isinstance(value, dict)
        or set(value) != {"stream_id", "seq", "sha256"}
        or value["stream_id"] != stream_id
        or not _uuid(stream_id)
        or type(value["seq"]) is not int
        or not 0 <= value["seq"] <= 2**63 - 1
        or not isinstance(value["sha256"], str)
        or not _DIGEST.fullmatch(value["sha256"])
        or value["seq"] == 0
        and value["sha256"] != ZERO
    ):
        raise RevocationIntegrityError("checkpoint_mismatch")


def _enrollment_event(event, deployment):
    if (
        not isinstance(event, dict)
        or set(event) != {"kind", "owner_user_id", "event_id", "name", "enrolled_stream_id"}
        or event["kind"] != "enrollment"
        or event["owner_user_id"] != deployment
        or not isinstance(event["name"], str)
        or not (
            event["name"] == "control"
            or event["name"].startswith("owners/")
            and _uuid(event["name"].removeprefix("owners/"))
        )
        or not _uuid(event["enrolled_stream_id"])
        or event["event_id"]
        != hashlib.sha256(
            _json([deployment, event["name"], event["enrolled_stream_id"]])
        ).hexdigest()
    ):
        raise RevocationIntegrityError()


def _read_registry(directory, deployment, *, adopt=True, output=None):
    """Verify immutable enrollment history against its head and independent control head.

    streams.json is a checked materialization only. A complete crash tail may
    advance all three checkpoints, but no checkpoint may move backwards or fork.
    """
    try:
        head = _read_json(directory, "streams.head.json")
        if not isinstance(head, dict):
            raise RevocationIntegrityError()
        stream_id = head.get("stream_id")
        _check_cursor(head, stream_id)
        control_fd = os.open(
            "control", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory
        )
        try:
            if os.fstat(control_fd).st_mode & 0o077:
                raise RevocationIntegrityError("unsafe_path")
            control_head = _read_json(control_fd, "head.json")
            if not isinstance(control_head, dict):
                raise RevocationIntegrityError()
            anchor = control_head.get("enrollment")
            _check_cursor(anchor, stream_id)
            with os.fdopen(_file(directory, "streams.json", os.O_RDONLY), "rb") as stream:
                raw_cache = stream.read(16 * 1024 * 1024 + 1)
            cache = _decode(raw_cache)
            if raw_cache != _json(cache) + b"\n" or len(raw_cache) > 16 * 1024 * 1024:
                raise RevocationIntegrityError()
            cursor, streams, ids = _empty_cursor(stream_id), {}, set()
            anchored = head == cursor
            cross_anchored = anchor == cursor
            cache_anchored = False
            with os.fdopen(_file(directory, "streams.jsonl", os.O_RDONLY), "rb") as stream:
                while raw := stream.readline(MAX_FRAME + 1):
                    frame = _decode(raw)
                    if (
                        len(raw) > MAX_FRAME
                        or not isinstance(frame, dict)
                        or set(frame) != _FRAME_KEYS
                        or raw != _json(frame) + b"\n"
                    ):
                        raise RevocationIntegrityError()
                    event = frame["event"]
                    _enrollment_event(event, deployment)
                    unsigned = {k: v for k, v in frame.items() if k != "sha256"}
                    if (
                        type(frame["schema_version"]) is not int
                        or frame["schema_version"] != 1
                        or frame["stream_id"] != stream_id
                        or type(frame["seq"]) is not int
                        or frame["seq"] != cursor["seq"] + 1
                        or frame["previous_sha256"] != cursor["sha256"]
                        or type(frame["payload_bytes"]) is not int
                        or frame["payload_bytes"] != len(_json(event))
                        or frame["sha256"] != hashlib.sha256(_json(unsigned)).hexdigest()
                        or event["name"] in streams
                        or event["enrolled_stream_id"] == stream_id
                        or event["enrolled_stream_id"] in ids
                        or not streams
                        and event["name"] != "control"
                    ):
                        raise RevocationIntegrityError()
                    cursor = _cursor(frame)
                    streams[event["name"]] = event["enrolled_stream_id"]
                    ids.add(event["enrolled_stream_id"])
                    anchored |= cursor == head
                    cross_anchored |= cursor == anchor
                    if isinstance(cache, dict) and cache.get("generation") == cursor["seq"]:
                        cache_anchored = cache == _registry_value(deployment, streams, cursor)
                    if output is not None:
                        output.write(raw)
            if not streams or not anchored or not cross_anchored or not cache_anchored:
                raise RevocationIntegrityError("checkpoint_mismatch")
            value = _registry_value(deployment, streams, cursor)
            if head != cursor or anchor != cursor or cache != value:
                if not adopt:
                    raise RecoveryRequiredError("recovery_pending")
                _atomic(directory, "streams.head.json", cursor)
                _atomic(control_fd, "head.json", dict(control_head, enrollment=cursor))
                _atomic(directory, "streams.json", value)
            return dict(value, cursor=cursor)
        finally:
            os.close(control_fd)
    except FileNotFoundError:
        raise RecoveryRequiredError() from None


def _write_registry(directory, deployment, streams, previous=None):
    if previous and any(streams.get(k) != v for k, v in previous["streams"].items()):
        raise RevocationIntegrityError()
    if previous:
        cursor = previous["cursor"]
    else:
        cursor = _empty_cursor(str(uuid4()))
        fd = _file(directory, "streams.jsonl", os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        os.fsync(fd)
        os.close(fd)
    # Append one small framed fact per stream; never overwrite enrollment history.
    for name, identity in streams.items():
        if previous and name in previous["streams"]:
            continue
        event = dict(
            kind="enrollment",
            owner_user_id=deployment,
            name=name,
            enrolled_stream_id=identity,
            event_id=hashlib.sha256(_json([deployment, name, identity])).hexdigest(),
        )
        frame = dict(
            schema_version=1,
            stream_id=cursor["stream_id"],
            seq=cursor["seq"] + 1,
            previous_sha256=cursor["sha256"],
            payload_bytes=len(_json(event)),
            event=event,
        )
        frame["sha256"] = hashlib.sha256(_json(frame)).hexdigest()
        fd = _file(directory, "streams.jsonl", os.O_WRONLY | os.O_APPEND)
        try:
            _write_all(fd, _json(frame) + b"\n")
            os.fsync(fd)
        finally:
            os.close(fd)
        cursor = _cursor(frame)
    _atomic(directory, "streams.head.json", cursor)
    control_fd = os.open(
        "control", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory
    )
    try:
        head = _read_json(control_fd, "head.json")
        _atomic(control_fd, "head.json", dict(head, enrollment=cursor))
    finally:
        os.close(control_fd)
    value = _registry_value(deployment, streams, cursor)
    _atomic(directory, "streams.json", value)
    return dict(value, cursor=cursor)


def _registry_streams(
    root,
    deployment,
    *,
    adopt=True,
    output=None,
    select=None,
    cursors=None,
    skip=None,
    requested=None,
):
    """Caller holds the authority lock. Enrollment is independent of DB rollback."""
    with _directory(root) as directory:
        registry = _read_registry(directory, deployment, adopt=adopt, output=output)
    if cursors is not None:
        cursors[registry["cursor"]["stream_id"]] = registry["cursor"]
    try:
        with _directory(root / "owners") as directory:
            actual = {"control", *("owners/" + name for name in os.listdir(directory))}
        if actual != set(registry["streams"]):
            raise (
                RecoveryRequiredError()
                if set(registry["streams"]) - actual
                else RevocationIntegrityError()
            )
        for name, stream_id in sorted(registry["streams"].items()):
            if name == skip:
                continue  # The append caller validates this stream under its append lock.
            selected = select is None or select(name)
            with _locked_stream(root / name) as directory:
                cursor, _, _ = _validate_stream(
                    directory,
                    stream_id,
                    None if name == "control" else name.split("/")[1],
                    adopt=adopt,
                    output=output if selected else None,
                    requested=requested,
                )
            if cursors is not None and selected:
                cursors[stream_id] = cursor
    except FileNotFoundError:
        raise RecoveryRequiredError() from None
    return registry


def _enroll_stream(root, deployment, name, registry, *, stream_id=None):
    if name in registry["streams"]:
        return registry
    stream_id = stream_id or str(uuid4())
    if stream_id in registry["streams"].values() or stream_id == registry["cursor"]["stream_id"]:
        raise RevocationConflictError()
    _initialize_stream(root / name, stream_id)
    with _directory(root) as directory:
        return _write_registry(
            directory, deployment, {**registry["streams"], name: stream_id}, registry
        )


def _json(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _invalid_constant(_):
    raise ValueError


def _decode(raw):
    try:
        return json.loads(raw, object_pairs_hook=_pairs, parse_constant=_invalid_constant)
    except (ValueError, UnicodeError, RecursionError, TypeError):
        raise RevocationIntegrityError() from None


def _uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _integer(value, minimum=0):
    if type(value) is not int or not minimum <= value <= 2**63 - 1:
        raise ValueError("bounded integer required")
    return value


def _owner(value):
    if not _uuid(value):
        raise ValueError("canonical owner UUID required")
    return value


def note_revocation_identity(source_app: str, external_note_id: str) -> str:
    if (
        not isinstance(source_app, str)
        or not source_app
        or not isinstance(external_note_id, str)
        or not external_note_id
    ):
        raise ValueError("note identity required")
    return "note:" + hashlib.sha256(_json([source_app, external_note_id])).hexdigest()


def revocation_selector(kind, identity):
    """Domain-separated selector, also used by insertion guards."""
    if (
        kind not in KINDS
        or not isinstance(identity, str)
        or not 1 <= len(identity.encode()) <= 4096
    ):
        raise ValueError("bounded identity required")
    if _uuid(identity) or _SELECTOR.fullmatch(identity):
        return identity
    return kind + ":" + hashlib.sha256(_json([kind, identity])).hexdigest()


def control_denial_key(kind, identity):
    return PREFIX + "deny:" + kind + ":" + revocation_selector(kind, identity)


def _path(value):
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or path == Path(path.anchor):
        raise RevocationIntegrityError("unsafe_path")
    return path


def _fsync_dir(fd):
    if hasattr(os, "O_PATH"):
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
def _directory(path, *, create=False, private=True):
    """Pin every component without following a symlink."""
    path = _path(path)
    ancestor_flags = (
        getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    )
    leaf_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(path.anchor, ancestor_flags)
    try:
        for index, part in enumerate(path.parts[1:]):
            last = index == len(path.parts) - 2
            flags = leaf_flags if last else ancestor_flags
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                else:
                    _fsync_dir(fd)
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if (last and private and info.st_mode & 0o077) or (
                info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX
            ):
                raise RevocationIntegrityError("unsafe_path")
        yield fd
    except FileNotFoundError:
        raise
    except OSError:
        raise RevocationIntegrityError("unsafe_path") from None
    finally:
        os.close(fd)


def _file(directory, name, flags):
    fd = os.open(
        name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600, dir_fd=directory
    )
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077:
            raise RevocationIntegrityError("unsafe_path")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _write_all(fd, data):
    pending = memoryview(data)
    while pending:
        written = os.write(fd, pending)
        if written <= 0:
            raise OSError
        pending = pending[written:]


def _atomic(directory, name, value):
    temporary = "." + uuid4().hex + ".tmp"
    try:
        fd = _file(directory, temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        try:
            _write_all(fd, _json(value) + b"\n")
            os.fsync(fd)
        finally:
            os.close(fd)
        # Refuse unsafe existing targets; replacement never follows them.
        try:
            check = _file(directory, name, os.O_RDONLY)
        except FileNotFoundError:
            pass
        else:
            os.close(check)
        os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


def _read_json(directory, name):
    with os.fdopen(_file(directory, name, os.O_RDONLY), "rb") as stream:
        raw = stream.read(MAX_FRAME + 1)
    value = _decode(raw)
    if len(raw) > MAX_FRAME or raw != _json(value) + b"\n":
        raise RevocationIntegrityError()
    return value


def _exists(path):
    return os.path.lexists(path)


@contextmanager
def _authority_lock(root, *, shared=False, create=True):
    root = _path(root)
    # Existing authorities always lock the root inode, even with an execute-only
    # parent. Only first-time creation takes parent -> root, in that order.
    with ExitStack() as stack:
        try:
            directory = stack.enter_context(_directory(root))
        except FileNotFoundError:
            if shared:
                raise
            if not create:
                raise RecoveryRequiredError() from None
            with _directory(root.parent, create=True, private=False) as parent:
                _flock(parent, fcntl.LOCK_EX)
                try:
                    try:
                        os.mkdir(root.name, 0o700, dir_fd=parent)
                    except FileExistsError:
                        pass
                    else:
                        os.fsync(parent)
                    directory = stack.enter_context(_directory(root))
                    _flock(directory, fcntl.LOCK_EX)
                finally:
                    _flock(parent, fcntl.LOCK_UN)
        else:
            _flock(directory, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        try:
            yield directory
        finally:
            _flock(directory, fcntl.LOCK_UN)


def resolve_recovery_layout(
    data_dir: Pathish,
    *,
    revocation_dir: Pathish | None = None,
    artifact_root: Pathish | None = None,
):
    data = _path(data_dir)
    layout = data / "recovery-layout.json"
    binding = None
    if _exists(layout):
        with _directory(data, private=False) as directory:
            binding = _read_json(directory, layout.name)
        if (
            not isinstance(binding, dict)
            or set(binding)
            != {"schema_version", "deployment_id", "revocation_dir", "artifact_root"}
            or type(binding["schema_version"]) is not int
            or binding["schema_version"] != 1
            or not _uuid(binding["deployment_id"])
        ):
            raise RevocationIntegrityError()
        for argument, key in ((revocation_dir, "revocation_dir"), (artifact_root, "artifact_root")):
            if argument is not None and _path(argument) != _path(binding[key]):
                raise RevocationIntegrityError("checkpoint_mismatch")
    root = _path(binding["revocation_dir"] if binding else revocation_dir or data / "revocations")
    artifacts = _path(
        binding["artifact_root"] if binding else artifact_root or data / "report-artifacts"
    )
    deployment = None
    if _exists(root):
        with _authority_lock(root, shared=True) as directory:
            try:
                deployment = _read_json(directory, "deployment.json")
            except FileNotFoundError:
                if binding:
                    raise RecoveryRequiredError() from None
                if set(os.listdir(directory)) - {
                    "initialize.lock",
                    "research-deletions.jsonl",
                    "research-deletions.jsonl.lock",
                }:
                    raise RecoveryRequiredError() from None
                # The pre-v4 runtime creates this directory before its first journal.
                # It is a validated legacy layout, not a damaged enrolled authority.
                return dict(
                    schema_version=1,
                    deployment_id=None,
                    revocation_dir=root,
                    artifact_root=artifacts,
                    enrolled=False,
                )
        if (
            not isinstance(deployment, dict)
            or set(deployment) != {"schema_version", "deployment_id"}
            or type(deployment["schema_version"]) is not int
            or deployment["schema_version"] != 1
            or not _uuid(deployment["deployment_id"])
        ):
            raise RevocationIntegrityError()
        if binding and binding["deployment_id"] != deployment["deployment_id"]:
            raise RevocationIntegrityError("checkpoint_mismatch")
    elif binding:
        raise RecoveryRequiredError()
    return dict(
        schema_version=1,
        deployment_id=deployment["deployment_id"] if deployment else None,
        revocation_dir=root,
        artifact_root=artifacts,
        enrolled=binding is not None,
    )


def _head_stream_id(directory):
    head = _read_json(directory, "head.json")
    if not isinstance(head, dict) or not _uuid(head.get("stream_id")):
        raise RevocationIntegrityError()
    return head["stream_id"]


def _empty_cursor(stream_id):
    return RevocationCursor(stream_id=stream_id, seq=0, sha256=ZERO)


@contextmanager
def _locked_stream(path, *, create=False):
    with _directory(path, create=create) as directory:
        lock = _file(directory, "append.lock", os.O_RDWR | (os.O_CREAT if create else 0))
        try:
            _flock(lock, fcntl.LOCK_EX)
            yield directory
        finally:
            os.close(lock)


def _initialize_stream(path, stream_id):
    with _locked_stream(path, create=True) as directory:
        try:
            fd = _file(directory, "revocations.jsonl", os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        except FileExistsError:
            _validate_stream(
                directory,
                _head_stream_id(directory),
                path.name if _uuid(path.name) else None,
                adopt=True,
            )
        else:
            os.fsync(fd)
            os.close(fd)
            _atomic(directory, "head.json", _empty_cursor(stream_id))


def initialize_revocation_root(revocation_dir: Pathish, *, deployment_id: str | None = None):
    root = _path(revocation_dir)
    if deployment_id is not None:
        _owner(deployment_id)
    with _authority_lock(root), _directory(root, create=True) as directory:
        lock = _file(directory, "initialize.lock", os.O_RDWR | os.O_CREAT)
        try:
            _flock(lock, fcntl.LOCK_EX)
            created_metadata = False
            try:
                metadata = _read_json(directory, "deployment.json")
            except FileNotFoundError:
                created_metadata = True
                # A partially initialized authority must not be silently replaced.
                if set(os.listdir(directory)) - {
                    "initialize.lock",
                    "research-deletions.jsonl",
                    "research-deletions.jsonl.lock",
                }:
                    raise RecoveryRequiredError()
                if _exists(root / "research-deletions.jsonl"):
                    with _legacy_snapshot(root / "research-deletions.jsonl"):
                        pass
                metadata = dict(schema_version=1, deployment_id=deployment_id or str(uuid4()))
                _atomic(directory, "deployment.json", metadata)
            if (
                set(metadata) != {"schema_version", "deployment_id"}
                or type(metadata["schema_version"]) is not int
                or metadata["schema_version"] != 1
                or not _uuid(metadata["deployment_id"])
            ):
                raise RevocationIntegrityError()
            if deployment_id is not None and metadata["deployment_id"] != deployment_id:
                raise RevocationIntegrityError("checkpoint_mismatch")
            if not created_metadata and (
                not _exists(root / "control") or not _exists(root / "owners")
            ):
                raise RecoveryRequiredError()
            if not created_metadata:
                _registry_streams(root, metadata["deployment_id"])
                return metadata
            stream_id = str(uuid4())
            _initialize_stream(root / "control", stream_id)
            with _directory(root / "owners", create=True):
                pass
            _write_registry(directory, metadata["deployment_id"], {"control": stream_id})
            return metadata
        finally:
            os.close(lock)


def write_recovery_layout(
    data_dir: Pathish,
    *,
    revocation_dir: Pathish | None = None,
    artifact_root: Pathish | None = None,
    deployment_id: str | None = None,
):
    data = _path(data_dir)
    layout = resolve_recovery_layout(
        data, revocation_dir=revocation_dir, artifact_root=artifact_root
    )
    metadata = initialize_revocation_root(
        layout["revocation_dir"], deployment_id=deployment_id or layout["deployment_id"]
    )
    binding = dict(
        schema_version=1,
        deployment_id=metadata["deployment_id"],
        revocation_dir=str(layout["revocation_dir"]),
        artifact_root=str(layout["artifact_root"]),
    )
    with _directory(data, create=True, private=False) as directory:
        _atomic(directory, "recovery-layout.json", binding)
    return binding


def _semantic(event):
    return {k: v for k, v in event.items() if k not in {"at_ns", "event_id"}}


def _event(kind, owner, target, event_id, min_epoch, role, status, min_version, aliases, now):
    if kind not in KINDS:
        raise ValueError("revocation kind required")
    _owner(owner)
    _integer(min_version, 1)
    _integer(now)
    if kind == "role_epoch":
        _integer(min_epoch, 1)
        if (
            target != owner
            or role not in {"viewer", "researcher", "maintainer", "admin"}
            or status not in {"active", "disabled"}
        ):
            raise ValueError("authorization snapshot required")
    elif (min_epoch, role, status) != (None, None, None):
        raise ValueError("unexpected authorization fields")
    if (
        not isinstance(aliases, (tuple, list))
        or len(aliases) > 64
        or any(not isinstance(v, str) or not (_uuid(v) or _SELECTOR.fullmatch(v)) for v in aliases)
    ):
        raise ValueError("opaque aliases required")
    result = dict(
        kind=kind,
        owner_user_id=owner,
        target_id=revocation_selector(kind, target),
        min_epoch=min_epoch,
        role=role,
        status=status,
        min_version=min_version,
        identity_aliases=sorted(set(aliases)),
    )
    if kind == "memory_suppression" and (
        not target.startswith("memory_suppression:")
        or len(aliases) != 2
        or {a.split(":")[0] for a in aliases} != {"memory_scope", "memory_condition"}
    ):
        raise ValueError("invalid suppression")
    if event_id is None:
        event_id = hashlib.sha256(_json(result)).hexdigest()
    elif not isinstance(event_id, str) or not (_uuid(event_id) or _DIGEST.fullmatch(event_id)):
        # Explicit caller keys are hashed too: arbitrary text must never enter a frame.
        if not isinstance(event_id, str) or not 1 <= len(event_id.encode()) <= 4096:
            raise ValueError("bounded event identity required")
        event_id = hashlib.sha256(_json(["event", event_id])).hexdigest()
    return dict(result, event_id=event_id, at_ns=now)


def _validate_event(event, owner):
    try:
        if (
            not isinstance(event, dict)
            or set(event) != _EVENT_KEYS
            or not (_uuid(event["event_id"]) or _DIGEST.fullmatch(event["event_id"]))
        ):
            raise ValueError
        normalized = _event(
            event["kind"],
            event["owner_user_id"],
            event["target_id"],
            event["event_id"],
            event["min_epoch"],
            event["role"],
            event["status"],
            event["min_version"],
            event["identity_aliases"],
            event["at_ns"],
        )
        if (
            normalized != event
            or (owner is None and event["kind"] not in CONTROL_KINDS)
            or (
                owner is not None
                and (event["owner_user_id"] != owner or event["kind"] in CONTROL_KINDS)
            )
        ):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise RevocationIntegrityError() from None


def _validate_stream(directory, stream_id, owner, *, adopt=False, output=None, requested=None):
    # This temporary, disk-backed index bounds Python memory for arbitrarily long
    # streams. It never changes either business database's frozen table set.
    with closing(sqlite3.connect("")) as seen:
        seen.execute("PRAGMA cache_size=-64")
        seen.execute("CREATE TABLE events(id TEXT PRIMARY KEY, semantic BLOB NOT NULL)")
        seen.execute(
            "CREATE TABLE epochs(owner TEXT, epoch INTEGER, role TEXT, status TEXT, PRIMARY KEY(owner,epoch))"
        )
        return _validate_stream_inner(
            directory, stream_id, owner, adopt=adopt, output=output, requested=requested, seen=seen
        )


def _validate_stream_inner(
    directory, stream_id, owner, *, adopt=False, output=None, requested=None, seen
):
    try:
        stored_head = _read_json(directory, "head.json")
        if not isinstance(stored_head, dict):
            raise RevocationIntegrityError()
        head = {k: v for k, v in stored_head.items() if k != "enrollment"}
        if (
            not isinstance(head, dict)
            or set(head) != {"stream_id", "seq", "sha256"}
            or ("enrollment" in stored_head and owner is not None)
            or head["stream_id"] != stream_id
            or type(head["seq"]) is not int
            or head["seq"] < 0
            or not isinstance(head["sha256"], str)
            or not _DIGEST.fullmatch(head["sha256"])
        ):
            raise RevocationIntegrityError()
        cursor, at, found = _empty_cursor(stream_id), 0, None
        anchored = head == cursor
        with os.fdopen(_file(directory, "revocations.jsonl", os.O_RDONLY), "rb") as stream:
            while raw := stream.readline(MAX_FRAME + 1):
                frame = _decode(raw)
                if (
                    len(raw) > MAX_FRAME
                    or not raw.endswith(b"\n")
                    or not isinstance(frame, dict)
                    or set(frame) != _FRAME_KEYS
                    or raw != _json(frame) + b"\n"
                ):
                    raise RevocationIntegrityError()
                _validate_event(frame["event"], owner)
                event = frame["event"]
                semantic = _json(_semantic(event))
                old = seen.execute(
                    "SELECT semantic FROM events WHERE id=?", (event["event_id"],)
                ).fetchone()
                if old is not None and old[0] != semantic:
                    raise RevocationConflictError()
                seen.execute(
                    "INSERT OR IGNORE INTO events VALUES(?,?)", (event["event_id"], semantic)
                )
                if event["kind"] == "role_epoch":
                    decision = (event["role"], event["status"])
                    old = seen.execute(
                        "SELECT role,status FROM epochs WHERE owner=? AND epoch=?",
                        (event["owner_user_id"], event["min_epoch"]),
                    ).fetchone()
                    if old is not None and old != decision:
                        raise RevocationConflictError()
                    seen.execute(
                        "INSERT OR IGNORE INTO epochs VALUES(?,?,?,?)",
                        (event["owner_user_id"], event["min_epoch"], *decision),
                    )
                unsigned = {k: v for k, v in frame.items() if k != "sha256"}
                if (
                    type(frame["schema_version"]) is not int
                    or frame["schema_version"] != 1
                    or frame["stream_id"] != stream_id
                    or type(frame["seq"]) is not int
                    or frame["seq"] != cursor["seq"] + 1
                    or frame["previous_sha256"] != cursor["sha256"]
                    or type(frame["payload_bytes"]) is not int
                    or frame["payload_bytes"] != len(_json(frame["event"]))
                    or frame["sha256"] != hashlib.sha256(_json(unsigned)).hexdigest()
                    or frame["event"]["at_ns"] < at
                ):
                    raise RevocationIntegrityError()
                cursor = RevocationCursor(
                    stream_id=stream_id, seq=frame["seq"], sha256=frame["sha256"]
                )
                at = frame["event"]["at_ns"]
                if cursor["seq"] == head["seq"]:
                    anchored = cursor == head
                if requested is not None:
                    prior = frame["event"]
                    if prior["event_id"] == requested["event_id"]:
                        if _semantic(prior) != _semantic(requested):
                            raise RevocationConflictError()
                        found = cursor
                    if (
                        prior["kind"] == requested["kind"] == "role_epoch"
                        and prior["owner_user_id"] == requested["owner_user_id"]
                        and prior["min_epoch"] == requested["min_epoch"]
                        and (prior["role"], prior["status"])
                        != (requested["role"], requested["status"])
                    ):
                        raise RevocationConflictError()
                if output is not None:
                    output.write(raw)
        if not anchored:
            raise RevocationIntegrityError("checkpoint_mismatch")
        if cursor != head and adopt:
            _atomic(
                directory,
                "head.json",
                dict(
                    cursor,
                    **(
                        {"enrollment": stored_head["enrollment"]}
                        if "enrollment" in stored_head
                        else {}
                    ),
                ),
            )
        elif cursor != head:
            raise RecoveryRequiredError("recovery_pending")
        return cursor, at, found
    except FileNotFoundError:
        raise RecoveryRequiredError() from None


def record_revocation(
    data_dir: Pathish,
    *,
    kind: RevocationKind,
    owner_user_id: str,
    target_id: str,
    event_id: str | None = None,
    min_epoch: int | None = None,
    role: MemberRole | None = None,
    status: MemberStatus | None = None,
    min_version: int = 1,
    identity_aliases: tuple[str, ...] = (),
    revocation_dir: Pathish | None = None,
    now_ns: int | None = None,
    expected_deployment_id: str | None = None,
) -> RevocationReceipt:
    event = _event(
        kind,
        owner_user_id,
        target_id,
        event_id,
        min_epoch,
        role,
        status,
        min_version,
        identity_aliases,
        time_ns() if now_ns is None else now_ns,
    )
    try:
        layout = resolve_recovery_layout(data_dir, revocation_dir=revocation_dir)
        root = layout["revocation_dir"]
        if expected_deployment_id is not None and layout["deployment_id"] != expected_deployment_id:
            raise RecoveryRequiredError()
        if expected_deployment_id is None and layout["deployment_id"] is None:
            metadata = initialize_revocation_root(root)
            layout["deployment_id"] = metadata["deployment_id"]
        with _authority_lock(
            root, shared=False, create=expected_deployment_id is None
        ) as directory:
            if expected_deployment_id is not None:
                try:
                    deployment = _read_json(directory, "deployment.json")
                except FileNotFoundError:
                    raise RecoveryRequiredError() from None
                if (
                    not isinstance(deployment, dict)
                    or deployment.get("deployment_id") != expected_deployment_id
                ):
                    raise RecoveryRequiredError()
            name = "control" if kind in CONTROL_KINDS else "owners/" + owner_user_id
            registry = _registry_streams(
                root,
                layout["deployment_id"],
                skip=name,
                requested=event if event_id is not None else None,
            )
            registry = _enroll_stream(root, layout["deployment_id"], name, registry)
            path = root / name
            with _locked_stream(path) as directory:
                stream_id = registry["streams"][name]
                cursor, previous_at, found = _validate_stream(
                    directory,
                    stream_id,
                    None if kind in CONTROL_KINDS else owner_user_id,
                    adopt=True,
                    requested=event,
                )
                if found is not None:
                    return RevocationReceipt(
                        schema_version=1,
                        deployment_id=layout["deployment_id"],
                        event_id=event["event_id"],
                        cursor=found,
                        appended=False,
                    )
                event["at_ns"] = max(previous_at, event["at_ns"])
                frame = dict(
                    schema_version=1,
                    stream_id=stream_id,
                    seq=cursor["seq"] + 1,
                    previous_sha256=cursor["sha256"],
                    payload_bytes=len(_json(event)),
                    event=event,
                )
                frame["sha256"] = hashlib.sha256(_json(frame)).hexdigest()
                raw = _json(frame) + b"\n"
                if len(raw) > MAX_FRAME:
                    raise ValueError("revocation frame limit")
                fd = _file(directory, "revocations.jsonl", os.O_WRONLY | os.O_APPEND)
                try:
                    _write_all(fd, raw)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                cursor = RevocationCursor(
                    stream_id=stream_id, seq=frame["seq"], sha256=frame["sha256"]
                )
                stored_head = _read_json(directory, "head.json")
                _atomic(
                    directory,
                    "head.json",
                    dict(
                        cursor,
                        **(
                            {"enrollment": stored_head["enrollment"]}
                            if "enrollment" in stored_head
                            else {}
                        ),
                    ),
                )
                return RevocationReceipt(
                    schema_version=1,
                    deployment_id=layout["deployment_id"],
                    event_id=event["event_id"],
                    cursor=cursor,
                    appended=True,
                )
    except RevocationError:
        raise
    except OSError:
        raise RevocationIntegrityError("unsafe_path") from None
    except sqlite3.Error:
        raise RevocationIntegrityError() from None


@contextmanager
def _snapshot(layout, owner=None, *, all_owners=False, adopt=True):
    root, deployment = layout["revocation_dir"], layout["deployment_id"]
    if deployment is None:
        raise RecoveryRequiredError()
    with tempfile.TemporaryFile(mode="w+b") as spool:
        with _authority_lock(root, shared=True):
            cursors = {}
            _registry_streams(
                root,
                deployment,
                adopt=adopt,
                output=spool,
                cursors=cursors,
                select=lambda name: name == "control"
                or all_owners
                or name == "owners/" + str(owner),
            )
        spool.seek(0)
        yield spool, cursors


def _frames(spool):
    spool.seek(0)
    for line in spool:
        yield _decode(line)


def _cursor(frame):
    return RevocationCursor(stream_id=frame["stream_id"], seq=frame["seq"], sha256=frame["sha256"])


@contextmanager
def _read_snapshot(db):
    owned = not db.in_transaction
    if owned:
        db.execute("BEGIN DEFERRED")
    try:
        yield
    finally:
        if owned and db.in_transaction:
            db.execute("ROLLBACK")


def _meta_get(db, key, *, private=False):
    with _read_snapshot(db):
        table, field, value = (
            ("note_sync_cursors", "source_app", "cursor")
            if private
            else ("wb_runtime_meta", "key", "value")
        )
        row = next(bounded_rows(db, table, (value,), where=f"{field}=?", params=(key,)), None)
        return _decode(row[value]) if row else None


def _meta_put(db, key, value, *, private=False):
    encoded = _json(value).decode()
    if private:
        db.execute(
            "INSERT INTO note_sync_cursors VALUES(?,?,?) ON CONFLICT(source_app) DO UPDATE SET cursor=excluded.cursor,updated_at=excluded.updated_at",
            (key, encoded, time()),
        )
    else:
        db.execute(
            "INSERT INTO wb_runtime_meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, encoded),
        )


def _private_effect_present(db, event):
    kind, target = event["kind"], event["target_id"]
    if (
        kind == "judgment"
        and not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='agent_research_judgments'"
        ).fetchone()
    ):
        return private_identity_denied(db, kind, target)
    if (
        kind == "local_file"
        and not db.execute("SELECT 1 FROM sqlite_master WHERE name='local_files'").fetchone()
    ):
        return False
    if kind == "memory_suppression":
        if event["min_version"] <= time():
            return True
        return bool(
            db.execute(
                "SELECT 1 FROM agent_memory_suppressions WHERE slot_hmac=? AND expires_at>=?",
                (target, event["min_version"]),
            ).fetchone()
        )
    if not private_identity_denied(db, kind, target):
        return False
    for identity in _private_targets(db, event):
        if kind == "judgment":
            if db.execute(
                "SELECT 1 FROM agent_research_judgments WHERE judgment_id=?", (identity,)
            ).fetchone():
                return False
        elif kind == "note":
            if db.execute(
                "SELECT 1 FROM highlight_notes WHERE note_id=? AND (deleted_at IS NULL OR highlight_text!='' OR note_markdown!='')",
                (identity,),
            ).fetchone():
                return False
        elif kind == "memory":
            if db.execute(
                "SELECT 1 FROM agent_memories WHERE memory_id=? AND (state!='retracted' OR body!='' OR source_refs_json!='[]')",
                (identity,),
            ).fetchone():
                return False
        elif kind == "session":
            if db.execute(
                "SELECT 1 FROM agent_sessions WHERE session_id=? AND (deleted_at IS NULL OR title!='' OR summary!='' OR notepad_json!='{}' OR cold_storage_key IS NOT NULL)",
                (identity,),
            ).fetchone():
                return False
        elif kind == "kb_node":
            if db.execute("SELECT 1 FROM kb_nodes WHERE node_id=?", (identity,)).fetchone():
                return False
        elif kind == "local_file":
            if db.execute(
                "SELECT 1 FROM local_files WHERE file_id=? AND state!='deleted'", (identity,)
            ).fetchone():
                return False
            database = next(
                row[2] for row in db.execute("PRAGMA database_list") if row[1] == "main"
            )
            if _uuid(identity) and os.path.lexists(
                Path(database).parent / "local-files" / (identity + ".raw")
            ):
                return False
        elif kind == "report":
            if db.execute(
                "SELECT 1 FROM kb_sources WHERE source_type='report' AND source_id=? AND state!='deleted'",
                (identity,),
            ).fetchone():
                return False
    return True


def _applied(db, cursors, spool, *, private=False):
    with _read_snapshot(db):
        result = {}
        table, column = (
            ("note_sync_cursors", "source_app") if private else ("wb_runtime_meta", "key")
        )
        for row in bounded_rows(
            db, table, (column,), where=f"{column} GLOB ?", params=(PREFIX + "cursor:*",)
        ):
            stream_id = row[column].removeprefix(PREFIX + "cursor:")
            if stream_id not in cursors:
                raise RecoveryRequiredError("revocation_missing")
        for stream_id, head in cursors.items():
            saved = _meta_get(db, PREFIX + "cursor:" + stream_id, private=private)
            if saved is None:
                saved = _empty_cursor(stream_id)
            if (
                not isinstance(saved, dict)
                or set(saved) != {"stream_id", "seq", "sha256"}
                or saved["stream_id"] != stream_id
                or type(saved["seq"]) is not int
                or not 0 <= saved["seq"] <= head["seq"]
            ):
                raise RevocationIntegrityError("checkpoint_mismatch")
            if saved["seq"] == 0 and saved != _empty_cursor(stream_id):
                raise RevocationIntegrityError("checkpoint_mismatch")
            result[stream_id] = saved
        incomplete = set()
        roles = {}
        for frame in _frames(spool):
            saved = result[frame["stream_id"]]
            if saved["seq"] == frame["seq"] and saved != _cursor(frame):
                raise RevocationIntegrityError("checkpoint_mismatch")
            event = frame["event"]
            if event["kind"] == "enrollment":
                continue
            if not private and event["kind"] == "role_epoch":
                old = roles.get(event["owner_user_id"])
                if old is None or old["event"]["min_epoch"] < event["min_epoch"]:
                    roles[event["owner_user_id"]] = frame
            if frame["seq"] <= saved["seq"]:
                if private:
                    owner = db.execute(
                        "SELECT owner_user_id FROM agent_kb_meta WHERE singleton=1"
                    ).fetchone()[0]
                    if (
                        event["owner_user_id"] == owner
                        and event["kind"] not in {"pat", "role_epoch", "enrollment"}
                        and not _private_effect_present(db, event)
                    ):
                        incomplete.add(frame["stream_id"])
                elif event["kind"] in CONTROL_KINDS:
                    denial = _meta_get(db, control_denial_key(event["kind"], event["target_id"]))
                    if (
                        not denial
                        or event["kind"] == "role_epoch"
                        and denial["min_epoch"] < event["min_epoch"]
                    ):
                        incomplete.add(frame["stream_id"])
                    if event["kind"] == "pat":
                        for token in _targets(
                            db, "wb_notes_tokens", "token_id", "pat", event["target_id"]
                        ):
                            if db.execute(
                                "SELECT 1 FROM wb_notes_tokens WHERE token_id=? AND revoked_at IS NULL",
                                (token,),
                            ).fetchone():
                                incomplete.add(frame["stream_id"])
                    elif event["kind"] == "report":
                        for report in _targets(
                            db, "wb_research_reports", "report_id", "report", event["target_id"]
                        ):
                            if db.execute(
                                "SELECT 1 FROM wb_research_reports WHERE report_id=? AND delete_requested_at IS NULL",
                                (report,),
                            ).fetchone():
                                incomplete.add(frame["stream_id"])
        for owner, frame in roles.items():
            event = frame["event"]
            row = db.execute(
                "SELECT authz_version,role,status,is_admin FROM wb_auth_members WHERE user_id=?",
                (owner,),
            ).fetchone()
            if row and row[0] > event["min_epoch"]:
                raise RecoveryRequiredError("checkpoint_mismatch")
            if (
                row
                and result[frame["stream_id"]]["seq"] >= frame["seq"]
                and tuple(row)
                != (
                    event["min_epoch"],
                    event["role"],
                    event["status"],
                    int(event["role"] == "admin"),
                )
            ):
                incomplete.add(frame["stream_id"])
        for stream_id in incomplete:
            result[stream_id] = _empty_cursor(stream_id)
        return result


def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _targets(db, table, column, kind, selector):
    if _uuid(selector) and table != "kb_sources":
        return [selector]
    return list(
        {
            r[column]
            for r in bounded_rows(
                db,
                table,
                (column, "source_key") if table == "kb_sources" else (column,),
                where="source_type=?" if table == "kb_sources" else "1",
                params=(kind,) if table == "kb_sources" else (),
            )
            if any(
                value is not None and revocation_selector(kind, value) == selector
                for name, value in r.items()
                if name != "_rowid"
            )
        }
    )


def _research_adapter(data, artifact_root):
    from ..research.files import ReportFiles
    from ..research.storage import ResearchStore

    store = ResearchStore.__new__(ResearchStore)
    store.clock = time
    store.path = Path(data) / "workbench.sqlite3"
    store.files = ReportFiles(artifact_root)
    return store


def _parent_selector(kind, identity):
    return "report:" + hashlib.sha256(_json(["legacy-parent", kind, identity])).hexdigest()


def _apply_parent_report(db, event, data, artifacts, revocation_dir):
    target, owner = event["target_id"], event["owner_user_id"]
    if _uuid(target):
        return False
    store = None
    for kind, query in (
        (
            "study",
            "SELECT id FROM wb_research_studies UNION SELECT study_id FROM wb_research_reports UNION SELECT study_id FROM wb_research_jobs UNION SELECT study_id FROM wb_research_tombstones",
        ),
        ("conversation", "SELECT id FROM wb_research_conversations"),
    ):
        for row in db.execute(query):
            parent = row[0]
            if _parent_selector(kind, parent) != target:
                continue
            if store is None:
                store = _research_adapter(data, artifacts)
            if kind == "study":
                children = db.execute(
                    "SELECT report_id FROM wb_research_reports WHERE study_id=? AND owner_user_id=? UNION SELECT id FROM wb_research_jobs WHERE study_id=? AND owner_user_id=? UNION SELECT job_id FROM wb_research_deliveries WHERE study_id=? AND owner_user_id=?",
                    (parent, owner, parent, owner, parent, owner),
                )
                study = parent
            else:
                saved = db.execute(
                    "SELECT storage_study_id FROM wb_research_conversations WHERE id=? AND owner_user_id=?",
                    (parent, owner),
                ).fetchone()
                if saved is None:
                    raise RevocationConflictError()
                study = saved[0]
                children = db.execute(
                    "SELECT job_id FROM wb_research_conversation_jobs WHERE conversation_id=?",
                    (parent,),
                )
            for child in children:
                record_revocation(
                    data,
                    kind="report",
                    owner_user_id=owner,
                    target_id=child[0],
                    revocation_dir=revocation_dir,
                    now_ns=event["at_ns"],
                )
                child_event = _event(
                    "report", owner, child[0], None, None, None, None, 1, (), event["at_ns"]
                )
                _apply_control(db, child_event, data, artifacts, revocation_dir=revocation_dir)
            store._apply_fact(
                db,
                dict(
                    kind=kind,
                    objectId=parent,
                    ownerUserId=owner,
                    studyId=study,
                    at=event["at_ns"] / 1_000_000_000,
                    reason="deleted",
                ),
            )
            return True
    return False


def _apply_control(db, event, data, artifact_root, *, revocation_dir=None):
    kind, owner, target = event["kind"], event["owner_user_id"], event["target_id"]
    now = event["at_ns"] / 1_000_000_000
    if kind == "pat":
        _meta_put(db, control_denial_key(kind, target), True)
        for token in _targets(db, "wb_notes_tokens", "token_id", kind, target):
            row = db.execute(
                "SELECT owner_user_id FROM wb_notes_tokens WHERE token_id=?", (token,)
            ).fetchone()
            if row and row[0] != owner:
                raise RevocationConflictError()
            db.execute(
                "UPDATE wb_notes_tokens SET revoked_at=COALESCE(revoked_at,?) WHERE token_id=?",
                (now, token),
            )
    elif kind == "role_epoch":
        key = control_denial_key(kind, target)
        saved = _meta_get(db, key)
        if (
            saved
            and saved["min_epoch"] == event["min_epoch"]
            and (saved["role"], saved["status"]) != (event["role"], event["status"])
        ):
            raise RevocationConflictError()
        if saved and saved["min_epoch"] > event["min_epoch"]:
            return
        _meta_put(db, key, {k: event[k] for k in ("min_epoch", "role", "status")})
        db.execute(
            "UPDATE wb_auth_members SET role=?,status=?,is_admin=?,authz_version=? WHERE user_id=?",
            (
                event["role"],
                event["status"],
                int(event["role"] == "admin"),
                event["min_epoch"],
                owner,
            ),
        )
        # The epoch invalidates cookies and PATs while preserving the existing
        # authz_stale error precedence. Explicit PAT revocation has its own denial.
        db.execute(
            "DELETE FROM wb_agent_stream_leases WHERE owner_user_id=? AND (authz_version<? OR ?='disabled')",
            (owner, event["min_epoch"], event["status"]),
        )
    elif kind == "session":
        if "wb_agent_usage_ledger" not in _tables(db):
            return
        sessions = set(_targets(db, "wb_agent_usage_ledger", "session_id", kind, target))
        for identity in sessions:
            db.execute(
                "DELETE FROM wb_agent_stream_leases WHERE owner_user_id=? AND turn_id IN (SELECT turn_id FROM wb_agent_usage_ledger WHERE owner_user_id=? AND session_id=?)",
                (owner, owner, identity),
            )
            db.execute(
                "UPDATE wb_agent_usage_ledger SET state='released',charged_turn=0,reserved_tokens=0,reserved_cost_nusd=0,error_code='source_deleted',settled_at=? WHERE owner_user_id=? AND session_id=? AND state='reserved' AND started=0 AND NOT EXISTS(SELECT 1 FROM wb_agent_calls c WHERE c.turn_id=wb_agent_usage_ledger.turn_id)",
                (now, owner, identity),
            )
    elif kind == "report":
        _meta_put(db, control_denial_key(kind, target), dict(owner_user_id=owner))
        if _apply_parent_report(db, event, data, artifact_root, revocation_dir):
            return
        store = _research_adapter(data, artifact_root)
        targets = set(_targets(db, "wb_research_reports", "report_id", kind, target))
        targets.update(_targets(db, "wb_research_jobs", "id", kind, target))
        for identity in targets:
            row = db.execute(
                "SELECT owner_user_id,study_id FROM wb_research_reports WHERE report_id=? UNION ALL SELECT owner_user_id,study_id FROM wb_research_jobs WHERE id=? UNION ALL SELECT owner_user_id,study_id FROM wb_research_deliveries WHERE job_id=? UNION ALL SELECT owner_user_id,study_id FROM wb_artifact_operations WHERE report_id=? UNION ALL SELECT owner_user_id,study_id FROM wb_research_tombstones WHERE object_id=? LIMIT 1",
                (identity, identity, identity, identity, identity),
            ).fetchone()
            if row and row[0] != owner:
                raise RevocationConflictError()
            study = row[1] if row else identity
            fact = dict(
                kind="job",
                objectId=identity,
                ownerUserId=owner,
                studyId=study,
                at=now,
                reason="deleted",
            )
            store._apply_fact(db, fact)
            if _uuid(identity):
                store.files.purge(identity)
            db.execute("DELETE FROM wb_research_artifacts WHERE report_id=?", (identity,))
            db.execute("DELETE FROM wb_research_reports WHERE report_id=?", (identity,))
            db.execute(
                "UPDATE wb_artifact_operations SET state='complete',manifest_json='{}',report_version=NULL,lease_token=NULL,lease_until=NULL WHERE report_id=?",
                (identity,),
            )


@contextmanager
def _savepoint(db):
    name = "replay_" + uuid4().hex
    db.execute(f"SAVEPOINT {name}")
    try:
        yield
        db.execute(f"RELEASE {name}")
    except BaseException:
        db.execute(f"ROLLBACK TO {name}")
        db.execute(f"RELEASE {name}")
        raise


def _control_snapshot_apply(db, spool, cursors, data, artifacts, *, layout=None, batch_size=100):
    if "wb_runtime_meta" not in _tables(db):
        raise RevocationReplayError("schema_invalid")
    applied, already = 0, None
    first = True
    while True:
        with ExitStack() as stack:
            # The caller already validated this snapshot. Reopen only after a
            # replay batch; the writer path below always takes a fresh snapshot.
            if layout is not None and not first:
                current, heads = stack.enter_context(_snapshot(layout))
            else:
                current, heads = spool, cursors
            first = False
            try:
                saved = _applied(db, heads, current)
            except (RevocationIntegrityError, RecoveryRequiredError):
                if layout is None:
                    raise
                # Another authorized writer can commit a newer epoch or cursor
                # after this read-only snapshot. Recheck fresh authority under
                # the SQLite writer lock before treating it as lost evidence.
                saved = {}
            if already is None and saved:
                already = sum(
                    1
                    for f in _frames(current)
                    if f["event"]["kind"] in CONTROL_KINDS | {"session"}
                    and f["seq"] <= saved[f["stream_id"]]["seq"]
                )
            if saved and all(saved[key] == cursor for key, cursor in heads.items()):
                return applied, already or 0
        with writer_transaction(db), ExitStack() as stack:
            if layout is not None:
                current, heads = stack.enter_context(_snapshot(layout))
            else:
                current, heads = spool, cursors
            saved = _applied(db, heads, current)
            epochs = {}
            for frame in _frames(current):
                event = frame["event"]
                if event["kind"] == "role_epoch":
                    old = epochs.get(event["owner_user_id"])
                    if old is None or event["min_epoch"] > old[0]:
                        epochs[event["owner_user_id"]] = (
                            event["min_epoch"],
                            event["role"],
                            event["status"],
                        )
            for owner, decision in epochs.items():
                row = db.execute(
                    "SELECT authz_version FROM wb_auth_members WHERE user_id=?", (owner,)
                ).fetchone()
                if row and row[0] > decision[0]:
                    raise RecoveryRequiredError("checkpoint_mismatch")
            scanned = 0
            for frame in _frames(current):
                if frame["seq"] <= saved[frame["stream_id"]]["seq"]:
                    continue
                event = frame["event"]
                relevant = event["kind"] in CONTROL_KINDS | {"session"}
                if relevant:
                    if event["kind"] == "role_epoch":
                        decision = epochs[event["owner_user_id"]]
                        event = {
                            **event,
                            "min_epoch": decision[0],
                            "role": decision[1],
                            "status": decision[2],
                        }
                    _apply_control(
                        db,
                        event,
                        data,
                        artifacts,
                        revocation_dir=layout["revocation_dir"] if layout else None,
                    )
                applied += int(relevant)
                saved[frame["stream_id"]] = _cursor(frame)
                scanned += 1
                if scanned >= batch_size:
                    break
            for stream_id, cursor in saved.items():
                _meta_put(db, PREFIX + "cursor:" + stream_id, cursor)


def _tombstone(db, kind, identity, now, version=1):
    db.execute(
        "INSERT INTO kb_tombstones VALUES(?,?,?,1,?) ON CONFLICT(source_type,source_id) DO UPDATE SET permanently_blocked=1,version=max(version,excluded.version)",
        (kind, identity, version, now),
    )


def private_identity_denied(db, kind, identity):
    return (
        db.execute(
            "SELECT 1 FROM kb_tombstones WHERE source_type=? AND source_id IN (?,?,?) AND permanently_blocked=1",
            (kind, identity, kind + ":" + identity, revocation_selector(kind, identity)),
        ).fetchone()
        is not None
    )


def _bound_kb(data, db):
    """Reuse cleanup primitives on the already pinned connection without a pool."""
    from .user_kb_store import UserKBStore

    class BoundKB(UserKBStore):
        _replaying = True

        def __init__(self):
            self.data_dir, self.clock = Path(data), time
            self.revocation_dir = None

        @contextmanager
        def connection(self, owner_user_id):
            yield db

        def delete_highlight_note(
            self, owner_user_id, note_id=None, *, version, now=None, **kwargs
        ):
            # Replay is an authoritative denial, not a new optimistic user edit.
            # Preserve the source version; Notes publishes its deleted HEAD.
            row = db.execute(
                "SELECT version FROM highlight_notes WHERE note_id=?", (note_id,)
            ).fetchone()
            _scrub_note(self, db, note_id, self._now(now), row[0] if row else version)
            return dict(result_code="deleted", note_id=note_id, version=row[0] if row else version)

    return BoundKB()


def _scrub_note(store, db, identity, now, version):
    from .note_sync import item_key

    note = next(
        bounded_rows(
            db,
            "highlight_notes",
            ("source_app", "external_note_id"),
            where="note_id=?",
            params=(identity,),
        ),
        None,
    )
    _tombstone(db, "note", identity, now, version)
    if note:
        alias = note_revocation_identity(note["source_app"], note["external_note_id"])
        _tombstone(db, "note", alias, now, version)
        store._redact_note_metadata(db, identity, now)
        key = item_key(note["source_app"], note["external_note_id"])
        record = _meta_get(db, key, private=True)
        if record:
            record["indexState"] = "deleted"
            db.execute(
                "UPDATE note_sync_cursors SET cursor=? WHERE source_app=?",
                (_json(record).decode(), key),
            )
    db.execute(
        "UPDATE highlight_notes SET highlight_text='',note_markdown='',deleted_at=COALESCE(deleted_at,?),updated_at=?,version=max(version,?) WHERE note_id=?",
        (now, now, version, identity),
    )
    store._delete_nodes(
        db, [r[0] for r in db.execute("SELECT node_id FROM kb_nodes WHERE note_id=?", (identity,))]
    )
    db.execute(
        "DELETE FROM agent_source_refs WHERE target_type='note' AND target_id=?", (identity,)
    )
    db.execute("UPDATE note_write_receipts SET result_code='deleted' WHERE note_id=?", (identity,))


def _private_targets(db, event):
    kind, target = event["kind"], event["target_id"]
    if (
        kind == "judgment"
        and not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='agent_research_judgments'"
        ).fetchone()
    ):
        return set()
    table, column = {
        "report": ("kb_sources", "source_id"),
        "note": ("highlight_notes", "note_id"),
        "memory": ("agent_memories", "memory_id"),
        "session": ("agent_sessions", "session_id"),
        "kb_node": ("kb_nodes", "node_id"),
        "local_file": ("local_files", "file_id"),
        "judgment": ("agent_research_judgments", "judgment_id"),
    }[kind]
    targets = set(_targets(db, table, column, kind, target))
    if kind == "report" and not _uuid(target):
        targets.update(
            row["source_id"]
            for row in bounded_rows(
                db,
                "kb_sources",
                ("source_id", "study_id"),
                where="source_type='report' AND study_id IS NOT NULL",
            )
            if _parent_selector("study", row["study_id"]) == target
        )
    if kind == "note":
        aliases = {target, *event["identity_aliases"]}
        if _uuid(target):
            original = next(
                bounded_rows(
                    db,
                    "highlight_notes",
                    ("source_app", "external_note_id"),
                    where="note_id=?",
                    params=(target,),
                ),
                None,
            )
            if original and aliases <= {
                target,
                note_revocation_identity(original["source_app"], original["external_note_id"]),
            }:
                return targets
        targets.update(
            row["note_id"]
            for row in bounded_rows(
                db, "highlight_notes", ("note_id", "source_app", "external_note_id")
            )
            if note_revocation_identity(row["source_app"], row["external_note_id"]) in aliases
        )
    return targets


def _scrub_identity_copies(store, db, identities, now, *, kind=None):
    # Source references name source keys, never raw object IDs of another kind.
    if kind is None:
        raise ValueError("typed identity required")
    sources = {
        row["source_key"]
        for row in bounded_rows(
            db, "kb_sources", ("source_key", "source_id"), where="source_type=?", params=(kind,)
        )
        if row["source_id"] in identities
        or revocation_selector(kind, row["source_id"]) in identities
    }
    if kind == "local_file":
        from .user_kb_store import _derived_sources

        sources |= {child for source in tuple(sources) for child in _derived_sources(db, source)}
    typed_identities = {kind: identities, "source": sources}

    from ..agent_skills.material_manifest import revoke_manifests
    from ..project_judgments.revocation import revoke_sources

    revoke_manifests(db, sources)
    revoke_sources(store, db, sources, now)

    def linked(target_type, target_id):
        return any(
            db.execute(
                "SELECT 1 FROM agent_source_refs WHERE source_id=? AND target_type=? AND target_id=?",
                (source, target_type, target_id),
            ).fetchone()
            for source in sources
        )

    for table, target_type, identity in (
        ("agent_memories", "memory", "memory_id"),
        ("agent_messages", "message", "message_id"),
        ("agent_tool_calls", "tool", "call_id"),
        ("agent_turn_events", "event", "turn_id"),
        ("agent_sessions", "notepad", "session_id"),
        ("kb_nodes", "node", "node_id"),
        ("highlight_notes", "note", "note_id"),
    ):
        columns = replay_projection(table)
        target_sql = (
            f"{table}.turn_id || ':' || {table}.seq"
            if target_type == "event"
            else f"{table}.{identity}"
        )
        predicates = [
            f"EXISTS (SELECT 1 FROM agent_source_refs r WHERE r.source_id IN (SELECT value FROM json_each(?)) AND r.target_type=? AND r.target_id={target_sql})"
        ]
        parameters = [_json(sorted(sources)).decode(), target_type]
        for column in columns:
            if column in JSON_FIELDS:
                predicates.append(f"{column} NOT IN ('[]','{{}}')")
            elif (
                column != identity
                and column in FIELD_KINDS
                and (kind is None or FIELD_KINDS[column] in {kind, "source"})
            ):
                if FIELD_KINDS[column] == "source":
                    predicates.append(f"{column} IN (SELECT value FROM json_each(?))")
                    parameters.append(_json(sorted(sources)).decode())
                else:
                    predicates.append(f"{column} IS NOT NULL")
        for row in bounded_rows(
            db,
            table,
            columns,
            where=" OR ".join(predicates),
            params=parameters,
        ):
            target = f"{row['turn_id']}:{row['seq']}" if target_type == "event" else row[identity]
            # The row's primary key is identity, not a reference to another kind.
            evidence = {k: v for k, v in row.items() if k not in {identity, "_rowid", "seq"}}
            if not linked(target_type, target) and not references(evidence, typed_identities):
                continue
            if table == "agent_memories":
                store._undo_memory(db, target, now)
            elif table == "agent_messages":
                db.execute(
                    "UPDATE agent_messages SET body='',source_refs_json='[]' WHERE rowid=?",
                    (row["_rowid"],),
                )
            elif table == "agent_tool_calls":
                db.execute(
                    "UPDATE agent_tool_calls SET input_json='{}',output_json='{}',source_refs_json='[]' WHERE rowid=?",
                    (row["_rowid"],),
                )
            elif table == "agent_turn_events":
                db.execute(
                    "UPDATE agent_turn_events SET payload_json='{}',source_refs_json='[]' WHERE rowid=?",
                    (row["_rowid"],),
                )
            elif table == "agent_sessions":
                db.execute(
                    "UPDATE agent_sessions SET notepad_json='{}',summary='' WHERE rowid=?",
                    (row["_rowid"],),
                )
            elif table == "kb_nodes":
                if kind == "local_file":
                    note = db.execute(
                        "SELECT note_id,retention_class,kind FROM kb_nodes WHERE node_id=?",
                        (target,),
                    ).fetchone()
                    if note and note["note_id"] and note["retention_class"] == "user_note":
                        continue
                store._delete_nodes(db, [target])
            elif table == "highlight_notes":
                if kind == "local_file":
                    db.execute(
                        "UPDATE highlight_notes SET highlight_text='',source_archived=1,updated_at=? WHERE note_id=?",
                        (now, target),
                    )
                else:
                    _scrub_note(store, db, target, now, row["version"])


def _apply_private(db, event, data):
    from .cold_retention import (
        _cold_directory,
        _rewrite_cold_sessions,
        _scrub_hot,
        purge_deleted_report,
    )
    from .user_kb_store import _derived_sources, _rebuild_fts

    kind, owner, target = event["kind"], event["owner_user_id"], event["target_id"]
    now, version = event["at_ns"] / 1_000_000_000, event["min_version"]
    store = _bound_kb(data, db)
    if kind == "judgment":
        from ..project_judgments.revocation import erase_judgment

        with store.transaction(owner):
            for identity in _private_targets(db, event):
                erase_judgment(store, db, owner, identity, now)
            _tombstone(db, kind, target, now, version)
        return
    if kind == "local_file":
        from ..local_files.lifecycle import purge_file

        with store.transaction(owner):
            from ..local_files.schema import install_schema as install_local_files

            install_local_files(db)
            _tombstone(db, kind, target, now, version)
            targets = _private_targets(db, event)
        for identity in targets:
            purge_file(store, db, owner, identity, now)
        _rewrite_cold_sessions(store, owner, (kind, target), now=now)
        return
    if kind == "memory_suppression":
        from .memory_records import replay_suppression

        with store.transaction(owner):
            replay_suppression(db, event, time())
        return
    with store.transaction(owner) as db:
        targets = _private_targets(db, event)
        newly_denied = not private_identity_denied(db, kind, target)
        for identity in {target, *event["identity_aliases"], *targets}:
            _tombstone(db, kind, identity, now, version)
            if kind in {"report", "session", "memory"}:
                _tombstone(db, kind, kind + ":" + identity, now, version)
        if newly_denied:
            store._bump(db, generation=True)
    if kind == "report":
        for identity in targets:
            purge_deleted_report(store, owner, identity, now=now, write_private_journal=False)
        with store.transaction(owner):
            _scrub_identity_copies(store, db, {target, *targets}, now, kind=kind)
        _rewrite_cold_sessions(store, owner, (kind, target), now=now)
        return
    with store.transaction(owner):
        _scrub_identity_copies(
            store, db, {target, *targets, *event["identity_aliases"]}, now, kind=kind
        )
        for identity in targets:
            # Object-backed sources and explicit provenance participate in the same
            # transitive erasure as report sources, before their edges are removed.
            sources = [
                r[0]
                for r in db.execute(
                    "SELECT source_key FROM kb_sources WHERE source_type=? AND (source_id=? OR source_key=?)",
                    (kind, identity, kind + ":" + identity),
                )
            ]
            for source in sources:
                for derived in _derived_sources(db, source):
                    row = db.execute(
                        "SELECT source_type,source_id FROM kb_sources WHERE source_key=?",
                        (derived,),
                    ).fetchone()
                    _tombstone(db, row[0], row[1], now, version)
                    db.execute(
                        "UPDATE kb_sources SET state='deleted',title='',updated_at=? WHERE source_key=?",
                        (now, derived),
                    )
                _scrub_hot(store, db, source, now, deleted=True)
                store._delete_nodes(
                    db,
                    [
                        r[0]
                        for r in db.execute(
                            "SELECT node_id FROM kb_nodes WHERE source_id=?", (source,)
                        )
                    ],
                )
            if kind == "note":
                _scrub_note(store, db, identity, now, version)
            elif kind == "memory":
                store._undo_memory(db, identity, now)
            elif kind == "kb_node":
                descendants = [
                    r[0]
                    for r in db.execute(
                        "WITH RECURSIVE subtree(id,node_id) AS (SELECT id,node_id FROM kb_nodes WHERE node_id=? UNION SELECT n.id,n.node_id FROM kb_nodes n JOIN subtree s ON n.parent_id=s.id) SELECT node_id FROM subtree",
                        (identity,),
                    )
                ]
                for descendant in descendants:
                    _tombstone(db, kind, descendant, now, version)
                    _tombstone(db, kind, revocation_selector(kind, descendant), now, version)
                store._delete_nodes(db, descendants)
            elif kind == "session":
                from ..agent_skills.run_revocation import revoke_scope

                revoke_scope(db, reason="session_deleted", session=identity, now=now)
                for row in db.execute(
                    "SELECT memory_id FROM agent_memories WHERE session_id=?", (identity,)
                ):
                    store._undo_memory(db, row[0], now)
                row = db.execute(
                    "SELECT cold_storage_key FROM agent_sessions WHERE session_id=?", (identity,)
                ).fetchone()
                if row and row[0]:
                    with _cold_directory(store, owner, row[0]) as (directory, filename):
                        try:
                            os.unlink(filename, dir_fd=directory)
                        except FileNotFoundError:
                            pass
                        os.fsync(directory)
                store._delete_nodes(
                    db,
                    [
                        r[0]
                        for r in db.execute(
                            "SELECT node_id FROM kb_nodes WHERE session_id=?", (identity,)
                        )
                    ],
                )
                db.execute("DELETE FROM agent_messages WHERE session_id=?", (identity,))
                db.execute("DELETE FROM agent_turns WHERE session_id=?", (identity,))
                db.execute(
                    "UPDATE agent_sessions SET title='',summary='',notepad_json='{}',deleted_at=COALESCE(deleted_at,?),cold_storage_key=NULL,cold_sha256=NULL WHERE session_id=?",
                    (now, identity),
                )
        _rebuild_fts(db)
    # The marker is advanced only after recoverable cold rewrites are durable.
    for identity in {target, *targets, *event["identity_aliases"]}:
        _rewrite_cold_sessions(store, owner, (kind, identity), now=now)
    with store.transaction(owner):
        db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts,rank) VALUES('integrity-check',1)")


def _owner_snapshot_apply(db, spool, cursors, data, owner):
    from .cold_retention import _cold_operations_lock, _reconcile_rewrites

    store = _bound_kb(data, db)
    saved = _applied(db, cursors, spool, private=True)
    if _exists(Path(data) / "private-agents" / owner / "cold" / ".rewrite-intents"):
        with _cold_operations_lock(store, owner):
            _reconcile_rewrites(store, owner)
    applied = already = 0
    if all(saved[key] == cursor for key, cursor in cursors.items()):
        return 0, sum(
            1
            for f in _frames(spool)
            if f["event"]["owner_user_id"] == owner
            and f["event"]["kind"] not in {"pat", "role_epoch", "enrollment"}
        )
    with _cold_operations_lock(store, owner):
        _reconcile_rewrites(store, owner)
    for frame in _frames(spool):
        event = frame["event"]
        if (
            event["owner_user_id"] == owner
            and event["kind"] == "role_epoch"
            and frame["seq"] > saved[frame["stream_id"]]["seq"]
        ):
            from ..agent_skills.run_revocation import revoke_scope

            with writer_transaction(db):
                revoke_scope(db, reason="authorization_revoked", epoch=event["min_epoch"])
        relevant = event["owner_user_id"] == owner and event["kind"] not in {
            "pat",
            "role_epoch",
            "enrollment",
        }
        if frame["seq"] <= saved[frame["stream_id"]]["seq"]:
            already += int(relevant)
            continue
        if relevant:
            _apply_private(db, event, data)
            applied += 1
    with writer_transaction(db):
        for stream_id, cursor in cursors.items():
            _meta_put(db, PREFIX + "cursor:" + stream_id, cursor, private=True)
    return applied, already


@contextmanager
def _legacy_snapshot(path, *, owner=None, prefix_bytes=None):
    """Validate legacy bytes, optionally a checkpointed prefix, into an on-disk snapshot."""
    import io

    from ..research.journal import records

    with tempfile.TemporaryFile(mode="w+b") as spool:
        digest, count, size = hashlib.sha256(), 0, 0
        with _directory(path.parent, private=owner is not None) as directory:
            with os.fdopen(_file(directory, path.name, os.O_RDONLY), "rb") as stream:
                _flock(stream.fileno(), fcntl.LOCK_SH)
                limit = MAX_FRAME if owner else 1024 * 1024
                while prefix_bytes is None or size < prefix_bytes:
                    raw = stream.readline(limit + 1)
                    if not raw:
                        break
                    if len(raw) > limit or not raw.endswith(b"\n"):
                        raise RevocationIntegrityError()
                    digest.update(raw)
                    size += len(raw)
                    if not raw.strip():
                        continue
                    decoded = _decode(raw)
                    if owner is None:
                        try:
                            _, fact = next(records(io.BytesIO(raw)))
                        except (ValueError, StopIteration):
                            raise RevocationIntegrityError() from None
                    else:
                        if (
                            not isinstance(decoded, dict)
                            or set(decoded) != {"privateJournalVersion", "bytes", "sha256", "fact"}
                            or type(decoded["privateJournalVersion"]) is not int
                            or decoded["privateJournalVersion"] != 1
                        ):
                            raise RevocationIntegrityError()
                        fact = decoded["fact"]
                        if (
                            not isinstance(fact, dict)
                            or set(fact) != {"ownerUserId", "kind", "objectId", "at"}
                            or fact["kind"] != "report"
                            or fact["ownerUserId"] != owner
                            or not isinstance(fact["objectId"], str)
                            or not 1 <= len(fact["objectId"]) <= 200
                            or type(fact["at"]) not in (int, float)
                            or not math.isfinite(fact["at"])
                            or fact["at"] < 0
                            or type(decoded["bytes"]) is not int
                            or decoded["bytes"] != len(_json(fact))
                            or decoded["sha256"] != hashlib.sha256(_json(fact)).hexdigest()
                        ):
                            raise RevocationIntegrityError()
                    spool.write(_json(fact) + b"\n")
                    count += 1
        spool.seek(0)
        yield spool, dict(sha256=digest.hexdigest(), bytes=size, count=count)


def _legacy_paths(data, owner=None, research_journal=None):
    data = Path(data)
    paths = []
    if owner:
        path = data / "private-agents" / owner / "private-deletions.jsonl"
        if _exists(path):
            paths.append((path, owner))
    if research_journal is not None:
        if _exists(research_journal):
            paths.append((_path(research_journal), None))
    else:
        candidates = set(data.glob("*.deletions.jsonl"))
        conventional = data / "research-deletions.jsonl"
        if _exists(conventional):
            candidates.add(conventional)
        paths.extend((path, None) for path in sorted(candidates))
        nested = data / "revocations" / "research-deletions.jsonl"
        if _exists(nested):
            paths.append((nested, None))
    return paths


def _private_legacy_paths(data):
    result = []
    parent = Path(data) / "private-agents"
    if _exists(parent):
        with _directory(parent) as directory:
            for owner in sorted(os.listdir(directory)):
                if not _uuid(owner):
                    raise RevocationIntegrityError("unsafe_path")
                path = parent / owner / "private-deletions.jsonl"
                if _exists(path):
                    result.append((path, owner))
    return result


def _legacy_key(path, owner):
    return PREFIX + "legacy:" + hashlib.sha256(_json([owner, path.name])).hexdigest()


def import_legacy_journals(
    data_dir: Pathish,
    *,
    owner_user_id: str | None = None,
    revocation_dir: Pathish | None = None,
    research_journal: Pathish | None = None,
    include_private: bool = True,
    connection: sqlite3.Connection | None = None,
    expected_deployment_id: str | None = None,
):
    imported, _ = _import_legacy_journals(
        data_dir,
        owner_user_id=owner_user_id,
        revocation_dir=revocation_dir,
        research_journal=research_journal,
        include_private=include_private,
        connection=connection,
        expected_deployment_id=expected_deployment_id,
    )
    return imported


def _import_legacy_journals(
    data_dir: Pathish,
    *,
    owner_user_id: str | None = None,
    revocation_dir: Pathish | None = None,
    research_journal: Pathish | None = None,
    include_private: bool = True,
    connection: sqlite3.Connection | None = None,
    expected_deployment_id: str | None = None,
) -> tuple[int, str | None]:
    if owner_user_id is not None:
        _owner(owner_user_id)
    if (
        expected_deployment_id is not None
        and resolve_recovery_layout(data_dir, revocation_dir=revocation_dir)["deployment_id"]
        != expected_deployment_id
    ):
        raise RecoveryRequiredError()
    imported = 0
    active_deployment = expected_deployment_id
    paths = _legacy_paths(data_dir, owner_user_id, research_journal)
    if owner_user_id is None and include_private:
        paths.extend(_private_legacy_paths(data_dir))
    private_destination = connection is not None and "note_sync_cursors" in _tables(connection)
    # Validate all sources first without retaining one descriptor per owner.
    for path, owner in paths:
        with _legacy_snapshot(path, owner=owner):
            pass
    for path, owner in paths:
        with _legacy_snapshot(path, owner=owner) as (spool, cursor):
            if (
                connection is not None
                and _meta_get(connection, _legacy_key(path, owner), private=private_destination)
                == cursor
            ):
                continue
            for raw in spool:
                fact = _decode(raw)
                if fact.get("reason") == "expired":
                    continue
                if not _uuid(fact["ownerUserId"]):
                    # Pre-v4 research fixtures can use non-UUID members; their
                    # original journal remains authoritative for that schema.
                    continue
                receipt = record_revocation(
                    data_dir,
                    kind="report",
                    owner_user_id=fact["ownerUserId"],
                    target_id=_parent_selector(fact["kind"], fact["objectId"])
                    if fact["kind"] in {"study", "conversation"}
                    else fact["objectId"],
                    event_id=hashlib.sha256(
                        _json(["legacy-private" if owner else "legacy-research", fact])
                    ).hexdigest(),
                    revocation_dir=revocation_dir,
                    now_ns=int(fact["at"] * 1_000_000_000),
                    expected_deployment_id=active_deployment,
                )
                active_deployment = active_deployment or receipt["deployment_id"]
                imported += receipt["appended"]
    return imported, active_deployment


def _legacy_control_apply(
    db,
    data,
    artifacts,
    revocation_dir,
    research_journal=None,
    *,
    expected_deployment_id: str | None = None,
):
    applied = 0
    for path, owner in _legacy_paths(data, research_journal=research_journal):
        with _legacy_snapshot(path) as (spool, cursor):
            key = _legacy_key(path, owner)
            if _meta_get(db, key) == cursor:
                continue
            store = _research_adapter(data, artifacts)
            with writer_transaction(db):
                for raw in spool:
                    fact = _decode(raw)
                    if fact["reason"] != "expired" and _uuid(fact["ownerUserId"]):
                        if fact["kind"] == "study":
                            rows = db.execute(
                                "SELECT report_id FROM wb_research_reports WHERE study_id=? AND owner_user_id=? UNION SELECT id FROM wb_research_jobs WHERE study_id=? AND owner_user_id=?",
                                (
                                    fact["studyId"],
                                    fact["ownerUserId"],
                                    fact["studyId"],
                                    fact["ownerUserId"],
                                ),
                            )
                        elif fact["kind"] == "conversation":
                            rows = db.execute(
                                "SELECT job_id FROM wb_research_conversation_jobs WHERE conversation_id=?",
                                (fact["objectId"],),
                            )
                        else:
                            rows = [(fact["objectId"],)]
                        for row in rows:
                            record_revocation(
                                data,
                                kind="report",
                                owner_user_id=fact["ownerUserId"],
                                target_id=row[0],
                                revocation_dir=revocation_dir,
                                expected_deployment_id=expected_deployment_id,
                            )
                    store._apply_fact(db, fact)
                    applied += 1
                _meta_put(db, key, cursor)
    # Expiry is a file purge, not a permanent report revocation. Finish it before
    # the recovery gate returns, including a retry after the journal checkpoint
    # was committed but a prior filesystem purge failed.
    pending_expiry = (
        "SELECT o.report_id,t.deleted_at FROM wb_artifact_operations o "
        "JOIN wb_research_tombstones t ON t.object_id=o.report_id AND t.owner_user_id=o.owner_user_id "
        "WHERE o.kind='purge' AND t.kind='report' AND t.reason='expired' "
        "AND (o.state!='complete' OR EXISTS(SELECT 1 FROM wb_research_reports r WHERE r.report_id=o.report_id AND r.content_state='deleting')) "
        "AND NOT EXISTS(SELECT 1 FROM wb_research_tombstones d WHERE d.owner_user_id=o.owner_user_id AND d.reason!='expired' "
        "AND ((d.kind IN ('job','report') AND d.object_id=o.report_id) OR (d.kind='study' AND d.object_id=o.study_id)))"
    )
    if db.execute(pending_expiry).fetchone() is None:
        return applied
    with writer_transaction(db):
        rows = db.execute(pending_expiry).fetchall()
        store = _research_adapter(data, artifacts)
        for identity, expired_at in rows:
            store.files.purge(identity)
            db.execute("DELETE FROM wb_research_artifacts WHERE report_id=?", (identity,))
            db.execute(
                "UPDATE wb_research_reports SET content_state='unavailable',delete_requested_at=NULL,archive_state='archived',archived_at=COALESCE(archived_at,?) WHERE report_id=?",
                (expired_at, identity),
            )
            db.execute(
                "UPDATE wb_artifact_operations SET state='complete',manifest_json='{}',report_version=NULL,lease_token=NULL,lease_until=NULL,error_code=NULL WHERE report_id=?",
                (identity,),
            )
    return applied


def _has_state(data, revocation_dir=None, owner=None, research_journal=None):
    layout = resolve_recovery_layout(data, revocation_dir=revocation_dir)
    return layout, bool(
        layout["enrolled"]
        or layout["deployment_id"]
        or _legacy_paths(data, owner, research_journal)
        or (owner is None and _private_legacy_paths(data))
    )


@contextmanager
def _row_connection(db):
    previous = db.row_factory
    db.row_factory = sqlite3.Row
    try:
        yield db
    finally:
        db.row_factory = previous


def ensure_control_revocations_replayed(
    data_dir: Pathish,
    *,
    connection: sqlite3.Connection,
    revocation_dir: Pathish | None = None,
    artifact_root: Pathish | None = None,
    research_journal: Pathish | None = None,
):
    require_no_pending_restore(data_dir)
    return _replay_control(
        data_dir,
        connection=connection,
        revocation_dir=revocation_dir,
        artifact_root=artifact_root,
        research_journal=research_journal,
    )


def _replay_control(
    data_dir, *, connection, revocation_dir=None, artifact_root=None, research_journal=None
):
    """Internal offline replay. Public gates must check the pending marker first."""
    layout, required = _has_state(data_dir, revocation_dir, research_journal=research_journal)
    try:
        if not required:
            if (
                "wb_runtime_meta" in _tables(connection)
                and connection.execute(
                    "SELECT 1 FROM wb_runtime_meta WHERE key GLOB ? LIMIT 1", (PREFIX + "*",)
                ).fetchone()
            ):
                # Authority and markers may have committed after the first state check.
                layout, required = _has_state(
                    data_dir, revocation_dir, research_journal=research_journal
                )
                if not required:
                    raise RecoveryRequiredError()
                _require_authority_for_markers(connection, layout, private=False)
            if not required:
                return
        if connection.in_transaction:
            raise RevocationReplayError()
        tables = _tables(connection)
        if "wb_runtime_meta" not in tables or (
            "wb_agent_meta" not in tables and not layout["enrolled"] and not layout["deployment_id"]
        ):
            if layout["enrolled"] or layout["deployment_id"]:
                raise RevocationReplayError("schema_invalid")
            # Unenrolled pre-v4 research retains its original journal cursor,
            # batching and JournalError boundary. The v4 gate must not consume
            # or validate that journal ahead of the legacy storage path.
            return
        expected_deployment = layout["deployment_id"]
        if artifact_root is not None:
            layout = resolve_recovery_layout(
                data_dir, revocation_dir=revocation_dir, artifact_root=artifact_root
            )
            if expected_deployment is not None and layout["deployment_id"] != expected_deployment:
                raise RecoveryRequiredError()
            expected_deployment = layout["deployment_id"]
        if expected_deployment is None and _markers_require_authority(
            connection, data_dir, research_journal=research_journal
        ):
            layout = resolve_recovery_layout(
                data_dir, revocation_dir=revocation_dir, artifact_root=artifact_root
            )
            expected_deployment = layout["deployment_id"]
            if expected_deployment is None:
                raise RecoveryRequiredError()
        with _row_connection(connection):
            private_legacy_cursors = []
            for path, owner in _private_legacy_paths(data_dir):
                with _legacy_snapshot(path, owner=owner) as (_, cursor):
                    key = _legacy_key(path, owner)
                    if _meta_get(connection, key) != cursor:
                        private_legacy_cursors.append((key, cursor))
            _, imported_deployment = _import_legacy_journals(
                data_dir,
                revocation_dir=revocation_dir,
                research_journal=research_journal,
                include_private=True,
                connection=connection,
                expected_deployment_id=expected_deployment,
            )
            expected_deployment = expected_deployment or imported_deployment
            _legacy_control_apply(
                connection,
                data_dir,
                layout["artifact_root"],
                revocation_dir,
                research_journal,
                expected_deployment_id=expected_deployment,
            )
            layout = resolve_recovery_layout(
                data_dir, revocation_dir=revocation_dir, artifact_root=artifact_root
            )
            if expected_deployment is not None and layout["deployment_id"] != expected_deployment:
                raise RecoveryRequiredError()
            if layout["deployment_id"] is None and _markers_require_authority(
                connection, data_dir, research_journal=research_journal
            ):
                layout = resolve_recovery_layout(
                    data_dir, revocation_dir=revocation_dir, artifact_root=artifact_root
                )
                if layout["deployment_id"] is None:
                    raise RecoveryRequiredError()
            if layout["deployment_id"] is not None:
                with _snapshot(layout) as (spool, cursors):
                    _control_snapshot_apply(
                        connection, spool, cursors, data_dir, layout["artifact_root"], layout=layout
                    )
            # Only advance retained legacy-source markers after their imported
            # control facts have committed. Capture before import so an append
            # racing this gate can never be acknowledged without replay.
            if private_legacy_cursors:
                with writer_transaction(connection):
                    for key, cursor in private_legacy_cursors:
                        _meta_put(connection, key, cursor)
    except RevocationError:
        raise
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError, EngineError):
        raise RevocationReplayError() from None


def ensure_owner_revocations_replayed(
    data_dir: Pathish,
    owner_user_id: str,
    *,
    connection: sqlite3.Connection,
    revocation_dir: Pathish | None = None,
):
    require_no_pending_restore(data_dir)
    return _replay_owner(
        data_dir, owner_user_id, connection=connection, revocation_dir=revocation_dir
    )


def _replay_owner(data_dir, owner_user_id, *, connection, revocation_dir=None):
    _owner(owner_user_id)
    layout, required = _has_state(data_dir, revocation_dir, owner_user_id)
    try:
        if not required:
            if connection.execute(
                "SELECT 1 FROM note_sync_cursors WHERE source_app GLOB ? LIMIT 1", (PREFIX + "*",)
            ).fetchone():
                layout, required = _has_state(data_dir, revocation_dir, owner_user_id)
                if not required:
                    raise RecoveryRequiredError()
                _require_authority_for_markers(connection, layout, private=True)
            if not required:
                return
    except sqlite3.Error:
        raise RevocationReplayError() from None
    with _directory(Path(data_dir) / "private-agents" / owner_user_id) as directory:
        fd = _file(directory, ".revocation-replay.lock", os.O_RDWR | os.O_CREAT)
        try:
            _flock(fd, fcntl.LOCK_EX)
            return _ensure_owner_revocations_replayed(
                data_dir,
                owner_user_id,
                connection=connection,
                revocation_dir=revocation_dir,
                expected_deployment_id=layout["deployment_id"],
            )
        finally:
            os.close(fd)


def _ensure_owner_revocations_replayed(
    data_dir: Pathish,
    owner_user_id: str,
    *,
    connection: sqlite3.Connection,
    revocation_dir: Pathish | None = None,
    expected_deployment_id: str | None = None,
):
    owner = _owner(owner_user_id)
    layout, required = _has_state(data_dir, revocation_dir, owner)
    try:
        if not required:
            if (
                expected_deployment_id is not None
                or connection.execute(
                    "SELECT 1 FROM note_sync_cursors WHERE source_app GLOB ? LIMIT 1",
                    (PREFIX + "*",),
                ).fetchone()
            ):
                raise RecoveryRequiredError()
            return
        if connection.in_transaction:
            raise RevocationReplayError()
        if expected_deployment_id is not None and layout["deployment_id"] != expected_deployment_id:
            raise RecoveryRequiredError()
        expected_deployment = expected_deployment_id or layout["deployment_id"]
        if expected_deployment is None and _markers_require_authority(
            connection, data_dir, private=True, owner=owner
        ):
            layout = resolve_recovery_layout(data_dir, revocation_dir=revocation_dir)
            expected_deployment = layout["deployment_id"]
            if expected_deployment is None:
                raise RecoveryRequiredError()
        _, imported_deployment = _import_legacy_journals(
            data_dir,
            owner_user_id=owner,
            revocation_dir=revocation_dir,
            expected_deployment_id=expected_deployment,
        )
        expected_deployment = expected_deployment or imported_deployment
        layout = resolve_recovery_layout(data_dir, revocation_dir=revocation_dir)
        if expected_deployment is not None and layout["deployment_id"] != expected_deployment:
            raise RecoveryRequiredError()
        if layout["deployment_id"] is None and _markers_require_authority(
            connection, data_dir, private=True, owner=owner
        ):
            layout = resolve_recovery_layout(data_dir, revocation_dir=revocation_dir)
            if layout["deployment_id"] is None:
                raise RecoveryRequiredError()
        with _row_connection(connection):
            if layout["deployment_id"] is not None:
                with _snapshot(layout, owner) as (spool, cursors):
                    counts = _owner_snapshot_apply(connection, spool, cursors, data_dir, owner)
            else:
                counts = (0, 0)
            for path, source_owner in _legacy_paths(data_dir, owner):
                if source_owner is None:
                    continue
                with _legacy_snapshot(path, owner=owner) as (_, cursor):
                    key = _legacy_key(path, owner)
                    if _meta_get(connection, key, private=True) != cursor:
                        with writer_transaction(connection):
                            _meta_put(connection, key, cursor, private=True)
            return counts
    except RevocationError:
        raise
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError, EngineError):
        raise RevocationReplayError() from None


def _owners(data, layout, selected=None):
    if selected is not None:
        return [_owner(selected)]
    result = set()
    for parent in (Path(data) / "private-agents", layout["revocation_dir"] / "owners"):
        if _exists(parent):
            with _directory(parent) as directory:
                for owner in os.listdir(directory):
                    if not _uuid(owner):
                        raise RevocationIntegrityError("unsafe_path")
                    result.add(owner)
    return sorted(result)


def _control_private_replay(db, data, layout, owner):
    applied = already = 0
    with _snapshot(layout, owner, all_owners=owner is None) as (spool, _):
        for frame in _frames(spool):
            event = frame["event"]
            if event["kind"] != "session":
                continue
            key = PREFIX + "session-applied:" + event["event_id"]
            if _meta_get(db, key):
                already += 1
                continue
            with writer_transaction(db):
                _apply_control(db, event, data, layout["artifact_root"])
                _meta_put(db, key, True)
            applied += 1
    return applied, already


def replay_revocations(
    data_dir: Pathish,
    *,
    owner_user_id: str | None = None,
    revocation_dir: Pathish | None = None,
    artifact_root: Pathish | None = None,
    batch_size: int = 100,
) -> ReplayReceipt:
    _integer(batch_size, 1)
    if owner_user_id is not None:
        _owner(owner_user_id)
    data = _path(data_dir)
    applied = already = seen = 0
    owners_replayed = []
    cursors = {}
    try:
        import_legacy_journals(data, owner_user_id=owner_user_id, revocation_dir=revocation_dir)
        layout = resolve_recovery_layout(
            data, revocation_dir=revocation_dir, artifact_root=artifact_root
        )
        control = data / "workbench.sqlite3"
        if layout["enrolled"] and not _exists(control):
            raise RecoveryRequiredError("schema_invalid")
        if _exists(control):
            from .control_schema import _open_control

            with _open_control(control) as db, _row_connection(db):
                db.execute("PRAGMA foreign_keys=ON")
                applied += _legacy_control_apply(db, data, layout["artifact_root"], revocation_dir)
                layout = resolve_recovery_layout(
                    data, revocation_dir=revocation_dir, artifact_root=artifact_root
                )
                with _snapshot(layout) as (spool, heads):
                    count, old = _control_snapshot_apply(
                        db,
                        spool,
                        heads,
                        data,
                        layout["artifact_root"],
                        layout=layout,
                        batch_size=batch_size,
                    )
                    applied += count
                    already += old
                count, old = _control_private_replay(db, data, layout, owner_user_id)
                applied += count
                already += old
        with _snapshot(layout, owner_user_id, all_owners=owner_user_id is None) as (spool, heads):
            seen = sum(1 for _ in _frames(spool))
            cursors.update(heads)
        from .user_kb_store import UserKBConnectionPool

        class ReplayPool(UserKBConnectionPool):
            def _check_pending(self):
                pass  # Explicit offline recovery; public pools always check the marker.

            def _replay(self, owner, db):
                counts = _replay_owner(
                    self.data_dir, owner, connection=db, revocation_dir=self.revocation_dir
                )
                self.counts.append(counts or (0, 0))

        pool = ReplayPool(data, revocation_dir=revocation_dir)
        pool.counts = []
        try:
            for owner in _owners(data, layout, owner_user_id):
                if not _exists(data / "private-agents" / owner / "agent_kb.sqlite3"):
                    continue  # Retain facts; do not fabricate an empty owner database.
                # _open performs the gate, so capture counts with a direct bound helper.
                with pool.acquire(owner):
                    pass
                owners_replayed.append(owner)
            applied += sum(count[0] for count in pool.counts)
            already += sum(count[1] for count in pool.counts)
        finally:
            pool.close_all()
        status = recovery_ready(
            data,
            owner_user_id=owner_user_id,
            revocation_dir=revocation_dir,
            artifact_root=artifact_root,
        )
        return ReplayReceipt(
            schema_version=1,
            scope=owner_user_id or "all",
            events_seen=seen,
            applications_applied=applied,
            applications_already_applied=already,
            owners_replayed=owners_replayed,
            cursors=cursors,
            pending=status["pending"] or 0,
            ready=status["ready"],
        )
    except RevocationError:
        raise
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError, EngineError):
        raise RevocationReplayError() from None


@contextmanager
def _readiness_snapshot(layout, owner=None, *, all_owners=False):
    # A validated, unenrolled fresh/legacy layout has no unified stream yet.
    # Readiness must still inspect legacy journals and saved database markers.
    if layout["deployment_id"] is None:
        with tempfile.TemporaryFile(mode="w+b") as spool:
            yield spool, {}
    else:
        with _snapshot(layout, owner, all_owners=all_owners, adopt=False) as snapshot:
            yield snapshot


def _markers_require_authority(
    db, data_dir, *, private=False, research_journal=None, owner=None
) -> bool:
    with _read_snapshot(db):
        table, column, value = (
            ("note_sync_cursors", "source_app", "cursor")
            if private
            else ("wb_runtime_meta", "key", "value")
        )
        empty = {"bytes": 0, "count": 0, "sha256": hashlib.sha256(b"").hexdigest()}
        for row in bounded_rows(
            db, table, (column, value), where=f"{column} GLOB ?", params=(PREFIX + "*",)
        ):
            saved = _decode(row[value])
            if not row[column].startswith(PREFIX + "legacy:"):
                return True
            if saved == empty:
                continue
            if (
                not isinstance(saved, dict)
                or set(saved) != set(empty)
                or type(saved["bytes"]) is not int
                or saved["bytes"] <= 0
                or type(saved["count"]) is not int
                or saved["count"] < 0
                or not isinstance(saved["sha256"], str)
                or not _DIGEST.fullmatch(saved["sha256"])
            ):
                return True
            matched = False
            paths = (
                _legacy_paths(data_dir, owner, research_journal)
                if private
                else [
                    *_legacy_paths(data_dir, None, research_journal),
                    *_private_legacy_paths(data_dir),
                ]
            )
            for path, source_owner in paths:
                if _legacy_key(path, source_owner) != row[column]:
                    continue
                matched = True
                if source_owner is not None and saved["count"] > 0:
                    return True
                try:
                    with _legacy_snapshot(
                        path, owner=source_owner, prefix_bytes=saved["bytes"]
                    ) as (spool, cursor):
                        # Match the original bytes and record count, while allowing
                        # valid appends after an expiry checkpoint (including purge retries).
                        if cursor != saved or (
                            source_owner is None
                            and any(_decode(raw).get("reason") != "expired" for raw in spool)
                        ):
                            return True
                except (OSError, RevocationIntegrityError):
                    return True
            if not matched:
                return True
        return False


def _require_authority_for_markers(db, layout, *, private=False):
    with _read_snapshot(db):
        if layout["deployment_id"] is not None:
            return
        table, column, value = (
            ("note_sync_cursors", "source_app", "cursor")
            if private
            else ("wb_runtime_meta", "key", "value")
        )
        empty = {"bytes": 0, "count": 0, "sha256": hashlib.sha256(b"").hexdigest()}
        for row in bounded_rows(
            db, table, (column, value), where=f"{column} GLOB ?", params=(PREFIX + "*",)
        ):
            # Pre-enrollment public gates may checkpoint a verified empty legacy
            # journal. Every other marker requires its durable unified authority.
            if not row[column].startswith(PREFIX + "legacy:") or _decode(row[value]) != empty:
                raise RecoveryRequiredError()


def recovery_ready(
    data_dir: Pathish,
    *,
    owner_user_id: str | None = None,
    revocation_dir: Pathish | None = None,
    artifact_root: Pathish | None = None,
) -> RecoveryStatus:
    if owner_user_id is not None:
        _owner(owner_user_id)
    data = _path(data_dir)
    cursors, checked, pending = {}, 0, 0
    try:
        layout = resolve_recovery_layout(
            data, revocation_dir=revocation_dir, artifact_root=artifact_root
        )
        with _readiness_snapshot(layout, owner_user_id, all_owners=owner_user_id is None) as (
            _,
            cursors,
        ):
            pass
        if _exists(data / "restore-pending.json"):
            return RecoveryStatus(
                ready=False,
                code="recovery_pending",
                pending=None,
                owners_checked=0,
                cursors=cursors,
            )
        from .control_schema import _open_control

        control = data / "workbench.sqlite3"
        if layout["enrolled"] and not _exists(control):
            raise RecoveryRequiredError("schema_invalid")
        if _exists(control):
            with (
                _open_control(control, readonly=True) as db,
                _readiness_snapshot(layout) as (spool, heads),
            ):
                _require_authority_for_markers(db, layout)
                saved = _applied(db, heads, spool)
                pending += sum(heads[key]["seq"] - saved[key]["seq"] for key in heads)
                for path, owner in _legacy_paths(data):
                    with _legacy_snapshot(path) as (_, cursor):
                        pending += int(_meta_get(db, _legacy_key(path, owner)) != cursor)
                with _readiness_snapshot(
                    layout, owner_user_id, all_owners=owner_user_id is None
                ) as (private_spool, _):
                    for frame in _frames(private_spool):
                        event = frame["event"]
                        if event["kind"] == "session":
                            pending += int(
                                not _meta_get(db, PREFIX + "session-applied:" + event["event_id"])
                            )
        for owner in _owners(data, layout, owner_user_id):
            path = data / "private-agents" / owner / "agent_kb.sqlite3"
            if not _exists(path):
                continue
            with (
                _open_control(path, readonly=True) as db,
                _readiness_snapshot(layout, owner) as (spool, heads),
            ):
                row = db.execute(
                    "SELECT owner_user_id FROM agent_kb_meta WHERE singleton=1"
                ).fetchone()
                if row is None or row[0] != owner:
                    raise RevocationIntegrityError("schema_invalid")
                checked += 1
                _require_authority_for_markers(db, layout, private=True)
                saved = _applied(db, heads, spool, private=True)
                pending += sum(heads[key]["seq"] - saved[key]["seq"] for key in heads)
                for path, who in _legacy_paths(data, owner):
                    if who:
                        with _legacy_snapshot(path, owner=who) as (_, cursor):
                            pending += int(
                                _meta_get(db, _legacy_key(path, who), private=True) != cursor
                            )
        return RecoveryStatus(
            ready=pending == 0,
            code="ok" if pending == 0 else "recovery_pending",
            pending=pending,
            owners_checked=checked,
            cursors=cursors,
        )
    except RevocationError as exc:
        return RecoveryStatus(
            ready=False, code=exc.code, pending=None, owners_checked=checked, cursors=cursors
        )
    except ControlSchemaError as exc:
        return RecoveryStatus(
            ready=False, code=exc.code, pending=None, owners_checked=checked, cursors=cursors
        )
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError, EngineError):
        return RecoveryStatus(
            ready=False, code="replay_failed", pending=None, owners_checked=checked, cursors=cursors
        )


def merge_revocation_roots(revocation_dir: Pathish, sources, *, data_dir: Pathish | None = None):
    """Validate all authorities before preserving the destination prefix and union."""
    root = _path(revocation_dir)
    data = _path(data_dir) if data_dir is not None else root.parent
    layouts = []
    with ExitStack() as stack:
        snapshots = []
        for source in sorted({_path(source) for source in sources}, key=str):
            layout = resolve_recovery_layout(_path(source).parent, revocation_dir=source)
            if layout["deployment_id"] is None:
                raise RecoveryRequiredError()
            layouts.append(layout)
            snapshots.append(stack.enter_context(_snapshot(layout, all_owners=True)))
        if not layouts:
            return 0
        deployment = layouts[0]["deployment_id"]
        if any(layout["deployment_id"] != deployment for layout in layouts):
            raise RevocationIntegrityError("checkpoint_mismatch")
        initialize_revocation_root(root, deployment_id=deployment)
        destination = resolve_recovery_layout(data, revocation_dir=root)
        dest_spool, _ = stack.enter_context(_snapshot(destination, all_owners=True))
        # Same stream IDs must be compatible prefixes, never divergent histories.
        for index, (left, _) in enumerate([(dest_spool, None), *snapshots]):
            for right, _ in snapshots[index:]:
                for frame in _frames(left):
                    for other in _frames(right):
                        event, prior = frame["event"], other["event"]
                        if event["event_id"] == prior["event_id"] and _semantic(event) != _semantic(
                            prior
                        ):
                            raise RevocationConflictError()
                        if (
                            event["kind"] == prior["kind"] == "role_epoch"
                            and event["owner_user_id"] == prior["owner_user_id"]
                            and event["min_epoch"] == prior["min_epoch"]
                            and (event["role"], event["status"]) != (prior["role"], prior["status"])
                        ):
                            raise RevocationConflictError()
                        if (
                            frame["stream_id"] == other["stream_id"]
                            and frame["seq"] == other["seq"]
                            and frame["sha256"] != other["sha256"]
                        ):
                            raise RevocationConflictError()
        # Include empty enrolled streams too; replaying frames alone loses them.
        with _authority_lock(root):
            registry = _registry_streams(root, deployment)
            for spool, _ in snapshots:
                # Use the already validated snapshot, not a second live registry
                # read that could enroll streams whose facts were never captured.
                for frame in _frames(spool):
                    event = frame["event"]
                    if event["kind"] == "enrollment":
                        registry = _enroll_stream(
                            root,
                            deployment,
                            event["name"],
                            registry,
                            stream_id=event["enrolled_stream_id"],
                        )
        appended = 0
        for spool, _ in snapshots:
            for frame in _frames(spool):
                event = frame["event"]
                if event["kind"] == "enrollment":
                    continue
                receipt = record_revocation(
                    data,
                    kind=event["kind"],
                    owner_user_id=event["owner_user_id"],
                    target_id=event["target_id"],
                    event_id=event["event_id"],
                    min_epoch=event["min_epoch"],
                    role=event["role"],
                    status=event["status"],
                    min_version=event["min_version"],
                    identity_aliases=tuple(event["identity_aliases"]),
                    revocation_dir=root,
                    now_ns=event["at_ns"],
                )
                appended += receipt["appended"]
        return appended
