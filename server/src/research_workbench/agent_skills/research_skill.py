"""Owner-private research drafts and an explicit, recoverable Track 1 confirmation."""

import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
from contextlib import contextmanager
from copy import copy
from datetime import datetime
from time import time
from uuid import uuid4

from ..agent_storage.user_kb_store import (
    _regular_file,
    private_user_directory,
    validate_strict_user_id,
)
from ..research.common import _field
from ..research.errors import ResearchError
from ..research.quality import quality_projection, short_title
from ..research.storage import ResearchStore

MESSAGES = {
    "invalid_input": "提交内容无效，请检查后重试。",
    "not_found": "内容不存在或当前账号无法访问。",
    "forbidden": "当前账号无权执行此操作。",
    "authz_stale": "授权已变更，请重新登录。",
    "unauthenticated": "请先登录。",
    "confirmation_mismatch": "确认内容已变更，请重新核对草稿。",
    "confirmation_expired": "确认已过期，请重新创建草稿。",
    "confirmation_rejected": "草稿已被拒绝。",
    "already_confirmed": "研究已提交或正在提交，无法拒绝。",
    "content_gone": "原提交内容已删除，不会重新生成。",
    "daily_limit": "今日生成额度已用完。",
    "active_limit": "你有生成尚未结束，请稍后重试。",
    "queue_full": "生成队列已满，请稍后重试。",
    "not_ready": "生成服务暂未就绪，请稍后重试。",
    "policy_unavailable": "生成配置暂不可用。",
    "member_inactive": "当前账号无研究权限。",
    "idempotency_conflict": "提交标记与原请求不一致。",
    "csrf_failed": "请求验证未通过，请刷新页面后重试。",
    "invalid_content_type": "请使用JSON格式提交。",
    "request_too_large": "提交内容过长。",
    "request_timeout": "提交超时，请检查原提交结果。",
    "storage_unavailable": "存储暂不可用，请稍后重试。",
    "internal_error": "服务暂不可用，请稍后重试。",
}


class ResearchSkillError(Exception):
    def __init__(self, code, message=None, status=409, *, retry_after=None):
        self.code = code if code in MESSAGES else "internal_error"
        self.message = MESSAGES[self.code]
        if self.code == "forbidden" and message == "Viewer 无权提交付费研究":
            self.message = message
        self.status = status
        self.retry_after = retry_after
        super().__init__(self.code)


def canonical_json(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def compute_confirmation_hash(
    *,
    call_id,
    owner_user_id,
    session_id,
    project_id,
    query,
    days,
    arguments_digest,
    draft_version,
    authz_version,
    confirmation_nonce,
    confirmation_expires_at,
):
    return hashlib.sha256(
        canonical_json(
            {
                "callId": call_id,
                "ownerUserId": owner_user_id,
                "sessionId": session_id,
                "projectId": project_id,
                "query": query,
                "days": days,
                "argumentsDigest": arguments_digest,
                "draftVersion": draft_version,
                "authzVersion": authz_version,
                "confirmationNonce": confirmation_nonce,
                "confirmationExpiresAt": confirmation_expires_at,
            }
        ).encode()
    ).hexdigest()


def _same(left, right):
    try:
        return (
            isinstance(left, str)
            and isinstance(right, str)
            and hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))
        )
    except UnicodeError:
        return False


