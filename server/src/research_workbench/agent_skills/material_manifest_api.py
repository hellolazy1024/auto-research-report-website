"""Independent routes; tool confirmation integration is intentionally deferred."""

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from ..agent_runtime.api import strict_body
from ..project_evidence.api import EvidenceRoute, parameters
from ..project_evidence.resolver import EvidenceResolver
from ..research_contracts import CreateMaterialManifest, MaterialManifestView
from .material_manifest import MaterialManifestStore


def build_material_manifest_router(
    *, runtime_router, member_dependency, research_store, public_resolver=None, clock
):
    resolver = EvidenceResolver(
        runtime_router.service.kb_store,
        research_store,
        public_resolver=public_resolver,
        clock=clock,
    )
    service = MaterialManifestStore(runtime_router, research_store, resolver, clock=clock)
    router = APIRouter(prefix="/api/agent", route_class=EvidenceRoute)
    router.service = service

    @router.post(
        "/sessions/{sessionId}/material-manifests",
        status_code=201,
        response_model=MaterialManifestView,
    )
    async def create(sessionId: str, request: Request, member=Depends(member_dependency)):
        service.authenticate(request, member, write=True)
        parameters(request, set())
        raw = await strict_body(
            request,
            set(CreateMaterialManifest.model_fields),
            set(CreateMaterialManifest.model_fields),
        )
        body = CreateMaterialManifest.model_validate(raw)
        return await run_in_threadpool(service.create, request, member, sessionId, body)

    @router.get("/material-manifests/{manifestId}", response_model=MaterialManifestView)
    def get(manifestId: str, request: Request, member=Depends(member_dependency)):
        parameters(request, set())
        return service.get(request, member, manifestId)

    return router
