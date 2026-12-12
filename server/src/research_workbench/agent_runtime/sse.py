"""Private, bounded SSE journal and the per-turn connection coordinator.

Only fixed error messages cross the HTTP boundary. The private runtime record is
stored in agent_tool_calls, not in the control plane; it preserves the sequence
high-water mark even when retention or source deletion removes journal rows.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from time import monotonic, time
from typing import NamedTuple
from uuid import uuid4

from fastapi import HTTPException
from starlette.responses import Response

from ..agent_storage.history_refs import history_message, history_ref

SAFE_ERROR_MESSAGES = {
    "invalid_request": "The request is invalid.",
    "state_conflict": "The requested state transition is unavailable.",
    "version_conflict": "The source version has changed.",
    "unauthenticated": "Authentication is required.",
    "authz_stale": "Please authenticate again.",
    "forbidden": "This operation is not permitted.",
    "not_found": "The requested resource was not found.",
    "file_scope_unavailable": "当前对话或项目已无此文件的使用范围。",
    "source_deleted": "来源已删除。",
    "idempotency_conflict": "The request conflicts with an earlier operation.",
    "stream_conflict": "The stream limit has been reached.",
    "stream_resume_unavailable": "This stream cannot be resumed.",
    "stream_start_timeout": "连接未能及时建立，请重新提交请求。",
    "site_budget_exhausted": "全站试用额度暂不可用，请稍后重试或联系管理员",
    "quota_exceeded": "The configured quota has been reached.",
    "rate_limited": "Please wait before trying again.",
    "provider_unavailable": "The model provider is unavailable.",
    "answer_timeout": "The answer generation timed out.",
    "answer_stream_interrupted": "The answer stream was interrupted.",
    "answer_invalid_response": "The answer service returned an invalid response.",
    "answer_empty": "The answer service returned no usable text.",
    "tool_failed": "The tool could not complete the operation.",
    "local_file_context_too_large": "所选内容超出本轮可处理范围，请缩小页码或问题范围；如勾选了多份文件，可适当减少选中文件。",
    "internal_error": "The operation could not be completed.",
    "cancelled": "The turn was cancelled.",
}
ERROR_STATUS = dict(
    invalid_request=400,
    state_conflict=409,
    version_conflict=409,
    unauthenticated=401,
    authz_stale=401,
    forbidden=403,
    not_found=404,
    file_scope_unavailable=403,
    source_deleted=410,
    idempotency_conflict=409,
    stream_conflict=409,
    stream_resume_unavailable=409,
    stream_start_timeout=409,
    site_budget_exhausted=429,
    quota_exceeded=429,
    rate_limited=429,
    provider_unavailable=502,
    answer_timeout=504,
    answer_stream_interrupted=502,
    answer_invalid_response=502,
    answer_empty=502,
    tool_failed=502,
    local_file_context_too_large=413,
    internal_error=500,
)
SSE_HEADERS = {
    "Content-Type": "text/event-stream; charset=utf-8",
    "Cache-Control": "no-store, no-transform",
    "X-Accel-Buffering": "no",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Vary": "Cookie",
}
EVENT_TYPES = frozenset(
    {
        "turn.started",
        "thinking.delta",
        "tool.called",
        "tool.result",
        "message.delta",
        "citation.attached",
        "memory.proposed",
        "memory.updated",
        "usage.recorded",
        "error",
        "turn.completed",
    }
)
CONTENT_EVENTS = frozenset(
    {
        "message.delta",
        "citation.attached",
        "tool.result",
        "memory.proposed",
        "memory.updated",
    }
)
TERMINAL_STATES = frozenset({"completed", "cancelled", "failed"})
PHASES = frozenset(
    {"planning", "searching", "retrieving", "synthesizing", "verifying", "finalizing"}
)
STATUSES = frozenset({"started", "in_progress", "completed"})
MAX_PAYLOAD_BYTES = 60_000
MAX_FRAME_BYTES = 65_536
REPLAY_SECONDS = 600.0
REPLAY_EVENTS = 1000
DEFAULT_SETTINGS = dict(
    use_reports=True, use_notes=True, use_global_memory=True, use_public_daily=True
)

LIFECYCLE_LOG = logging.getLogger(__name__ + ".lifecycle")
LIFECYCLE_EVENTS = frozenset(
    {
        "turn_created",
        "stream_handshake_rejected",
        "stream_handshake_accepted",
        "turn_started",
        "disconnect",
        "grace_expired",
        "terminal_settlement",
    }
)
LIFECYCLE_REASONS = frozenset(SAFE_ERROR_MESSAGES) | {"csrf_rejected", "origin_mismatch"}


def _lifecycle_payload(
    event, *, at, turn_id=None, request_id=None, reason=None, status=None, duration_ms=None
):
    if not isinstance(event, str) or event not in LIFECYCLE_EVENTS:
        return
    data = dict(event=event, at=utc_iso(at))
    for key, value in (("turn_id", turn_id), ("request_id", request_id)):
        if isinstance(value, str) and re.fullmatch(
            r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", value
        ):
            data[key] = value
    if reason is not None:
        data["reason"] = (
            reason if isinstance(reason, str) and reason in LIFECYCLE_REASONS else "internal_error"
        )
    if isinstance(status, str) and status in {
        "prepared",
        "running",
        "completed",
        "cancelled",
        "failed",
        "pending",
        "settled",
        "accepted",
        "rejected",
    }:
        data["status"] = status
    if type(duration_ms) in (int, float) and math.isfinite(duration_ms) and duration_ms >= 0:
        data["duration_ms"] = round(duration_ms, 3)
    return data


def observe_lifecycle(
    event, *, at, turn_id=None, request_id=None, reason=None, status=None, duration_ms=None
):
    """Closed schema: never accept request objects, arbitrary fields or exception text.

    Callers may supply a turn identity only after verifying its owner. Request
    identities are generated on the server, never copied from HTTP headers.
    """
    data = _lifecycle_payload(
        event,
        at=at,
        turn_id=turn_id,
        request_id=request_id,
        reason=reason,
        status=status,
        duration_ms=duration_ms,
    )
    if data is not None:
        LIFECYCLE_LOG.info("agent_lifecycle %s", json_line(data))


class LifecycleFormatter(logging.Formatter):
    """Production's generic formatter drops dynamic fields; allow only this schema."""

    def format(self, record):
        try:
            if record.msg != "agent_lifecycle %s" or len(record.args) != 1:
                return "agent_lifecycle internal_error"
            data = json.loads(record.args[0])
            safe = _lifecycle_payload(
                data.get("event"),
                at=datetime.fromisoformat(data["at"]).timestamp(),
                **{
                    key: data.get(key)
                    for key in (
                        "turn_id",
                        "request_id",
                        "reason",
                        "status",
                        "duration_ms",
                    )
                },
            )
            if safe is not None:
                return "agent_lifecycle " + json_line(safe)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            pass
        # No message interpolation or traceback formatting on any error path.
        return "agent_lifecycle internal_error"


