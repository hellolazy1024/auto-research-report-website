"""Owner-only Notes service over the v4 control and v1 private store primitives.

Reserved ``@notes-v1:`` entries in the private store's opaque sync-cursor table
hold content-free checkpoints/receipts. Additive catalog triggers track lifecycle
revisions in opaque runtime metadata without changing the frozen table layouts.
Wire metadata lives in note-owned KB nodes, so the existing deletion and FTS
erasure machinery owns its lifetime too. Neither table is an authorization source.
"""

import base64
import fcntl
import hashlib
import hmac
import importlib
import importlib.util
import inspect
import json
import math
import os
import re
import secrets
import stat
import sys
import threading
from contextlib import contextmanager
from time import time
from uuid import uuid4

from starlette.concurrency import run_in_threadpool

from ..agent_storage.control_schema import _verify_pat_secret
from ..agent_storage.note_lifecycle import changes_since, install_catalog_tracking, owner_revision
from ..agent_storage.note_quota import active_note_count
from ..agent_storage.note_sync import (
    EXPIRY_MIGRATION,
    EXPORT_FILTER_FIELDS,
    EXPORT_SEQUENCE_INDEXES,
    SEMANTIC_DIGEST_VERSION,
    install_expiry_tracking,
    install_repair_tracking,
    semantic_digest,
)
from ..agent_storage.note_targets import ARCHIVAL_REDACTION_REVISION, sanitize_report_target
from ..agent_storage.user_kb_store import (
    MAX_ACTIVE_NOTES,
    NoteLimitError,
    SourceArchivedError,
    SourceDeletedError,
    VersionConflictError,
    _derived_sources,
    _source_ancestors,
)
from ..auth.security import check_csrf, check_local_origin, cookie
from ..public_content_source import SourceResolutionError, is_public_selection
from .hmac_auth import normalize_clock
from .rate_limit import BoundedRateLimiter, NotesSecurityLimits
from .validation import (
    MAX_SAFE_INTEGER,
    NotesError,
    datetime_parts,
    datetime_seconds,
    fields,
    integer,
    iso_time,
    json_bytes,
    require,
    uuid_value,
    validate_note_event,
)

PREFIX = "@notes-v1:"
WRITING_ROLES = frozenset({"researcher", "maintainer", "admin"})


def _revocation_log():
    name = "research_workbench.agent_storage.revocation_log"
    # Only the exact, not-yet-merged module may be absent. A present module
    # with broken dependencies or an incomplete API must stop the transaction.
    if name not in sys.modules and importlib.util.find_spec(name) is None:
        return None
    module = importlib.import_module(name)
    for export in ("record_revocation", "note_revocation_identity"):
        if not callable(getattr(module, export)):
            raise ImportError("invalid revocation log API")
    return module


def _hash(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode("utf-8")).hexdigest()


def _mac(key, value):
    return hmac.new(key, value, hashlib.sha256).hexdigest()


def _b64(value):
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _get(db, name):
    row = db.execute(
        "SELECT cursor FROM note_sync_cursors WHERE source_app=?", (PREFIX + name,)
    ).fetchone()
    return json.loads(row[0]) if row else None


def _put(db, name, value, at):
    db.execute(
        "INSERT INTO note_sync_cursors VALUES(?,?,?) ON CONFLICT(source_app) DO UPDATE SET cursor=excluded.cursor,updated_at=excluded.updated_at",
        (PREFIX + name, json_bytes(value).decode("utf-8"), at),
    )


def _key(db):
    value = _get(db, "key")
    if value is None:
        value = secrets.token_hex(32)
        _put(db, "key", value, 0)
    return bytes.fromhex(value)


def _item_key(source, external):
    return "item:" + _hash(json_bytes([source, external]))


def _table(db, name):
    return (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        is not None
    )


