"""Cookie-authenticated independent judgment and matrix endpoints."""

import re

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from ..agent_runtime.api import strict_body
from ..project_evidence.api import EvidenceRoute, parameters
from ..project_evidence.resolver import EvidenceResolver, fail
from ..research_contracts import CONDITION_FIELDS, WriteJudgment
from .store import ProjectJudgmentsStore


def if_match(request, *, required):
    matches = request.headers.getlist("if-match")
    if not matches and not required:
        return None
    match = (
        re.fullmatch(r'(?:"([1-9][0-9]{0,9})"|([1-9][0-9]{0,9}))', matches[0])
        if len(matches) == 1
        else None
    )
    if match and int(match[1] or match[2]) <= 2_147_483_647:
        return int(match[1] or match[2])
    raise fail(409, "version_conflict")


async def write_body(request):
    raw = await strict_body(
        request,
        set(WriteJudgment.model_fields),
    )
    try:
        return WriteJudgment.model_validate(raw)
    except (ValidationError, RequestValidationError) as exc:
        from fastapi import HTTPException

        raise HTTPException(
            422,
            {
                "code": "judgment_validation",
                "errors": [
                    {"field": ".".join(map(str, e["loc"])), "code": e["type"], "message": e["msg"]}
                    for e in exc.errors()
                ],
            },
        ) from None


def build_project_judgments_router(
    *, runtime_router, member_dependency, research_store, public_resolver=None, clock
):
    resolver = EvidenceResolver(
        runtime_router.service.kb_store,
        research_store,
        public_resolver=public_resolver,
        clock=clock,
    )
    service = ProjectJudgmentsStore(runtime_router, research_store, resolver, clock=clock)
    router = APIRouter(prefix="/api/agent/projects", route_class=EvidenceRoute)
    router.service = service

    @router.get("/{projectId}/judgments")
    def list_judgments(projectId: str, request: Request, member=Depends(member_dependency)):
        service._context(request, member, projectId)
        params = parameters(
            request,
            {"cursor", "limit", "mechanismKey", "lifecycle", "epistemicStatus", "includeHistory"},
        )
        limit = params.pop("limit", "50")
        if not re.fullmatch(r"[1-9][0-9]{0,2}", limit) or int(limit) > 100:
            raise fail(422, "invalid_limit")
        for key in ("lifecycle", "epistemicStatus"):
            if key in params and params[key] not in (
                {"active", "superseded", "retracted"}
                if key == "lifecycle"
                else {"hypothesis", "supported_in_scope", "refuted", "inconclusive"}
            ):
                raise fail(422, "invalid_filter")
        history = params.pop("includeHistory", "false")
        if history not in {"true", "false"}:
            raise fail(422, "invalid_filter")
        return service.list(
            request, member, projectId, limit=int(limit), includeHistory=history == "true", **params
        )

    @router.post("/{projectId}/judgments", status_code=201)
    async def create_judgment(
        projectId: str, request: Request, response: Response, member=Depends(member_dependency)
    ):
        service._context(request, member, projectId, write=True)
        parameters(request, set())
        body = await write_body(request)
        card = await run_in_threadpool(service.save, request, member, projectId, body)
        response.headers["ETag"] = f'"{card.revision}"'
        return card

    @router.patch("/{projectId}/judgments/{judgmentId}")
    async def revise_judgment(
        projectId: str,
        judgmentId: str,
        request: Request,
        response: Response,
        member=Depends(member_dependency),
    ):
        service._context(request, member, projectId, write=True)
        parameters(request, set())
        body = await write_body(request)
        card = await run_in_threadpool(
            service.save,
            request,
            member,
            projectId,
            body,
            judgmentId,
            if_match(request, required=True),
        )
        response.headers["ETag"] = f'"{card.revision}"'
        return card

    @router.delete("/{projectId}/judgments/{judgmentId}", status_code=204)
    def delete_judgment(
        projectId: str, judgmentId: str, request: Request, member=Depends(member_dependency)
    ):
        service._context(request, member, projectId, write=True)
        parameters(request, set())
        service.remove(request, member, projectId, judgmentId, if_match(request, required=False))
        return Response(status_code=204)

    @router.get("/{projectId}/mechanism-matrix")
    def matrix(projectId: str, request: Request, member=Depends(member_dependency)):
        service._context(request, member, projectId)
        params = parameters(request, {"mechanismKey", "includeHistory", *CONDITION_FIELDS})
        history = params.pop("includeHistory", "false")
        if history not in {"true", "false"}:
            raise fail(422, "invalid_filter")
        if any(not value.strip() for value in params.values()):
            raise fail(422, "invalid_filter")
        return service.matrix(
            request, member, projectId, includeHistory=history == "true", **params
        )

    return router