def configure_lifecycle_logging():
    """Keep the host's safe log destination without changing its generic policy."""
    from ..logging import MetadataOnlyFormatter

    if any(isinstance(handler.formatter, LifecycleFormatter) for handler in LIFECYCLE_LOG.handlers):
        return
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.StreamHandler) and isinstance(
            handler.formatter, MetadataOnlyFormatter
        ):
            output = logging.StreamHandler(handler.stream)
            output.setFormatter(LifecycleFormatter())
            LIFECYCLE_LOG.addHandler(output)
            LIFECYCLE_LOG.setLevel(logging.INFO)
            LIFECYCLE_LOG.propagate = False
            return


class AgentRuntimeError(HTTPException):
    def __init__(self, status_code, code):
        if code not in ERROR_STATUS:
            status_code, code = 500, "internal_error"
        self.code, self.message = code, SAFE_ERROR_MESSAGES[code]
        super().__init__(status_code, {"code": code, "message": self.message})


def fail(code):
    return AgentRuntimeError(ERROR_STATUS[code], code)


def safe_error_payload(code):
    if code not in SAFE_ERROR_MESSAGES:
        code = "internal_error"
    return dict(
        code=code,
        message=SAFE_ERROR_MESSAGES[code],
        retryable=code
        in {"rate_limited", "provider_unavailable", "tool_failed", "local_file_context_too_large"},
        traceId=str(uuid4()),
    )


def utc_iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z")


def json_line(value):
    # Escaping the two Unicode line separators is necessary even with UTF-8 JSON.
    try:
        result = (
            json.dumps(
                value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
            )
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        )
        result.encode("utf-8")
        return result
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise fail("invalid_request") from None


def validate_event(event_type, payload):
    if event_type not in EVENT_TYPES or type(payload) is not dict:
        raise fail("invalid_request")
    if event_type == "thinking.delta" and (
        set(payload) != {"phase", "status"}
        or payload["phase"] not in PHASES
        or payload["status"] not in STATUSES
    ):
        raise fail("invalid_request")
    if event_type == "turn.completed" and (
        set(payload) != {"status", "settlementState"}
        or payload["status"] not in TERMINAL_STATES
        or payload["settlementState"] not in {"pending", "settled"}
    ):
        raise fail("invalid_request")
    if event_type == "error" and (
        payload.get("code") not in SAFE_ERROR_MESSAGES
        or payload.get("message") != SAFE_ERROR_MESSAGES[payload["code"]]
    ):
        raise fail("invalid_request")
    if "paragraphIndex" in payload and (
        type(payload["paragraphIndex"]) is not int or not 0 <= payload["paragraphIndex"] < 4096
    ):
        raise fail("invalid_request")
    if event_type == "message.delta" and not isinstance(payload.get("text"), str):
        raise fail("invalid_request")


def encode_sse_frame(turn_id, seq, event_type, payload, *, at):
    validate_event(event_type, payload)
    if not re.fullmatch(r"[0-9a-f-]{36}", turn_id) or type(seq) is not int or seq < 1:
        raise fail("invalid_request")
    if len(json_line(payload).encode()) > MAX_PAYLOAD_BYTES:
        raise fail("invalid_request")
    data = json_line(dict(v=1, turnId=turn_id, seq=seq, at=utc_iso(at), payload=payload))
    result = f"id: {turn_id}:{seq}\nevent: {event_type}\ndata: {data}\n\n".encode()
    if len(result) > MAX_FRAME_BYTES:
        raise fail("invalid_request")
    return result


def split_message_delta_chunks(
    text, *, turn_id, message_id, start_seq=1, at=0.0, payload_extra=None
):
    """Yield payloads, preserving codepoints, including JSON escape overhead."""
    if not isinstance(text, str):
        raise fail("invalid_request")
    offset, seq = 0, start_seq
    while offset < len(text) or (offset == 0 and not text):
        low, high, accepted = 0, min(len(text) - offset, MAX_PAYLOAD_BYTES), 0
        while low <= high:
            mid = (low + high) // 2
            payload = dict(
                messageId=message_id, text=text[offset : offset + mid], **(payload_extra or {})
            )
            try:
                encode_sse_frame(turn_id, seq, "message.delta", payload, at=at)
            except AgentRuntimeError:
                high = mid - 1
            else:
                accepted, low = mid, mid + 1
        if not accepted and text:
            raise fail("invalid_request")
        yield dict(
            messageId=message_id, text=text[offset : offset + accepted], **(payload_extra or {})
        )
        if not text:
            break
        offset, seq = offset + accepted, seq + 1


