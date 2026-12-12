"""Composable Notes router. Errors are responses, never app-wrapped exceptions."""

from time import time

from fastapi import APIRouter, Request
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response

from ..agent_storage.control_schema import ControlStoreError
from .hmac_auth import (
    HMACAuthenticator,
    canonical_path_and_query,
    idempotency_key,
    read_bounded_body,
    reject_duplicate_headers,
    require_json,
)
from .memories_api import add_memories_routes
from .rate_limit import NotesSecurityLimits
from .service import NotesService, note_version, query_integer, query_parameters
from .validation import (
    MAX_BATCH_BYTES,
    MAX_EVENT_BYTES,
    MESSAGES,
    RESPONSE_HEADERS,
    NotesError,
    external_note_id,
    json_bytes,
    parse_strict_json_bytes,
    require,
    source_app,
    uuid_value,
    validate_batch,
    validate_note_event,
)


class NotesRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe_handler(request):
            try:
                return await handler(request)
            except NotesError as error:
                return error.response()
            except ControlStoreError as error:
                return NotesError(error.status_code, error.code).response()
            except HTTPException as error:
                code = error.detail.get("code") if isinstance(error.detail, dict) else None
                aliases = {
                    "member_disabled": "forbidden",
                    "member_not_allowed": "forbidden",
                    "auth_unavailable": "storage_unavailable",
                    "invalid_host": "invalid_request",
                    "csrf_failed": "csrf_invalid",
                    "auth_required": "unauthenticated",
                    "authentication_required": "unauthenticated",
                }
                code = aliases.get(code, code)
                if code not in MESSAGES:
                    code = {
                        401: "unauthenticated",
                        403: "forbidden",
                        404: "not_found",
                        422: "validation_failed",
                    }.get(error.status_code, "invalid_request")
                return NotesError(error.status_code, code).response()
            except Exception:
                # Do not format/log exception text, bodies, headers or credentials.
                return NotesError(503, "storage_unavailable").response()

        return safe_handler


