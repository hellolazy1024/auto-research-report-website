"""Server-authenticated execution API. Never mounts GitHub or anonymous research."""

import asyncio
import hmac
import logging
import os
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic, time

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException

from .budget_recovery import BudgetClient, BudgetJournal
from .producer import producer_classes
from .protocol import GENERATION_CONFIG
from .research_policy import STAGES, ResearchExecutionConfig
from .storage import EngineError, EngineStore, ExecutionCancelled

LOG = logging.getLogger(__name__)


def reject(status, code):
    return JSONResponse(
        {
            "detail": {
                "code": code,
                "message": "Internal execution request was rejected.",
            }
        },
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


class ServerBoundary:
    def __init__(self, app, *, token):
        self.app, self.token = app, token.encode("ascii")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def safe_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = dict(message.get("headers", []))
                headers[b"cache-control"] = b"no-store"
                headers[b"x-content-type-options"] = b"nosniff"
                headers[b"referrer-policy"] = b"no-referrer"
                message = {**message, "headers": list(headers.items())}
            await send(message)

        async def error(status, code):
            await reject(status, code)(scope, receive, safe_send)

        path = scope["path"]
        if path.startswith("/internal/") or path == "/readyz":
            headers = scope.get("headers", [])
            credentials = [v for k, v in headers if k == b"authorization"]
            if (
                len(credentials) != 1
                or not hmac.compare_digest(credentials[0], b"Bearer " + self.token)
                or any(k in {b"origin", b"cookie"} for k, v in headers)
            ):
                await error(401, "server_auth_required")
                return
            if scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
                body = bytearray()
                try:
                    async with asyncio.timeout(10):
                        while True:
                            part = await receive()
                            if part["type"] == "http.disconnect":
                                return
                            body.extend(part.get("body", b""))
                            if len(body) > 16384:
                                await error(413, "request_too_large")
                                return
                            if not part.get("more_body", False):
                                break
                except TimeoutError:
                    await error(408, "request_timeout")
                    return
                delivered = False

                async def bounded_receive():
                    nonlocal delivered
                    if delivered:
                        return await receive()
                    delivered = True
                    return {
                        "type": "http.request",
                        "body": bytes(body),
                        "more_body": False,
                    }

                upstream = bounded_receive
            else:
                upstream = receive
        else:
            upstream = receive
        try:
            await self.app(scope, upstream, safe_send)
        except Exception as exc:
            LOG.error("Engine request failed (%s)", type(exc).__name__)
            if not started:
                await error(503, "engine_unavailable")


def _query(
    text,
    *,
    days,
    progress,
    journal,
    execution_id,
    budget_origin,
    budget_token,
    execution_config=None,
):
    from dataclasses import replace

    from sage_vllm_daily.agents.harness import LLMClient
    from sage_vllm_daily.config import ModelConfig
    from sage_vllm_daily.topics.query import run_query

    from .site_budget import BudgetTransport

    limits = ResearchExecutionConfig.from_env() if execution_config is None else execution_config
    if not isinstance(limits, ResearchExecutionConfig):
        raise ValueError("invalid research execution configuration")
    policy = limits.upstream_policy(LLMClient)
    expires = monotonic() + limits.max_seconds

    def checkpoint(stage):
        if monotonic() >= expires:
            raise TimeoutError("research deadline exceeded")
        if progress:
            progress(stage)

    config = replace(
        ModelConfig.for_report(os.getenv("RESEARCH_MODEL_BACKEND") or None),
        timeout_seconds=limits.timeout_seconds,
        max_tokens=limits.max_tokens,
    )
    transport = BudgetTransport(
        config,
        origin=budget_origin,
        token=budget_token,
        progress=checkpoint,
        journal=journal,
        execution_id=execution_id,
        deadline=expires,
        allowed_models={getattr(limits, stage).model for stage in STAGES} | {config.model}
        if policy is not None
        else None,
    )
    try:
        options = {"research_stage_policy": policy} if policy is not None else {}
        checkpoint("processing")
        with LLMClient(config, transport=transport, **options) as model:
            result = run_query(
                text, days=days, model=model, progress=checkpoint, max_seconds=limits.max_seconds
            )
            checkpoint("processing")
            return result
    finally:
        if transport.exhausted:
            checkpoint("site_budget_exhausted")


def _pdf(report, output):
    from sage_vllm_daily.topics.pdf import render_pdf

    return render_pdf(report, output)


def create_app(
    *,
    data_dir,
    token,
    generation_config=GENERATION_CONFIG,
    query=None,
    pdf_renderer=None,
    clock=time,
    max_active=10,
    minimum_free_bytes=256 * 1024 * 1024,
    execution_config=None,
):
    if execution_config is None:
        execution_config = ResearchExecutionConfig.from_env()
    if not isinstance(execution_config, ResearchExecutionConfig):
        raise ValueError("invalid research execution configuration")
    if execution_config.stage_policy:
        from sage_vllm_daily.agents.harness import LLMClient

        execution_config.upstream_policy(LLMClient)
    if (
        not isinstance(token, str)
        or len(token) < 32
        or not token.isascii()
        or any(c.isspace() for c in token)
    ):
        raise ValueError("private server credential required")
    if not isinstance(generation_config, str) or not 1 <= len(generation_config) <= 128:
        raise ValueError("generation configuration identity required")
    if type(max_active) is not int or not 1 <= max_active <= 10000:
        raise ValueError("invalid execution capacity")
    directory = Path(data_dir)
    if not directory.is_absolute() or any(p.is_symlink() for p in [directory, *directory.parents]):
        raise ValueError("explicit regular absolute execution directory required")

    InstanceLock, ResearchWorker = producer_classes()

    @asynccontextmanager
    async def lifespan(application):
        with InstanceLock(directory):
            store = EngineStore(
                directory,
                generation_config=generation_config,
                max_active=max_active,
                clock=clock,
            )
            store.recover_interrupted()
            journal = BudgetJournal(store)
            journal.recover_interrupted()
            budget_origin = os.environ.get("ENGINE_SITE_BUDGET_ORIGIN", "http://127.0.0.1:8767")
            callbacks = BudgetClient(budget_origin, token)
            stopping = asyncio.Event()

            def budgeted_query(text, *, days, progress):
                def checkpoint(stage):
                    if worker.stopping.is_set():
                        raise ExecutionCancelled()
                    progress(stage)

                return _query(
                    text,
                    days=days,
                    progress=checkpoint,
                    journal=journal,
                    execution_id=store.execution_context.identity,
                    budget_origin=budget_origin,
                    budget_token=token,
                    execution_config=execution_config,
                )

            async def reconcile_budget():
                while True:
                    try:
                        await asyncio.to_thread(callbacks.replay, journal)
                    except Exception as exc:
                        LOG.error("Budget reconciliation deferred (%s)", type(exc).__name__)
                    if stopping.is_set():
                        return
                    try:
                        await asyncio.wait_for(stopping.wait(), timeout=5)
                    except TimeoutError:
                        continue

            worker = ResearchWorker(
                store,
                query or budgeted_query,
                pdf_renderer or _pdf,
                model_identity=lambda: {"generationConfig": generation_config},
            )
            application.state.engine_store = store
            application.state.engine_worker = worker
            recovery = asyncio.create_task(reconcile_budget())
            worker.start()
            try:
                yield
            finally:
                await asyncio.to_thread(worker.stop)
                application.state.engine_worker = None
                stopping.set()
                await recovery
                callbacks.close()

    app = FastAPI(
        title="Internal research engine",
        version="1",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    @app.exception_handler(EngineError)
    async def engine_error(request, exc):
        return reject(exc.status, exc.code)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return reject(422, "invalid_execution")

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return reject(
            exc.status_code,
            "not_found" if exc.status_code == 404 else "request_rejected",
        )

    async def payload(request):
        try:
            return await request.json()
        except (ValueError, UnicodeError):
            raise EngineError("invalid_execution", 422) from None

    async def digest_body(request):
        value = await payload(request)
        if (
            not isinstance(value, dict)
            or set(value) != {"requestDigest"}
            or not isinstance(value["requestDigest"], str)
        ):
            raise EngineError("invalid_execution", 422)
        return value["requestDigest"]

    @app.get("/healthz")
    def health():
        return {"status": "ok", "service": "internal-research-engine"}

    @app.get("/readyz")
    def ready():
        worker = getattr(app.state, "engine_worker", None)
        if (
            not worker
            or not worker.ready()
            or shutil.disk_usage(directory).free < minimum_free_bytes
        ):
            return reject(503, "engine_unavailable")
        return {
            "status": "ready",
            "protocolVersion": 1,
            "generationConfig": generation_config,
        }

    @app.put("/internal/v1/executions/{identity}")
    async def submit(identity, request: Request):
        if (
            not app.state.engine_worker.ready()
            or shutil.disk_usage(directory).free < minimum_free_bytes
        ):
            return reject(503, "engine_unavailable")
        status, new = app.state.engine_store.accept(identity, await payload(request))
        app.state.engine_worker.notify()
        return JSONResponse(status, status_code=202 if new else 200)

    @app.get("/internal/v1/executions/{identity}")
    def status(identity):
        return app.state.engine_store.get(identity)

    @app.get("/internal/v1/executions/{identity}/artifacts/{fmt}")
    def artifact(identity, fmt):
        data, meta = app.state.engine_store.artifact(identity, fmt)
        return Response(
            data,
            media_type=None,
            headers={
                "Content-Type": meta["contentType"],
                "Content-Length": str(meta["bytes"]),
                "ETag": '"' + meta["sha256"] + '"',
                "X-Artifact-Version": str(meta["version"]),
            },
        )

    @app.post("/internal/v1/executions/{identity}/cancel")
    async def cancel(identity, request: Request):
        return app.state.engine_store.cancel(identity, await digest_body(request))

    @app.post("/internal/v1/executions/{identity}/ack")
    async def acknowledge(identity, request: Request):
        return app.state.engine_store.acknowledge(identity, await digest_body(request))

    app.add_middleware(ServerBoundary, token=token)
    return app