class EventJournal:
    def __init__(
        self,
        kb_store,
        *,
        clock=time,
        page_size=50,
        control_store=None,
        public_source_validator=None,
        feedback_source_validator=None,
    ):
        if type(page_size) is not int or not 1 <= page_size <= 50:
            raise ValueError("page_size must be between 1 and 50")
        self.kb_store, self.clock, self.page_size = kb_store, clock, page_size
        self.control_store = control_store
        self.public_source_validator = public_source_validator
        self.feedback_source_validator = feedback_source_validator

    @staticmethod
    def metadata(db, turn_id):
        row = db.execute(
            "SELECT output_json FROM agent_tool_calls WHERE call_id=?", (f"{turn_id}:runtime",)
        ).fetchone()
        return json.loads(row[0]) if row else {}

    def update_metadata(self, owner, turn_id, **values):
        with self.kb_store.transaction(owner) as db:
            # Liveness and insertion share the private writer lock. A disconnect
            # may have read the turn before another process committed deletion.
            if not db.execute(
                "SELECT 1 FROM agent_turns t JOIN agent_sessions s ON s.session_id=t.session_id WHERE t.turn_id=? AND s.deleted_at IS NULL AND NOT EXISTS (SELECT 1 FROM kb_tombstones k WHERE k.source_type='turn' AND k.source_id=t.turn_id AND k.permanently_blocked=1) AND NOT EXISTS (SELECT 1 FROM kb_tombstones k WHERE k.source_type='session' AND k.source_id=s.session_id AND k.permanently_blocked=1)",
                (turn_id,),
            ).fetchone():
                return {}
            meta = self.metadata(db, turn_id) | values
            db.execute(
                "INSERT INTO agent_tool_calls(call_id,turn_id,tool_name,output_json,created_at) "
                "VALUES(?,?,'_runtime',?,?) ON CONFLICT(call_id) DO UPDATE SET output_json=excluded.output_json",
                (f"{turn_id}:runtime", turn_id, json_line(meta), self.clock()),
            )
            return meta

    history_ref = staticmethod(history_ref)

    def history_message(self, db, key):
        try:
            return history_message(db, key, session_check=self.kb_store._session)
        except (ValueError, TypeError, KeyError):
            raise fail("stream_resume_unavailable") from None

    def materialize_history_sources(self, owner, db, refs):
        # Storage consumers (including memory confirmation/listing) use FK source
        # provenance. The entire verified closure is attached to each derivative;
        # these rows represent identities, not ungraded copies of retained excerpts.
        for key in refs:
            if (
                not key.startswith("history:")
                or db.execute("SELECT 1 FROM kb_sources WHERE source_key=?", (key,)).fetchone()
            ):
                continue
            self.history_message(db, key)
            # Identity revocation must not add a study restriction to global
            # memories. Their evidence parents retain the existing source scopes.
            self.kb_store.upsert_kb_source(
                owner,
                key.partition(":")[2],
                source_key=key,
                source_type="history",
                now=self.clock(),
            )

    def source_closure(self, db, source_ids, *, excerpt=False):
        """Include identity-only provenance even before it has a kb_sources row."""
        pending, found = list(source_ids), set()
        while pending:
            key = pending.pop()
            if not isinstance(key, str) or not key:
                raise fail("stream_resume_unavailable")
            if key in found:
                continue
            found.add(key)
            source = db.execute(
                "SELECT source_type,source_id FROM kb_sources WHERE source_key=?", (key,)
            ).fetchone()
            if source is not None and source[0] in {"memory", "note"}:
                pending.append(f"{source[0]}:{source[1]}")
            pending.extend(
                r[0]
                for r in db.execute(
                    "SELECT source_id FROM agent_source_refs WHERE target_type='source' AND target_id=?",
                    (key,),
                )
            )
            kind, _, identity = key.partition(":")
            if kind == "history":
                message = self.history_message(db, key)
                parents = set(json.loads(message["source_refs_json"]))
                if excerpt:
                    parents.difference_update(
                        self.metadata(db, message["turn_id"])
                        .get("retainedMessages", {})
                        .get(message["message_id"], [])
                    )
                pending.extend(parents)
            elif source is not None and source["source_type"] == "session":
                version = db.execute(
                    "SELECT source_version FROM kb_sources WHERE source_key=?", (key,)
                ).fetchone()[0]
                if version.startswith("history-"):
                    manifest = db.execute(
                        "SELECT output_json FROM agent_tool_calls WHERE call_id=?",
                        (f"{source['source_id']}:history-index",),
                    ).fetchone()
                    if manifest is None:
                        raise fail("stream_resume_unavailable")
                    manifest = json.loads(manifest[0])
                    if (
                        not isinstance(manifest, dict)
                        or manifest.get("version") != version
                        or not isinstance(manifest.get("sources"), list)
                    ):
                        raise fail("stream_resume_unavailable")
                    pending.extend(manifest["sources"])
            elif kind == "memory":
                row = db.execute(
                    "SELECT * FROM agent_memories WHERE memory_id=?", (identity,)
                ).fetchone()
                if row is None or row["state"] != "committed" or row["deleted_at"] is not None:
                    raise fail("stream_resume_unavailable")
                refs = json.loads(row["source_refs_json"])
                if type(refs) is not list:
                    raise fail("stream_resume_unavailable")
                pending.extend(refs)
            elif kind == "note":
                row = db.execute(
                    "SELECT * FROM highlight_notes WHERE note_id=?", (identity,)
                ).fetchone()
                if row is None or row["deleted_at"] is not None:
                    raise fail("stream_resume_unavailable")
                pending.append(row["source_id"])
                if row["report_id"]:
                    parent = db.execute(
                        "SELECT source_key FROM kb_sources WHERE source_type='report' AND source_id=?",
                        (row["report_id"],),
                    ).fetchone()
                    if parent is None:
                        raise fail("stream_resume_unavailable")
                    pending.append(parent[0])
            if kind in {"memory", "note"}:
                pending.extend(
                    r[0]
                    for r in db.execute(
                        "SELECT source_id FROM agent_source_refs WHERE target_type=? AND target_id=?",
                        (kind, identity),
                    )
                )
        return found

    def verify_sources(
        self,
        owner,
        source_ids,
        *,
        excerpt=True,
        retained_source_ids=(),
        session_id=None,
        db=None,
        control=None,
    ):
        source_ids = tuple(source_ids)
        if db is None:
            with self.kb_store.connection(owner) as connection:
                return self.verify_sources(
                    owner,
                    source_ids,
                    excerpt=excerpt,
                    retained_source_ids=retained_source_ids,
                    session_id=session_id,
                    db=connection,
                    control=control,
                )
        try:
            if control is None and self.control_store is not None:
                # One fresh replay gate per synchronous validation, not per reference.
                # Keep SQL checks live on this connection; never cache ACL decisions.
                with self.control_store.connection() as connection:
                    return self.verify_sources(
                        owner,
                        source_ids,
                        excerpt=excerpt,
                        retained_source_ids=retained_source_ids,
                        session_id=session_id,
                        db=db,
                        control=connection,
                    )
            refs = self.source_closure(db, source_ids)
            excerpts = (
                self.source_closure(db, set(source_ids) - set(retained_source_ids), excerpt=True)
                if excerpt
                else set()
            )
            session = None
            settings = DEFAULT_SETTINGS.copy()
            if session_id is not None:
                session = self.kb_store._session(db, session_id, writable=False)
                if control is not None and session["study_id"]:
                    saved = control.execute(
                        "SELECT * FROM wb_project_settings WHERE owner_user_id=? AND study_id=?",
                        (owner, session["study_id"]),
                    ).fetchone()
                    if saved:
                        settings.update({k: bool(saved[k]) for k in settings})
            archived_any = False
            for key in refs:
                source = self.kb_store._live_source(db, key)
                kind, _, identity = key.partition(":")
                if kind not in {"memory", "note", "history"}:
                    if source is None:
                        raise ValueError("missing source")
                    kind, identity = source["source_type"], source["source_id"]
                if kind == "feedback" or key.startswith("feedback-query:"):
                    if (
                        kind != "feedback"
                        or source is None
                        or self.feedback_source_validator is None
                        or not self.feedback_source_validator(owner, source)
                    ):
                        raise ValueError("unavailable feedback")
                if key.startswith("sealed-public:"):
                    if (
                        kind != "public_daily"
                        or self.public_source_validator is None
                        or not self.public_source_validator(source)
                    ):
                        raise ValueError("unavailable sealed publication")
                if db.execute(
                    "SELECT 1 FROM kb_tombstones WHERE permanently_blocked=1 AND (source_id=? OR (source_type=? AND source_id=?))",
                    (key, kind, identity),
                ).fetchone():
                    raise ValueError("revoked identity")
                if kind in {"memory", "note"}:
                    # A noncanonical source key still has to prove the live identity.
                    self.source_closure(db, (f"{kind}:{identity}",))
                if session is not None:
                    switch = {
                        "report": "use_reports",
                        "note": "use_notes",
                        "notes": "use_notes",
                        "public_daily": "use_public_daily",
                    }.get(kind)
                    if switch and not settings[switch]:
                        raise ValueError("disabled source")
                    if kind == "memory" and not settings["use_global_memory"]:
                        raise ValueError("disabled memory")
                    if kind == "memory":
                        from ..agent_storage.memory_records import meta_readable

                        if not meta_readable(db, identity, session["study_id"]):
                            raise ValueError("unavailable memory scope")
                    if (
                        source is not None
                        and kind != "memory"
                        and source["study_id"] not in {None, session["study_id"]}
                    ):
                        raise ValueError("foreign study")
                if kind == "local_file":
                    from ..local_files.policy import allowed

                    if session_id is None or not allowed(
                        db, identity, session_id, control=control, owner=owner
                    ):
                        raise ValueError("local file outside current scope")
                archived = False
                if source is not None:
                    cutoff = source["readable_until"]
                    archived = source["state"] == "summary_only" or (
                        (kind == "report" or cutoff is not None)
                        and (
                            type(cutoff) not in (int, float)
                            or not math.isfinite(cutoff)
                            or cutoff <= max(0, self.clock())
                        )
                    )
                if kind == "report" and control is not None:
                    if control.execute(
                        "SELECT 1 FROM wb_research_tombstones WHERE (object_id=? AND kind IN ('report','job')) OR (object_id=? AND kind='study')",
                        (identity, source["study_id"]),
                    ).fetchone():
                        raise ValueError("revoked report")
                    report = control.execute(
                        "SELECT * FROM wb_research_reports WHERE report_id=?", (identity,)
                    ).fetchone()
                    if report is not None:
                        if (
                            report["owner_user_id"] != owner
                            or report["delete_requested_at"] is not None
                            or report["content_state"] != "ready"
                        ):
                            raise ValueError("deleted report")
                        cutoff = report["user_readable_until"]
                        archived |= (
                            report["archive_state"] != "online"
                            or type(cutoff) not in (int, float)
                            or not math.isfinite(cutoff)
                            or cutoff <= max(0, self.clock())
                        )
                if archived and key in excerpts:
                    raise ValueError("expired excerpt")
                archived_any |= archived
            return refs, archived_any
        except (ValueError, TypeError, KeyError):
            raise fail("stream_resume_unavailable") from None

    def persist_refs(
        self, owner, db, source_ids, target_type, target_id, *, session_id, retained_source_ids=()
    ):
        refs, archived = self.verify_sources(
            owner, source_ids, db=db, session_id=session_id, retained_source_ids=retained_source_ids
        )
        real = {
            key
            for key in refs
            if db.execute("SELECT 1 FROM kb_sources WHERE source_key=?", (key,)).fetchone()
        }
        # Only real keys enter the FK table. Identity refs remain in source_refs_json.
        # _refs(excerpt=False) still checks active deletion for retained summaries.
        self.kb_store._refs(db, real, target_type, target_id, self.clock(), excerpt=False)
        self.kb_store._refs(db, real, "session", session_id, self.clock(), excerpt=False)
        return refs, archived

    def event_provenance(self, db, turn_id, event):
        refs = set(json.loads(event["source_refs_json"]))
        refs.update(
            r[0]
            for r in db.execute(
                "SELECT source_id FROM agent_source_refs WHERE target_type='event' AND target_id=?",
                (f"{turn_id}:{event['seq']}",),
            )
        )
        meta = self.metadata(db, turn_id)
        retained = meta.get("retainedEvents", {}).get(str(event["seq"]), [])
        session_id = db.execute(
            "SELECT session_id FROM agent_turns WHERE turn_id=?", (turn_id,)
        ).fetchone()[0]
        return self.verify_sources(
            owner=db.execute("SELECT owner_user_id FROM agent_kb_meta").fetchone()[0],
            source_ids=refs,
            retained_source_ids=retained,
            session_id=session_id,
            db=db,
        )

    def append(
        self,
        owner,
        turn_id,
        event_type,
        payload,
        *,
        source_ids=(),
        retained_source_ids=(),
        _memory_completion=False,
    ):
        validate_event(event_type, payload)
        with self.kb_store.transaction(owner) as db:
            row = db.execute(
                "SELECT t.state,t.session_id FROM agent_turns t JOIN agent_sessions s ON s.session_id=t.session_id WHERE t.turn_id=? AND s.deleted_at IS NULL AND NOT EXISTS (SELECT 1 FROM kb_tombstones k WHERE k.permanently_blocked=1 AND ((k.source_type='session' AND k.source_id=s.session_id) OR (k.source_type='turn' AND k.source_id=t.turn_id)))",
                (turn_id,),
            ).fetchone()
            if row is None:
                raise fail("not_found")
            meta = self.metadata(db, turn_id)
            if row[0] in TERMINAL_STATES and not (
                event_type == "turn.completed"
                and meta.get("completionPending") is True
                and row[0] == payload["status"]
                or _memory_completion
                and row[0] == "completed"
                and event_type == "memory.updated"
                and meta.get("answerPersisted") is True
            ):
                raise fail("idempotency_conflict")
            if db.execute(
                "SELECT 1 FROM agent_turn_events WHERE turn_id=? AND event_type='turn.completed'",
                (turn_id,),
            ).fetchone():
                raise fail("idempotency_conflict")
            max_seq = db.execute(
                "SELECT COALESCE(MAX(seq),0) FROM agent_turn_events WHERE turn_id=?", (turn_id,)
            ).fetchone()[0]
            high = max(meta.get("lastSeq", max_seq), max_seq)
            if high != max_seq and event_type not in {"error", "turn.completed"}:
                raise fail("stream_resume_unavailable")
            now, seq = self.clock(), high + 1
            encode_sse_frame(turn_id, seq, event_type, payload, at=now)
            self.kb_store._session(db, row["session_id"])
            source_ids, _ = self.persist_refs(
                owner,
                db,
                source_ids,
                "event",
                f"{turn_id}:{seq}",
                session_id=row["session_id"],
                retained_source_ids=retained_source_ids,
            )
            db.execute(
                "INSERT INTO agent_turn_events VALUES(?,?,?,?,?,?)",
                (
                    turn_id,
                    seq,
                    event_type,
                    json_line(payload),
                    json_line(sorted(set(source_ids))),
                    now,
                ),
            )
            if event_type == "turn.completed":
                db.execute(
                    "UPDATE agent_turns SET state=?,completed_at=? WHERE turn_id=?",
                    (payload["status"], now, turn_id),
                )
            db.execute(
                "UPDATE agent_sessions SET last_active_at=? WHERE session_id=?",
                (now, row["session_id"]),
            )
            self.kb_store._bump(db)
            actual = seq
            expired = db.execute(
                "SELECT COALESCE(MAX(seq),0) FROM agent_turn_events WHERE turn_id=? AND created_at<?",
                (turn_id, now - REPLAY_SECONDS),
            ).fetchone()[0]
            floor = max(meta.get("firstSeq", 1), seq - REPLAY_EVENTS + 1, expired + 1)
            self.update_metadata(
                owner,
                turn_id,
                lastSeq=actual,
                firstSeq=floor,
                retainedEvents={
                    k: v
                    for k, v in (
                        meta.get("retainedEvents", {})
                        | (
                            {str(seq): sorted(set(retained_source_ids))}
                            if retained_source_ids
                            else {}
                        )
                    ).items()
                    if int(k) >= floor
                },
                **({"completionPending": False} if event_type == "turn.completed" else {}),
            )
            db.execute(
                # Citation cards are durable history, not just the short SSE replay
                # window. Existing source erasure and archive handlers still scrub them.
                "DELETE FROM agent_turn_events WHERE turn_id=? AND event_type!='citation.attached' AND (created_at<? OR seq<=?)",
                (turn_id, now - REPLAY_SECONDS, seq - REPLAY_EVENTS),
            )
            return actual

    def page(self, owner, turn_id, after):
        with self.kb_store.connection(owner) as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM agent_turn_events WHERE turn_id=? AND seq>? ORDER BY seq ASC LIMIT ?",
                    (turn_id, after, self.page_size),
                ).fetchall()
            ]

    def validate_replay(self, owner, turn_id, last_event_id=None, *, verify_window=True):
        cutoff = self.clock() - REPLAY_SECONDS
        with self.kb_store.connection(owner) as db:
            maximum = db.execute(
                "SELECT COALESCE(MAX(seq),0) FROM agent_turn_events WHERE turn_id=?", (turn_id,)
            ).fetchone()[0]
            meta = self.metadata(db, turn_id)
            if maximum != meta.get("lastSeq", maximum):
                raise fail("stream_resume_unavailable")
            if last_event_id is not None:
                if not isinstance(last_event_id, str) or not re.fullmatch(
                    re.escape(turn_id) + r":[1-9][0-9]{0,18}", last_event_id
                ):
                    raise fail("stream_resume_unavailable")
                after = int(last_event_id.rsplit(":", 1)[1])
                if after > maximum or maximum - after > REPLAY_EVENTS:
                    raise fail("stream_resume_unavailable")
                cursor = db.execute(
                    "SELECT * FROM agent_turn_events WHERE turn_id=? AND seq=?", (turn_id, after)
                ).fetchone()
                if cursor is None or cursor["created_at"] < cutoff:
                    raise fail("stream_resume_unavailable")
                if verify_window:
                    self.frame(owner, turn_id, dict(cursor))
            else:
                first = db.execute(
                    "SELECT MIN(seq) FROM agent_turn_events WHERE turn_id=? AND seq>=? AND created_at>=?",
                    (turn_id, max(1, maximum - REPLAY_EVENTS + 1), cutoff),
                ).fetchone()[0]
                expired = db.execute(
                    "SELECT COALESCE(MAX(seq),0) FROM agent_turn_events WHERE turn_id=? AND created_at<?",
                    (turn_id, cutoff),
                ).fetchone()[0]
                expected = max(meta.get("firstSeq", 1), maximum - REPLAY_EVENTS + 1, expired + 1)
                if maximum and (first is None or first != expected):
                    raise fail("stream_resume_unavailable")
                after = (first or 1) - 1
            count, earliest = db.execute(
                "SELECT COUNT(*),MIN(created_at) FROM agent_turn_events WHERE turn_id=? AND seq>?",
                (turn_id, after),
            ).fetchone()
            if count != maximum - after or (count and earliest < cutoff):
                raise fail("stream_resume_unavailable")
        if verify_window:
            scanned = after
            while scanned < maximum:
                page = self.page(owner, turn_id, scanned)
                if not page:
                    raise fail("stream_resume_unavailable")
                for event in page:
                    if event["seq"] > maximum:
                        break
                    if event["seq"] != scanned + 1:
                        raise fail("stream_resume_unavailable")
                    self.frame(owner, turn_id, event)
                    scanned = event["seq"]
        return after

    def frame(self, owner, turn_id, event):
        # Re-read the row: a page fetched before deletion is not authorization.
        with self.kb_store.connection(owner) as db:
            current = db.execute(
                "SELECT * FROM agent_turn_events WHERE turn_id=? AND seq=?", (turn_id, event["seq"])
            ).fetchone()
            if (
                current is None
                or dict(current) != event
                or current["created_at"] < self.clock() - REPLAY_SECONDS
            ):
                raise fail("stream_resume_unavailable")
            try:
                if (
                    not json.loads(current["payload_json"])
                    or type(json.loads(current["source_refs_json"])) is not list
                ):
                    raise ValueError("scrubbed event")
                self.event_provenance(db, turn_id, current)
                encode_sse_frame(
                    turn_id,
                    event["seq"],
                    event["event_type"],
                    json.loads(event["payload_json"]),
                    at=event["created_at"],
                )
            except (AgentRuntimeError, ValueError, TypeError, KeyError, OverflowError):
                raise fail("stream_resume_unavailable") from None
            return encode_sse_frame(
                turn_id,
                event["seq"],
                event["event_type"],
                json.loads(event["payload_json"]),
                at=event["created_at"],
            )


