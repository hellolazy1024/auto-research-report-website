"""Wheel-contained release contracts, bounded validation and leased live snapshots.

Publishers may import the schemas, validate_snapshot and validate_snapshot_retention.
validate_snapshot returns an owned snapshot reference: always call release() afterwards.
No repository data files or optional JSON Schema package are needed at runtime.
"""

import gzip
import hashlib
import json
import math
import os
import re
import stat
import threading
import time
import zlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from types import MappingProxyType

MAX_FILES = 20_000
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
MAX_JSON_BYTES = 32 * 1024 * 1024
MAX_DEPTH = 64
CHUNK_SIZE = 64 * 1024
REPORTS_MANIFEST = "word-reports-release.json"
ENCODINGS_MANIFEST = "static-encodings.json"
HEX64 = r"^[0-9a-f]{64}$"
DAY = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
TOPIC = r"^[a-z0-9][a-z0-9-]*$"
REPORT_EXTENSIONS = {".json", ".png", ".pdf", ".md", ".html", ".docx", ".tex", ".bib", ".zip"}
INTERNAL_NAMES = {
    REPORTS_MANIFEST,
    ENCODINGS_MANIFEST,
    "workbench-release.json",
    "LEASE",
    "ACTIVE",
    "encoded",
}
ACTIVE_HTML = re.compile(
    r"<script\b|javascript:|\bon[a-z]+\s*=|<iframe\b|<object\b|<embed\b|<base\b|data:text/html",
    re.IGNORECASE,
)


def _object(properties, required=None, **extra):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
        **extra,
    }


def _array(items, **extra):
    return {"type": "array", "items": items, **extra}


