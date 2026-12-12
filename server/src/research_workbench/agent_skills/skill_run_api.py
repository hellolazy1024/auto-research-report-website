"""Off-loop skill-run API with durable SSE polling (persist before delivery)."""

import asyncio
import re

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from ..agent_runtime.api import strict_body
from ..agent_runtime.sse import AgentRuntimeError
from ..project_evidence.api import EvidenceRoute, parameters
from ..project_evidence.resolver import EvidenceResolver, fail
from ..research_contracts import (
    CancelSkillRun,
    CreateSkillRun,
    ResumeSkillRun,
    SkillArtifact,
    SkillRunView,
)
from .artifact_store import ArtifactStore
from .workflow_runner import WorkflowRunner


def build_skill_run_router(
    *,
    runtime_router,
    member_dependency,
    research_store,
    public_resolver=None,
    clock,
    executor=None,
    timeouts=None,
    poll_seconds=0.25,
    defer_execution=False,
):
    resolver = EvidenceResolver(
        runtime_router.service.kb_store,
        research_store,
        public_resolver=public_resolver,
        clock=clock,
    )
    store = ArtifactStore(runtime_router, research_store, resolver, clock=clock)
    runner = WorkflowRunner(store, executor, timeouts=timeouts)
    router = APIRouter(prefix="/api/agent", route_class=EvidenceRoute)
    router.service, router.runner = store, runner

    async def identity(request, member, *, write=False, stream=False):
        return await asyncio.to_thread(store.identity, request, member, write=write, stream=stream)

    async def body(request, model):
        parameters(request, set())
        return model.model_validate(
            await strict_body(request, set(model.model_fields), set(model.model_fields))
        )

    @router.post("/sessions/{sessionId}/skill-runs", status_code=202, response_model=SkillRunView)
    async def create(
        sessionId: str,
        request: Request,
        background: BackgroundTasks,
        member=Depends(member_dependency),
    ):
        actor = await identity(request, member, write=True)
        payload = await body(request, CreateSkillRun)
        if runner.executor is None and not defer_execution:
            raise fail(503, "stage_executor_unavailable")
        result, created = await asyncio.to_thread(store.create_run, actor, sessionId, payload)
        if created and runner.executor is not None:
            background.add_task(runner.execute, actor, result.id)
        return result

    @router.get("/skill-runs/{runId}", response_model=SkillRunView)
    async def get(runId: str, request: Request, member=Depends(member_dependency)):
        parameters(request, set())
        return await asyncio.to_thread(store.get_run, await identity(request, member), runId)

    @router.post("/skill-runs/{runId}/resume", status_code=202, response_model=SkillRunView)
    async def resume(
        runId: str, request: Request, background: BackgroundTasks, member=Depends(member_dependency)
    ):
        actor = await identity(request, member, write=True)
        payload = await body(request, ResumeSkillRun)
        if runner.executor is None and not defer_execution:
            raise fail(503, "stage_executor_unavailable")
        result, resumed = await asyncio.to_thread(store.resume_run, actor, runId, payload)
        if resumed and runner.executor is not None:
            background.add_task(runner.execute, actor, runId)
        return result

    @router.post("/skill-runs/{runId}/cancel", response_model=SkillRunView)
    async def cancel(runId: str, request: Request, member=Depends(member_dependency)):
        actor = await identity(request, member, write=True)
        return await asyncio.to_thread(
            store.cancel_run, actor, runId, await body(request, CancelSkillRun)
        )

    @router.get("/skill-runs/{runId}/artifacts/{artifactId}", response_model=SkillArtifact)
    async def artifact(
        runId: str, artifactId: str, request: Request, member=Depends(member_dependency)
    ):
        parameters(request, set())
        return await asyncio.to_thread(
            store.get_artifact, await identity(request, member), runId, artifactId
        )

    @router.get("/skill-runs/{runId}/events")
    async def events(runId: str, request: Request, member=Depends(member_dependency)):
        parameters(request, set())
        ids = request.headers.getlist("last-event-id")
        if (
            len(ids) > 1
            or ids
            and (not re.fullmatch(r"[0-9]{1,16}", ids[0]) or int(ids[0]) > 9_007_199_254_740_991)
        ):
            raise fail(422, "invalid_event_cursor")
        after = int(ids[0]) if ids else None
        actor = await identity(request, member, stream=True)
        await asyncio.to_thread(store.next_event, actor, runId, after)

        async def stream():
            nonlocal after
            while True:
                # A yield returns control to the network. Reauthorize and read
                # just one current event after every resume; keep no old batch.
                try:
                    actor = await identity(request, member, stream=True)
                    event, terminal = await asyncio.to_thread(store.next_event, actor, runId, after)
                except (HTTPException, AgentRuntimeError):
                    return
                if event is not None:
                    after = event.seq
                    yield f"id: {event.seq}\nevent: {event.type}\ndata: {event.model_dump_json()}\n\n"
                    if event.type in {"source.revoked", "snapshot_required"}:
                        return
                    continue
                if terminal or await request.is_disconnected():
                    return
                await asyncio.sleep(poll_seconds)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
        )

    return router