@dataclass
class TurnRuntimeState:
    turn_id: str
    owner_user_id: str
    session_id: str
    authz_version: int
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    thread_cancel_event: threading.Event = field(default_factory=threading.Event)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    connected: asyncio.Event = field(default_factory=asyncio.Event)
    superseded_event: asyncio.Event = field(default_factory=asyncio.Event)
    revoked_event: asyncio.Event = field(default_factory=asyncio.Event)
    fence: int = 0
    connection_id: str | None = None
    auth_session_hash: str | None = None
    allow_new_side_effects: bool = False
    disconnect_deadline: float | None = None
    disconnect_monotonic_deadline: float | None = None
    terminal: bool = False
    cancelled: bool = False
    task: asyncio.Task | None = None
    watcher: asyncio.Task | None = None
    monitor: asyncio.Task | None = None
    call_index: int = 0
    inflight_calls: set[str] = field(default_factory=set)
    source_ids: set[str] = field(default_factory=set)
    excerpt_source_ids: set[str] = field(default_factory=set)
    retained_source_ids: set[str] = field(default_factory=set)
    references: list[dict] = field(default_factory=list)
    public_sources: dict[str, dict] = field(default_factory=dict)


class StreamHandle(NamedTuple):
    """Immutable response ownership; mutable turn state is never a cleanup token."""

    iterator: object
    connection_id: str
    fence: int
    auth_session_hash: str
    superseded: asyncio.Event

    def __aiter__(self):
        return self.iterator

    async def __anext__(self):
        return await anext(self.iterator)

    async def aclose(self):
        await self.iterator.aclose()