_STRING = {"type": "string"}
_HASH = {"type": "string", "pattern": HEX64}
_DAY = {"type": "string", "pattern": DAY}
_NATURAL = {"type": "integer", "minimum": 0}
_COUNTS = _object({name: _NATURAL for name in ("upstream", "ascend", "papers")})
_FILE = _object(
    {"sha256": _HASH, "size": {**_NATURAL, "maximum": MAX_FILE_BYTES}}, additionalProperties=False
)
_GZIP_PROPERTIES = {
    "gzipPath": _STRING,
    "gzipSha256": _HASH,
    "gzipSize": {"type": "integer", "minimum": 1, "maximum": MAX_FILE_BYTES},
    "identitySha256": _HASH,
    "identitySize": {**_NATURAL, "maximum": MAX_FILE_BYTES},
}
_GZIP = _object(
    _GZIP_PROPERTIES, ["gzipPath", "gzipSha256", "gzipSize"], additionalProperties=False
)
ENCODINGS_MANIFEST_SCHEMA = _object(
    {
        "format": {"const": "research-workbench-encodings-v1"},
        "files": {
            "type": "object",
            "maxProperties": MAX_FILES,
            "additionalProperties": _object(_GZIP_PROPERTIES, additionalProperties=False),
        },
        "immutableAssets": _array(_STRING),
    },
    ["format", "files"],
    additionalProperties=False,
)
REPORTS_MANIFEST_SCHEMA = _object(
    {
        "format": {"const": "research-workbench-reports-v1"},
        "api": {"const": "same-origin"},
        "base": {"const": "/"},
        "mode": {"const": "workbench"},
        "sourceRepository": {"const": "intellistream/auto-research-report-website"},
        "sourceCommit": {"type": "string", "pattern": r"^[0-9a-f]{40}$"},
        "createdAt": {"type": "string", "minLength": 1},
        "files": {
            "type": "object",
            "minProperties": 1,
            "maxProperties": MAX_FILES,
            "additionalProperties": _FILE,
        },
        "encodings": {"type": "object", "maxProperties": MAX_FILES, "additionalProperties": _GZIP},
        "retainedFrom": _array(_HASH, maxItems=MAX_FILES),
        "rollbackOf": {"anyOf": [{"type": "null"}, _HASH]},
        "encodingsManifest": {
            "anyOf": [
                {"type": "null"},
                _object(
                    {
                        "path": {"const": ENCODINGS_MANIFEST},
                        "sha256": _HASH,
                        "size": {"type": "integer", "minimum": 1, "maximum": MAX_JSON_BYTES},
                    },
                    additionalProperties=False,
                ),
            ]
        },
    },
    [
        "format",
        "api",
        "base",
        "mode",
        "sourceRepository",
        "sourceCommit",
        "createdAt",
        "files",
        "encodings",
        "retainedFrom",
    ],
    additionalProperties=False,
)
CATALOG_SCHEMA = _object(
    {
        "schemaVersion": {"type": "integer", "const": 1},
        "days": {
            "type": "object",
            "minProperties": 1,
            "propertyNames": _DAY,
            "additionalProperties": _object(
                {
                    "current": _HASH,
                    "versions": _array(
                        _object({"sha256": _HASH, "path": _STRING, "counts": _COUNTS}), minItems=1
                    ),
                }
            ),
        },
    }
)
_PAIR = {"day": _DAY, "version": _HASH}
FLOW_INDEX_SCHEMA = _object(
    {
        "schemaVersion": {"type": "integer", "const": 1},
        "entries": _array(
            _object({**_PAIR, **{name: _STRING for name in ("stage", "number", "workId", "title")}})
        ),
        "chapters": _array(
            _object(
                {
                    **_PAIR,
                    "stage": _STRING,
                    "title": _STRING,
                    "intro": _STRING,
                    "sources": _array(_STRING),
                    "workIds": _array(_STRING),
                }
            )
        ),
    },
    ["schemaVersion", "entries"],
)
_PART = _object({"text": _STRING, "url": _STRING}, ["text"])
_PARAGRAPH = _array(_PART)
_SOURCE_REVIEW = _object(
    {
        "reviewer": _STRING,
        "reviewedAt": _STRING,
        "status": {"enum": ["passed", "corrected", "unverified"]},
        "summary": _STRING,
        "sources": _array(_STRING),
        "headSha": _STRING,
    },
    ["reviewer", "reviewedAt", "status", "summary", "sources"],
)
_BLOCK = {
    "anyOf": [
        _object(
            {
                "kind": {"const": "paragraph"},
                "parts": _PARAGRAPH,
                "chapterIntro": {"type": "boolean"},
            },
            ["kind", "parts"],
        ),
        _object({"kind": {"const": "group"}, "title": _STRING}),
        _object(
            {
                "kind": {"const": "entry"},
                "number": _STRING,
                "title": _STRING,
                "workId": _STRING,
                "paragraphs": _array(_PARAGRAPH),
                "sourceReview": _SOURCE_REVIEW,
                **{
                    name: {"type": "boolean"}
                    for name in ("needsReview", "provisionalLocation", "titlePending", "brief")
                },
            },
            ["kind", "number", "title", "paragraphs"],
        ),
    ]
}
DAILY_REPORT_SCHEMA = _object(
    {
        "schemaVersion": {"type": "integer", "const": 1},
        "day": _DAY,
        "sha256": _HASH,
        "title": _STRING,
        "intro": _array(_PARAGRAPH),
        "counts": _COUNTS,
        "warnings": _array(_STRING),
        "sections": _array(
            _object(
                {
                    "key": _STRING,
                    "title": _STRING,
                    "blocks": _array(_BLOCK),
                    "figure": _STRING,
                    "intro": _STRING,
                },
                ["key", "title", "blocks"],
            )
        ),
        "original": _STRING,
        "originalName": _STRING,
        "pipelineStatus": {
            "enum": [
                "completed_program_checks",
                "complete_with_pending",
                "partial_draft",
                "no_cards",
            ]
        },
        "publicationStatus": {"enum": ["preview", "reviewed"]},
        "sourceReview": _object(
            {
                "parentVersion": _HASH,
                "reviewer": _STRING,
                "reviewedAt": _STRING,
                "counts": {"type": "object", "additionalProperties": _NATURAL},
                "editorialSections": _array(_STRING),
            },
            ["parentVersion", "reviewer", "reviewedAt", "counts"],
        ),
    },
    ["schemaVersion", "day", "sha256", "title", "intro", "counts", "warnings", "sections"],
)
TOPICS_SCHEMA = _object(
    {
        "schemaVersion": {"type": "integer", "enum": [1, 2]},
        "topics": _array(
            _object(
                {
                    "id": {"type": "string", "pattern": TOPIC},
                    "title": _STRING,
                    "description": _STRING,
                    "labels": {"type": "object", "additionalProperties": _STRING},
                    "coverage": _object(
                        {"firstDay": _DAY, "lastDay": _DAY, "days": _NATURAL, "prs": _NATURAL}
                    ),
                    "counts": _object(
                        {
                            "total": _NATURAL,
                            "byRepository": {"type": "object", "additionalProperties": _NATURAL},
                        }
                    ),
                    "entries": _array(
                        _object(
                            {
                                **_PAIR,
                                **{
                                    name: _STRING
                                    for name in (
                                        "workId",
                                        "title",
                                        "repository",
                                        "url",
                                        "number",
                                        "label",
                                        "reason",
                                        "method",
                                        "summary",
                                        "stage",
                                    )
                                },
                            },
                            [
                                *list(_PAIR),
                                "workId",
                                "title",
                                "repository",
                                "url",
                                "number",
                                "label",
                                "reason",
                                "method",
                                "summary",
                            ],
                        )
                    ),
                    "report": _object(
                        {
                            name: _STRING
                            for name in ("manifestPath", "htmlPath", "markdownPath", "pdfPath")
                        },
                        [],
                    ),
                    "academicPaper": _object(
                        {
                            "manifestPath": _STRING,
                            "assets": {
                                "type": "object",
                                "additionalProperties": _object(
                                    {"path": _STRING, "sha256": _HASH, "bytes": _NATURAL}
                                ),
                            },
                        },
                        [],
                    ),
                    "survey": {"type": "object"},
                },
                ["id", "title", "description", "labels", "coverage", "counts", "entries"],
            ),
            minItems=1,
        ),
    }
)


