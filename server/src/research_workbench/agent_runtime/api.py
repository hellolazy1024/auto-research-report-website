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
from time import time
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from ..auth.security import check_csrf, cookie, fingerprint
from .engine import DEFAULT_SETTINGS, AgentRuntimeService
from .ledger import member_field, validate_idempotency_key
from .sse import (
    ERROR_STATUS,
    SSE_HEADERS,
    AgentRuntimeError,
    CancellableSSEResponse,
    fail,
    json_line,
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
            try:
                if any(key.lower() in _FORBIDDEN_QUERY for key in request.query_params):
                    raise fail("invalid_request")
                response = await handler(request)
            except AgentRuntimeError as exc:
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
                )
            except HTTPException:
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

    @router.post("/sessions", status_code=201)
    async def create_session(request: Request, member=Depends(member_dependency)):
        owner, epoch, session_hash = authenticate(request, member, write=True)
        body = await strict_body(request, {"title", "studyId", "memoryMode", "consentVersion"})
        title = text_field(body.get("title", ""), maximum=200, minimum=0)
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
            with kb_store.transaction(owner):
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
        if request.query_params:
            raise fail("invalid_request")
        result = service.session_detail(owner, session_id)
        authenticate(request, member)
        return result

    @router.post("/sessions/{session_id}/turns", status_code=201)
    async def create_turn(session_id: str, request: Request, member=Depends(member_dependency)):
        owner, epoch, _ = authenticate(request, member)
        service.session(owner, session_id)
        authenticate(request, member, write=True)
        keys = request.headers.getlist("idempotency-key")
        if len(keys) != 1:
            raise fail("invalid_request")
        key = validate_idempotency_key(keys[0])
        body = await strict_body(
            request, {"message", "tool", "arguments", "references"}, {"message"}
        )
        body["message"] = text_field(body["message"])
        if "arguments" in body and "tool" not in body:
            raise fail("invalid_request")
        if "tool" in body:
            service.skills.registry.resolve(body["tool"], body.get("arguments", {}))
        if "references" in body:
            body["references"] = service.references.resolve(owner, body["references"])
        if body.get("tool") in {"research_query", "research_query_draft"}:
            arguments = body.get("arguments", {})
            for project_key in ("projectId", "studyId"):
                if project_key in arguments and arguments[project_key] is not None:
                    if not isinstance(arguments[project_key], str):
                        raise fail("invalid_request")
                    service.project_settings(owner, arguments[project_key])
        authenticate(request, member, write=True)
        row = service.ledger.reserve_turn(
            owner, session_id, body, idempotency_key=key, authz_version=epoch
        )
        return dict(
            turnId=row["turn_id"],
            sessionId=session_id,
            state=row["state"],
            eventsUrl=f"/api/agent/turns/{row['turn_id']}/events",
            reservationId=row["turn_id"],
        )

    @router.get("/turns/{turn_id}")
    async def turn_status(turn_id: str, request: Request, member=Depends(member_dependency)):
        owner, _, _ = authenticate(request, member)
        return await service.turn_status(owner, turn_id)

    @router.get("/turns/{turn_id}/events")
    async def events(turn_id: str, request: Request, member=Depends(member_dependency)):
        owner, _, session_hash = authenticate(request, member, stream=True)
        state = service.state(owner, turn_id)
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