class CancellableSSEResponse(Response):
    """Cancel the actual ASGI send under backpressure, not just its producer."""

    def __init__(self, coordinator, state, handle):
        super().__init__(content=b"", status_code=200, headers=SSE_HEADERS)
        del self.headers["content-length"]
        self.coordinator, self.state, self.handle = coordinator, state, handle

    async def __call__(self, scope, receive, send):
        coordinator, state, handle = self.coordinator, self.state, self.handle
        service = coordinator.service
        abort, disconnected = asyncio.Event(), asyncio.Event()
        pending_frame = None
        response_started = False

        def checked(worker, snapshot, frame):
            worker.authorize_state(snapshot, auth_session_hash=handle.auth_session_hash, write=True)
            if snapshot.revoked_event.is_set() or not worker.streams._lease_current(
                snapshot, handle.connection_id, handle.fence, renew=True
            ):
                return False
            if frame and frame.startswith(b"id: "):
                seq = int(frame.split(b"\n", 1)[0].rsplit(b":", 1)[1])
                with worker.kb_store.connection(snapshot.owner_user_id) as db:
                    row = db.execute(
                        "SELECT * FROM agent_turn_events WHERE turn_id=? AND seq=?",
                        (snapshot.turn_id, seq),
                    ).fetchone()
                if (
                    row is None
                    or worker.journal.frame(snapshot.owner_user_id, snapshot.turn_id, dict(row))
                    != frame
                ):
                    return False
            return True

        async def authorized():
            if getattr(state, "local_context_turn", False):
                from .context_work import context_work

                result = await context_work(
                    service, state, checked, pending_frame, content=False, cancellable=False
                )
            else:
                result = checked(service, state, pending_frame)
            return result and not state.revoked_event.is_set() and not handle.superseded.is_set()

        async def watch_authority():
            while not abort.is_set():
                try:
                    if not await authorized():
                        abort.set()
                        return
                except AgentRuntimeError as exc:
                    abort.set()
                    if exc.code in {"unauthenticated", "authz_stale", "forbidden"}:
                        state.revoked_event.set()
                        await service.cancel_turn(state.turn_id)
                    return
                await asyncio.sleep(coordinator.tick)

        async def watch_disconnect():
            while True:
                if (await receive())["type"] == "http.disconnect":
                    disconnected.set()
                    abort.set()
                    return

        async def guarded_send(message):
            async def send_message():
                nonlocal response_started
                await send(message)
                if message["type"] == "http.response.start":
                    response_started = True

            if abort.is_set():
                return False
            send_task = asyncio.create_task(send_message())
            aborted = asyncio.create_task(abort.wait())
            try:
                await asyncio.wait((send_task, aborted), return_when=asyncio.FIRST_COMPLETED)
                if abort.is_set():
                    return False
                await send_task
                return True
            finally:
                for task in (send_task, aborted):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(send_task, aborted, return_exceptions=True)

        watchers = [asyncio.create_task(watch_authority()), asyncio.create_task(watch_disconnect())]
        producer = None
        aborted = asyncio.create_task(abort.wait())
        try:
            # Start contains no private data. Also race it so the entire lifecycle is cancellable.
            if not await guarded_send(
                {"type": "http.response.start", "status": 200, "headers": self.raw_headers}
            ):
                return
            while not abort.is_set():
                producer = asyncio.create_task(anext(handle.iterator))
                await asyncio.wait((producer, aborted), return_when=asyncio.FIRST_COMPLETED)
                if abort.is_set():
                    break
                try:
                    pending_frame = producer.result()
                except StopAsyncIteration:
                    break
                if not await authorized():
                    abort.set()
                    break
                if not await guarded_send(
                    {"type": "http.response.body", "body": pending_frame, "more_body": True}
                ):
                    break
                pending_frame = None
        except AgentRuntimeError:
            abort.set()
        finally:
            for task in [*watchers, aborted, producer]:
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(
                *(task for task in [*watchers, aborted, producer] if task is not None),
                return_exceptions=True,
            )
            await handle.aclose()
            await coordinator.disconnect(state, handle.connection_id, handle.fence)
            if response_started and not disconnected.is_set():
                # Empty termination is safe even after revocation; it must never stall cleanup.
                try:
                    await asyncio.wait_for(
                        send({"type": "http.response.body", "body": b"", "more_body": False}),
                        timeout=coordinator.tick,
                    )
                except (TimeoutError, OSError):
                    pass


