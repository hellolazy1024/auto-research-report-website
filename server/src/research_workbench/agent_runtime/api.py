"""Opt-in router factory; this module does not install routes or start services.

Isolated tests still use real v4 sessions: call control_store.create_v4_session,
then send the returned token as workbench_session (or __Host-workbench_session).
There is no header authentication bypass. A composing auth dependency may place
its already verified session fingerprint in request.state.auth_session_hash.
"""

from __future__ import annotations

import asyncio
import json
import math
from time import monotonic, time
from types import SimpleNamespace
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from ..auth.security import check_csrf, cookie, fingerprint
from .engine import DEFAULT_SETTINGS, AgentRuntimeService, requested_skill
from .ledger import member_field, validate_idempotency_key
from .session_service import turns_query
from .sse import (
    ERROR_STATUS,
    SSE_HEADERS,
    AgentRuntimeError,
    CancellableSSEResponse,
    fail,
    json_line,
    observe_lifecycle,
)

_FORBIDDEN_QUERY = frozenset(
    {"token", "csrf", "csrf_token", "session", "access_token", "api_key", "authorization"}
)
_HTTP_HEADERS = {
    key: value
    for key, value in SSE_HEADERS.items()
    if key not in {"Content-Type", "X-Accel-Buffering"}
}


class AgentRuntimeASGI:
    """Serve this adapter outside create_app()'s final HTTP boundary.

    The host's generic security middleware replaces Cache-Control with no-store.
    This opt-in composition adapter preserves every host check and restores the
    stricter SSE header contract only on successful agent event responses.
    Mount the router after the host lifespan installs its feature routes.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def sse_send(message):
            if (
                scope["type"] == "http"
                and scope.get("path", "").startswith("/api/agent/turns/")
                and scope.get("path", "").endswith("/events")
                and message["type"] == "http.response.start"
                and message["status"] == 200
                and any(
                    key.lower() == b"content-type" and value.startswith(b"text/event-stream")
                    for key, value in message.get("headers", [])
                )
            ):
                required = {k.lower().encode(): v.encode() for k, v in SSE_HEADERS.items()}
                # Preserve any additional Vary tokens installed by the host.
                vary = {"Cookie"}
                for key, value in message["headers"]:
                    if key.lower() == b"vary":
                        vary.update(
                            v.strip() for v in value.decode("latin1").split(",") if v.strip()
                        )
                required[b"vary"] = ", ".join(sorted(vary)).encode("latin1")
                message = dict(
                    message,
                    headers=[(k, v) for k, v in message["headers"] if k.lower() not in required]
                    + list(required.items()),
                )
            await send(message)

        await self.app(scope, receive, sse_send)


class AgentRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def protected(request):
            handshake = self.path == "/api/agent/turns/{turn_id}/events"
            began = monotonic()
            code = "internal_error"
            if handshake:
                request.state.agent_observation_id = str(uuid4())
            try:
                if any(key.lower() in _FORBIDDEN_QUERY for key in request.query_params):
                    raise fail("invalid_request")
                response = await handler(request)
            except AgentRuntimeError as exc:
                code = exc.code
                response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
            except HTTPException as exc:
                code = {
                    400: "invalid_request",
                    401: "unauthenticated",
                    403: "forbidden",
                    404: "not_found",
                }.get(exc.status_code, "internal_error")
                if isinstance(exc.detail, dict) and exc.detail.get("code") in ERROR_STATUS:
                    code = exc.detail["code"]
                safe = fail(code)
                response = JSONResponse({"detail": safe.detail}, status_code=safe.status_code)
            except Exception:
                safe = fail("internal_error")
                response = JSONResponse({"detail": safe.detail}, status_code=500)
            if handshake:
                rejected = response.status_code >= 400
                observe_lifecycle(
                    "stream_handshake_rejected" if rejected else "stream_handshake_accepted",
                    at=time(),
                    request_id=request.state.agent_observation_id,
                    # This field is set only after service.state verifies ownership.
                    turn_id=getattr(request.state, "agent_observed_turn", None),
                    reason=(getattr(request.state, "agent_handshake_reason", None) or code)
                    if rejected
                    else None,
                    status="rejected" if rejected else "accepted",
                    duration_ms=(monotonic() - began) * 1000,
                )
            for key, value in _HTTP_HEADERS.items():
                response.headers.setdefault(key, value)
            return response

        return protected


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate key")
        value[key] = item
    return value


def _reject_constant(_):
    raise ValueError("invalid constant")


async def strict_body(request, allowed, required=(), *, optional=False):
    types = request.headers.getlist("content-type")
    is_json = len(types) == 1 and types[0].split(";", 1)[0].strip().lower() == "application/json"
    if not is_json and not optional:
        raise fail("invalid_request")
    data = bytearray()
    try:
        async with asyncio.timeout(10):
            async for chunk in request.stream():
                if len(data) + len(chunk) > 128 * 1024:
                    raise AgentRuntimeError(413, "invalid_request")
                data.extend(chunk)
        if not data and optional and not types:
            return {}
        if not is_json:
            raise fail("invalid_request")
        value = json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_constant
        )
        # Also rejects overflow floats (1e999) and unpaired Unicode surrogates.
        json_line(value)
    except (ValueError, UnicodeError, RecursionError, TimeoutError):
        raise fail("invalid_request") from None
    if type(value) is not dict or set(value) - set(allowed) or set(required) - set(value):
        raise fail("invalid_request")
    return value


def text_field(value, *, maximum=32000, minimum=1):
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise fail("invalid_request")
    return value.strip()


def build_agent_runtime_router(
    *,
    member_dependency,
    control_store,
    kb_store,
    research_store=None,
    systemone_client=None,
    answer_generator=None,
    memory_config=None,
    memory_client=None,
    legacy_memory_proposals=False,
    skill_registry=None,
    auth_config=None,
    clock=time,
    heartbeat_seconds=15.0,
    disconnect_grace_seconds=15.0,
    research_draft_creator=None,
    tree_cache=None,
    public_daily_provider=None,
    revocation_recorder=None,
) -> APIRouter:
    service = AgentRuntimeService(
        control_store=control_store,
        kb_store=kb_store,
        research_store=research_store,
        systemone_client=systemone_client,
        answer_generator=answer_generator,
        memory_config=memory_config,
        memory_client=memory_client,
        legacy_memory_proposals=legacy_memory_proposals,
        skill_registry=skill_registry,
        auth_config=auth_config,
        clock=clock,
        heartbeat_seconds=heartbeat_seconds,
        disconnect_grace_seconds=disconnect_grace_seconds,
        research_draft_creator=research_draft_creator,
        tree_cache=tree_cache,
        public_daily_provider=public_daily_provider,
        revocation_recorder=revocation_recorder,
    )
    router = APIRouter(prefix="/api/agent", route_class=AgentRoute)
    router.service = service

    def authenticate(request, member, *, write=False, stream=False):
        owner = member_field(member, "user_id")
        if not isinstance(owner, str):
            raise fail("unauthenticated")
        config = auth_config or getattr(
            getattr(request.app.state, "workbench_auth", None), "config", None
        )
        if config is not None:
            token = cookie(request, config.cookie_prefix + "session")
            if token is None:
                raise fail("unauthenticated")
        else:
            tokens = [
                token
                for name in ("__Host-workbench_session", "workbench_session")
                if (token := cookie(request, name)) is not None
            ]
            if len(tokens) > 1:
                raise fail("unauthenticated")
            token = tokens[0] if tokens else None
        session_hash = (
            fingerprint(token) if token else getattr(request.state, "auth_session_hash", None)
        )
        if session_hash is None:
            raise fail("unauthenticated")
        if write or stream or request.method in {"POST", "PATCH", "DELETE"}:
            if token is None:
                raise fail("unauthenticated")
            try:
                check_csrf(
                    request,
                    config or SimpleNamespace(workbench_origin=str(request.base_url).rstrip("/")),
                    token,
                    allow_same_origin_fetch_get=stream,
                )
            except HTTPException:
                if stream:
                    expected = (
                        config.workbench_origin if config else str(request.base_url).rstrip("/")
                    )
                    request.state.agent_handshake_reason = (
                        "origin_mismatch"
                        if request.headers.getlist("origin") != [expected]
                        else "csrf_rejected"
                    )
                raise fail("forbidden") from None
        with control_store.connection() as db:
            session = db.execute(
                "SELECT * FROM wb_auth_sessions WHERE token_hash=?", (session_hash,)
            ).fetchone()
        if (
            session is None
            or session["user_id"] != owner
            or session["revoked_at"] is not None
            or type(session["expires_at"]) not in (int, float)
            or not math.isfinite(session["expires_at"])
            or session["expires_at"] <= clock()
        ):
            raise fail("unauthenticated")
        epoch = member_field(member, "authz_version", None)
        if epoch is None:
            epoch = session["authz_version"]
        authoritative = service.ledger.authorize(
            owner, epoch, write=write, auth_session_hash=session_hash
        )
        # CurrentMember.role is intentionally not an authorization authority.
        request.state.agent_authz_version = authoritative["authz_version"]
        request.state.agent_auth_session_hash = session_hash
        return owner, authoritative["authz_version"], session_hash

    router.authenticate = authenticate

    def detached_request(request):
        # Authentication publishes only opaque status fields back on the loop.
        scope = dict(request.scope)
        scope["state"] = dict(scope.get("state", {}))
        return Request(scope)

    async def authenticate_async(request, member, *, stream=False, session_id=None):
        from .context_work import context_work
        from .sse import TurnRuntimeState

        detached = detached_request(request)
        pending = TurnRuntimeState("authentication", member_field(member, "user_id"), "", 0)

        def check(worker, snapshot):
            result = authenticate(detached, member, stream=stream)
            if session_id is not None:
                worker.session(result[0], session_id)
                authenticate(detached, member, write=True)
            return result

        try:
            return await context_work(service, pending, check, content=False)
        finally:
            for name in (
                "agent_authz_version",
                "agent_auth_session_hash",
                "agent_handshake_reason",
            ):
                if hasattr(detached.state, name):
                    setattr(request.state, name, getattr(detached.state, name))

    @router.post("/sessions", status_code=201)
    async def create_session(request: Request, member=Depends(member_dependency)):
        owner, epoch, session_hash = authenticate(request, member, write=True)
        body = await strict_body(
            request, {"title", "studyId", "memoryMode", "consentVersion", "reuseEmpty"}
        )
        title = text_field(body.get("title", ""), maximum=200, minimum=0)
        reuse_empty = body.get("reuseEmpty", False)
        if type(reuse_empty) is not bool:
            raise fail("invalid_request")
        study = body.get("studyId")
        if study is not None:
            if not isinstance(study, str):
                raise fail("invalid_request")
            service.project_settings(owner, study)
        mode, consent = body.get("memoryMode", "confirm_first"), body.get("consentVersion")
        if (
            not isinstance(mode, str)
            or mode not in {"confirm_first", "auto_commit_with_undo"}
            or (
                mode == "auto_commit_with_undo"
                and (not isinstance(consent, str) or not consent.strip())
            )
            or (mode == "confirm_first" and consent is not None)
        ):
            raise fail("invalid_request")
        with control_store.transaction() as control:
            service.ledger.authorize(
                owner, epoch, write=True, auth_session_hash=session_hash, db=control
            )
            if (
                study is not None
                and not control.execute(
                    "SELECT 1 FROM wb_research_studies WHERE id=? AND owner_user_id=?",
                    (study, owner),
                ).fetchone()
            ):
                raise fail("not_found")
            with kb_store.transaction(owner) as private:
                if reuse_empty and title in {"", "新对话"}:
                    candidates = private.execute(
                        "SELECT session_id FROM agent_sessions s WHERE study_id IS ? AND title_origin='pending' AND deleted_at IS NULL AND archived_at IS NULL AND memory_mode=? AND consent_version IS ? AND title IN ('','新对话') AND summary='' AND notepad_json='{}' AND NOT EXISTS (SELECT 1 FROM kb_tombstones k WHERE k.source_type='session' AND k.source_id=s.session_id AND k.permanently_blocked=1) AND NOT EXISTS (SELECT 1 FROM note_sync_cursors c WHERE c.source_app='@session-v1:delete:'||s.session_id) AND NOT EXISTS (SELECT 1 FROM agent_messages m WHERE m.session_id=s.session_id) AND NOT EXISTS (SELECT 1 FROM agent_turns t WHERE t.session_id=s.session_id) AND NOT EXISTS (SELECT 1 FROM agent_memories m WHERE m.session_id=s.session_id) AND NOT EXISTS (SELECT 1 FROM agent_source_refs r WHERE r.target_type='session' AND r.target_id=s.session_id) ORDER BY last_active_at DESC,session_id LIMIT 100",
                        (study, mode, consent),
                    ).fetchall()
                    for candidate in candidates:
                        sid = candidate[0]
                        if control.execute(
                            "SELECT 1 FROM wb_agent_usage_ledger WHERE session_id=? LIMIT 1", (sid,)
                        ).fetchone():
                            continue
                        # Includes deletion intents/tombstones and live authorization checks.
                        try:
                            service.live_session(owner, sid)
                        except HTTPException:
                            continue
                        return JSONResponse(service.sessions.summary(owner, sid), status_code=200)
                session_id = kb_store.create_session(
                    owner, study_id=study, title=title, now=clock()
                )
                if mode != "confirm_first":
                    kb_store.set_session_memory_mode(
                        owner, session_id, mode, consent_version=consent, now=clock()
                    )
        return service.sessions.summary(owner, session_id)

    @router.get("/sessions")
    async def sessions(request: Request, member=Depends(member_dependency)):
        owner, _, _ = authenticate(request, member)
        result = service.sessions.list(owner, request.query_params)
        authenticate(request, member)
        return result

    @router.patch("/sessions/{session_id}")
    async def rename_session(session_id: str, request: Request, member=Depends(member_dependency)):
        owner, _, _ = authenticate(request, member)
        if request.query_params:
            raise fail("invalid_request")
        service.session(owner, session_id)
        _, epoch, session_hash = authenticate(request, member, write=True)
        body = await strict_body(request, {"title"}, {"title"})
        return service.sessions.rename(owner, session_id, body["title"], epoch, session_hash)

    @router.patch("/sessions/{session_id}/project")
    async def move_session(session_id: str, request: Request, member=Depends(member_dependency)):
        owner, _, _ = authenticate(request, member)
        if request.query_params:
            raise fail("invalid_request")
        service.session(owner, session_id)
        _, epoch, session_hash = authenticate(request, member, write=True)
        body = await strict_body(request, {"studyId", "expectedStudyId"}, {"studyId"})
        expected = (
            {"expected_study_id": body["expectedStudyId"]} if "expectedStudyId" in body else {}
        )
        return service.sessions.move(
            owner, session_id, body["studyId"], epoch, session_hash, **expected
        )

    @router.delete("/sessions/{session_id}")
    async def delete_session(session_id: str, request: Request, member=Depends(member_dependency)):
        owner, _, _ = authenticate(request, member)
        if request.query_params:
            raise fail("invalid_request")
        service.session(owner, session_id)
        _, epoch, session_hash = authenticate(request, member, write=True)
        await strict_body(request, set(), optional=True)
        return await service.sessions.delete(owner, session_id, epoch, session_hash)

    @router.get("/sessions/{session_id}")
    async def session_detail(session_id: str, request: Request, member=Depends(member_dependency)):
        owner, _, _ = authenticate(request, member)
        result = service.session_detail(owner, session_id, **turns_query(request.query_params))
        authenticate(request, member)
        service.revalidate_session_detail(owner, result)
        return JSONResponse(result)

    @router.post("/sessions/{session_id}/turns", status_code=201)
    async def create_turn(session_id: str, request: Request, member=Depends(member_dependency)):
        owner, epoch, _ = await authenticate_async(request, member, session_id=session_id)
        keys = request.headers.getlist("idempotency-key")
        if len(keys) != 1:
            raise fail("invalid_request")
        key = validate_idempotency_key(keys[0])
        body = await strict_body(
            request, {"message", "tool", "arguments", "references", "excludedFileIds"}, {"message"}
        )
        text_field(body["message"])
        if len(body["message"]) > 32000:
            raise fail("invalid_request")
        # Validate without rewriting the original question sent to the model.
        if "arguments" in body and "tool" not in body:
            raise fail("invalid_request")
        if "tool" in body:
            service.skills.registry.resolve(body["tool"], body.get("arguments", {}))
        if isinstance(body.get("references"), list) and any(
            isinstance(chip, dict) and chip.get("kind") == "local_file"
            for chip in body["references"]
        ):
            check_budget = getattr(service.answer_generator, "check_budget", None)
            if check_budget is not None:
                check_budget(body["message"])
            from .context_work import context_work
            from .engine import SkillContext
            from .sse import TurnRuntimeState

            detached = detached_request(request)
            pending = TurnRuntimeState("pending", owner, session_id, epoch)

            def reserve_local(worker, snapshot):
                authenticate(detached, member, write=True)
                normalized = dict(body)
                normalized["references"] = worker.references.resolve(
                    owner, normalized["references"], context=SkillContext(worker.skills, snapshot)
                )
                if "excludedFileIds" in normalized:
                    from ..local_files.retrieval import validate_exclusions

                    normalized["excludedFileIds"] = validate_exclusions(
                        worker,
                        owner,
                        session_id,
                        normalized["excludedFileIds"],
                        normalized["references"],
                    )
                try:
                    versions = worker.references.snapshot_arguments(
                        owner, normalized.get("tool"), normalized.get("arguments", {})
                    )
                except AgentRuntimeError:
                    versions = None
                if normalized.get("tool") in {"research_query", "research_query_draft"}:
                    arguments = normalized.get("arguments", {})
                    for project_key in ("projectId", "studyId"):
                        if project_key in arguments and arguments[project_key] is not None:
                            if not isinstance(arguments[project_key], str):
                                raise fail("invalid_request")
                            worker.project_settings(owner, arguments[project_key])
                return worker.ledger.reserve_turn(
                    owner,
                    session_id,
                    normalized,
                    idempotency_key=key,
                    authz_version=epoch,
                    report_argument_versions=versions,
                )

            row = await context_work(service, pending, reserve_local)
            return dict(
                turnId=row["turn_id"],
                sessionId=session_id,
                state=row["state"],
                eventsUrl=f"/api/agent/turns/{row['turn_id']}/events",
                reservationId=row["turn_id"],
                requestedSkill=requested_skill(body),
            )
        if "references" in body:
            from .engine import SkillContext
            from .sse import TurnRuntimeState

            reference_context = SkillContext(
                service.skills, TurnRuntimeState("pending", owner, session_id, epoch)
            )
            body["references"] = service.references.resolve(
                owner, body["references"], context=reference_context
            )
        if "excludedFileIds" in body:
            from ..local_files.retrieval import validate_exclusions

            body["excludedFileIds"] = validate_exclusions(
                service, owner, session_id, body["excludedFileIds"], body.get("references", [])
            )
        try:
            report_versions = service.references.snapshot_arguments(
                owner, body.get("tool"), body.get("arguments", {})
            )
        except AgentRuntimeError:
            # Keep tool validation failures on the existing execution path.
            # Without a complete snapshot this turn can never be auto-retried.
            report_versions = None
        if body.get("tool") in {"research_query", "research_query_draft"}:
            arguments = body.get("arguments", {})
            for project_key in ("projectId", "studyId"):
                if project_key in arguments and arguments[project_key] is not None:
                    if not isinstance(arguments[project_key], str):
                        raise fail("invalid_request")
                    service.project_settings(owner, arguments[project_key])
        authenticate(request, member, write=True)
        row = service.ledger.reserve_turn(
            owner,
            session_id,
            body,
            idempotency_key=key,
            authz_version=epoch,
            report_argument_versions=report_versions,
        )
        return dict(
            turnId=row["turn_id"],
            sessionId=session_id,
            state=row["state"],
            eventsUrl=f"/api/agent/turns/{row['turn_id']}/events",
            reservationId=row["turn_id"],
            requestedSkill=requested_skill(body),
        )

    @router.get("/turns/{turn_id}")
    async def turn_status(turn_id: str, request: Request, member=Depends(member_dependency)):
        owner, _, _ = authenticate(request, member)
        if request.query_params:
            raise fail("invalid_request")
        result = service.turn_payload(owner, turn_id)
        authenticate(request, member)
        service.revalidate_turn_payload(owner, result)
        return JSONResponse(result)

    @router.get("/turns/{turn_id}/sources")
    async def retrieval_sources(turn_id: str, request: Request, member=Depends(member_dependency)):
        from .retrieval_history import turn_sources

        owner, _, _ = authenticate(request, member)
        if request.query_params:
            raise fail("invalid_request")
        service.turn_payload(owner, turn_id)
        authenticate(request, member)
        return JSONResponse(turn_sources(service, owner, turn_id))

    @router.get("/turns/{turn_id}/events")
    @router.post("/turns/{turn_id}/events")
    async def events(turn_id: str, request: Request, member=Depends(member_dependency)):
        owner, _, session_hash = await authenticate_async(request, member, stream=True)
        if request.method == "POST":
            await strict_body(request, set(), optional=True)
        state = await service.load_state(owner, turn_id)
        request.state.agent_observed_turn = state.turn_id
        headers = request.headers.getlist("last-event-id")
        if len(headers) > 1:
            raise fail("stream_resume_unavailable")
        handle = await service.streams.connect(
            state, auth_session_hash=session_hash, last_event_id=headers[0] if headers else None
        )
        return CancellableSSEResponse(service.streams, state, handle)

    @router.post("/turns/{turn_id}/cancel")
    async def cancel(turn_id: str, request: Request, member=Depends(member_dependency)):
        owner, _, _ = authenticate(request, member)
        service.state(owner, turn_id)
        authenticate(request, member, write=True)
        await strict_body(request, set(), optional=True)
        changed = await service.cancel_turn(
            turn_id, authorize=lambda: authenticate(request, member, write=True)
        )
        return JSONResponse(
            await service.turn_status(owner, turn_id),
            status_code=202 if changed else 200,
        )

    @router.get("/usage")
    async def usage(request: Request, member=Depends(member_dependency)):
        authenticate(request, member)
        return service.ledger.get_dual_track_usage(member, research_store=research_store)

    @router.get("/projects/{study_id}/settings")
    async def settings(study_id: str, request: Request, member=Depends(member_dependency)):
        owner, _, _ = authenticate(request, member)
        return service.project_settings(owner, study_id)

    @router.patch("/projects/{study_id}/settings")
    async def update_settings(study_id: str, request: Request, member=Depends(member_dependency)):
        owner, _, _ = authenticate(request, member)
        service.project_settings(owner, study_id)
        _, epoch, session_hash = authenticate(request, member, write=True)
        body = await strict_body(request, set(DEFAULT_SETTINGS))
        if not body or any(type(value) is not bool for value in body.values()):
            raise fail("invalid_request")
        with control_store.transaction() as control:
            service.ledger.authorize(
                owner, epoch, write=True, auth_session_hash=session_hash, db=control
            )
            current = service.project_settings(owner, study_id)
            settings = current | body
            control.execute(
                "INSERT INTO wb_project_settings(study_id,owner_user_id,use_reports,use_notes,use_global_memory,use_public_daily,updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(study_id) DO UPDATE SET use_reports=excluded.use_reports,use_notes=excluded.use_notes,use_global_memory=excluded.use_global_memory,use_public_daily=excluded.use_public_daily,updated_at=excluded.updated_at",
                (study_id, owner, *(int(settings[key]) for key in DEFAULT_SETTINGS), clock()),
            )
            if "use_global_memory" in body:
                control.execute(
                    "INSERT INTO wb_runtime_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    ("memory_choice:v2:" + study_id, str(int(body["use_global_memory"]))),
                )
            return settings

    return router