class ReleaseValidationError(ValueError):
    """Only bounded, non-sensitive reason codes belong in health/log output."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def _require(condition, reason):
    if not condition:
        raise ReleaseValidationError(reason)


def validate_schema(value, schema):
    """Validate the JSON Schema vocabulary used by the six embedded contracts.

    This is deliberately not a general-purpose JSON Schema interpreter.
    Semantic paths, UTC dates, hashes and cross-references are checked separately.
    """
    if "anyOf" in schema:
        for option in schema["anyOf"]:
            try:
                validate_schema(value, option)
                break
            except ReleaseValidationError:
                pass
        else:
            raise ReleaseValidationError("schema")
    kinds = {
        "object": dict,
        "array": list,
        "string": str,
        "integer": int,
        "boolean": bool,
        "null": type(None),
    }
    if "type" in schema:
        _require(type(value) is kinds[schema["type"]], "schema")
    if "const" in schema:
        _require(type(value) is type(schema["const"]) and value == schema["const"], "schema")
    if "enum" in schema:
        _require(value in schema["enum"], "schema")
    if isinstance(value, dict):
        _require(
            schema.get("minProperties", 0) <= len(value) <= schema.get("maxProperties", MAX_FILES),
            "schema",
        )
        _require(set(schema.get("required", ())).issubset(value), "schema")
        properties = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if "propertyNames" in schema:
                validate_schema(key, schema["propertyNames"])
            if key in properties:
                validate_schema(item, properties[key])
            elif isinstance(extra, dict):
                validate_schema(item, extra)
            else:
                _require(extra, "schema")
    elif isinstance(value, list):
        _require(
            schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", MAX_FILES), "schema"
        )
        for item in value:
            validate_schema(item, schema.get("items", {}))
    elif isinstance(value, str):
        _require(len(value) >= schema.get("minLength", 0), "schema")
        if "pattern" in schema:
            _require(re.fullmatch(schema["pattern"], value) is not None, "schema")
    elif type(value) is int:
        _require(schema.get("minimum", value) <= value <= schema.get("maximum", value), "schema")


def strict_json_loads(raw):
    _require(len(raw) <= MAX_JSON_BYTES, "json_size")

    def pairs(items):
        result = {}
        for key, value in items:
            _require(key not in result, "json_duplicate_key")
            result[key] = value
        return result

    def constant(_):
        raise ReleaseValidationError("json_nonfinite")

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        if isinstance(exc, ReleaseValidationError):
            raise
        raise ReleaseValidationError("json_invalid") from None
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        _require(depth <= MAX_DEPTH, "json_depth")
        if isinstance(item, dict):
            pending.extend((v, depth + 1) for v in item.values())
        elif isinstance(item, list):
            pending.extend((v, depth + 1) for v in item)
        elif isinstance(item, float):
            _require(math.isfinite(item), "json_nonfinite")
    return value


def safe_relative_path(name):
    _require(isinstance(name, str) and 0 < len(name) <= 4096, "unsafe_path")
    parts = name.split("/")
    _require(
        len(parts) <= MAX_DEPTH
        and not any(
            not part or part.startswith(".") or part.endswith((".", " ")) for part in parts
        ),
        "unsafe_path",
    )
    _require(not any(ord(c) < 32 or ord(c) == 127 or c in "\\:%?#" for c in name), "unsafe_path")
    return name


def is_internal_path(name):
    return any(
        part.casefold() in {n.casefold() for n in INTERNAL_NAMES} for part in name.split("/")
    )


def valid_day(value):
    if not isinstance(value, str) or not re.fullmatch(DAY, value):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def is_immutable_report_path(name):
    parts = name.split("/")
    if len(parts) >= 4 and parts[0] == "word-reports":
        if valid_day(parts[1]) and re.fullmatch(HEX64, parts[2]):
            return True
        return (
            len(parts) >= 5
            and parts[1] in {"topic-papers", "topic-reports"}
            and re.fullmatch(TOPIC, parts[2]) is not None
            and re.fullmatch(HEX64, parts[3]) is not None
        )
    return False


def _not_link(info):
    return not stat.S_ISLNK(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


class SafeDirectory:
    """Anchor all POSIX opens to directory FDs; Windows rejects symlinks/reparse points."""

    def __init__(self, path, *, _fd=None):
        self.path = Path(path).absolute()
        _require(".." not in self.path.parts, "unsafe_path")
        self.fd = _fd
        if _fd is not None:
            return
        if os.name == "posix":
            ancestor_flags = (
                getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            )
            leaf_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            fd = os.open(
                self.path.anchor, ancestor_flags if len(self.path.parts) > 1 else leaf_flags
            )
            try:
                for index, part in enumerate(self.path.parts[1:]):
                    flags = leaf_flags if index == len(self.path.parts) - 2 else ancestor_flags
                    next_fd = os.open(part, flags, dir_fd=fd)
                    os.close(fd)
                    fd = next_fd
                self.fd = fd
            except BaseException:
                os.close(fd)
                raise
        else:
            self._check_windows(self.path, directory=True)

    @staticmethod
    def _check_windows(path, *, directory=False):
        for parent in reversed(path.parents):
            info = parent.lstat()
            _require(_not_link(info) and stat.S_ISDIR(info.st_mode), "unsafe_file")
        info = path.lstat()
        _require(_not_link(info), "unsafe_file")
        _require(
            stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode), "unsafe_file"
        )
        return info

    def _parent(self, name):
        parts = safe_relative_path(name).split("/")
        fd = os.dup(self.fd)
        try:
            for part in parts[:-1]:
                flags = (
                    getattr(os, "O_PATH", os.O_RDONLY)
                    | os.O_DIRECTORY
                    | os.O_NOFOLLOW
                    | os.O_CLOEXEC
                )
                next_fd = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            return fd, parts[-1]
        except BaseException:
            os.close(fd)
            raise

    def child(self, name):
        safe_relative_path(name)
        if self.fd is None:
            return SafeDirectory(self.path / name)
        parent, leaf = self._parent(name)
        try:
            fd = os.open(
                leaf, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent
            )
        finally:
            os.close(parent)
        return SafeDirectory(self.path / name, _fd=fd)

    def open(self, name, *, size=None, limit=MAX_FILE_BYTES):
        safe_relative_path(name)
        if self.fd is not None:
            parent, leaf = self._parent(name)
            try:
                fd = os.open(
                    leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent
                )
            finally:
                os.close(parent)
        else:
            path = self.path / name
            before = self._check_windows(path)
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            info = os.fstat(fd)
            _require(stat.S_ISREG(info.st_mode) and info.st_size <= limit, "unsafe_file")
            if self.fd is None:
                after = self._check_windows(path)
                _require(
                    (before.st_dev, before.st_ino)
                    == (info.st_dev, info.st_ino)
                    == (after.st_dev, after.st_ino),
                    "unsafe_file",
                )
            _require(size is None or info.st_size == size, "file_size")
            return fd
        except BaseException:
            os.close(fd)
            raise

    def read(self, name, *, size=None, limit=MAX_FILE_BYTES):
        with os.fdopen(self.open(name, size=size, limit=limit), "rb") as stream:
            raw = stream.read(limit + 1)
        _require(len(raw) <= limit and (size is None or len(raw) == size), "file_size")
        return raw

    def stat(self, name):
        safe_relative_path(name)
        if self.fd is None:
            self._check_windows(self.path, directory=True)
            return (self.path / name).lstat()
        parent, leaf = self._parent(name)
        try:
            return os.stat(leaf, dir_fd=parent, follow_symlinks=False)
        finally:
            os.close(parent)

    def inventory(self, *, reject_empty_dirs=False):
        result = set()
        entries = 0

        def visit(directory, prefix, depth):
            nonlocal entries
            _require(depth <= MAX_DEPTH, "file_depth")
            empty = True
            with os.scandir(
                directory.fd if directory.fd is not None else directory.path
            ) as listing:
                for entry in listing:
                    empty = False
                    entries += 1
                    _require(entries <= MAX_FILES * 3, "file_count")
                    name = prefix + entry.name
                    safe_relative_path(name)
                    info = entry.stat(follow_symlinks=False)
                    _require(_not_link(info), "unsafe_file")
                    if stat.S_ISDIR(info.st_mode):
                        with directory.child(entry.name) as child:
                            visit(child, name + "/", depth + 1)
                    else:
                        _require(stat.S_ISREG(info.st_mode), "unsafe_file")
                        result.add(name)
                        _require(len(result) <= MAX_FILES, "file_count")
            _require(not (reject_empty_dirs and prefix and empty), "undeclared_file")

        visit(self, "", 0)
        return result

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def verify_file(root, name, expected):
    validate_schema(expected, _FILE)
    digest = hashlib.sha256()
    total = 0
    with os.fdopen(root.open(name, size=expected["size"]), "rb") as stream:
        while chunk := stream.read(CHUNK_SIZE):
            total += len(chunk)
            _require(total <= expected["size"], "file_size")
            digest.update(chunk)
    _require(total == expected["size"] and digest.hexdigest() == expected["sha256"], "file_hash")


def validate_encodings(root, files, encodings):
    paths = set()
    normalized = {}
    for logical, encoding in encodings.items():
        validate_schema(encoding, _GZIP)
        _require(logical in files and not is_internal_path(logical), "encoding_identity")
        identity = files[logical]
        for key, expected in (
            ("identitySha256", identity["sha256"]),
            ("identitySize", identity["size"]),
        ):
            _require(key not in encoding or encoding[key] == expected, "encoding_identity")
        path = safe_relative_path(encoding["gzipPath"])
        _require(
            path.startswith("encoded/") and path.endswith(".gz") and path not in paths,
            "encoding_path",
        )
        paths.add(path)
        verify_file(root, path, {"sha256": encoding["gzipSha256"], "size": encoding["gzipSize"]})
        with os.fdopen(root.open(path, size=encoding["gzipSize"]), "rb") as stream:
            try:
                with gzip.GzipFile(fileobj=stream) as compressed:
                    raw = compressed.read(identity["size"] + 1)
            except (OSError, EOFError, zlib.error) as exc:
                raise ReleaseValidationError("encoding_gzip") from exc
        _require(
            len(raw) == identity["size"] and hashlib.sha256(raw).hexdigest() == identity["sha256"],
            "encoding_content",
        )
        normalized[logical] = {
            **encoding,
            "identitySha256": identity["sha256"],
            "identitySize": identity["size"],
        }
    return normalized


def _local_reference(value, files, prefix):
    safe_relative_path(value)
    _require(value.startswith(prefix) and "word-reports/" + value in files, "reference")


def validate_report_indexes(root, files):
    """Validate an already hashed files map; root contains the word-reports directory."""
    documents = {}
    for name, schema in (
        ("catalog.json", CATALOG_SCHEMA),
        ("flow-index.json", FLOW_INDEX_SCHEMA),
        ("topics.json", TOPICS_SCHEMA),
    ):
        key = "word-reports/" + name
        _require(key in files, "missing_index")
        document = strict_json_loads(root.read(key, size=files[key]["size"], limit=MAX_JSON_BYTES))
        validate_schema(document, schema)
        documents[name] = document
    versions = set()
    catalog = documents["catalog.json"]
    for day, record in catalog["days"].items():
        _require(valid_day(day), "date")
        hashes = [v["sha256"] for v in record["versions"]]
        _require(len(set(hashes)) == len(hashes) and record["current"] in hashes, "catalog_current")
        for version in record["versions"]:
            sha = version["sha256"]
            versions.add((day, sha))
            _require(version["path"] == f"{day}/{sha}/report.json", "reference")
            _local_reference(version["path"], files, f"{day}/{sha}/")
    # Validate historical daily reports too, even if no longer selected by an index.
    for name, metadata in files.items():
        parts = name.split("/")
        if len(parts) != 4 or parts[-1] != "report.json":
            continue
        _require(valid_day(parts[1]) and re.fullmatch(HEX64, parts[2]), "report_identity")
        report = strict_json_loads(root.read(name, size=metadata["size"], limit=MAX_JSON_BYTES))
        validate_schema(report, DAILY_REPORT_SCHEMA)
        _require(report["day"] == parts[1] and report["sha256"] == parts[2], "report_identity")
        prefix = f"{parts[1]}/{parts[2]}/"
        for section in report["sections"]:
            if "figure" in section:
                _local_reference(section["figure"], files, prefix)
        if "original" in report:
            _local_reference(report["original"], files, prefix)
        if "originalName" in report:
            _require("/" not in safe_relative_path(report["originalName"]), "reference")
        if (parts[1], parts[2]) in versions:
            version = next(
                v for v in catalog["days"][parts[1]]["versions"] if v["sha256"] == parts[2]
            )
            _require(report["counts"] == version["counts"], "report_counts")
    flow = documents["flow-index.json"]
    for entry in flow["entries"] + flow.get("chapters", []):
        _require((entry["day"], entry["version"]) in versions, "reference")
    topics = documents["topics.json"]["topics"]
    _require(len({t["id"] for t in topics}) == len(topics), "topic_id")
    for topic in topics:
        _require(
            valid_day(topic["coverage"]["firstDay"]) and valid_day(topic["coverage"]["lastDay"]),
            "date",
        )
        for entry in topic["entries"]:
            _require((entry["day"], entry["version"]) in versions, "reference")
        for key, folder in (("report", "topic-reports"), ("academicPaper", "topic-papers")):
            if key not in topic:
                continue
            publication = topic[key]

            def reference(value):
                safe_relative_path(value)
                parts = value.split("/")
                _require(
                    len(parts) >= 4
                    and parts[0] == folder
                    and parts[1] == topic["id"]
                    and re.fullmatch(HEX64, parts[2]),
                    "reference",
                )
                _local_reference(value, files, f"{folder}/{topic['id']}/{parts[2]}/")

            for field in ("manifestPath", "htmlPath", "markdownPath", "pdfPath"):
                if field in publication:
                    reference(publication[field])
            if key == "academicPaper":
                for asset in publication.get("assets", {}).values():
                    reference(asset["path"])
                    metadata = files["word-reports/" + asset["path"]]
                    _require(
                        asset["sha256"] == metadata["sha256"]
                        and asset["bytes"] == metadata["size"],
                        "reference_hash",
                    )
    return documents


def validate_snapshot_retention(
    previous_files, candidate_files, *, previous_catalog=None, candidate_catalog=None
):
    """Reject changed/missing immutable URLs and (optionally) removed catalog versions.

    Rollback publishers must merge retained immutable files into the new snapshot.
    Index rollback is allowed by omitting the optional catalogs; URL retention is not.
    """
    for name, metadata in previous_files.items():
        if is_immutable_report_path(name):
            _require(candidate_files.get(name) == metadata, "retention")
    if previous_catalog is not None:
        _require(candidate_catalog is not None, "retention")
        for day, record in previous_catalog["days"].items():
            old = {v["sha256"] for v in record["versions"]}
            new = {v["sha256"] for v in candidate_catalog["days"].get(day, {}).get("versions", [])}
            _require(old <= new, "retention")


class _SnapshotLease:
    def __init__(self, root, lease_fd):
        self.root = root
        self.lease_fd = lease_fd
        self.refs = 1
        self.lock = threading.Lock()

    def acquire(self):
        with self.lock:
            _require(self.refs > 0, "snapshot_closed")
            self.refs += 1

    def release(self):
        with self.lock:
            _require(self.refs > 0, "snapshot_closed")
            self.refs -= 1
            if self.refs == 0:
                os.close(self.lease_fd)
                self.root.close()


@dataclass(frozen=True)
class LiveReportSnapshot:
    snapshot_id: str
    source_commit: str
    files: object
    encodings: object
    _lease: _SnapshotLease

    @property
    def root_fd(self):
        return self._lease.root.fd

    @property
    def root(self):
        return self._lease.root

    def acquire(self):
        self._lease.acquire()
        return self

    def release(self):
        self._lease.release()


def _freeze_map(value):
    return MappingProxyType({k: MappingProxyType(dict(v)) for k, v in value.items()})


def validate_snapshot(snapshot_dir, snapshot_id=None):
    """Acquire LEASE before validation; return one reference owned by the caller.

    snapshot_dir may be a Path (including staging) or an owned SafeDirectory.
    Supplying a SafeDirectory transfers its ownership, even on validation failure.
    """
    root = snapshot_dir if isinstance(snapshot_dir, SafeDirectory) else SafeDirectory(snapshot_dir)
    lease_fd = None
    try:
        lease_fd = root.open("LEASE", size=0)
        if os.name == "posix":
            import fcntl

            fcntl.flock(lease_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        raw = root.read(REPORTS_MANIFEST, limit=MAX_JSON_BYTES)
        actual_id = hashlib.sha256(raw).hexdigest()
        _require(snapshot_id is None or actual_id == snapshot_id, "manifest_hash")
        manifest = strict_json_loads(raw)
        validate_schema(manifest, REPORTS_MANIFEST_SCHEMA)
        try:
            created = datetime.fromisoformat(manifest["createdAt"].replace("Z", "+00:00"))
            _require(
                "T" in manifest["createdAt"] and created.utcoffset() == timedelta(0), "created_at"
            )
        except ValueError:
            raise ReleaseValidationError("created_at") from None
        files = manifest["files"]
        for name in files:
            safe_relative_path(name)
            _require(
                name.startswith("word-reports/")
                and not is_internal_path(name)
                and PurePosixPath(name).suffix in REPORT_EXTENSIONS,
                "file_type",
            )
        encodings = manifest["encodings"]
        # Check inventory and budgets before hashing/decompression.
        expected = {REPORTS_MANIFEST, "LEASE", *files}
        total = len(raw) + sum(v["size"] for v in files.values())
        for encoding in encodings.values():
            expected.add(safe_relative_path(encoding["gzipPath"]))
            total += encoding["gzipSize"]
        encoding_receipt = manifest.get("encodingsManifest")
        if encoding_receipt is not None:
            expected.add(ENCODINGS_MANIFEST)
            total += encoding_receipt["size"]
        _require(len(expected) <= MAX_FILES and total <= MAX_TOTAL_BYTES, "snapshot_budget")
        _require(root.inventory(reject_empty_dirs=True) == expected, "undeclared_file")
        for name, metadata in files.items():
            verify_file(root, name, metadata)
            if name.endswith(".html"):
                try:
                    html = root.read(name, size=metadata["size"]).decode("utf-8")
                except UnicodeError:
                    raise ReleaseValidationError("html_utf8") from None
                _require(not ACTIVE_HTML.search(html), "html_active_content")
        normalized = validate_encodings(root, files, encodings)
        if encoding_receipt is not None:
            verify_file(
                root, ENCODINGS_MANIFEST, {k: encoding_receipt[k] for k in ("sha256", "size")}
            )
            encoding_manifest = strict_json_loads(
                root.read(ENCODINGS_MANIFEST, size=encoding_receipt["size"], limit=MAX_JSON_BYTES)
            )
            validate_schema(encoding_manifest, ENCODINGS_MANIFEST_SCHEMA)
            _require(encoding_manifest["files"] == normalized, "encoding_manifest")
        validate_report_indexes(root, files)
        return LiveReportSnapshot(
            actual_id,
            manifest["sourceCommit"],
            _freeze_map(files),
            _freeze_map(normalized),
            _SnapshotLease(root, lease_fd),
        )
    except BaseException:
        if lease_fd is not None:
            os.close(lease_fd)
        root.close()
        raise


def read_active(root):
    raw = root.read("ACTIVE", limit=65)
    _require(re.fullmatch(rb"[0-9a-f]{64}\n?", raw) is not None, "active_invalid")
    return raw[:64].decode("ascii")


def validate_reports_dir_preflight(reports_dir):
    with SafeDirectory(reports_dir) as root:
        try:
            root.stat("ACTIVE")
        except FileNotFoundError:
            return
        for _ in range(3):
            snapshot_id = read_active(root)
            snapshot = validate_snapshot(root.child("snapshots/" + snapshot_id), snapshot_id)
            try:
                if read_active(root) == snapshot_id:
                    return
            finally:
                snapshot.release()
        raise ReleaseValidationError("active_changed")


class LiveReportsManager:
    """One reload at a time; cheap polling, bounded diagnostics, last-known-good service."""

    def __init__(self, reports_dir, *, retry_interval=30.0):
        self.reports_dir = Path(reports_dir)
        self.retry_interval = retry_interval
        self._lock = threading.Lock()
        self._reload_lock = threading.Lock()
        self._active = None
        self._closed = False
        self._observed = object()
        self._retry_at = 0.0
        self._degraded = False
        self._error = None
        self._failures = {}
        self._success_at = None

    def _active_stat(self):
        try:
            with SafeDirectory(self.reports_dir) as root:
                info = root.stat("ACTIVE")
            return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
        except FileNotFoundError:
            return ("missing",)
        except (OSError, ValueError):
            return ("unreadable",)

    def needs_reload(self):
        current = self._active_stat()
        with self._lock:
            return not self._closed and (
                current != self._observed or time.monotonic() >= self._retry_at
            )

    def acquire(self):
        with self._lock:
            return self._active.acquire() if self._active is not None else None

    def summary(self):
        with self._lock:
            return {
                "mode": "overlay" if self._active is not None else "fallback",
                "activeSnapshotId": self._active.snapshot_id if self._active else None,
                "activeSourceCommit": self._active.source_commit if self._active else None,
                "lastActivationSuccessAt": self._success_at,
                "degraded": self._degraded,
                "lastReloadError": self._error,
                "reloadFailureCounts": dict(self._failures),
            }

    def reload_if_changed(self):
        with self._reload_lock:
            if not self.needs_reload():
                return
            observed = self._active_stat()
            candidate = None
            try:
                with SafeDirectory(self.reports_dir) as root:
                    for _ in range(3):
                        observed = self._active_stat()
                        snapshot_id = read_active(root)
                        with self._lock:
                            same = (
                                self._active is not None and self._active.snapshot_id == snapshot_id
                            )
                        if not same:
                            candidate = validate_snapshot(
                                root.child("snapshots/" + snapshot_id), snapshot_id
                            )
                        if read_active(root) != snapshot_id:
                            if candidate is not None:
                                candidate.release()
                                candidate = None
                            continue
                        with self._lock:
                            if self._closed:
                                return
                            old = self._active
                            if candidate is not None:
                                self._active = candidate
                                candidate = None
                                self._success_at = datetime.now(timezone.utc).isoformat()
                            self._observed = observed
                            self._retry_at = float("inf")
                            self._degraded = False
                            self._error = None
                        if not same and old is not None:
                            old.release()
                        return
                    raise ReleaseValidationError("active_changed")
            except (OSError, ValueError) as exc:
                reason = (
                    exc.reason
                    if isinstance(exc, ReleaseValidationError)
                    else ("missing" if isinstance(exc, FileNotFoundError) else "io_error")
                )
                with self._lock:
                    self._observed = observed
                    if (
                        self._active is None
                        and isinstance(exc, FileNotFoundError)
                        and observed == ("missing",)
                    ):
                        self._retry_at = float("inf")
                        self._degraded = False
                        self._error = None
                        return
                    self._retry_at = time.monotonic() + self.retry_interval
                    self._degraded = True
                    self._error = reason
                    self._failures[reason] = min(self._failures.get(reason, 0) + 1, 2**63 - 1)
            finally:
                if candidate is not None:
                    candidate.release()

    def close(self):
        # Wait for validation threads, including a cancelled asyncio.to_thread caller.
        with self._reload_lock, self._lock:
            self._closed = True
            old, self._active = self._active, None
        if old is not None:
            old.release()