def _receipt_mac_key(kb_store, auth_config):
    domain = b"wb-notes-receipt-digest-v1"
    # Durable receipts must survive OAuth and integration credential rotation.
    # Serialize first creation so startups cannot observe a partially written key.
    kb_store.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(
        kb_store.data_dir / ".notes-receipt-mac.key",
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    with os.fdopen(descriptor, "r+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        metadata = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(metadata.st_mode)
            or stat.S_IMODE(metadata.st_mode) != 0o600
            or metadata.st_nlink != 1
            or metadata.st_uid != os.geteuid()
        ):
            raise ValueError("receipt MAC key must be private and regular")
        secret = stream.read(33)
        if not secret:
            secret = secrets.token_bytes(32)
            stream.write(secret)
            stream.flush()
            os.fsync(stream.fileno())
        if len(secret) != 32:
            raise ValueError("invalid receipt MAC key file")
    return hmac.digest(secret, domain, "sha256")


class NotesService:
    def __init__(
        self,
        *,
        member_dependency,
        control_store,
        kb_store,
        research_store=None,
        auth_config=None,
        clock=time,
        limits=None,
        pat_rate_limiter=None,
        pat_invalid_rate_limiter=None,
        revocation_recorder=None,
    ):
        self.member_dependency = member_dependency
        self.control = control_store
        self.kb = kb_store
        self.research = research_store
        self.auth_config = auth_config
        self.clock = normalize_clock(clock)
        self.public_source_resolver = None
        self.limits = limits or NotesSecurityLimits()
        self.pat_rate_limiter = (
            pat_rate_limiter
            if pat_rate_limiter is not None
            else BoundedRateLimiter(
                limit_per_window=self.limits.pat_rate_limit_per_minute,
                max_buckets=self.limits.max_rate_buckets,
                clock=self.clock,
            )
        )
        self.pat_invalid_rate_limiter = (
            pat_invalid_rate_limiter
            if pat_invalid_rate_limiter is not None
            else BoundedRateLimiter(
                limit_per_window=self.limits.pat_invalid_rate_limit_per_minute,
                max_buckets=self.limits.max_rate_buckets,
                clock=self.clock,
            )
        )
        self._pat_rate_lock = threading.Lock()
        self.revocation_recorder = revocation_recorder
        self._receipt_mac_key = _receipt_mac_key(kb_store, auth_config)
        with self._research_connection() as db:
            install_catalog_tracking(db)

    def resolve_public_source(self, target, expected_text=None):
        if self.public_source_resolver is None:
            raise NotesError(404, "not_found")
        try:
            return self.public_source_resolver.resolve(target, expected_text)
        except SourceResolutionError as error:
            if error.code == "source_unavailable":
                raise NotesError(404, "not_found") from None
            raise NotesError(422, "validation_failed") from None

    def current_member(self, member, *, writing=False):
        owner = (
            member.get("user_id") if isinstance(member, dict) else getattr(member, "user_id", None)
        )
        epoch = (
            member.get("authz_version")
            if isinstance(member, dict)
            else getattr(member, "authz_version", None)
        )
        current = self.control.get_member_authz(owner)
        if (
            current is None
            or current["status"] != "active"
            or type(epoch) is not int
            or epoch < 1
            or current["authz_version"] != epoch
        ):
            raise NotesError(401, "authz_stale")
        if current["role"] not in WRITING_ROLES | {"viewer"} or (
            writing and current["role"] not in WRITING_ROLES
        ):
            raise NotesError(403, "forbidden")
        uuid_value(current["user_id"])
        return current

    def require_mutable_owner(self, owner, *, config=None):
        policy = self.auth_config if config is None else config
        if owner in getattr(policy, "read_only_user_ids", ()):
            raise NotesError(403, "read_only_account")

    async def authenticate_user(self, request, *, session_only=False):
        config = self.auth_config or getattr(
            getattr(request.app.state, "workbench_auth", None), "config", None
        )
        names = {"__Host-workbench_session", "workbench_session"}
        if config is not None:
            names.add(config.cookie_prefix + "session")
        sessions = []
        for header in request.headers.getlist("cookie"):
            for part in header.split(";"):
                name, separator, _ = part.strip().partition("=")
                if separator and (name in names or name.lower().endswith("_session")):
                    sessions.append(part)
        authorization = request.headers.get("authorization")
        if len(sessions) > 1 or (
            authorization is not None and any(request.headers.getlist("cookie"))
        ):
            raise NotesError(400, "invalid_request")
        if authorization is not None:
            if session_only:
                raise NotesError(403, "forbidden")
            if not authorization.startswith("Bearer "):
                await run_in_threadpool(self._invalid_pat, "malformed")
            member = await run_in_threadpool(self._pat, authorization[7:], request.method)
            await run_in_threadpool(self._consume_pat_limits, member)
        else:
            if not sessions:
                raise NotesError(401, "unauthenticated")
            member = await run_in_threadpool(self.member_dependency, request)
            if inspect.isawaitable(member):
                member = await member
            if config is not None and request.method not in {"GET", "HEAD", "OPTIONS"}:
                # authenticate_request alone does not check CSRF. require_member
                # already does, but this also protects injected AuthService adapters.
                check_local_origin(request, config)
                token = cookie(request, config.cookie_prefix + "session")
                if token is None:
                    raise NotesError(401, "unauthenticated")
                check_csrf(request, config, token)
        member = await run_in_threadpool(
            self.current_member, member, writing=request.method == "PUT"
        )
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            self.require_mutable_owner(member["user_id"], config=config)
        return member

    def _invalid_pat(self, bucket):
        allowed, retry = self.pat_invalid_rate_limiter.check_and_consume(bucket)
        if not allowed:
            raise NotesError(429, "rate_limited", retry_after=retry)
        raise NotesError(401, "unauthenticated")

    def _consume_pat_limits(self, member):
        keys = ("token:" + member["token_id"], "owner:" + member["user_id"])
        with self._pat_rate_lock:
            consume_many = getattr(self.pat_rate_limiter, "check_many_and_consume", None)
            if consume_many is not None:
                allowed, retry = consume_many(keys)
                if not allowed:
                    raise NotesError(429, "rate_limited", retry_after=retry)
            else:
                for key in keys:
                    allowed, retry = self.pat_rate_limiter.check_only(key)
                    if not allowed:
                        raise NotesError(429, "rate_limited", retry_after=retry)
                for key in keys:
                    allowed, retry = self.pat_rate_limiter.check_and_consume(key)
                    if not allowed:
                        raise NotesError(429, "rate_limited", retry_after=retry)

    def record_bypass_revocation(
        self, *, kind, owner_user_id, target_id, min_version=1, identity_aliases=(), now_ns=None
    ):
        """Record erasures that bypass the storage layer's public deletion methods."""
        recorder = self.revocation_recorder
        identity_keyword = "target_id"
        if recorder is None:
            module = _revocation_log()
            if module is None:
                return
            recorder = module.record_revocation
        else:
            # Accept the older identity keyword without retrying a recorder that
            # may already have appended a durable record before raising.
            parameters = inspect.signature(recorder).parameters
            if "target_id" not in parameters and "object_id" in parameters:
                identity_keyword = "object_id"
        recorder(
            self.kb.data_dir,
            kind=kind,
            owner_user_id=owner_user_id,
            **{identity_keyword: target_id},
            min_version=min_version,
            identity_aliases=identity_aliases,
            revocation_dir=getattr(self.kb, "revocation_dir", None)
            or getattr(self.auth_config, "revocation_dir", None),
            now_ns=now_ns,
        )

    def _pat(self, token, method):
        scope = "notes:write" if method in {"PUT", "DELETE"} else "notes:read"
        match = re.fullmatch(r"wb_pat_([0-9a-f]{12})_([A-Za-z0-9_-]{43})", token)
        bucket = match[1] if match else "malformed"
        allowed, retry = self.pat_invalid_rate_limiter.check_only(bucket)
        if not allowed:
            raise NotesError(429, "rate_limited", retry_after=retry)
        if match is None:
            self._invalid_pat(bucket)
        with self.control.connection() as db:
            # One read snapshot, using the store's constant-time verifier even
            # for unknown prefixes. Never reveal owner state before verification.
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM wb_notes_tokens WHERE prefix=?", (match[1],)).fetchone()
            valid = _verify_pat_secret(match[2], row["secret_hash"] if row else "")
            if (
                not valid
                or row is None
                or row["revoked_at"] is not None
                or row["expires_at"] <= self.clock()
            ):
                self._invalid_pat(bucket)
            member = db.execute(
                "SELECT user_id,role,status,authz_version FROM wb_auth_members WHERE user_id=?",
                (row["owner_user_id"],),
            ).fetchone()
            if (
                member is None
                or member["status"] != "active"
                or row["authz_version"] < 1
                or row["authz_version"] != member["authz_version"]
            ):
                raise NotesError(401, "authz_stale")
            scopes = json.loads(row["scopes"])
            if scope not in scopes:
                raise NotesError(403, "scope_denied")
            if method == "PUT" and member["role"] not in WRITING_ROLES:
                raise NotesError(403, "forbidden")
            return dict(member) | {"token_id": row["token_id"], "scopes": scopes}

    def resolve_identity(self, integration, identity):
        kind = identity["kind"]
        with self.control.connection() as db:
            if kind == "github_id":
                row = db.execute(
                    "SELECT user_id FROM wb_auth_members WHERE github_id=?", (identity["value"],)
                ).fetchone()
                owner = row[0] if row else None
            elif kind == "workbench_user_id":
                owner = identity["value"]
            else:
                if identity["provider"] != integration.source_app:
                    raise NotesError(400, "identity_unbound")
                row = db.execute(
                    "SELECT owner_user_id FROM wb_integration_bindings WHERE integration_id=? AND external_user_id=? AND enabled=1",
                    (integration.integration_id, identity["external_user_id"]),
                ).fetchone()
                owner = row[0] if row else None
            bound = (
                owner
                and db.execute(
                    "SELECT 1 FROM wb_integration_bindings WHERE integration_id=? AND owner_user_id=? AND enabled=1",
                    (integration.integration_id, owner),
                ).fetchone()
            )
        member = self.control.get_member_authz(owner) if owner else None
        if not bound or member is None:
            raise NotesError(400, "identity_unbound")
        if member["status"] != "active":
            raise NotesError(403, "forbidden")
        if kind == "external_binding":
            resolved = self.control.resolve_integration_binding(
                integration.integration_id, identity["external_user_id"]
            )
            if resolved != owner:
                raise NotesError(400, "identity_unbound")
        return self.current_member(member)

    def _research_connection(self):
        if self.research is not None:
            connection = getattr(self.research, "connection", None) or getattr(
                self.research, "_connection", None
            )
            if connection is not None:
                return connection()
        return self.control.connection()

    def check_project(self, owner, project_id):
        if project_id is None:
            return
        with self._research_connection() as db:
            if (
                not _table(db, "wb_research_studies")
                or not db.execute(
                    "SELECT 1 FROM wb_research_studies WHERE id=? AND owner_user_id=?",
                    (project_id, owner),
                ).fetchone()
            ):
                raise NotesError(404, "not_found")

    def report_state(self, owner, report_id, private_db, *, now=None):
        """Select only authoritative lifecycle/owner metadata, never report bodies."""
        private_tomb = private_db.execute(
            "SELECT 1 FROM kb_tombstones WHERE source_type='report' AND source_id=? AND permanently_blocked=1",
            (report_id,),
        ).fetchone()
        with self._research_connection() as db:
            row = None
            if _table(db, "wb_research_reports"):
                row = db.execute(
                    "SELECT report_id,owner_user_id,study_id,report_version,user_readable_until,archive_state,content_state,delete_requested_at FROM wb_research_reports WHERE report_id=?",
                    (report_id,),
                ).fetchone()
            facts, tomb = [], None
            if _table(db, "wb_research_tombstones"):
                facts = db.execute(
                    "SELECT owner_user_id,study_id,deleted_at,reason FROM wb_research_tombstones WHERE kind IN ('job','report') AND object_id=?",
                    (report_id,),
                ).fetchall()
                study = row["study_id"] if row else facts[0]["study_id"] if facts else None
                tomb = db.execute(
                    "SELECT owner_user_id FROM wb_research_tombstones WHERE kind='study' AND object_id=? AND reason!='expired'",
                    (study,),
                ).fetchone()
            if (
                (row is not None and row["owner_user_id"] != owner)
                or (tomb is not None and tomb[0] != owner)
                or any(fact["owner_user_id"] != owner for fact in facts)
            ):
                raise NotesError(404, "not_found")
            expired = [fact for fact in facts if fact["reason"] == "expired"]
            if (
                tomb
                or private_tomb
                or any(fact["reason"] != "expired" for fact in facts)
                or (
                    row is not None
                    and not expired
                    and (
                        row["delete_requested_at"] is not None or row["content_state"] == "deleting"
                    )
                )
            ):
                return {"deleted": True, "archived": False, "report_id": report_id}
            if expired:
                # Match the outbox worker: expiry-only artifact purges archive
                # report content while retained user notes stay readable/writable,
                # even after the authoritative catalog row has been purged.
                cutoff = min(fact["deleted_at"] for fact in expired)
                if row and type(row["user_readable_until"]) in (int, float):
                    if math.isfinite(row["user_readable_until"]) and row["user_readable_until"] > 0:
                        cutoff = min(cutoff, row["user_readable_until"])
                source = private_db.execute(
                    "SELECT source_version FROM kb_sources WHERE source_type='report' AND source_id=?",
                    (report_id,),
                ).fetchone()
                return {
                    **(dict(row) if row else {}),
                    "report_id": report_id,
                    "study_id": row["study_id"] if row else expired[0]["study_id"],
                    "report_version": row["report_version"]
                    if row
                    else source[0]
                    if source
                    else "1",
                    "user_readable_until": cutoff,
                    "deleted": False,
                    "archived": True,
                }
            if row is None:
                # An owner-isolated indexed source cannot override a missing
                # authoritative catalog row. A known deleted report stays denied.
                raise NotesError(404, "not_found")
            row = dict(row)
        cutoff = row["user_readable_until"]
        valid = type(cutoff) in (float, int) and math.isfinite(cutoff) and cutoff > 0
        row.update(
            deleted=False,
            archived=row["archive_state"] == "archived"
            or not valid
            or cutoff <= (self.clock() if now is None else now),
        )
        return row

    def _record(self, db, source, external, *, repair=True):
        record = _get(db, _item_key(source, external))
        persisted = record is not None
        row = db.execute(
            "SELECT * FROM highlight_notes WHERE source_app=? AND external_note_id=?",
            (source, external),
        ).fetchone()
        if record is None and row is not None:
            record = {
                "externalNoteId": external,
                "sourceApp": source,
                "version": row["version"],
                "operation": "delete" if row["deleted_at"] is not None else "upsert",
                "visibility": "private",
                "createdAt": iso_time(row["created_at"]),
                "updatedAt": iso_time(row["updated_at"]),
                "noteId": row["note_id"],
                "sourceKey": row["source_id"],
                "reportId": row["report_id"],
                "sequence": 0,
                "digest": "",
                "indexState": "deleted" if row["deleted_at"] is not None else "indexed",
            }
        if record and row is not None and row["deleted_at"] is not None:
            changed = (
                not persisted
                or record["operation"] != "delete"
                or record["version"] < row["version"]
            )
            record.update(
                operation="delete",
                version=max(record["version"], row["version"]),
                indexState="deleted",
            )
            record.setdefault(
                "deletedAt",
                max(
                    (iso_time(row["deleted_at"]), record["createdAt"], record["updatedAt"]),
                    key=datetime_parts,
                ),
            )
            record["updatedAt"] = max(
                (record["updatedAt"], record["deletedAt"]), key=datetime_parts
            )
            if changed and repair:
                # Report cleanup can delete through UserKBStore independently
                # of HTTP. Give the new minimal HEAD its own digest even when
                # mandatory deletion cannot advance a ceiling version.
                record.update(
                    digest=self._semantic_digest(db, self._archival_head_event(db, record, row)),
                    semanticDigestVersion=SEMANTIC_DIGEST_VERSION,
                )
                self.kb._bump(db)
                self._save_record(db, record)
        return record

    def _reports(self, db, event, current):
        identities = {event.get("target", {}).get("reportId")}
        if current:
            identities.update(current.get("provenanceReportIds", []))
            identities.add(current.get("reportId"))
            note = db.execute(
                "SELECT report_id FROM highlight_notes WHERE note_id=?", (current["noteId"],)
            ).fetchone()
            if note:
                identities.add(note[0])
            if current.get("sourceKey"):
                for key in _source_ancestors(db, [current["sourceKey"]]):
                    row = db.execute(
                        "SELECT source_type,source_id FROM kb_sources WHERE source_key=?", (key,)
                    ).fetchone()
                    if row and row["source_type"] == "report":
                        identities.add(row["source_id"])
        return identities - {None}

    def _preflight(self, db, owner, event):
        from ..local_files.notes import preflight as file_note_preflight

        file_note_preflight(self, db, owner, event)
        self.check_project(owner, event.get("projectId"))
        current = self._record(db, event["sourceApp"], event["externalNoteId"])
        if current and event.get("operation") == "upsert":
            file_sources = [
                db.execute(
                    "SELECT source_id FROM kb_sources WHERE source_key=? AND source_type='local_file'",
                    (key,),
                ).fetchone()
                for key in _source_ancestors(db, [current.get("sourceKey", "")])
            ]
            if any(row and row[0] != event.get("target", {}).get("fileId") for row in file_sources):
                raise NotesError(409, "version_conflict")
        for report in self._reports(db, event, current):
            # Deleted/archived reports are valid owned targets. _commit records
            # their terminal per-item outcomes; only unknown/foreign IDs fail here.
            self.report_state(owner, report, db)

    @staticmethod
    def _outcome(event, current, status):
        response = {key: event[key] for key in ("externalNoteId", "sourceApp", "version")}
        response.update(
            status=status,
            noteId=current["noteId"] if current else None,
            indexState=current["indexState"] if current else "not_indexed",
        )
        if current:
            response["currentVersion"] = current["version"]
        if status in {
            "version_conflict",
            "source_deleted",
            "report_archived",
            "note_limit_reached",
        }:
            response["errorCode"] = status
        return response

    def _save_record(self, db, record):
        record["sequence"] = db.execute(
            "SELECT change_seq FROM agent_kb_meta WHERE singleton=1"
        ).fetchone()[0]
        _put(
            db, _item_key(record["sourceApp"], record["externalNoteId"]), record, record["sequence"]
        )
        db.execute(
            "DELETE FROM note_sync_cursors WHERE source_app=?",
            (PREFIX + "dirty-note:" + record["noteId"],),
        )

    def _barrier(self, db, owner, event):
        module = _revocation_log()
        if module is None:
            target_id = "note:" + _hash(json_bytes([event["sourceApp"], event["externalNoteId"]]))
        else:
            target_id = module.note_revocation_identity(event["sourceApp"], event["externalNoteId"])
        self.record_bypass_revocation(
            kind="note", owner_user_id=owner, target_id=target_id, min_version=event["version"]
        )
        identity = self.kb._note_tombstone_id(event["sourceApp"], event["externalNoteId"])
        db.execute(
            "INSERT INTO kb_tombstones VALUES('note',?,?,1,?) ON CONFLICT(source_type,source_id) DO UPDATE SET permanently_blocked=1",
            (identity, event["version"], self.clock()),
        )

    @staticmethod
    def _semantic_digest(db, event, *, normalize_target=True):
        _key(db)
        return semantic_digest(db, event, normalize_target=normalize_target)

    def _migrate_semantic_digest(self, db, current, event, raw_event):
        if (
            not current
            or current.get("semanticDigestVersion") == SEMANTIC_DIGEST_VERSION
            or current["version"] != event["version"]
            or current["operation"] != event["operation"]
            or raw_event is None
        ):
            return
        # Never infer the original event from a possibly scrubbed projection.
        # Transient request data must prove the retained old MAC before migration.
        legacy = dict(event)
        if "target" in raw_event:
            legacy["target"] = dict(raw_event["target"])
            if "reportId" in event["target"]:
                legacy["target"]["reportId"] = event["target"]["reportId"]
        digest = self._semantic_digest(db, event)
        if current.get("digest") not in {
            digest,
            self._semantic_digest(db, legacy, normalize_target=False),
        }:
            return
        current.update(digest=digest, semanticDigestVersion=SEMANTIC_DIGEST_VERSION)
        _put(
            db,
            _item_key(current["sourceApp"], current["externalNoteId"]),
            current,
            current["sequence"],
        )
        if current["operation"] == "upsert":
            self.kb._redact_note_metadata(db, current["noteId"], self.clock())
            current.update(_get(db, _item_key(current["sourceApp"], current["externalNoteId"])))

    def _is_pull_redaction(self, db, current, event):
        if event["operation"] != "upsert" or event["highlightText"]:
            return False
        row = db.execute(
            "SELECT * FROM highlight_notes WHERE note_id=?", (current["noteId"],)
        ).fetchone()
        reports = self._reports(db, {}, current)
        if row is None or row["deleted_at"] is not None or not reports:
            return False
        expected = self._archival_head_event(db, current, row)
        if expected is None or datetime_parts(event["updatedAt"]) < datetime_parts(
            current["updatedAt"]
        ):
            return False
        expected["updatedAt"] = event["updatedAt"]
        report_id = row["report_id"] or current.get("reportId") or sorted(reports)[0]
        expected["target"] = sanitize_report_target(expected["target"], report_id=report_id)
        # A trusted retention checkpoint can erase excerpts, never replace the
        # user's note text, identity, project, or retained report location. Use
        # the upsert semantics shared with ingestion: legacy report locations
        # are canonicalized and deletedAt null is equivalent to its omission.
        return self._semantic_digest(db, validate_note_event(expected)) == self._semantic_digest(
            db, event
        )

    def _commit(
        self, db, member, event, *, direct_delete=False, raw_event=None, trusted_retention=False
    ):
        owner = member["user_id"]
        self.require_mutable_owner(owner)
        self.current_member(member, writing=event["operation"] == "upsert")
        if "target" in event:
            event = {**event, "target": sanitize_report_target(event["target"])}
        current = self._record(db, event["sourceApp"], event["externalNoteId"])
        self._migrate_semantic_digest(db, current, event, raw_event)
        digest = self._semantic_digest(db, event)
        if current and event["version"] < current["version"]:
            return self._outcome(event, current, "ignored_stale")
        ceiling_retention = (
            trusted_retention
            and current
            and current["operation"] == "upsert"
            and event["version"] == current["version"] == MAX_SAFE_INTEGER
        )
        ceiling_delete = ceiling_retention and event["operation"] == "delete"
        ceiling_redaction = (
            ceiling_retention
            and current.get("digest") != digest
            and self._is_pull_redaction(db, current, event)
        )
        if (
            current
            and event["version"] == current["version"]
            and not (ceiling_delete or ceiling_redaction)
        ):
            same = current.get("digest") == digest and current["operation"] == event["operation"]
            same |= direct_delete and current["operation"] == "delete"
            return self._outcome(event, current, "duplicate" if same else "version_conflict")
        provenance = self._reports(db, event, current)
        report_states = [self.report_state(owner, rid, db) for rid in sorted(provenance)]
        archived = any(report["archived"] for report in report_states) or bool(ceiling_redaction)
        if any(report["deleted"] for report in report_states):
            if event["operation"] == "upsert":
                self._barrier(db, owner, event)
                return self._outcome(event, current, "source_deleted")
        if event["operation"] == "upsert":
            tomb = db.execute(
                "SELECT 1 FROM kb_tombstones WHERE source_type='note' AND source_id=? AND permanently_blocked=1",
                (self.kb._note_tombstone_id(event["sourceApp"], event["externalNoteId"]),),
            ).fetchone()
            if tomb or (current and current["operation"] == "delete"):
                return self._outcome(event, current, "source_deleted")
            if current and self._reports(db, {}, current) and "reportId" not in event["target"]:
                return self._outcome(event, current, "version_conflict")
            if event["highlightText"] and archived:
                return self._outcome(event, current, "report_archived")
            if is_public_selection(event["target"]):
                self.resolve_public_source(event["target"], event["highlightText"])
        note_id = current["noteId"] if current else str(uuid4())
        source_key = current.get("sourceKey") if current else "note:" + note_id
        savepoint = "notes_" + uuid4().hex
        db.execute(f"SAVEPOINT {savepoint}")
        try:
            if event["operation"] == "delete":
                result = self.kb.delete_highlight_note(
                    owner,
                    note_id,
                    source_app=event["sourceApp"],
                    external_note_id=event["externalNoteId"],
                    version=event["version"],
                    retention_delete=bool(ceiling_delete),
                )
            else:
                refs = []
                if event.get("target", {}).get("fileId"):
                    refs.append("local_file:" + event["target"]["fileId"])
                for report in report_states:
                    rid = report["report_id"]
                    source = db.execute(
                        "SELECT source_key FROM kb_sources WHERE source_type='report' AND source_id=?",
                        (rid,),
                    ).fetchone()
                    report_key = source[0] if source else rid
                    # NULL/invalid authoritative cutoffs fail closed. Store a
                    # bounded past cutoff, never infer a new thirty-day window.
                    cutoff = report["user_readable_until"]
                    if type(cutoff) not in (int, float) or not math.isfinite(cutoff) or cutoff <= 0:
                        cutoff = 1
                    existing = db.execute(
                        "SELECT source_version FROM kb_sources WHERE source_key=?", (report_key,)
                    ).fetchone()
                    self.kb.upsert_kb_source(
                        owner,
                        rid,
                        source_key=report_key,
                        source_type="report",
                        source_version=report["report_version"],
                        expected_source_version=existing[0] if existing else None,
                        study_id=report["study_id"],
                        readable_until=cutoff,
                        state="summary_only" if report["archived"] else "ready",
                    )
                    refs.append(report_key)
                existing_source = db.execute(
                    "SELECT source_version,source_type FROM kb_sources WHERE source_key=?",
                    (source_key,),
                ).fetchone()
                if existing_source is None or existing_source["source_type"] == "note":
                    self.kb.upsert_kb_source(
                        owner,
                        note_id,
                        source_key=source_key,
                        source_type="note",
                        source_version=event["version"],
                        study_id=event.get("projectId"),
                        source_refs=refs,
                    )
                if ceiling_redaction:
                    self.kb._redact_note_metadata(db, note_id, self.clock())
                    db.execute(
                        "UPDATE highlight_notes SET highlight_text='',source_archived=1,updated_at=? WHERE note_id=?",
                        (self.clock(), note_id),
                    )
                    self.kb._delete_nodes(
                        db,
                        [
                            row[0]
                            for row in db.execute(
                                "SELECT node_id FROM kb_nodes WHERE note_id=? AND retention_class='source_excerpt'",
                                (note_id,),
                            )
                        ],
                    )
                    self.kb._bump(db)
                    result = {"result_code": "updated"}
                else:
                    result = self.kb.upsert_highlight_note(
                        owner,
                        source_app=event["sourceApp"],
                        external_note_id=event["externalNoteId"],
                        source_id=source_key,
                        version=event["version"],
                        highlight_text=event["highlightText"],
                        note_markdown=event["noteMarkdown"],
                        visibility=event["visibility"],
                        note_id=note_id,
                    )
                wire = {
                    key: value
                    for key, value in event.items()
                    if key not in {"highlightText", "noteMarkdown"}
                }
                # Node ownership ensures standard delete/expiry/source cascades
                # erase this metadata as well. It is deliberately not searchable.
                self.kb._node(
                    db,
                    "note:" + note_id + ":wire",
                    source_key,
                    level=3,
                    kind="notes_wire_metadata",
                    retention_class="user_note",
                    title="",
                    body=json_bytes(wire).decode("utf-8"),
                    note_id=note_id,
                    now=self.clock(),
                )
        except (
            SourceDeletedError,
            SourceArchivedError,
            VersionConflictError,
            NoteLimitError,
        ) as error:
            db.execute(f"ROLLBACK TO {savepoint}")
            db.execute(f"RELEASE {savepoint}")
            status = (
                "note_limit_reached" if isinstance(error, NoteLimitError) else "version_conflict"
            )
            if isinstance(error, SourceDeletedError):
                self._barrier(db, owner, event)
                status = "source_deleted"
            elif isinstance(error, SourceArchivedError):
                status = "report_archived"
            return self._outcome(event, current, status)
        status = {"created": "applied", "updated": "applied"}.get(
            result["result_code"], result["result_code"]
        )
        if status not in {"applied", "deleted"}:
            db.execute(f"ROLLBACK TO {savepoint}")
            db.execute(f"RELEASE {savepoint}")
            return self._outcome(event, current, status)
        db.execute(f"RELEASE {savepoint}")
        record = {
            key: event[key]
            for key in (
                "externalNoteId",
                "sourceApp",
                "version",
                "operation",
                "visibility",
                "createdAt",
                "updatedAt",
            )
        }
        if event["operation"] == "delete":
            record["deletedAt"] = event["deletedAt"]
        record.update(
            noteId=note_id,
            sourceKey=source_key,
            digest=digest,
            semanticDigestVersion=SEMANTIC_DIGEST_VERSION,
            reportId=event.get("target", {}).get(
                "reportId", current.get("reportId") if current else None
            ),
            provenanceReportIds=sorted(provenance),
            projectId=event.get("projectId", current.get("projectId") if current else None),
            indexState="deleted" if status == "deleted" else "pending",
        )
        if archived or (current and current.get("archivalRedactionSynced")):
            record["archivalRedactionSynced"] = True
            record["archivalRedactionRevision"] = ARCHIVAL_REDACTION_REVISION
        self._save_record(db, record)
        return self._outcome(event, record, status)

    def _receipt(self, db, scope, key, digest):
        name = "receipt:" + _hash(json_bytes([scope, key]))
        old = _get(db, name)
        if old and old["expiresAt"] is not None and old["expiresAt"] < self.clock():
            db.execute("DELETE FROM note_sync_cursors WHERE source_app=?", (PREFIX + name,))
            old = None
        if old and not hmac.compare_digest(old["digest"], digest):
            raise NotesError(409, "idempotency_conflict")
        return name, old["response"] if old else None

    def _remember(self, db, name, digest, response, *, persistent=False):
        _put(
            db,
            name,
            {
                "digest": digest,
                "response": response,
                "expiresAt": None if persistent else self.clock() + 86400,
            },
            self.clock(),
        )
        db.execute(
            "DELETE FROM note_sync_cursors WHERE source_app LIKE '@notes-v1:receipt:%' AND json_extract(cursor,'$.expiresAt') IS NOT NULL AND updated_at<?",
            (self.clock() - 86400,),
        )

    def ingest_batch(self, integration, payload, raw_body):
        member = self.resolve_identity(integration, payload["identity"])
        owner, events = member["user_id"], payload["events"]
        self.require_mutable_owner(owner)
        for event in events:
            if event.get("target", {}).get("fileId"):
                raise NotesError(403, "forbidden")
            if event["sourceApp"] != integration.source_app:
                raise NotesError(403, "forbidden")
            self.current_member(member, writing=event["operation"] == "upsert")
        # Bind only request semantics. Authentication key rotation and fresh
        # nonce/timestamp/signature fields must not change a durable receipt.
        digest = _mac(
            self._receipt_mac_key,
            json_bytes([integration.method, integration.path_and_query, integration.integration_id])
            + b"\n"
            + raw_body,
        )
        idem_digest = _hash(integration.idempotency_key)
        # Reserve the integration-wide key first. A received intent is retried;
        # only an applied receipt denotes completion. Never store private text.
        with self.kb.transaction(owner) as db:
            _, saved = self._receipt(
                db, "integration:" + integration.integration_id, integration.idempotency_key, digest
            )
            for event in events:
                self.check_project(owner, event.get("projectId"))
                if saved is None:
                    self._preflight(db, owner, event)
        receipt = self.control.record_integration_receipt(
            integration.integration_id, idem_digest, digest, owner
        )
        with self.kb.transaction(owner) as db:
            self.current_member(member)
            name, saved = self._receipt(
                db, "integration:" + integration.integration_id, integration.idempotency_key, digest
            )
            if saved is None:
                if receipt["state"] == "applied":
                    # A restored private DB must not replay a completed mutation
                    # when its corresponding durable response is unavailable.
                    raise NotesError(503, "storage_unavailable")
                for event in events:
                    self._preflight(db, owner, event)
                # Raw targets are used transiently only to verify legacy event
                # digests; receipts continue to compare the exact request bytes.
                raw_events = json.loads(raw_body)["events"]
                saved = {
                    "requestId": str(uuid4()),
                    "results": [
                        self._commit(db, member, event, raw_event=raw_event)
                        for event, raw_event in zip(events, raw_events, strict=True)
                    ],
                }
                self.current_member(member)
                self._remember(db, name, digest, saved, persistent=True)
        self.control.record_integration_receipt(
            integration.integration_id,
            idem_digest,
            digest,
            owner,
            state="applied",
            result_codes=[
                "source_archived" if r["status"] == "report_archived" else r["status"]
                for r in saved["results"]
            ],
        )
        return saved

    def write_item(
        self, member, source, external, key, raw_body, path, *, event=None, version=None
    ):
        owner = member["user_id"]
        self.require_mutable_owner(owner)
        with self.kb.transaction(owner) as db:
            self.current_member(member, writing=event is not None)
            method = "PUT" if event is not None else "DELETE"
            digest = _mac(_key(db), json_bytes([method, path, version]) + b"\n" + raw_body)
            name, saved = self._receipt(db, "user:" + owner, key, digest)
            if saved is not None:
                return saved
            current = self._record(db, source, external)
            if member["role"] == "viewer" and current is None:
                raise NotesError(404, "not_found")
            deleting = event is None
            if deleting:
                stamp = max(
                    [
                        iso_time(self.clock()),
                        *([current["createdAt"], current["updatedAt"]] if current else []),
                    ],
                    key=datetime_parts,
                )
                event = {
                    "externalNoteId": external,
                    "sourceApp": source,
                    "version": version,
                    "operation": "delete",
                    "visibility": "private",
                    "createdAt": current["createdAt"] if current else stamp,
                    "updatedAt": stamp,
                    "deletedAt": stamp,
                }
            self._preflight(db, owner, event)
            outcome = self._commit(
                db,
                member,
                event,
                direct_delete=deleting,
                raw_event=None if deleting else json.loads(raw_body),
            )
            response = {"requestId": str(uuid4()), **outcome}
            # Commit a source deletion latch even when the HTTP result is 410.
            if "errorCode" not in outcome:
                self._remember(db, name, digest, response)
            self.current_member(member)
        if "errorCode" in outcome:
            raise NotesError(
                409 if outcome["status"] in {"version_conflict", "note_limit_reached"} else 410,
                outcome["errorCode"],
            )
        return response

    @staticmethod
    def _pull_key(kind, integration_id):
        if kind not in {"state", "intent", "reconcile"}:
            raise ValueError("invalid pull state kind")
        return "pull-" + kind + ":" + _hash(integration_id)

    def _read_pull(self, owner, integration_id, kind):
        with self.kb.transaction(owner) as db:
            return _get(db, self._pull_key(kind, integration_id))

    def _write_pull(self, db, integration_id, kind, value):
        key = self._pull_key(kind, integration_id)
        if value is None:
            db.execute("DELETE FROM note_sync_cursors WHERE source_app=?", (PREFIX + key,))
        else:
            _put(db, key, value, self.clock())

    def read_pull_state(self, owner_user_id, integration_id):
        return self._read_pull(owner_user_id, integration_id, "state") or {
            "cursor": None,
            "consecutive_failures": 0,
            "next_retry_at": 0,
            "last_success_at": None,
            "last_error_code": None,
        }

    def write_pull_state(self, owner_user_id, integration_id, state):
        with self.kb.transaction(owner_user_id) as db:
            self._write_pull(db, integration_id, "state", state)

    def read_pull_intent(self, owner_user_id, integration_id):
        return self._read_pull(owner_user_id, integration_id, "intent")

    def read_pull_reconciliation(self, owner_user_id, integration_id):
        return self._read_pull(owner_user_id, integration_id, "reconcile")

    def _pull_member(self, integration, owner):
        with self.control.connection() as db:
            row = db.execute(
                "SELECT source_app,enabled FROM wb_external_integrations WHERE integration_id=?",
                (integration.integration_id,),
            ).fetchone()
        if not row or not row["enabled"] or row["source_app"] != integration.source_app:
            raise NotesError(401, "invalid_signature")
        member = self.resolve_identity(integration, {"kind": "workbench_user_id", "value": owner})
        self.require_mutable_owner(member["user_id"])
        return member

    def start_pull_reconciliation(self, integration, owner_user_id):
        member = self._pull_member(integration, owner_user_id)
        with self.kb.transaction(owner_user_id) as db:
            self.current_member(member)
            baseline = {
                _hash(row["external_note_id"]): row["version"]
                for row in db.execute(
                    "SELECT external_note_id,version FROM highlight_notes WHERE source_app=? AND deleted_at IS NULL",
                    (integration.source_app,),
                )
            }
            reconciliation = {
                "scanId": uuid4().hex,
                "scanCursor": None,
                "sourceApp": integration.source_app,
                "baseline": baseline,
                "seen_hashes": [],
                "pagesScanned": 0,
            }
            self._write_pull(db, integration.integration_id, "reconcile", reconciliation)
            self._write_pull(db, integration.integration_id, "intent", None)
            return reconciliation

    def abort_pull_reconciliation(self, owner_user_id, integration_id):
        with self.kb.transaction(owner_user_id) as db:
            self._write_pull(db, integration_id, "reconcile", None)
            self._write_pull(db, integration_id, "intent", None)
            state = _get(db, self._pull_key("state", integration_id)) or {}
            state["needs_reconciliation"] = True
            self._write_pull(db, integration_id, "state", state)

    def _finalize_pull_reconciliation(self, db, member, reconciliation):
        source = reconciliation["sourceApp"]
        seen = set(reconciliation["seen_hashes"])
        baseline = reconciliation["baseline"]
        rows = db.execute(
            "SELECT external_note_id,version FROM highlight_notes WHERE source_app=? AND deleted_at IS NULL",
            (source,),
        ).fetchall()
        deleted = 0
        for row in rows:
            digest = _hash(row["external_note_id"])
            if digest in seen or baseline.get(digest) != row["version"]:
                continue
            current = self._record(db, source, row["external_note_id"])
            if (
                not current
                or current["operation"] == "delete"
                or current["version"] != baseline[digest]
            ):
                continue
            stamp = max(
                (iso_time(self.clock()), current["createdAt"], current["updatedAt"]),
                key=datetime_parts,
            )
            event = {
                "externalNoteId": current["externalNoteId"],
                "sourceApp": source,
                "version": min(MAX_SAFE_INTEGER, current["version"] + 1),
                "operation": "delete",
                "visibility": "private",
                "createdAt": current["createdAt"],
                "updatedAt": stamp,
                "deletedAt": stamp,
            }
            result = self._commit(db, member, event, direct_delete=True, trusted_retention=True)
            if result["status"] not in {"deleted", "duplicate"}:
                raise NotesError(503, "storage_unavailable")
            deleted += result["status"] == "deleted"
        return deleted

    def apply_pull_page(self, integration, owner_user_id, page, *, since_cursor=None, now=None):
        """Durable, content-free intent, then atomic events/receipt/checkpoint.

        A crash before the second transaction leaves the old cursor and intent.
        An uncommitted retry may refresh its page; committed replays prove the MAC.
        Only the final page of a full scan can sweep its unchanged baseline.
        """
        member = self._pull_member(integration, owner_user_id)
        fields(
            page,
            ("identity", "events", "nextCursor", "hasMore"),
            ("identity", "events", "nextCursor", "hasMore"),
        )
        require(page["identity"] == {"kind": "workbench_user_id", "value": owner_user_id})
        require(isinstance(page["events"], list) and len(page["events"]) <= 100)
        require(isinstance(page["nextCursor"], str) and 1 <= len(page["nextCursor"]) <= 4096)
        require(type(page["hasMore"]) is bool)
        events = [validate_note_event(event) for event in page["events"]]
        require(all(event["sourceApp"] == integration.source_app for event in events))
        stamp = self.clock() if now is None else now
        integration_id = integration.integration_id
        digest = _mac(self._receipt_mac_key, json_bytes(page))
        with self.kb.transaction(owner_user_id) as db:
            state = _get(db, self._pull_key("state", integration_id)) or {}
            reconciliation = _get(db, self._pull_key("reconcile", integration_id))
            scope = reconciliation["scanId"] if reconciliation else None
            request_key = _hash(
                json_bytes(
                    [integration_id, integration.source_app, since_cursor, page["nextCursor"]]
                )
            )
            page_key = _hash(json_bytes([request_key, scope]))
            previous = state.get("receipt")
            if previous and (
                previous["key"] == page_key
                or (
                    reconciliation is None
                    and state.get("cursor") == page["nextCursor"]
                    and previous.get("request_key") == request_key
                )
            ):
                if not hmac.compare_digest(previous["digest"], digest):
                    raise NotesError(409, "idempotency_conflict")
                state.update(
                    consecutive_failures=0,
                    last_error_code=None,
                    next_retry_at=0,
                    last_success_at=stamp,
                )
                self._write_pull(db, integration_id, "state", state)
                return {"events_applied": 0, "events_rejected": 0, "reconciliations_completed": 0}
            expected = reconciliation["scanCursor"] if reconciliation else state.get("cursor")
            if expected != since_cursor:
                raise NotesError(409, "state_conflict")
            if reconciliation and reconciliation["sourceApp"] != integration.source_app:
                raise NotesError(409, "state_conflict")
            intent = {
                "key": page_key,
                "request_key": request_key,
                "digest": digest,
                "from_cursor": since_cursor,
                "scope": scope,
            }
            pending = _get(db, self._pull_key("intent", integration_id))
            if pending is not None and (
                "from_cursor" not in pending
                or "scope" not in pending
                or pending["from_cursor"] != since_cursor
                or pending["scope"] != scope
            ):
                raise NotesError(409, "idempotency_conflict")
            # The cursor is still at this request's origin, so an earlier intent
            # in the same scan never committed. Its provider page may have grown.
            self._write_pull(db, integration_id, "intent", intent)
        # This is a separate durable transaction, deliberately after the intent.
        with self.kb.transaction(owner_user_id) as db:
            member = self._pull_member(integration, owner_user_id)
            if _get(db, self._pull_key("intent", integration_id)) != intent:
                raise NotesError(409, "state_conflict")
            state = _get(db, self._pull_key("state", integration_id)) or {}
            reconciliation = _get(db, self._pull_key("reconcile", integration_id))
            expected = reconciliation["scanCursor"] if reconciliation else state.get("cursor")
            if (
                expected != since_cursor
                or (reconciliation["scanId"] if reconciliation else None) != scope
            ):
                raise NotesError(409, "state_conflict")
            results = []
            for event, raw_event in zip(events, page["events"], strict=True):
                self._preflight(db, owner_user_id, event)
                outcome = self._commit(
                    db, member, event, raw_event=raw_event, trusted_retention=True
                )
                results.append(outcome)
            if any(result["status"] == "note_limit_reached" for result in results):
                # Leave the provider cursor unchanged: retry this whole page after
                # space is freed rather than silently dropping rejected imports.
                raise NotesError(409, "note_limit_reached")
            completed = 0
            if reconciliation:
                reconciliation["seen_hashes"] = sorted(
                    set(reconciliation["seen_hashes"])
                    | {_hash(e["externalNoteId"]) for e in events}
                )
                reconciliation["pagesScanned"] += 1
                reconciliation["scanCursor"] = page["nextCursor"]
                if not page["hasMore"]:
                    self._finalize_pull_reconciliation(db, member, reconciliation)
                    reconciliation = None
                    completed = 1
                self._write_pull(db, integration_id, "reconcile", reconciliation)
            if reconciliation is None:
                state["cursor"] = page["nextCursor"]
                state["needs_reconciliation"] = False
            state.update(
                receipt=intent,
                source_app=integration.source_app,
                consecutive_failures=0,
                last_error_code=None,
                next_retry_at=0,
                last_success_at=stamp,
            )
            self.current_member(member)
            self._write_pull(db, integration_id, "state", state)
            self._write_pull(db, integration_id, "intent", None)
        return {
            "events_applied": sum(result["status"] in {"applied", "deleted"} for result in results),
            "events_rejected": sum("errorCode" in result for result in results),
            "reconciliations_completed": completed,
        }

    def _pending_repairs(self, db, owner):
        checkpoint = _get(db, "lifecycle-checkpoint")
        if checkpoint is None:
            return True
        if not db.execute(
            "SELECT 1 FROM note_sync_cursors WHERE source_app=?", (EXPIRY_MIGRATION,)
        ).fetchone():
            return True
        if db.execute(
            "SELECT 1 FROM note_sync_cursors WHERE source_app>=? AND source_app<? LIMIT 1",
            (PREFIX + "dirty-", PREFIX + "dirty."),
        ).fetchone():
            return True
        if db.execute(
            "SELECT 1 FROM note_sync_cursors INDEXED BY notes_expiry_due WHERE source_app GLOB '@notes-v1:due-*' AND updated_at<=? LIMIT 1",
            (int(self.clock()),),
        ).fetchone():
            return True
        with self._research_connection() as catalog:
            return owner_revision(catalog, owner) != checkpoint["catalogRevision"]

    @contextmanager
    def _read_snapshot(self, owner):
        """Release the read snapshot before acquiring/rechecking the repair writer."""
        while True:
            with self.kb.connection(owner) as db:
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                try:
                    if not self._pending_repairs(db, owner):
                        yield db
                        return
                finally:
                    db.rollback()
                    db.execute("PRAGMA query_only=OFF")
            with self.kb.transaction(owner) as db:
                if self._pending_repairs(db, owner):
                    self._reconcile_cold_archived_notes(db, owner)

    def _repair_candidates(self, db, owner, *, now):
        """Visit only dirty identities, new catalog revisions and unreconciled due work."""
        dirty = db.execute(
            "SELECT source_app FROM note_sync_cursors WHERE source_app>=? AND source_app<?",
            (PREFIX + "dirty-", PREFIX + "dirty."),
        ).fetchall()
        notes = {
            row[0].removeprefix(PREFIX + "dirty-note:")
            for row in dirty
            if row[0].startswith(PREFIX + "dirty-note:")
        }
        sources = {
            row[0].removeprefix(PREFIX + "dirty-source:")
            for row in dirty
            if row[0].startswith(PREFIX + "dirty-source:")
        }
        reports = set()
        checkpoint = _get(db, "lifecycle-checkpoint") or {"catalogRevision": 0}
        # A single catalog snapshot pairs its owner watermark with its changes.
        with self._research_connection() as catalog:
            catalog.execute("BEGIN")
            revision = owner_revision(catalog, owner)
            previous = checkpoint["catalogRevision"]
            changes = changes_since(
                catalog, owner, previous if previous <= revision else 0, revision
            )
            for kind, identity in changes:
                if kind == "report":
                    reports.add(identity)
                else:
                    if _table(catalog, "wb_research_reports"):
                        reports.update(
                            row[0]
                            for row in catalog.execute(
                                "SELECT report_id FROM wb_research_reports WHERE owner_user_id=? AND study_id=?",
                                (owner, identity),
                            )
                        )
                    sources.update(
                        row[0]
                        for row in db.execute(
                            "SELECT source_key FROM kb_sources WHERE study_id=? AND source_type='report'",
                            (identity,),
                        )
                    )
            has_reports = _table(catalog, "wb_research_reports")
            for report in reports:
                row = (
                    catalog.execute(
                        "SELECT archive_state,user_readable_until FROM wb_research_reports WHERE report_id=? AND owner_user_id=?",
                        (report, owner),
                    ).fetchone()
                    if has_reports
                    else None
                )
                cutoff = row["user_readable_until"] if row else None
                if (
                    row
                    and row["archive_state"] != "archived"
                    and type(cutoff) in (int, float)
                    and math.isfinite(cutoff)
                    and cutoff > now
                ):
                    _put(db, "due-report:" + report, True, cutoff)
        # Associate each selected deadline with its work. Discovery must leave a
        # due marker intact until every affected note has completed reconciliation.
        due = {
            row[0]: set()
            for row in db.execute(
                "SELECT source_app FROM note_sync_cursors INDEXED BY notes_expiry_due WHERE source_app GLOB '@notes-v1:due-*' AND updated_at<=?",
                (now,),
            )
        }
        reports.update(
            name.removeprefix(PREFIX + "due-report:")
            for name in due
            if name.startswith(PREFIX + "due-report:")
        )
        sources.update(
            name.removeprefix(PREFIX + "due-source:")
            for name in due
            if name.startswith(PREFIX + "due-source:")
        )
        source_reports = {}
        for report in reports:
            source = db.execute(
                "SELECT source_key FROM kb_sources WHERE source_type='report' AND source_id=?",
                (report,),
            ).fetchone()
            if source:
                sources.add(source[0])
                source_reports[source[0]] = report
            related = {
                row[0]
                for row in db.execute(
                    "SELECT note_id FROM highlight_notes WHERE report_id=?", (report,)
                )
            }
            related.update(
                json.loads(row[0])["noteId"]
                for row in db.execute(
                    "SELECT cursor FROM note_sync_cursors WHERE source_app GLOB '@notes-v1:item:*' AND json_extract(cursor,'$.reportId')=?",
                    (report,),
                )
            )
            notes.update(related)
            if PREFIX + "due-report:" + report in due:
                due[PREFIX + "due-report:" + report].update(related)
        for source in sources:
            related = set()
            for key in _derived_sources(db, source):
                related.update(
                    row[0]
                    for row in db.execute(
                        "SELECT note_id FROM highlight_notes WHERE source_id=?", (key,)
                    )
                )
                related.update(
                    row[0]
                    for row in db.execute(
                        "SELECT target_id FROM agent_source_refs WHERE source_id=? AND target_type='note'",
                        (key,),
                    )
                )
            notes.update(related)
            if PREFIX + "due-source:" + source in due:
                due[PREFIX + "due-source:" + source].update(related)
            report = source_reports.get(source)
            if report is not None and PREFIX + "due-report:" + report in due:
                due[PREFIX + "due-report:" + report].update(related)
        return notes, dirty, due, revision

    @staticmethod
    def _archival_head_event(db, record, row):
        if record["operation"] == "delete":
            return {
                key: record[key]
                for key in (
                    "externalNoteId",
                    "sourceApp",
                    "version",
                    "operation",
                    "visibility",
                    "createdAt",
                    "updatedAt",
                    "deletedAt",
                )
            }
        wire = db.execute(
            "SELECT body FROM kb_nodes WHERE node_id=?", ("note:" + record["noteId"] + ":wire",)
        ).fetchone()
        if wire is None:
            # Storage-only notes have no valid wire projection to reconstruct.
            return None
        return {
            **json.loads(wire[0]),
            "version": record["version"],
            "updatedAt": record["updatedAt"],
            "highlightText": "",
            "noteMarkdown": row["note_markdown"],
        }

    def _reconcile_cold_archived_notes(self, db, owner):
        """Repair only queued identities; completed reads do no note-table scrub."""
        # The caller already holds the private writer transaction. Pin all
        # deadline, redaction and publication decisions to this one instant.
        reconcile_now = int(self.clock())
        install_repair_tracking(db)
        install_expiry_tracking(db)
        _key(db)
        candidates, dirty, due, revision = self._repair_candidates(db, owner, now=reconcile_now)
        states = {}
        completed = set()
        for note_id in candidates:
            row = db.execute("SELECT * FROM highlight_notes WHERE note_id=?", (note_id,)).fetchone()
            if row is None:
                completed.add(note_id)
                continue
            record = self._record(db, row["source_app"], row["external_note_id"])
            if record is None:
                continue
            if row["deleted_at"] is not None:
                completed.add(note_id)
                continue
            # A legacy filtering hint must not override verified source lineage.
            reports = self._reports(db, {}, {**record, "reportId": None})
            if not reports:
                # No report archival applies to this note's verified lineage.
                completed.add(note_id)
                continue
            archived = bool(row["source_archived"])
            for rid in reports:
                if rid not in states:
                    states[rid] = self.report_state(owner, rid, db, now=reconcile_now)
                archived |= states[rid]["archived"]
            try:
                _, source_archived = self.kb._source(db, row["source_id"], reconcile_now)
                archived |= source_archived
            except SourceDeletedError:
                completed.add(note_id)
                continue
            if not archived:
                if any(states[rid]["deleted"] for rid in reports):
                    # Deletion cancels archival only when no retained source is
                    # itself due for physical redaction.
                    completed.add(note_id)
                continue
            changed = self.kb._redact_note_metadata(db, row["note_id"], reconcile_now)
            record = self._record(db, row["source_app"], row["external_note_id"])
            if (
                record.get("archivalRedactionSynced")
                and record.get("archivalRedactionRevision", 0) >= ARCHIVAL_REDACTION_REVISION
                and not record.get("archivalRedactionPending")
                and not changed
                and row["source_archived"]
            ):
                # Older republication code wrote an empty MAC. This is the
                # already-published redacted HEAD, not the original event whose
                # nonempty legacy MAC must still be proven by a raw retry.
                if not record.get("digest"):
                    head = self._archival_head_event(db, record, row)
                    if head is not None:
                        record.update(
                            digest=self._semantic_digest(db, head),
                            semanticDigestVersion=SEMANTIC_DIGEST_VERSION,
                        )
                        # Digest maintenance must not move a published checkpoint.
                        _put(
                            db,
                            _item_key(record["sourceApp"], record["externalNoteId"]),
                            record,
                            record["sequence"],
                        )
                completed.add(note_id)
                continue
            stamp = max(
                (iso_time(reconcile_now), record["createdAt"], record["updatedAt"]),
                key=datetime_parts,
            )
            version = min(MAX_SAFE_INTEGER, max(record["version"], row["version"]) + 1)
            if (
                not (row["note_markdown"] or "")
                .strip()
                .strip(
                    "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
                )
            ):
                self.kb.delete_highlight_note(
                    owner, row["note_id"], version=version, now=reconcile_now, retention_delete=True
                )
                record.update(operation="delete", deletedAt=stamp, indexState="deleted")
            else:
                db.execute(
                    "UPDATE highlight_notes SET highlight_text='',source_archived=1,version=?,updated_at=? WHERE note_id=?",
                    (version, reconcile_now, row["note_id"]),
                )
                self.kb._delete_nodes(
                    db,
                    [
                        node[0]
                        for node in db.execute(
                            "SELECT node_id FROM kb_nodes WHERE note_id=? AND retention_class='source_excerpt'",
                            (row["note_id"],),
                        )
                    ],
                )
                self.kb._bump(db)
            record.update(
                version=version,
                updatedAt=stamp,
                archivalRedactionSynced=True,
                archivalRedactionRevision=ARCHIVAL_REDACTION_REVISION,
                archivalRedactionPending=False,
                semanticDigestVersion=SEMANTIC_DIGEST_VERSION,
            )
            # The new HEAD has its own semantics, including at the version ceiling.
            head = self._archival_head_event(db, record, row)
            record["digest"] = self._semantic_digest(db, head) if head is not None else ""
            self._save_record(db, record)
            completed.add(note_id)
        db.executemany(
            "DELETE FROM note_sync_cursors WHERE source_app=?", [(row[0],) for row in dirty]
        )
        # Clear markers generated by the repairs themselves, including legacy rows
        # that already had the current revision and required no publication.
        db.executemany(
            "DELETE FROM note_sync_cursors WHERE source_app=?",
            [(PREFIX + "dirty-note:" + note_id,) for note_id in candidates],
        )
        db.executemany(
            "DELETE FROM note_sync_cursors WHERE source_app=? AND updated_at<=?",
            [(name, reconcile_now) for name, affected in due.items() if affected <= completed],
        )
        _put(db, "lifecycle-checkpoint", {"catalogRevision": revision}, 0)

    def _view(self, db, owner, record, *, session_id=None, external=False):
        if external and any(
            db.execute(
                "SELECT 1 FROM kb_sources WHERE source_key=? AND source_type='local_file'", (key,)
            ).fetchone()
            for key in _source_ancestors(db, [record.get("sourceKey", "")])
        ):
            return None
        if record["operation"] == "delete":
            return {
                k: record[k]
                for k in (
                    "externalNoteId",
                    "sourceApp",
                    "version",
                    "operation",
                    "visibility",
                    "createdAt",
                    "updatedAt",
                    "deletedAt",
                    "noteId",
                    "indexState",
                )
            }
        row = db.execute(
            "SELECT * FROM highlight_notes WHERE note_id=? AND deleted_at IS NULL",
            (record["noteId"],),
        ).fetchone()
        if row is None:
            return None
        metadata = db.execute(
            "SELECT body FROM kb_nodes WHERE node_id=? AND note_id=?",
            ("note:" + record["noteId"] + ":wire", record["noteId"]),
        ).fetchone()
        if metadata:
            event = json.loads(metadata[0])
            if event.get("target", {}).get("fileId"):
                from ..local_files.notes import view as file_note_view

                return file_note_view(
                    self, db, owner, record, row, event, session_id=session_id, external=external
                )
        archived = False
        for rid in self._reports(db, {}, record):
            state = self.report_state(owner, rid, db)
            if state["deleted"]:
                return None
            archived |= state["archived"]
        try:
            _, source_archived = self.kb._source(db, row["source_id"], self.clock())
            archived |= source_archived
        except SourceDeletedError:
            return None
        metadata = db.execute(
            "SELECT body FROM kb_nodes WHERE node_id=? AND note_id=?",
            ("note:" + record["noteId"] + ":wire", record["noteId"]),
        ).fetchone()
        if metadata is None:
            # Older storage-only notes have no selectors/tags wire projection.
            # Do not invent a target or expose a partial, invalid contract object.
            return None
        event = json.loads(metadata[0])
        if archived:
            event["target"] = sanitize_report_target(
                event["target"], report_id=record.get("reportId")
            )
        event.update(
            version=record["version"],
            updatedAt=record["updatedAt"],
            highlightText="" if archived else row["highlight_text"],
            noteMarkdown=row["note_markdown"],
            noteId=record["noteId"],
            indexState=record["indexState"],
        )
        return event

    def get_item(self, member, source, external, *, session_id=None, external_access=False):
        self.current_member(member)
        with self._read_snapshot(member["user_id"]) as db:
            record = self._record(db, source, external, repair=False)
            result = (
                self._view(
                    db, member["user_id"], record, session_id=session_id, external=external_access
                )
                if record and record["operation"] != "delete"
                else None
            )
            self.current_member(member)
        if result is None:
            raise NotesError(404, "not_found")
        return result

    def _cursor(self, db, context, offset):
        payload = json_bytes(
            {
                "v": 1,
                "context": context,
                "offset": offset,
                "issuedAt": self.clock(),
                "expiresAt": self.clock() + 86400,
            }
        )
        return _b64(payload) + "." + _b64(hmac.new(_key(db), payload, hashlib.sha256).digest())

    def _read_cursor(self, db, token, context, maximum, *, pull=False):
        if token is None:
            return 0
        try:
            if (
                len(token) > 4096
                or re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]{43}", token) is None
            ):
                raise ValueError
            encoded, mac = token.split(".")
            raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
            signature = base64.urlsafe_b64decode(mac + "=")
            if (
                _b64(raw) != encoded
                or _b64(signature) != mac
                or not hmac.compare_digest(
                    signature, hmac.new(_key(db), raw, hashlib.sha256).digest()
                )
            ):
                raise ValueError
            value = json.loads(raw)
            if (
                value["v"] != 1
                or value["context"] != context
                or type(value["offset"]) is not int
                or not 0 <= value["offset"] <= maximum
                or not value["issuedAt"] <= self.clock() <= value["expiresAt"]
            ):
                raise ValueError
            return value["offset"]
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise NotesError(
                410 if pull else 400, "cursor_expired" if pull else "invalid_request"
            ) from None

    def list_items(
        self,
        member,
        *,
        source=None,
        project=None,
        report=None,
        tombstones=False,
        limit=50,
        cursor=None,
        integration=None,
        session_id=None,
        external_access=False,
    ):
        owner = member["user_id"]
        self.current_member(member)
        self.check_project(owner, project)
        with self._read_snapshot(owner) as db:
            if report:
                self.report_state(owner, report, db)
            maximum = db.execute(
                "SELECT change_seq FROM agent_kb_meta WHERE singleton=1"
            ).fetchone()[0]
            context = [owner, source, project, report, tombstones, integration]
            if session_id is not None or external_access:
                context.extend([session_id, external_access])
            after = self._read_cursor(db, cursor, context, maximum, pull=integration is not None)
            values = {"source": source, "project": project, "report": report}
            filters = tuple(field for field in EXPORT_FILTER_FIELDS if values[field] is not None)
            index = EXPORT_SEQUENCE_INDEXES[filters, tombstones]
            predicates = ["source_app GLOB '@notes-v1:item:*'", "updated_at>?"]
            parameters = [after]
            for field in filters:
                predicates.append(f"json_extract(cursor,'$.{EXPORT_FILTER_FIELDS[field]}')=?")
                parameters.append(values[field])
            if not tombstones:
                predicates.append("json_extract(cursor,'$.operation')!='delete'")
            records = db.execute(
                f"SELECT cursor FROM note_sync_cursors INDEXED BY {index} "
                f"WHERE {' AND '.join(predicates)} ORDER BY updated_at,source_app",
                parameters,
            )
            page = []
            for entry in records:
                record = json.loads(entry[0])
                record = self._record(
                    db, record["sourceApp"], record["externalNoteId"], repair=False
                )
                if not tombstones and record["operation"] == "delete":
                    continue
                item = self._view(
                    db,
                    owner,
                    record,
                    session_id=session_id,
                    external=integration is not None or external_access,
                )
                if item is not None:
                    page.append((record["sequence"], item))
                if len(page) > limit:
                    break
            has_more = len(page) > limit
            page = page[:limit]
            offset = page[-1][0] if has_more else maximum
            checkpoint = (
                self._cursor(db, context, offset) if has_more or integration is not None else None
            )
            self.current_member(member)
            if integration is not None:
                return {
                    "identity": {"kind": "workbench_user_id", "value": owner},
                    "events": [
                        validate_note_event(
                            {k: v for k, v in item.items() if k not in {"noteId", "indexState"}}
                        )
                        for _, item in page
                    ],
                    "nextCursor": checkpoint,
                    "hasMore": has_more,
                }
            total = active_note_count(db)
            return {
                "quota": {
                    "used": total,
                    "limit": MAX_ACTIVE_NOTES,
                    "remaining": max(0, MAX_ACTIVE_NOTES - total),
                },
                "items": [item for _, item in page],
                "nextCursor": checkpoint,
                "hasMore": has_more,
            }

    @staticmethod
    def _token_metadata(row):
        return {
            "tokenId": row["token_id"],
            "prefix": row["prefix"],
            "scopes": json.loads(row["scopes"]),
            "createdAt": iso_time(row["created_at"]),
            "expiresAt": iso_time(row["expires_at"]),
            "revokedAt": iso_time(row["revoked_at"]) if row["revoked_at"] is not None else None,
        }

    def list_tokens(self, member):
        self.current_member(member)
        with self.control.connection() as db:
            rows = db.execute(
                "SELECT token_id,prefix,scopes,created_at,expires_at,revoked_at FROM wb_notes_tokens WHERE owner_user_id=? ORDER BY created_at,token_id",
                (member["user_id"],),
            ).fetchall()
        return {"tokens": [self._token_metadata(row) for row in rows]}

    def issue_token(self, member, body):
        fields(body, ("scopes", "expiresInDays", "expiresAt"), ("scopes",))
        scopes = body["scopes"]
        require(
            isinstance(scopes, list)
            and 1 <= len(scopes) <= 2
            and all(isinstance(s, str) and s in {"notes:read", "notes:write"} for s in scopes)
        )
        require(len(set(scopes)) == len(scopes))
        self.current_member(member, writing="notes:write" in scopes)
        require(not ("expiresInDays" in body and "expiresAt" in body))
        # The frozen Notes OpenAPI does not define token-management lifetimes.
        # Use an explicit bounded local policy: 30 days by default, at most 365.
        if "expiresAt" in body:
            expires = datetime_seconds(body["expiresAt"])
            require(self.clock() < expires <= self.clock() + 365 * 86400)
        else:
            expires = self.clock() + integer(body.get("expiresInDays", 30), 1, 365) * 86400
        token = self.control.issue_notes_pat(member["user_id"], scopes, expires_at=expires)
        prefix = token.split("_", 3)[2]
        with self.control.connection() as db:
            row = db.execute(
                "SELECT token_id,prefix,scopes,created_at,expires_at,revoked_at FROM wb_notes_tokens WHERE owner_user_id=? AND prefix=?",
                (member["user_id"], prefix),
            ).fetchone()
        self.current_member(member)
        return {"token": token, **self._token_metadata(row)}

    def revoke_token(self, member, token_id):
        self.current_member(member)
        if not self.control.revoke_notes_pat(member["user_id"], token_id):
            raise NotesError(404, "not_found")


def query_parameters(request, allowed):
    values = {}
    for key, value in request.query_params.multi_items():
        if key not in allowed or key in values:
            raise NotesError(400, "invalid_request")
        values[key] = value
    return values


def query_integer(value, default, *, minimum=1, maximum=100):
    if value is None:
        return default
    require(isinstance(value, str) and re.fullmatch(r"[0-9]+", value) is not None)
    significant = value.lstrip("0") or "0"
    require(len(significant) <= len(str(maximum)))
    return integer(int(significant), minimum, maximum)


def note_version(request):
    return query_integer(request.headers.get("x-note-version"), None, maximum=MAX_SAFE_INTEGER)