class StreamCoordinator:
    """One event loop per service; DB leases fence competing service instances."""

    def __init__(self, service, *, heartbeat_seconds=15.0, disconnect_grace_seconds=15.0):
        for value in (heartbeat_seconds, disconnect_grace_seconds):
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError("positive finite timing required")
        self.service = service
        self.heartbeat_seconds = heartbeat_seconds
        self.disconnect_grace_seconds = disconnect_grace_seconds
        self.tick = min(0.05, heartbeat_seconds)
        self.lease_seconds = max(2, math.ceil(heartbeat_seconds * 3))

    def refresh_execution_connection(self, state):
        with self.service.control_store.connection() as db:
            lease = db.execute(
                "SELECT * FROM wb_agent_stream_leases WHERE turn_id=?", (state.turn_id,)
            ).fetchone()
        return self._apply_execution_connection(state, lease)

    def _apply_execution_connection(self, state, lease):
        if lease is not None and lease["lease_until"] > self.service.clock():
            if lease["fence"] > state.fence:
                state.superseded_event.set()
            if not state.terminal and not state.cancelled:
                state.allow_new_side_effects = True
                state.connected.set()
            return lease
        if lease is not None:
            # The current client may belong to another worker. Its disconnection
            # pauses this executor too, while the durable grace deadline runs.
            state.allow_new_side_effects = False
            state.connected.clear()
        return None

    async def reconcile_disconnect_deadline(self, turn_id):
        state = self.service.states[turn_id]
        async with state.lock:
            await self._reconcile_locked(state)
        return state

    async def _reconcile_locked(self, state):
        if getattr(state, "local_context_turn", False):
            from .context_work import context_work

            def reconcile(worker, snapshot):
                result = worker.streams._reconcile_storage(snapshot)
                values = {
                    name: getattr(snapshot, name)
                    for name in (
                        "terminal",
                        "cancelled",
                        "allow_new_side_effects",
                        "disconnect_deadline",
                        "disconnect_monotonic_deadline",
                    )
                }
                return (
                    result,
                    values,
                    snapshot.connected.is_set(),
                    snapshot.superseded_event.is_set(),
                )

            (cancel, grace_expired), values, connected, superseded = await context_work(
                self.service, state, reconcile, content=False, cancellable=False
            )
            state.terminal |= values.pop("terminal")
            state.cancelled |= values.pop("cancelled")
            for name, value in values.items():
                setattr(state, name, value)
            (state.connected.set if connected else state.connected.clear)()
            if superseded:
                state.superseded_event.set()
        else:
            cancel, grace_expired = self._reconcile_storage(state)
        if state.terminal:
            state.allow_new_side_effects = False
            state.cancel_event.set()
            state.thread_cancel_event.set()
            state.connected.set()
            if (
                state.task is not None
                and state.task is not asyncio.current_task()
                and not state.task.done()
            ):
                state.task.cancel()
        if grace_expired:
            observe_lifecycle(
                "grace_expired",
                at=self.service.clock(),
                turn_id=state.turn_id,
                reason="cancelled",
                status="cancelled",
            )
        if cancel:
            await self.service.cancel_locked(state)

    def _reconcile_storage(self, state):
        service = self.service
        cancel = False
        grace_expired = False
        # Serialize the authoritative fence check and durable cancellation intent
        # with lease acquisition. Never act on a lease read before this writer lock.
        with service.control_store.transaction() as control:
            lease = control.execute(
                "SELECT * FROM wb_agent_stream_leases WHERE turn_id=?", (state.turn_id,)
            ).fetchone()
            with service.kb_store.transaction(state.owner_user_id) as db:
                private = db.execute(
                    "SELECT state FROM agent_turns WHERE turn_id=?", (state.turn_id,)
                ).fetchone()
                meta = service.journal.metadata(db, state.turn_id)
                if not state.terminal and (private is None or private[0] in TERMINAL_STATES):
                    # Another worker may have finalized cancellation while this
                    # executor is still blocked inside a provider call.
                    state.terminal = True
                    state.cancelled = (
                        private is None
                        or private[0] == "cancelled"
                        or bool(meta.get("cancelRequested"))
                    )
                    state.allow_new_side_effects = False
                deadline = meta.get("disconnectDeadline")
                if not state.terminal and lease is not None:
                    if lease["fence"] > meta.get("disconnectFence", 0):
                        deadline = None
                    if lease["lease_until"] <= service.clock() and deadline is None:
                        # Explicit disconnects use lease_until=0 and already save
                        # their deadline; a vanished tailer leaves its real expiry.
                        deadline = (lease["lease_until"] or service.clock()) + (
                            self.disconnect_grace_seconds
                        )
                        state.disconnect_monotonic_deadline = None
                    if deadline != meta.get("disconnectDeadline") or (
                        deadline is not None and lease["fence"] != meta.get("disconnectFence")
                    ):
                        meta = service.journal.update_metadata(
                            state.owner_user_id,
                            state.turn_id,
                            disconnectDeadline=deadline,
                            disconnectFence=lease["fence"],
                        )
                self._apply_execution_connection(state, lease)
                if deadline != state.disconnect_deadline or deadline is None:
                    state.disconnect_monotonic_deadline = None
                state.disconnect_deadline = deadline
                if deadline is not None and state.disconnect_monotonic_deadline is None:
                    state.disconnect_monotonic_deadline = monotonic() + max(
                        0, min(self.disconnect_grace_seconds, deadline - service.clock())
                    )
                state.cancelled |= bool(meta.get("cancelRequested"))
                cancel = not state.terminal and (
                    state.cancelled
                    or (
                        deadline is not None
                        and (
                            service.clock() >= deadline
                            or monotonic() >= state.disconnect_monotonic_deadline
                        )
                    )
                )
                if cancel:
                    if not meta.get("cancelRequested") and deadline is not None:
                        grace_expired = True
                    service.journal.update_metadata(
                        state.owner_user_id, state.turn_id, cancelRequested=True
                    )
                    state.allow_new_side_effects = False
        # Settlement may take its own control-plane writer lock. The durable intent
        # above prevents any subsequent connection from reviving this execution.
        return cancel, grace_expired

    async def connect(self, state, *, auth_session_hash, last_event_id=None):
        service = self.service
        async with state.lock:
            await self._reconcile_locked(state)
            connection_id = str(uuid4())
            try:
                if getattr(state, "local_context_turn", False):
                    from .context_work import context_work

                    after, lease = await context_work(
                        service,
                        state,
                        lambda worker, snapshot: worker.streams._prepare_connection(
                            snapshot, auth_session_hash, last_event_id, connection_id
                        ),
                        content=False,
                        cancellable=False,
                    )
                else:
                    after, lease = self._prepare_connection(
                        state, auth_session_hash, last_event_id, connection_id
                    )
            except BaseException as exc:
                if isinstance(exc, AgentRuntimeError) and exc.code == "not_found":
                    state.terminal = state.cancelled = True
                    state.allow_new_side_effects = False
                    state.cancel_event.set()
                    state.thread_cancel_event.set()
                    state.revoked_event.set()
                    state.superseded_event.set()
                    state.connected.set()
                    for task in (state.task, state.monitor, state.watcher):
                        if (
                            task is not None
                            and task is not asyncio.current_task()
                            and not task.done()
                        ):
                            task.cancel()
                raise
            # Expired leases are retained as durable fence high-water marks.
            fence = lease["fence"]
            state.superseded_event.set()
            state.superseded_event = asyncio.Event()
            superseded = state.superseded_event
            state.fence, state.connection_id = fence, connection_id
            state.auth_session_hash = auth_session_hash
            state.disconnect_deadline = None
            state.disconnect_monotonic_deadline = None
            state.allow_new_side_effects = not state.terminal and not state.cancelled
            state.connected.set()
            if not state.terminal:
                service.start_turn(state)
            return StreamHandle(
                self.stream(state, connection_id, fence, superseded, after),
                connection_id,
                fence,
                auth_session_hash,
                superseded,
            )

    def _prepare_connection(self, state, auth_session_hash, last_event_id, connection_id):
        service = self.service
        service.authorize_state(state, auth_session_hash=auth_session_hash, write=True)
        after = service.journal.validate_replay(state.owner_user_id, state.turn_id, last_event_id)
        lease = service.ledger.control_call(
            service.control_store.acquire_stream_lease,
            state.owner_user_id,
            state.turn_id,
            auth_session_hash=auth_session_hash,
            connection_id=connection_id,
            authz_version=state.authz_version,
            lease_seconds=self.lease_seconds,
        )
        try:
            # Serialize final private validation with erasure after lease admission.
            with service.kb_store.transaction(state.owner_user_id):
                session = service.live_session(state.owner_user_id, state.session_id)
                if session["archived_at"] is not None:
                    raise fail("stream_resume_unavailable")
                service.journal.update_metadata(
                    state.owner_user_id,
                    state.turn_id,
                    fence=lease["fence"],
                    disconnectDeadline=None,
                )
        except BaseException as exc:
            with service.control_store.transaction() as control:
                deleted = isinstance(exc, AgentRuntimeError) and exc.code == "not_found"
                control.execute(
                    (
                        "DELETE FROM wb_agent_stream_leases"
                        if deleted
                        else "UPDATE wb_agent_stream_leases SET lease_until=0"
                    )
                    + " WHERE turn_id=? AND connection_id=? AND fence=?",
                    (state.turn_id, connection_id, lease["fence"]),
                )
            raise
        return after, lease

    def _lease_current(self, state, connection_id, fence, *, renew=False):
        service = self.service
        with (
            service.control_store.transaction()
            if renew
            else service.control_store.connection() as db
        ):
            if renew:
                return (
                    db.execute(
                        "UPDATE wb_agent_stream_leases SET lease_until=? WHERE turn_id=? AND connection_id=? AND fence=? AND lease_until>?",
                        (
                            service.clock() + self.lease_seconds,
                            state.turn_id,
                            connection_id,
                            fence,
                            service.clock(),
                        ),
                    ).rowcount
                    == 1
                )
            return (
                db.execute(
                    "SELECT 1 FROM wb_agent_stream_leases WHERE turn_id=? AND connection_id=? AND fence=? AND lease_until>?",
                    (state.turn_id, connection_id, fence, service.clock()),
                ).fetchone()
                is not None
            )

    @staticmethod
    def metadata_high(db, turn_id):
        row = db.execute(
            "SELECT COALESCE(MAX(seq),0) FROM agent_turn_events WHERE turn_id=?", (turn_id,)
        ).fetchone()
        return row[0]

    async def stream(self, state, connection_id, fence, superseded, after):
        service = self.service
        last_ping = monotonic()

        async def read(function):
            if getattr(state, "local_context_turn", False):
                from .context_work import context_work

                return await context_work(
                    service, state, function, content=False, cancellable=False
                )
            return function(service, state)

        def authorized(worker, snapshot, *, renew=False):
            worker.authorize_state(snapshot, write=True)
            return not snapshot.revoked_event.is_set() and worker.streams._lease_current(
                snapshot, connection_id, fence, renew=renew
            )

        try:
            while not superseded.is_set():

                def page_read(worker, snapshot):
                    if not authorized(worker, snapshot, renew=True):
                        return None
                    return worker.journal.page(snapshot.owner_user_id, snapshot.turn_id, after)

                page = await read(page_read)
                if page is None or state.revoked_event.is_set() or superseded.is_set():
                    return
                # The full window was authorized before headers. Recheck bounds
                # and gaps here; frame() reauthorizes the actual content at yield.
                for event in page:
                    if superseded.is_set() or state.revoked_event.is_set():
                        return
                    if event["seq"] != after + 1:
                        return

                    def frame_read(worker, snapshot):
                        if not authorized(worker, snapshot):
                            return None
                        return worker.journal.frame(snapshot.owner_user_id, snapshot.turn_id, event)

                    frame = await read(frame_read)
                    if frame is None or superseded.is_set() or state.revoked_event.is_set():
                        return
                    after = event["seq"]
                    yield frame
                    if event["event_type"] == "turn.completed":
                        return
                    if monotonic() - last_ping >= self.heartbeat_seconds:
                        break
                if superseded.is_set() or state.revoked_event.is_set():
                    return
                if not await read(authorized):
                    return
                if monotonic() - last_ping >= self.heartbeat_seconds:
                    last_ping = monotonic()
                    yield b": ping\n\n"

                def private_read(worker, snapshot):
                    with worker.kb_store.connection(snapshot.owner_user_id) as db:
                        private = db.execute(
                            "SELECT state FROM agent_turns WHERE turn_id=?", (snapshot.turn_id,)
                        ).fetchone()
                        return private[0] if private else None, worker.streams.metadata_high(
                            db, snapshot.turn_id
                        )

                private, high = await read(private_read)
                if private in TERMINAL_STATES:
                    state.terminal = True
                if state.terminal and not page:
                    # A terminal event may have been appended while a heartbeat
                    # yield was suspended. Re-read before deciding to close.
                    if high <= after:
                        return
                    continue
                # A takeover/revocation wakes the old iterator without waiting for
                # the heartbeat. Short ticks also support an externally moved clock.
                waits = [
                    asyncio.create_task(event.wait())
                    for event in (superseded, state.revoked_event, state.changed)
                ]
                try:
                    await asyncio.wait(
                        waits, timeout=self.tick, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    for task in waits:
                        task.cancel()
                    await asyncio.gather(*waits, return_exceptions=True)
                state.changed.clear()
        except AgentRuntimeError as exc:
            if exc.code in {"unauthenticated", "authz_stale", "forbidden"}:
                await service.cancel_turn(state.turn_id)
            # Revocation never gets an explanatory content frame.
        finally:
            await self.disconnect(state, connection_id, fence)

    async def disconnect(self, state, connection_id, fence):
        service = self.service
        local = getattr(state, "local_context_turn", False)

        async def work(function):
            if local:
                from .context_work import context_work

                return await context_work(
                    service, state, function, content=False, cancellable=False
                )
            return function(service, state)

        def release(worker, snapshot):
            with worker.control_store.transaction() as db:
                return db.execute(
                    "UPDATE wb_agent_stream_leases SET lease_until=0 WHERE turn_id=? AND connection_id=? AND fence=? AND lease_until!=0",
                    (snapshot.turn_id, connection_id, fence),
                ).rowcount

        def private_status(worker, snapshot):
            with worker.kb_store.connection(snapshot.owner_user_id) as db:
                row = db.execute(
                    "SELECT state FROM agent_turns WHERE turn_id=?", (snapshot.turn_id,)
                ).fetchone()
                return row[0] if row else None

        def lease(worker, snapshot):
            with worker.control_store.connection() as db:
                row = db.execute(
                    "SELECT * FROM wb_agent_stream_leases WHERE turn_id=?", (snapshot.turn_id,)
                ).fetchone()
                return dict(row) if row else None

        async with state.lock:
            removed = await work(release)
            if state.connection_id != connection_id or state.fence != fence:
                return
            state.connection_id = None
            if not removed:
                # Stream ownership moved. Execution continues under the live lease.
                self._apply_execution_connection(state, await work(lease))
                state.superseded_event.set()
                return
            observe_lifecycle("disconnect", at=service.clock(), turn_id=state.turn_id)
            private = await work(private_status)
            state.terminal |= private is None or private in TERMINAL_STATES
            state.allow_new_side_effects = False
            state.connected.clear()
            if state.terminal:
                service.prune_states()
            if not state.terminal and removed:
                state.disconnect_deadline = service.clock() + self.disconnect_grace_seconds
                state.disconnect_monotonic_deadline = monotonic() + self.disconnect_grace_seconds
                deadline = state.disconnect_deadline
                await work(
                    lambda worker, snapshot: worker.journal.update_metadata(
                        snapshot.owner_user_id,
                        snapshot.turn_id,
                        disconnectDeadline=deadline,
                        disconnectFence=fence,
                    )
                )
                if state.watcher is None or state.watcher.done():
                    state.watcher = asyncio.create_task(self._watch(state))

    async def _watch(self, state):
        while not state.terminal and state.disconnect_deadline is not None:
            await self.reconcile_disconnect_deadline(state.turn_id)
            await asyncio.sleep(self.tick)