def _identifier(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 200 or not value.isprintable():
        raise ResearchSkillError("invalid_input", status=422)
    return value


class ResearchSkillBridge:
    def __init__(
        self, control_store, kb_store, research_store, *, clock=time, confirmation_ttl_seconds=900
    ):
        if type(confirmation_ttl_seconds) is not int or confirmation_ttl_seconds < 1:
            raise ValueError("positive confirmation lifetime required")
        self.control_store, self.kb_store, self.research_store = (
            control_store,
            kb_store,
            research_store,
        )
        self.clock, self.confirmation_ttl_seconds = clock, confirmation_ttl_seconds

    def _authz(self, user, *, require_write=False, connection=None):
        owner = user if isinstance(user, str) else _field(user, "user_id")
        try:
            validate_strict_user_id(owner)
        except ValueError:
            raise ResearchSkillError("forbidden", status=403) from None
        current = (
            self.control_store.get_member_authz(owner)
            if connection is None
            else connection.execute(
                "SELECT user_id,role,status,authz_version FROM wb_auth_members WHERE user_id=?",
                (owner,),
            ).fetchone()
        )
        if not current or current["status"] != "active":
            raise ResearchSkillError("forbidden", status=403)
        carries_epoch = (
            "authz_version" in user if isinstance(user, dict) else hasattr(user, "authz_version")
        )
        epoch = _field(user, "authz_version")
        if carries_epoch and (
            type(epoch) is not int or epoch < 1 or epoch != current["authz_version"]
        ):
            raise ResearchSkillError("authz_stale", status=401)
        if require_write and (current["role"] == "viewer" or _field(user, "role") == "viewer"):
            raise ResearchSkillError("forbidden", "Viewer 无权提交付费研究", 403)
        return owner, current

    def _arguments(self, user, project_id, query, days):
        _identifier(project_id)
        try:
            query = ResearchStore._query(query, days)
            self.research_store.get_study(user, project_id)
        except ResearchError as exc:
            raise ResearchSkillError(exc.code, status=exc.status) from None
        return {"projectId": project_id, "query": query, "days": days}

    @staticmethod
    def _session(db, session_id):
        _identifier(session_id)
        row = db.execute(
            "SELECT * FROM agent_sessions WHERE session_id=? AND deleted_at IS NULL AND archived_at IS NULL",
            (session_id,),
        ).fetchone()
        if row is None:
            raise ResearchSkillError("not_found", status=404)
        return row

    def _load(self, db, call_id):
        _identifier(call_id)
        row = db.execute(
            "SELECT c.*,t.session_id FROM agent_tool_calls c JOIN agent_turns t USING(turn_id) WHERE c.call_id=? AND c.tool_name='research_query'",
            (call_id,),
        ).fetchone()
        if row is None:
            raise ResearchSkillError("not_found", status=404)
        self._session(db, row["session_id"])
        args, state = json.loads(row["input_json"]), json.loads(row["output_json"])
        # Retention/deletion scrubbing intentionally makes an old card unavailable.
        if not {"projectId", "query", "days"} <= args.keys() or "status" not in state:
            raise ResearchSkillError("not_found", status=404)
        return dict(row), args, state

    @staticmethod
    def _hash(owner, row, args, state):
        return compute_confirmation_hash(
            call_id=row["call_id"],
            owner_user_id=owner,
            session_id=row["session_id"],
            project_id=args["projectId"],
            query=args["query"],
            days=args["days"],
            arguments_digest=state["argumentsDigest"],
            draft_version=state["draftVersion"],
            authz_version=state["authzVersion"],
            confirmation_nonce=state["confirmationNonce"],
            confirmation_expires_at=state["confirmationExpiresAt"],
        )

    def _pending(self, owner, row, args, epoch, version):
        state = {
            "status": "pending_confirmation",
            "draftVersion": version,
            "authzVersion": epoch,
            "argumentsDigest": hashlib.sha256(canonical_json(args).encode()).hexdigest(),
            "confirmationNonce": secrets.token_hex(16),
            "confirmationExpiresAt": self.clock() + self.confirmation_ttl_seconds,
            "researchIdempotencyKey": f"agent-research:{row['call_id']}:v{version}",
        }
        state["confirmationHash"] = self._hash(owner, row, args, state)
        return state

    def _save(self, db, call_id, state):
        db.execute(
            "UPDATE agent_tool_calls SET output_json=? WHERE call_id=?",
            (canonical_json(state), call_id),
        )
        session_id = db.execute(
            "SELECT t.session_id FROM agent_tool_calls c JOIN agent_turns t USING(turn_id) WHERE c.call_id=?",
            (call_id,),
        ).fetchone()[0]
        self._touch_session(db, session_id, self.clock())
        self.kb_store._bump(db)

    @staticmethod
    def _touch_session(db, session_id, now):
        db.execute(
            "UPDATE agent_sessions SET last_active_at=MAX(last_active_at, ?) WHERE session_id=?",
            (now, session_id),
        )

    def _quota(self, user):
        usage = self.research_store.usage(user)
        quota = {
            key: usage[key]
            for key in (
                "dailyGenerationLimit",
                "charged",
                "active",
                "activeJobLimit",
                "day",
                "resetsAt",
            )
        }
        return quota | {
            "remainingDaily": max(0, quota["dailyGenerationLimit"] - quota["charged"]),
            "remainingActive": max(0, quota["activeJobLimit"] - quota["active"]),
            "timezone": "Asia/Shanghai",
        }

    def create_draft(
        self, user, session_id, project_id, query, days=30, *, turn_id=None, call_id=None
    ):
        owner, _ = self._authz(user)
        with self.kb_store.connection(owner) as db:
            self._session(db, session_id)
        _, authz = self._authz(user, require_write=True)
        args = self._arguments(user, project_id, query, days)
        if call_id is None:
            call_id = str(uuid4())
        elif (
            not isinstance(call_id, str)
            or re.fullmatch(r"^[A-Za-z0-9_:-][A-Za-z0-9_.:-]{0,99}\Z", call_id) is None
            or call_id in {".", ".."}
        ):
            raise ResearchSkillError("invalid_input", status=422)
        now = self.clock()
        row = {"call_id": call_id, "session_id": session_id, "created_at": now}
        state = self._pending(owner, row, args, authz["authz_version"], 1)
        with self.kb_store.transaction(owner) as db:
            self._session(db, session_id)
            if db.execute("SELECT 1 FROM agent_tool_calls WHERE call_id=?", (call_id,)).fetchone():
                raise ResearchSkillError("confirmation_mismatch", status=409)
            if turn_id is None:
                turn_id = str(uuid4())
                db.execute(
                    "INSERT INTO agent_turns(turn_id,session_id,state,created_at,completed_at) VALUES(?,?,'completed',?,?)",
                    (turn_id, session_id, now, now),
                )
            else:
                _identifier(turn_id)
                if not db.execute(
                    "SELECT 1 FROM agent_turns WHERE turn_id=? AND session_id=?",
                    (turn_id, session_id),
                ).fetchone():
                    raise ResearchSkillError("not_found", status=404)
            row["turn_id"] = turn_id
            db.execute(
                "INSERT INTO agent_tool_calls(call_id,turn_id,tool_name,input_json,output_json,source_refs_json,created_at) VALUES(?,?,'research_query',?,?,'[]',?)",
                (call_id, turn_id, canonical_json(args), canonical_json(state), now),
            )
            self._touch_session(db, session_id, now)
            self.kb_store._bump(db)
        return self._card(user, owner, row, args, state)

    def update_draft(self, user, call_id, *, project_id=None, query=None, days=None):
        owner, _ = self._authz(user)
        with self.kb_store.connection(owner) as db:
            row, old_args, old_state = self._load(db, call_id)
        _, authz = self._authz(user, require_write=True)
        args = self._arguments(
            user,
            project_id if project_id is not None else old_args["projectId"],
            query if query is not None else old_args["query"],
            days if days is not None else old_args["days"],
        )
        with self.kb_store.transaction(owner) as db:
            row, current_args, state = self._load(db, call_id)
            if (
                state != old_state
                or current_args != old_args
                or state["status"] != "pending_confirmation"
            ):
                raise ResearchSkillError("confirmation_mismatch")
            if self.clock() >= state["confirmationExpiresAt"]:
                raise ResearchSkillError("confirmation_expired")
            if args != current_args:
                state = self._pending(
                    owner, row, args, authz["authz_version"], state["draftVersion"] + 1
                )
                db.execute(
                    "UPDATE agent_tool_calls SET input_json=? WHERE call_id=?",
                    (canonical_json(args), call_id),
                )
                self._save(db, call_id, state)
            else:
                self._touch_session(db, row["session_id"], self.clock())
                self.kb_store._bump(db)
        return self._card(user, owner, row, args, state)

    def get_tool_call(self, user, call_id):
        owner, _ = self._authz(user)
        with self.kb_store.connection(owner) as db:
            row, args, state = self._load(db, call_id)
        return self._card(user, owner, row, args, state)

    def confirm_tool_call(
        self,
        user,
        call_id,
        *,
        confirmation_hash,
        arguments_digest=None,
        project_id=None,
        query=None,
        days=None,
        model=None,
        ready=True,
        notify_worker=None,
        session_token_hash=None,
    ):
        owner, _ = self._authz(user)
        with self.kb_store.connection(owner) as db:
            self._load(db, call_id)
        # The lock spans both databases without holding either SQLite writer.
        # Separate bridges/processes share it, and a crash releases it automatically.
        with self._confirmation_lock(owner):
            return self._confirm_tool_call(
                user,
                call_id,
                confirmation_hash=confirmation_hash,
                arguments_digest=arguments_digest,
                project_id=project_id,
                query=query,
                days=days,
                model=model,
                ready=ready,
                notify_worker=notify_worker,
                session_token_hash=session_token_hash,
            )

    @contextmanager
    def _confirmation_lock(self, owner):
        with private_user_directory(self.kb_store.data_dir, owner) as directory:
            fd = _regular_file(directory, ".research-confirm.lock", os.O_RDWR | os.O_CREAT)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)

    def _accepted(self, owner, key):
        with self.control_store.connection() as db:
            return (
                db.execute(
                    "SELECT 1 FROM wb_research_keys WHERE owner_user_id=? AND operation='job' AND key_hash=?",
                    (owner, self.research_store._key(key)),
                ).fetchone()
                is not None
            )

    def _enqueue(self, user, args, state, *, model, ready, session_token_hash=None):
        # A request-local view preserves Track 1's submission contract while
        # checking the draft epoch under the very writer that reserves quota.
        # Never replace a resolver/connection on the shared research store.
        submission = copy(self.research_store)

        @contextmanager
        def connection(*, write=False):
            with self.research_store._connection(write=write) as db:
                if write:
                    owner, current = self._authz(user, require_write=True, connection=db)
                    if current["authz_version"] != state["authzVersion"]:
                        raise ResearchSkillError("authz_stale", status=401)
                    if session_token_hash is not None:
                        session = db.execute(
                            "SELECT user_id, revoked_at, expires_at, authz_version FROM wb_auth_sessions WHERE token_hash=?",
                            (session_token_hash,),
                        ).fetchone()
                        if (
                            session is None
                            or session["user_id"] != owner
                            or session["revoked_at"] is not None
                            or not session["expires_at"] > self.clock()
                        ):
                            raise ResearchSkillError("unauthenticated", status=401)
                        if (
                            type(session["authz_version"]) is not int
                            or session["authz_version"] < 1
                            or session["authz_version"] != current["authz_version"]
                        ):
                            raise ResearchSkillError("authz_stale", status=401)
                yield db

        submission._connection = connection
        return submission.enqueue(
            user,
            args["projectId"],
            args["query"],
            args["days"],
            idempotency_key=state["researchIdempotencyKey"],
            model=model,
            ready=ready,
        )

    def _confirm_tool_call(
        self,
        user,
        call_id,
        *,
        confirmation_hash,
        arguments_digest,
        project_id,
        query,
        days,
        model,
        ready,
        notify_worker,
        session_token_hash,
    ):
        owner, authz = self._authz(user, require_write=True)
        expired = False
        with self.kb_store.transaction(owner) as db:
            row, args, state = self._load(db, call_id)
            if state["authzVersion"] != authz["authz_version"]:
                raise ResearchSkillError("authz_stale", status=401)
            if (
                not confirmation_hash
                or not _same(confirmation_hash, state["confirmationHash"])
                or not _same(confirmation_hash, self._hash(owner, row, args, state))
            ):
                raise ResearchSkillError("confirmation_mismatch")
            digest = hashlib.sha256(canonical_json(args).encode()).hexdigest()
            if not _same(digest, state["argumentsDigest"]):
                raise ResearchSkillError("confirmation_mismatch")
            if query is not None:
                try:
                    query = ResearchStore._query(query, args["days"])
                except ResearchError:
                    raise ResearchSkillError("confirmation_mismatch") from None
            if (
                arguments_digest is not None
                and not _same(arguments_digest, digest)
                or project_id is not None
                and project_id != args["projectId"]
                or query is not None
                and query != args["query"]
                or days is not None
                and (type(days) is not int or days != args["days"])
            ):
                raise ResearchSkillError("confirmation_mismatch")
            prior = state["status"]
            if prior == "rejected":
                raise ResearchSkillError("confirmation_rejected")
            if prior == "deleted":
                raise ResearchSkillError("content_gone", status=410)
            if prior != "confirmed" and (
                prior != "confirming"
                or self.clock() >= state["confirmationExpiresAt"]
                and not self._accepted(owner, state["researchIdempotencyKey"])
            ):
                expired = self.clock() >= state["confirmationExpiresAt"]
                state["status"] = "expired" if expired else "confirming"
                if not expired:
                    state["confirmStartedAt"] = self.clock()
                self._save(db, call_id, state)
            key = state["researchIdempotencyKey"]
        if expired:
            raise ResearchSkillError("confirmation_expired")
        # Never hold a private writer while Track 1 reserves quota in the control DB.
        try:
            _, current = self._authz(user, require_write=True)
            if current["authz_version"] != state["authzVersion"]:
                raise ResearchSkillError("authz_stale", status=401)
            job, reused = self._enqueue(
                user,
                args,
                state,
                model=model,
                ready=ready,
                session_token_hash=session_token_hash,
            )
        except (ResearchError, ResearchSkillError) as exc:
            accepted = self._accepted(owner, key)
            with self.kb_store.transaction(owner) as db:
                _, _, latest = self._load(db, call_id)
                if latest["researchIdempotencyKey"] == key:
                    if exc.code == "content_gone":
                        latest["status"] = "deleted"
                    elif not accepted and prior != "confirmed" and latest["status"] == "confirming":
                        latest["status"] = "pending_confirmation"
                    latest["lastErrorCode"] = exc.code if exc.code in MESSAGES else "internal_error"
                    self._save(db, call_id, latest)
            raise
        with self.kb_store.transaction(owner) as db:
            row, args, state = self._load(db, call_id)
            if state["researchIdempotencyKey"] != key:
                raise ResearchSkillError("confirmation_mismatch")
            state.update(
                status="confirmed",
                confirmedAt=state.get("confirmedAt", self.clock()),
                jobId=job["id"],
                studyId=job["studyId"],
                reportId=job.get("reportId"),
                researchIdempotencyKey=key,
            )
            state.pop("lastErrorCode", None)
            self._save(db, call_id, state)
        if notify_worker is not None and not reused:
            notify_worker()
        result = self._card(user, owner, row, args, state, job=job)
        result["reused"] = prior == "confirmed" or reused
        return result

    def reject_tool_call(self, user, call_id, *, reason=None):
        owner, _ = self._authz(user)
        with self.kb_store.transaction(owner) as db:
            row, args, state = self._load(db, call_id)
            # An in-flight submission may already have been accepted by Track 1.
            if state["status"] in {"confirmed", "confirming", "deleted"}:
                raise ResearchSkillError("already_confirmed")
            if state["status"] != "rejected":
                state.update(status="rejected", rejectedAt=self.clock())
                if isinstance(reason, str):
                    state["reason"] = "".join(c for c in reason[:200] if c.isprintable())
                self._save(db, call_id, state)
        return self._card(user, owner, row, args, state)

    @staticmethod
    def _phase(job, ready):
        status, stage = job.get("status"), job.get("stage")
        if job.get("deleteState") is not None or status == "deleted":
            return "deleted"
        if status in {"queued", "failed"}:
            return status
        if status == "complete":
            if job.get("reportArchived") or job.get("reportExpired"):
                return "archived"
            # Delivery phase only. qualityStatus separately describes question coverage.
            return "ready" if ready else "rendering"
        if isinstance(stage, str) and stage.startswith("supplementing_"):
            return "supplementing"
        return {
            "planning": "searching",
            "searching": "searching",
            "summarizing": "synthesizing",
            "analyzing": "synthesizing",
            "synthesizing": "synthesizing",
            "supplementing": "supplementing",
            "reviewing": "reviewing",
            "revising": "revising",
            "verifying": "reviewing",
            "rendering": "rendering",
            "processing": "searching",
        }.get(stage, "queued")

    def _card(self, user, owner, row, args, state, *, job=None, quota=None):
        card = {k: v for k, v in state.items() if k != "confirmationNonce"}
        card.update(
            callId=row["call_id"],
            sessionId=row["session_id"],
            turnId=row["turn_id"],
            toolName="research_query",
            createdAt=row["created_at"],
            draft=dict(args),
            **args,
        )
        card["quota"] = self._quota(user) if quota is None else quota
        if (
            card["status"] == "pending_confirmation"
            and self.clock() >= card["confirmationExpiresAt"]
        ):
            card["status"] = "expired"
        if card["status"] not in {"confirmed", "deleted"} or not card.get("jobId"):
            return card
        if job is None:
            try:
                job = self.research_store.get_job(user, state["studyId"], state["jobId"])
            except ResearchError as exc:
                if exc.status != 404 and exc.code != "content_gone":
                    raise
                job = {"status": "deleted"}
        report_id = job.get("reportId") or state.get("reportId")
        indexed = False
        if report_id and job.get("status") != "deleted":
            with self.kb_store.connection(owner) as db:
                indexed = bool(
                    db.execute(
                        "SELECT 1 FROM kb_sources s WHERE s.source_type='report' AND s.source_id=? AND s.state IN ('ready','summary_only') AND NOT EXISTS (SELECT 1 FROM kb_tombstones t WHERE t.permanently_blocked=1 AND t.source_type='report' AND t.source_id IN (s.source_key,s.source_id))",
                        (report_id,),
                    ).fetchone()
                )
        job = dict(job)
        cutoff = job.get("userReadableUntil")
        readable = (
            isinstance(cutoff, str) and self.clock() < datetime.fromisoformat(cutoff).timestamp()
        )
        ready = bool(
            readable
            and job.get("status") == "complete"
            and not job.get("reportExpired")
            and not job.get("reportArchived")
            and job.get("report")
            and job.get("deleteState") is None
        )
        if not ready:
            job.update(report={}, hasPdf=False, quality=None, **quality_projection(None))
            job["title"] = short_title(None, args["query"])
            if job.get("status") == "complete" and not readable:
                job.update(reportExpired=True, reportArchived=True)
        card.update(
            title=short_title(job.get("title"), args["query"]),
            **quality_projection(job if ready else None),
            job=job,
            jobStatus=job.get("status"),
            stage=job.get("stage"),
            stageHistory=job.get("stageHistory", []),
            progressPhase=self._phase(job, ready),
            reportReady=ready,
            reportArchived=bool(job.get("reportArchived")),
            reportId=report_id,
            report=job.get("report", {}) if ready else {},
            finishedAt=job.get("finishedAt"),
            userReadableUntil=job.get("userReadableUntil"),
            errorCode=job.get("errorCode"),
            retryable=bool(job.get("retryable")),
            kbIndexed=indexed,
        )
        return card

    def report_origin(self, user, study_id, job_id):
        """Resolve the confirmed research call without exposing other owners' sessions."""
        owner, _ = self._authz(user)
        _identifier(study_id)
        _identifier(job_id)
        job = self.research_store.get_job(user, study_id, job_id)
        if job.get("deleteState") not in (None, "none") or job.get("status") == "deleted":
            raise ResearchSkillError("not_found", status=404)
        with self.kb_store.connection(owner) as db:
            rows = db.execute(
                """SELECT c.call_id,s.session_id,s.study_id FROM agent_tool_calls c
                   JOIN agent_turns t USING(turn_id) JOIN agent_sessions s USING(session_id)
                   WHERE c.tool_name='research_query'
                     AND s.deleted_at IS NULL AND s.archived_at IS NULL
                     AND json_extract(c.output_json,'$.status')='confirmed'
                     AND json_extract(c.output_json,'$.jobId')=?
                     AND json_extract(c.output_json,'$.studyId')=?
                     AND json_extract(c.input_json,'$.projectId')=?
                   LIMIT 2""",
                (job_id, study_id, study_id),
            ).fetchall()
        # Never guess in the event of ambiguous or scrubbed historical data.
        if len(rows) != 1:
            return None
        row = rows[0]
        return {
            "sessionId": row["session_id"],
            "projectId": row["study_id"],
            "callId": row["call_id"],
        }

    def list_session_research_cards(self, user, session_id):
        owner, _ = self._authz(user)
        with self.kb_store.connection(owner) as db:
            self._session(db, session_id)
            ids = [
                r[0]
                for r in db.execute(
                    "SELECT c.call_id FROM agent_tool_calls c JOIN agent_turns t USING(turn_id) WHERE c.tool_name='research_query' AND t.session_id=? ORDER BY c.created_at,c.call_id",
                    (session_id,),
                )
            ]
            drafts = []
            for call_id in ids:
                try:
                    drafts.append(self._load(db, call_id))
                except ResearchSkillError as exc:
                    if exc.code != "not_found":
                        raise
        quota = self._quota(user)
        return [self._card(user, owner, *draft, quota=quota) for draft in drafts]