def build_agent_notes_router(
    *,
    member_dependency,
    control_store,
    kb_store,
    research_store=None,
    auth_config=None,
    integration_secret_resolver=None,
    clock=time,
) -> APIRouter:
    router = APIRouter(route_class=NotesRoute)
    limits = getattr(auth_config, "notes_security_limits", None)
    if limits is None:
        limits = NotesSecurityLimits.from_env()
    service = NotesService(
        member_dependency=member_dependency,
        control_store=control_store,
        kb_store=kb_store,
        research_store=research_store,
        auth_config=auth_config,
        limits=limits,
        clock=clock,
    )
    hmac_auth = HMACAuthenticator(
        control_store, integration_secret_resolver, clock=clock, limits=limits
    )

    async def prepare(request, allowed=(), maximum=MAX_EVENT_BYTES):
        raw = await read_bounded_body(request, maximum)
        if "authorization" in request.headers and any(request.headers.getlist("cookie")):
            raise NotesError(400, "invalid_request")
        reject_duplicate_headers(request)
        params = query_parameters(request, allowed)
        return raw, params

    @router.post("/api/integrations/notes/v1/events:batch")
    async def batch(request: Request):
        raw, _ = await prepare(request, maximum=MAX_BATCH_BYTES)
        integration = await hmac_auth.authenticate(request, raw)
        payload = validate_batch(parse_strict_json_bytes(raw))
        response = await run_in_threadpool(service.ingest_batch, integration, payload, raw)
        # Persisted objects have canonical key order; use it on the first
        # response too so retries remain byte-identical across restarts.
        return Response(
            json_bytes(response), media_type="application/json", headers=RESPONSE_HEADERS
        )

    @router.get("/api/notes/v1/public-source")
    async def public_source(request: Request):
        raw, params = await prepare(request, ("dailyReportId", "anchor"))
        await service.authenticate_user(request)
        require(not raw and set(params) == {"dailyReportId", "anchor"})
        result = await run_in_threadpool(service.resolve_public_source, params)
        return JSONResponse(result, headers=RESPONSE_HEADERS)

    @router.get("/api/notes/v1/items")
    async def list_items(request: Request):
        raw, params = await prepare(
            request,
            (
                "sourceApp",
                "projectId",
                "reportId",
                "includeTombstones",
                "limit",
                "cursor",
                "sessionId",
            ),
        )
        member = await service.authenticate_user(request)
        if raw:
            raise NotesError(400, "invalid_request")
        source = source_app(params["sourceApp"]) if "sourceApp" in params else None
        project = uuid_value(params["projectId"]) if "projectId" in params else None
        report = uuid_value(params["reportId"]) if "reportId" in params else None
        tombstones = params.get("includeTombstones", "false")
        require(tombstones in {"true", "false"})
        response = await run_in_threadpool(
            service.list_items,
            member,
            source=source,
            project=project,
            report=report,
            tombstones=tombstones == "true",
            limit=query_integer(params.get("limit"), 50),
            cursor=params.get("cursor"),
            session_id=uuid_value(params["sessionId"]) if "sessionId" in params else None,
            external_access=bool(request.headers.get("authorization")),
        )
        return JSONResponse(response, headers=RESPONSE_HEADERS)

    @router.api_route(
        "/api/notes/v1/items/{external_note_id:path}", methods=["GET", "PUT", "DELETE"]
    )
    async def item(request: Request):
        raw, params = await prepare(request, ("sourceApp", "sessionId"))
        member = await service.authenticate_user(request)
        if request.method != "PUT" and raw:
            raise NotesError(400, "invalid_request")
        external = external_note_id(request.path_params["external_note_id"])
        if "sourceApp" not in params:
            raise NotesError(400, "invalid_request")
        try:
            source = source_app(params["sourceApp"])
        except NotesError:
            raise NotesError(400, "invalid_request") from None
        if request.method == "GET":
            response = await run_in_threadpool(
                service.get_item,
                member,
                source,
                external,
                session_id=uuid_value(params["sessionId"]) if "sessionId" in params else None,
                external_access=bool(request.headers.get("authorization")),
            )
        else:
            key = idempotency_key(request)
            event = None
            version = None
            if request.method == "PUT":
                require_json(request)
                event = validate_note_event(parse_strict_json_bytes(raw))
                if event.get("target", {}).get("fileId") and request.headers.get("authorization"):
                    raise NotesError(403, "forbidden")
                require(
                    event["operation"] == "upsert"
                    and event["externalNoteId"] == external
                    and event["sourceApp"] == source
                )
            else:
                version = note_version(request)
                require(version is not None)
            response = await run_in_threadpool(
                service.write_item,
                member,
                source,
                external,
                key,
                raw,
                canonical_path_and_query(request),
                event=event,
                version=version,
            )
        return JSONResponse(response, headers=RESPONSE_HEADERS)

    @router.api_route("/api/notes/v1/tokens", methods=["GET", "POST"])
    async def tokens(request: Request):
        raw, _ = await prepare(request)
        member = await service.authenticate_user(request, session_only=True)
        if request.method == "POST":
            require_json(request)
            response = await run_in_threadpool(
                service.issue_token, member, parse_strict_json_bytes(raw)
            )
            return JSONResponse(response, status_code=201, headers=RESPONSE_HEADERS)
        if raw:
            raise NotesError(400, "invalid_request")
        return JSONResponse(
            await run_in_threadpool(service.list_tokens, member), headers=RESPONSE_HEADERS
        )

    @router.delete("/api/notes/v1/tokens/{token_id}")
    async def revoke_token(request: Request):
        raw, _ = await prepare(request)
        member = await service.authenticate_user(request, session_only=True)
        if raw:
            raise NotesError(400, "invalid_request")
        await run_in_threadpool(service.revoke_token, member, request.path_params["token_id"])
        return Response(status_code=204, headers=RESPONSE_HEADERS)

    @router.get("/notes/export")
    async def export(request: Request):
        raw, params = await prepare(
            request, ("owner_user_id", "since_cursor", "limit"), MAX_BATCH_BYTES
        )
        integration = await hmac_auth.authenticate(request, raw, pull=True)
        if "owner_user_id" not in params:
            raise NotesError(400, "invalid_request")
        identity = {"kind": "workbench_user_id", "value": uuid_value(params["owner_user_id"])}
        member = await run_in_threadpool(service.resolve_identity, integration, identity)
        response = await run_in_threadpool(
            service.list_items,
            member,
            source=integration.source_app,
            tombstones=True,
            limit=query_integer(params.get("limit"), 100),
            cursor=params.get("since_cursor"),
            integration=integration.integration_id,
        )
        return JSONResponse(response, headers=RESPONSE_HEADERS)

    add_memories_routes(router, service)

    async def unknown_notes_route(request: Request):
        maximum = (
            MAX_BATCH_BYTES
            if request.url.path.startswith("/api/integrations/notes/v1/")
            else MAX_EVENT_BYTES
        )
        await read_bounded_body(request, maximum)
        reject_duplicate_headers(request)
        return NotesError(404, "not_found").response()

    # Keep unmatched Notes paths/methods out of the application's generic
    # HTTPException wrapper as well. Outer middleware still owns its own errors.
    for prefix in ("/api/notes/v1", "/api/integrations/notes/v1"):
        router.add_api_route(
            prefix + "/{unmatched:path}",
            unknown_notes_route,
            methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            include_in_schema=False,
        )
    router.service = service
    router.hmac_auth = hmac_auth
    return router
