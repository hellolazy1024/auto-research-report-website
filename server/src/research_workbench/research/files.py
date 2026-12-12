"""Immutable private artifacts with directory-relative, no-follow filesystem access."""

import codecs
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from collections import OrderedDict
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from uuid import UUID

from ..archive_contract import (
    MAX_QUALITY_ISSUE_CHARS,
    MAX_QUALITY_ISSUES,
    artifact_operation_lock,
)
from ..engine_protocol import MAX_ARTIFACT_BYTES
from .engine_client import MIMES, _content_type
from .quality import bound_quality, report_quality, short_title

FORMATS = frozenset(MIMES)
HASH = re.compile(r"[0-9a-f]{64}")


class ArtifactFileError(Exception):
    def __init__(self, code="artifact_unavailable"):
        super().__init__(code)
        self.code = code


class ArtifactCancelled(ArtifactFileError):
    def __init__(self):
        super().__init__("artifact_cancelled")


def opaque_id(value):
    try:
        if str(UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ArtifactFileError("artifact_reference_invalid") from None
    return value


def content_metadata(stream):
    """Extract only bounded, truthful quality metadata; never rewrite report bytes."""
    try:

        def invalid(value):
            raise ValueError("nonfinite")

        report = json.load(stream, parse_constant=invalid)
        if (
            not isinstance(report, dict)
            or not isinstance(report.get("version"), str)
            or not 1 <= len(report["version"]) <= 512
        ):
            raise ValueError("version")
        report["version"].encode("utf-8")
    except (ValueError, UnicodeError, RecursionError):
        raise ArtifactFileError("artifact_integrity_failed") from None
    review = report.get("review")
    review = review if isinstance(review, dict) else {}

    def status(value):
        return value if isinstance(value, str) and len(value) <= 128 else None

    checks = review.get("checks")
    last_check = (
        checks[-1] if isinstance(checks, list) and checks and isinstance(checks[-1], dict) else {}
    )
    raw_issues = review.get("issues", last_check.get("issues", []))
    if not isinstance(raw_issues, list):
        raw_issues = []
    issues, truncated = [], False
    for issue in raw_issues:
        # Both original string reasons and existing structured review reasons are supported.
        value = (
            issue
            if isinstance(issue, str)
            else (issue.get("reason") if isinstance(issue, dict) else None)
        )
        if not isinstance(value, str) or not value.strip():
            continue
        if len(issues) >= MAX_QUALITY_ISSUES:
            truncated = True
            break
        truncated |= len(value) > MAX_QUALITY_ISSUE_CHARS
        issues.append(value[:MAX_QUALITY_ISSUE_CHARS])
    quality = dict(
        **report_quality(report.get("quality")),
        title=short_title(report.get("title"), report.get("query")),
        synthesisStatus=status(report.get("synthesisStatus")),
        reviewStatus=status(review.get("status")),
        issues=issues,
        issuesTruncated=truncated,
    )
    try:
        bound_quality(quality)
    except UnicodeError:
        raise ArtifactFileError("artifact_integrity_failed") from None
    original = report.get("coverage")
    original = original if isinstance(original, dict) else {}

    def valid_date(value):
        try:
            return (
                value
                if isinstance(value, str)
                and len(value) == 10
                and date.fromisoformat(value).isoformat() == value
                else None
            )
        except ValueError:
            return None

    coverage = {key: valid_date(original.get(key)) for key in ("startDate", "endDate")}
    if (
        coverage["startDate"]
        and coverage["endDate"]
        and coverage["startDate"] > coverage["endDate"]
    ):
        coverage = {"startDate": None, "endDate": None}
    return dict(report_version=report["version"], quality=quality, coverage=coverage)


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


class ReportFiles:
    """POSIX private storage; unsupported secure filesystem operations fail closed."""

    def __init__(self, root):
        path = Path(root)
        if not path.is_absolute() or path == Path(path.anchor) or ".." in path.parts:
            raise ValueError("An absolute dedicated artifact root is required")
        self.root = path
        self._verified = OrderedDict()
        with self._root(create=True) as fd:
            for name in ("objects", "staging", "locks"):
                with self._walk(fd, (name,), create=True):
                    pass

    @contextmanager
    def _root(self, *, create=False):
        if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
            raise ValueError("Secure directory-relative file operations are required")
        ancestor_flags = (
            getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        )
        leaf_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        descriptor = os.open(self.root.anchor, ancestor_flags)
        try:
            for index, part in enumerate(self.root.parts[1:]):
                last = index == len(self.root.parts) - 2
                flags = leaf_flags if last else ancestor_flags
                try:
                    child = os.open(part, flags, dir_fd=descriptor)
                except FileNotFoundError:
                    if not create or not last:
                        raise
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                    else:
                        _fsync_dir(descriptor)
                    child = os.open(part, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            if stat.S_IMODE(os.fstat(descriptor).st_mode) & 0o077:
                raise ArtifactFileError("artifact_reference_invalid")
            yield descriptor
        finally:
            os.close(descriptor)

    @contextmanager
    def _walk(self, descriptor, parts, *, create=False):
        ancestor_flags = (
            getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        )
        leaf_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        current = os.dup(descriptor)
        try:
            for index, part in enumerate(parts):
                if (
                    not isinstance(part, str)
                    or part in {"", ".", ".."}
                    or "/" in part
                    or "\\" in part
                ):
                    raise ArtifactFileError("artifact_reference_invalid")
                flags = leaf_flags if index == len(parts) - 1 else ancestor_flags
                try:
                    child = os.open(part, flags, dir_fd=current)
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=current)
                    except FileExistsError:
                        pass
                    else:
                        _fsync_dir(current)
                    child = os.open(part, flags, dir_fd=current)
                os.close(current)
                current = child
                if stat.S_IMODE(os.fstat(current).st_mode) & 0o077:
                    raise ArtifactFileError("artifact_reference_invalid")
            yield current
        finally:
            os.close(current)

    @contextmanager
    def report_lock(self, report_id):
        with self._root() as root, self._walk(root, ("locks",)) as directory:
            descriptor = os.open(
                opaque_id(report_id) + ".lock",
                os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600,
                dir_fd=directory,
            )
            try:
                self._check_regular(descriptor)
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                yield
            finally:
                os.close(descriptor)

    @staticmethod
    def key(report_id, version, fmt):
        if fmt not in FORMATS or not isinstance(version, str) or not 1 <= len(version) <= 512:
            raise ArtifactFileError("artifact_reference_invalid")
        version_key = hashlib.sha256(version.encode()).hexdigest()
        return f"objects/{opaque_id(report_id)}/{version_key}/report.{fmt}"

    def _key_parts(self, key, *, report_id=None, fmt=None):
        if not isinstance(key, str):
            raise ArtifactFileError("artifact_reference_invalid")
        parts = key.split("/")
        if (
            len(parts) != 4
            or parts[0] != "objects"
            or not HASH.fullmatch(parts[2])
            or not parts[3].startswith("report.")
        ):
            raise ArtifactFileError("artifact_reference_invalid")
        identity, format_name = opaque_id(parts[1]), parts[3][7:]
        if (
            format_name not in FORMATS
            or report_id is not None
            and identity != report_id
            or fmt is not None
            and fmt != format_name
        ):
            raise ArtifactFileError("artifact_reference_invalid")
        return parts

    @staticmethod
    def _check_regular(descriptor):
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise ArtifactFileError("artifact_reference_invalid")
        return info

    def _regular(self, directory, filename, *, write=False):
        # Never truncate an existing file before proving it is safe. Staging is unlinked first.
        if write:
            try:
                os.unlink(filename, dir_fd=directory)
            except FileNotFoundError:
                pass
        flags = (
            os.O_NOFOLLOW
            | os.O_NONBLOCK
            | (os.O_WRONLY | os.O_CREAT | os.O_EXCL if write else os.O_RDONLY)
        )
        descriptor = os.open(filename, flags, 0o600, dir_fd=directory)
        try:
            self._check_regular(descriptor)
            return descriptor
        except BaseException:
            os.close(descriptor)
            raise

    def _verify(self, directory, filename, meta):
        descriptor = self._regular(directory, filename)
        with os.fdopen(descriptor, "rb") as stream:
            if os.fstat(stream.fileno()).st_size != meta["bytes"]:
                raise ArtifactFileError("artifact_integrity_failed")
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(65536), b""):
                digest.update(chunk)
            if digest.hexdigest() != meta["sha256"]:
                raise ArtifactFileError("artifact_integrity_failed")

    @staticmethod
    def manifest(manifest):
        if not isinstance(manifest, dict) or not {"html", "json"} <= set(manifest) <= FORMATS:
            raise ArtifactFileError("artifact_integrity_failed")
        for fmt, meta in manifest.items():
            if (
                not isinstance(meta, dict)
                or set(meta) != {"bytes", "sha256", "version", "contentType"}
                or type(meta["bytes"]) is not int
                or not 1 <= meta["bytes"] <= MAX_ARTIFACT_BYTES
                or not isinstance(meta["sha256"], str)
                or not HASH.fullmatch(meta["sha256"])
                or type(meta["version"]) is not int
                or meta["version"] != 1
                or not _content_type(meta["contentType"], fmt)
            ):
                raise ArtifactFileError("artifact_integrity_failed")

    def _metadata(self, directory):
        with os.fdopen(self._regular(directory, "report.json"), "rb") as stream:
            metadata = content_metadata(stream)
        decoder = codecs.getincrementaldecoder("utf-8")()
        try:
            with os.fdopen(self._regular(directory, "report.html"), "rb") as stream:
                for chunk in iter(lambda: stream.read(65536), b""):
                    decoder.decode(chunk)
                decoder.decode(b"", final=True)
        except UnicodeError:
            raise ArtifactFileError("artifact_integrity_failed") from None
        return metadata

    def references(self, report_id, version, manifest):
        return {
            fmt: {
                "storage_id": "local-private-v1",
                "storage_key": self.key(report_id, version, fmt),
                **meta,
            }
            for fmt, meta in manifest.items()
        }

    def _existing(self, root, report_id, version, manifest):
        parts = self._key_parts(self.key(report_id, version, "json"))[:-1]
        try:
            final = self._walk(root, parts)
            directory = final.__enter__()
        except FileNotFoundError:
            return None
        try:
            if set(os.listdir(directory)) != {"report." + fmt for fmt in manifest}:
                raise ArtifactFileError("artifact_integrity_failed")
            for fmt, meta in manifest.items():
                self._verify(directory, "report." + fmt, meta)
            metadata = self._metadata(directory)
            if metadata["report_version"] != version:
                raise ArtifactFileError("artifact_integrity_failed")
            return metadata
        finally:
            final.__exit__(None, None, None)

    def publish(
        self,
        report_id,
        operation_id,
        manifest,
        fetch_chunks,
        *,
        cancelled,
        verified,
        commit,
        known_version=None,
    ):
        """Staging IO precedes the shared file lock and a short catalog transaction."""
        report_id, operation_id = opaque_id(report_id), opaque_id(operation_id)
        self.manifest(manifest)
        with self.report_lock(report_id), self._root() as root:
            if cancelled():
                raise ArtifactCancelled()
            if known_version is not None:
                metadata = self._existing(root, report_id, known_version, manifest)
                if metadata is not None:
                    with artifact_operation_lock(self.root):
                        if cancelled():
                            raise ArtifactCancelled()
                        self._clear_staging(root, report_id)
                        return commit(self.references(report_id, known_version, manifest), metadata)
            with self._walk(root, ("staging", report_id), create=True) as staging_parent:
                with self._walk(staging_parent, (operation_id,), create=True) as staging:
                    # Only this immutable execution owns the staging operation.
                    identities = {}
                    for fmt, meta in manifest.items():
                        if cancelled():
                            raise ArtifactCancelled()
                        digest, received = hashlib.sha256(), 0
                        with os.fdopen(
                            self._regular(staging, "report." + fmt, write=True), "wb"
                        ) as stream:
                            for chunk in fetch_chunks(fmt):
                                if cancelled():
                                    raise ArtifactCancelled()
                                if (
                                    not isinstance(chunk, bytes)
                                    or received + len(chunk) > meta["bytes"]
                                ):
                                    raise ArtifactFileError("artifact_integrity_failed")
                                received += len(chunk)
                                digest.update(chunk)
                                stream.write(chunk)
                            stream.flush()
                            os.fsync(stream.fileno())
                            identities[fmt] = self._identity(os.fstat(stream.fileno()))
                        if received != meta["bytes"] or digest.hexdigest() != meta["sha256"]:
                            raise ArtifactFileError("artifact_integrity_failed")
                    if set(os.listdir(staging)) != {"report." + fmt for fmt in manifest}:
                        raise ArtifactFileError("artifact_integrity_failed")
                    metadata = self._metadata(staging)
                    os.fsync(staging)
                version = metadata["report_version"]
                verified(version)
                refs = self.references(report_id, version, manifest)
                with artifact_operation_lock(self.root):
                    if cancelled():
                        raise ArtifactCancelled()
                    with self._walk(root, ("objects", report_id), create=True) as parent:
                        version_key = hashlib.sha256(version.encode()).hexdigest()
                        if self._existing(root, report_id, version, manifest) is None:
                            os.rename(
                                operation_id,
                                version_key,
                                src_dir_fd=staging_parent,
                                dst_dir_fd=parent,
                            )
                            os.fsync(parent)
                            os.fsync(staging_parent)
                            for fmt, meta in manifest.items():
                                self._remember(
                                    refs[fmt]["storage_key"], (identities[fmt], meta["sha256"])
                                )
                        else:
                            self._remove(staging_parent, operation_id)
                    if cancelled():
                        raise ArtifactCancelled()
                    self._clear_staging(root, report_id)
                    return commit(refs, metadata)

    def _clear_staging(self, root, report_id):
        with self._walk(root, ("staging",)) as parent:
            self._remove(parent, report_id)

    @staticmethod
    def _identity(info):
        # ctime cannot be restored with utime: include it to catch same-size/same-mtime edits.
        return (
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
            info.st_mode,
            info.st_nlink,
        )

    def _remember(self, key, identity):
        self._verified[key] = identity
        self._verified.move_to_end(key)
        if len(self._verified) > 1024:
            self._verified.popitem(last=False)

    def open(self, key, meta, *, report_id, fmt, verify=True, strict=False):
        parts = self._key_parts(key, report_id=report_id, fmt=fmt)
        try:
            with self._root() as root, self._walk(root, parts[:-1]) as parent:
                descriptor = self._regular(parent, parts[-1])
                stream = os.fdopen(descriptor, "rb")
                try:
                    info = os.fstat(stream.fileno())
                    if (
                        info.st_size != meta["bytes"]
                        or not 0 <= meta["bytes"] <= MAX_ARTIFACT_BYTES
                    ):
                        raise ArtifactFileError("artifact_integrity_failed")
                    identity = (self._identity(info), meta["sha256"])
                    if verify and (strict or self._verified.get(key) != identity):
                        # Verify cold/changed files before response headers, retaining a private
                        # disk snapshot with bounded memory. Hot reads use write-time identity.
                        content = tempfile.TemporaryFile(mode="w+b")
                        try:
                            digest = hashlib.sha256()
                            for chunk in iter(lambda: stream.read(65536), b""):
                                if content.tell() + len(chunk) > meta["bytes"]:
                                    raise ArtifactFileError("artifact_integrity_failed")
                                digest.update(chunk)
                                content.write(chunk)
                            if (
                                digest.hexdigest() != meta["sha256"]
                                or self._identity(os.fstat(stream.fileno())) != identity[0]
                            ):
                                raise ArtifactFileError("artifact_integrity_failed")
                        except BaseException:
                            content.close()
                            raise
                        self._remember(key, identity)
                        stream.close()
                        content.seek(0)
                        return content
                    return stream
                except BaseException:
                    stream.close()
                    raise
        except OSError:
            raise ArtifactFileError("artifact_unavailable") from None

    def _remove(self, directory, name):
        try:
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return
        if stat.S_ISDIR(info.st_mode):
            with self._walk(directory, (name,)) as child:
                for item in os.listdir(child):
                    self._remove(child, item)
                os.fsync(child)
            os.rmdir(name, dir_fd=directory)
        else:
            os.unlink(name, dir_fd=directory)
        os.fsync(directory)

    def purge(self, report_id):
        report_id = opaque_id(report_id)
        with self.report_lock(report_id), artifact_operation_lock(self.root), self._root() as root:
            for category in ("objects", "staging"):
                with self._walk(root, (category,)) as parent:
                    self._remove(parent, report_id)
