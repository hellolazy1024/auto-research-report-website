"""Composable private research-skill routes; application wiring is intentionally external."""

import asyncio
import json
import re
import shutil
import sqlite3
from time import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from ..agent_storage.control_schema import ControlStoreError
from ..archive_backup import RECOVERY_GENERATION_BLOCK
from ..auth.security import check_csrf, cookie, fingerprint
from ..research.common import _field
from ..research.errors import ResearchError
from .outbox_worker import AgentOutboxWorker
from .research_skill import MESSAGES, ResearchSkillBridge, ResearchSkillError

__all__ = ["build_agent_skills_router", "ResearchSkillBridge", "AgentOutboxWorker"]

HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
MAX_BODY_BYTES = 16 * 1024


def _error(code, status, retry_after=None):
    error = ResearchSkillError(code, status=status)
    headers = dict(HEADERS)
    if retry_after is not None:
        headers["Retry-After"] = str(max(1, int(retry_after) + 1))
    return JSONResponse(
        {"detail": {"code": error.code, "message": error.message}},
        status_code=status,
        headers=headers,
    )


class PrivateRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def private(request):
            try:
                response = await handler(request)
            except (ResearchSkillError, ResearchError) as exc:
                response = _error(exc.code, exc.status, exc.retry_after)
            except ControlStoreError as exc:
                response = _error(exc.code, exc.status_code)
            except RequestValidationError:
                response = _error("invalid_input", 422)
            except HTTPException as exc:
                code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
                if code in {"origin_rejected", "csrf_failed"}:
                    code = "csrf_failed"
                if code not in MESSAGES:
                    code = {
                        401: "unauthenticated",
                        403: "forbidden",
                        404: "not_found",
                        422: "invalid_input",
                    }.get(exc.status_code, "internal_error")
                response = _error(code, exc.status_code)
            except (sqlite3.Error, OSError):
                response = _error("storage_unavailable", 503)
            except Exception:
                response = _error("internal_error", 500)
            for name, value in HEADERS.items():
                response.headers[name] = value
            return response

        return private


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _constant(value):
    raise ValueError("non-JSON constant")


async def _body(request, allowed, required=(), *, optional=False):
    media = request.headers.getlist("content-type")
    if not (optional and not media) and (
        len(media) != 1 or media[0].split(";", 1)[0].strip().lower() != "application/json"
    ):
        raise ResearchSkillError("invalid_content_type", status=415)
    raw = bytearray()
    try:
        async with asyncio.timeout(10):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_BODY_BYTES:
                    raise ResearchSkillError("request_too_large", status=413)
                raw.extend(chunk)
    except TimeoutError:
        raise ResearchSkillError("request_timeout", status=408) from None
    if optional and not raw:
        return {}
    if not media:
        raise ResearchSkillError("invalid_content_type", status=415)
    try:
        payload = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant
        )
    except (ValueError, UnicodeError, RecursionError):
        raise ResearchSkillError("invalid_input", status=422) from None
    if not isinstance(payload, dict) or set(payload) - set(allowed) or set(required) - set(payload):
        raise ResearchSkillError("invalid_input", status=422)
    return payload


def build_agent_skills_router(
    *,
    member_dependency,
    control_store,
    kb_store,
    research_store,
    auth_config=None,
    clock=time,
    research_worker=None,
    model_identity=None,
    confirmation_ttl_seconds=900,
    readiness_check=None,
):
    bridge = ResearchSkillBridge(
        control_store,
        kb_store,
        research_store,
        clock=clock,
        confirmation_ttl_seconds=confirmation_ttl_seconds,
    )
    router = APIRouter(route_class=PrivateRoute)

    def member(request: Request, user=Depends(member_dependency)):
        request.state.research_skill_session_token_hash = None
        config = (
            auth_config
            if auth_config is not None
            else getattr(getattr(request.app.state, "workbench_auth", None), "config", None)
        )
        if config is None and request.method == "POST":
            raise ResearchSkillError("not_ready", status=503)
        if config is not None:
            secret = cookie(request, config.cookie_prefix + "session")
            if secret is None:
                raise ResearchSkillError("unauthenticated", status=401)
            current = control_store.verify_session_authz(secret)
            owner = user if isinstance(user, str) else _field(user, "user_id")
            if current["user_id"] != owner:
                raise ResearchSkillError("forbidden", status=403)
            request.state.research_skill_session_token_hash = fingerprint(secret)
            if request.method == "POST":
                fetch_site = request.headers.getlist("sec-fetch-site")
                if request.headers.getlist("origin") != [config.workbench_origin] or (
                    fetch_site and fetch_site not in [["same-origin"], ["same-site"], ["none"]]
                ):
                    raise ResearchSkillError("csrf_failed", status=403)
                tokens = request.headers.getlist("x-csrf-token")
                if len(tokens) != 1 or re.fullmatch(r"[0-9A-Fa-f]{64}", tokens[0]) is None:
                    raise ResearchSkillError("csrf_failed", status=403)
                check_csrf(request, config, secret)
        bridge._authz(user)
        return user

    @router.post("/api/agent/sessions/{session_id}/research-drafts", status_code=201)
    async def create_draft(session_id: str, request: Request, user=Depends(member)):
        payload = await _body(
            request, {"projectId", "query", "days", "turnId", "callId"}, {"projectId", "query"}
        )
        return await asyncio.to_thread(
            bridge.create_draft,
            user,
            session_id,
            payload["projectId"],
            payload["query"],
            payload.get("days", 30),
            turn_id=payload.get("turnId"),
            call_id=payload.get("callId"),
        )

    @router.get("/api/agent/tool-calls/{call_id}")
    def get_tool_call(call_id: str, user=Depends(member)):
        return bridge.get_tool_call(user, call_id)

    @router.post("/api/agent/tool-calls/{call_id}/confirm")
    async def confirm_tool_call(call_id: str, request: Request, user=Depends(member)):
        payload = await _body(
            request,
            {"confirmationHash", "argumentsDigest", "projectId", "query", "days"},
            {"confirmationHash"},
        )
        if any(payload[key] is None for key in payload):
            raise ResearchSkillError("confirmation_mismatch")
        worker = (
            research_worker
            if research_worker is not None
            else getattr(request.app.state, "research_worker", None)
        )
        if readiness_check is not None:
            ready = bool(readiness_check())
        else:
            ready = bool(
                worker is not None and callable(getattr(worker, "ready", None)) and worker.ready()
            )
            host_config = getattr(request.app.state, "workbench_config", None)
            if host_config is not None:
                try:
                    ready = ready and (
                        not getattr(host_config, "maintenance", False)
                        and not (host_config.data_dir / RECOVERY_GENERATION_BLOCK).exists()
                        and not getattr(request.app.state, "maintenance_failed", False)
                        and all(
                            shutil.disk_usage(path).free >= host_config.minimum_free_bytes
                            for path in (host_config.data_dir, host_config.artifact_root)
                        )
                    )
                except OSError:
                    ready = False
        model = model_identity
        if model is None:
            config = getattr(request.app.state, "workbench_config", None)
            engine = getattr(config, "engine", None)
            if engine is not None:
                model = {"generationConfig": engine.generation_config}
        if callable(model):
            model = model()
        return await asyncio.to_thread(
            bridge.confirm_tool_call,
            user,
            call_id,
            confirmation_hash=payload["confirmationHash"],
            arguments_digest=payload.get("argumentsDigest"),
            project_id=payload.get("projectId"),
            query=payload.get("query"),
            days=payload.get("days"),
            model=model,
            ready=ready,
            notify_worker=getattr(worker, "notify", None),
            session_token_hash=request.state.research_skill_session_token_hash,
        )

    @router.post("/api/agent/tool-calls/{call_id}/reject")
    async def reject_tool_call(call_id: str, request: Request, user=Depends(member)):
        payload = await _body(request, {"reason"}, optional=True)
        if "reason" in payload and not isinstance(payload["reason"], str):
            raise ResearchSkillError("invalid_input", status=422)
        return await asyncio.to_thread(
            bridge.reject_tool_call, user, call_id, reason=payload.get("reason")
        )

    @router.get("/api/agent/projects/{study_id}/jobs/{job_id}/origin")
    def report_origin(study_id: str, job_id: str, user=Depends(member)):
        return {"source": bridge.report_origin(user, study_id, job_id)}

    @router.get("/api/agent/sessions/{session_id}/research-cards")
    def research_cards(session_id: str, user=Depends(member)):
        return {
            "sessionId": session_id,
            "cards": bridge.list_session_research_cards(user, session_id),
        }

    return router
