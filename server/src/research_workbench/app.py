"""The private workbench entry. Legacy anonymous routes are never mounted."""

import asyncio
import inspect
import logging
import math
import os
import shutil
import sqlite3
import stat
import threading
from contextlib import asynccontextmanager, closing, suppress
from datetime import datetime
from time import monotonic, time
from uuid import uuid4

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException

from .admin import audit_page, with_member_logins
from .agent_runtime.workers import (
    ColdRetentionScheduler,
    NotesPullSupervisor,
    NotesPullSyncProtocol,
    UnstartedTurnReconciler,
    build_notes_pull_runner,
    build_notes_secret_resolver,
    default_quota_seeder,
    lifecycle_call,
    optional_attribute,
    safe_health,
    seed_default_quotas,
    writer_metrics_snapshot,
)
from .agent_storage.control_schema import ControlSchemaError
from .archive_backup import RECOVERY_GENERATION_BLOCK
from .archive_contract import (
    ARCHIVE_MIGRATION_PENDING,
    private_artifact_root,
    require_archive_schema,
)
from .assistant_chat import chat_router
from .config import WorkbenchConfig, authentication_config
from .feedback_api import build_feedback_router
from .feedback_store import FeedbackStore
from .public_content_source import PublicSourceResolver
from .report_release import LiveReportsManager
from .runtime import InstanceLock
from .security import RequestBoundary, StaticCacheToken, error_response
from .site_budget import SiteBudget
from .site_budget_api import SiteBudgetBoundary
from .web import WorkbenchStaticFiles

LOG = logging.getLogger(__name__)


class _BoundaryFastAPI(FastAPI):
    def __init__(self, *, boundary_config, static_token, **kwargs):
        super().__init__(**kwargs)
        self._boundary_config = boundary_config
        self._static_token = static_token

    def build_middleware_stack(self):
        # ServerErrorMiddleware must send its 500 through the same final boundary.
        return SiteBudgetBoundary(
            RequestBoundary(
                super().build_middleware_stack(),
                config=self._boundary_config,
                static_token=self._static_token,
            ),
            owner=self,
            config=self._boundary_config,
        )


async def _live_reports_loop(manager, interval):
    while True:
        await asyncio.sleep(interval)
        if manager.needs_reload():
            await asyncio.to_thread(manager.reload_if_changed)


def _prepare_directory(config):
    if (config.data_dir / ARCHIVE_MIGRATION_PENDING).exists():
        raise ValueError("offline archive candidate validation has not completed")
    previous_version = require_archive_schema(config.database, website=True)
    if previous_version == 3 and not config.artifact_root.exists():
        with closing(sqlite3.connect(config.database.as_uri() + "?mode=ro", uri=True)) as current:
            if current.execute("SELECT 1 FROM wb_research_artifacts LIMIT 1").fetchone():
                raise ValueError("private report files are missing; complete recovery is required")
    config.data_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    if stat.S_IMODE(config.data_dir.stat().st_mode) & 0o077:
        raise ValueError("workbench data directory must be private (mode 0700)")
    if (config.data_dir / "research.sqlite3").exists():
        raise ValueError("legacy research data must be archived separately")
    if (config.data_dir / "restore-pending.json").exists():
        raise ValueError("offline restore checks have not completed")
    private_artifact_root(config.artifact_root, create=True)
    config.revocation_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    if stat.S_IMODE(config.revocation_dir.stat().st_mode) & 0o077:
        raise ValueError("revocation directory must be private (mode 0700)")
    if (config.data_dir / ".workbench-initialized").exists() and not config.database.is_file():
        raise ValueError("initialized persistent database is missing; restore review is required")
    if config.database.is_symlink():
        raise ValueError("workbench database must not be a symlink")
    with closing(sqlite3.connect(config.database)) as connection, connection:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if any(not name.startswith(("wb_", "sqlite_")) for name in tables):
            raise ValueError("legacy or unknown tables cannot be adopted")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS wb_runtime_meta (key TEXT PRIMARY KEY, value TEXT)"
        )
        for key, value in (
            ("audience", "private-workbench"),
            ("version", "1"),
            ("origin", config.origin),
        ):
            row = connection.execute(
                "SELECT value FROM wb_runtime_meta WHERE key=?", (key,)
            ).fetchone()
            if row is not None and row[0] != value:
                raise ValueError("workbench data directory belongs to another deployment")
            connection.execute("INSERT OR IGNORE INTO wb_runtime_meta VALUES (?, ?)", (key, value))
    config.database.chmod(0o600)
    journal = config.revocation_dir / "research-deletions.jsonl"
    descriptor = os.open(
        journal, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600
    )
    os.close(descriptor)


def _services(config, auth_config, github, engine_client, dispatcher_factory, clock):
    from .auth import AuthService, AuthStore, require_admin, require_member
    from .research import RemoteDispatcher, ResearchConfig, ResearchService, ResearchStore
    from .research.artifact_client import EngineClient

    class AdminDisplayResearchStore(ResearchStore):
        # The research module still owns authorization, ordering, timing and accounting.
        def admin_queue(self, user, *, limit=20, offset=0):
            payload = super().admin_queue(user, limit=limit, offset=offset)
            return with_member_logins(config.database, payload, "jobs")

        def admin_usage(self, user, *, day=None):
            payload = super().admin_usage(user, day=day)
            return with_member_logins(config.database, payload, "usage")

    auth_store = AuthStore(
        config.database, clock=clock, agent_quota_defaults=config.agent.quota_defaults()
    )
    auth = AuthService(auth_config, auth_store, github=github)
    auth.initialize()
    research = AdminDisplayResearchStore(
        config.database,
        member_resolver=auth_store.require_active_member,
        config=ResearchConfig(
            strict_artifact_verification=config.research_strict_artifact_verification,
            report_retention_seconds=config.report_days * 86400,
            artifact_root=config.artifact_root,
            study_retention_seconds=config.study_days * 86400,
            max_active_jobs=config.global_active_limit,
            deletion_journal=config.revocation_dir / "research-deletions.jsonl",
            audit_retention_seconds=config.audit_days * 86400,
        ),
        clock=clock,
    )
    research.site_budget = SiteBudget(auth_store, config.site_budget, clock=clock)
    require_archive_schema(config.database, website=True)
    research.prune()
    research.process_artifact_operations(limit=20)
    client = engine_client if engine_client is not None else EngineClient(config.engine)
    factory = dispatcher_factory or RemoteDispatcher
    worker = factory(research, client, clock=clock)
    service = ResearchService(
        research,
        member_dependency=require_member,
        admin_dependency=require_admin,
        worker=worker,
        model_identity=lambda: {"generationConfig": config.engine.generation_config}
        if config.engine
        else {"unconfigured": True},
    )
    return auth, research, worker, service


def _maintenance(config, store, clock):
    store.prune()
    store.process_artifact_operations(limit=20)
    now = clock()
    retention = config.audit_days * 86400
    with closing(sqlite3.connect(config.database)) as connection, connection:
        for table in ("wb_auth_oauth", "wb_auth_invitations", "wb_auth_notices"):
            connection.execute(f"DELETE FROM {table} WHERE expires_at<=?", (now,))
        connection.execute("DELETE FROM wb_auth_audit WHERE created_at<=?", (now - retention,))
        connection.execute(
            "DELETE FROM wb_auth_sessions WHERE expires_at<=? OR (revoked_at IS NOT NULL AND revoked_at<=?)",
            (now - retention, now - retention),
        )


async def _maintenance_loop(application, config, store, clock):
    while True:
        await asyncio.sleep(300)
        try:
            await asyncio.to_thread(_maintenance, config, store, clock)
            application.state.maintenance_failed = False
        except Exception as exc:
            application.state.maintenance_failed = True
            LOG.error("Workbench maintenance failed (%s)", type(exc).__name__)


async def _agent_outbox_loop(config, worker, interval):
    def tick():
        if not (config.data_dir / RECOVERY_GENERATION_BLOCK).exists():
            worker.enqueue_expired_reports()
            worker.run_once()

    worker.set_running(True)
    try:
        while True:
            # Cancelling to_thread alone leaves its SQLite work running. Drain the
            # bounded batch before lifespan closes the owner-private connection pool.
            task = asyncio.create_task(asyncio.to_thread(tick))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                try:
                    await task
                except Exception as exc:
                    LOG.error(
                        "Agent outbox failed (%s)",
                        type(exc).__name__,
                        extra={"error_code": exc.code}
                        if isinstance(exc, ControlSchemaError)
                        else {},
                    )
                raise
            except Exception as exc:
                worker.record_failure()
                LOG.error(
                    "Agent outbox failed (%s)",
                    type(exc).__name__,
                    extra={"error_code": exc.code} if isinstance(exc, ControlSchemaError) else {},
                )
            await asyncio.sleep(interval)
    finally:
        worker.set_running(False)


def _generation_storage_ready(config):
    try:
        return all(
            shutil.disk_usage(path).free >= config.minimum_free_bytes
            for path in (config.data_dir, config.artifact_root)
        )
    except OSError:
        return False


def create_app(
    *,
    config=None,
    auth_config=None,
    github=None,
    engine_client=None,
    dispatcher_factory=None,
    clock=time,
    live_reports_poll_interval=1.0,
    agent_systemone_client=None,
    agent_answer_generator=None,
    agent_skill_registry=None,
    agent_skill_stage_executor=None,
    integration_secret_resolver=None,
    agent_heartbeat_seconds=None,
    agent_disconnect_grace_seconds=None,
    agent_outbox_poll_interval=None,
    notes_pull_sync_runner: NotesPullSyncProtocol | None = None,
    agent_cold_retention_interval_seconds=None,
    agent_tree_cache=None,
):
    """Constructor injection is for controlled tests; no fake-identity environment mode exists."""
    from .auth import AuthSecurityMiddleware, require_admin
    from .auth.service import require_agent_member

    config = config or WorkbenchConfig.from_env()
    auth_config = auth_config or authentication_config(config)
    if agent_heartbeat_seconds is None:
        agent_heartbeat_seconds = config.agent.heartbeat_seconds
    if agent_disconnect_grace_seconds is None:
        agent_disconnect_grace_seconds = config.agent.disconnect_grace_seconds
    if agent_outbox_poll_interval is None:
        agent_outbox_poll_interval = config.agent.outbox_poll_interval_seconds
    if not auth_config.configured or auth_config.workbench_origin != config.origin:
        raise ValueError(
            "auth must use the configured workbench origin and real session implementation"
        )
    if live_reports_poll_interval <= 0:
        raise ValueError("live reports polling interval must be positive")
    if (
        type(agent_outbox_poll_interval) not in (int, float)
        or not math.isfinite(agent_outbox_poll_interval)
        or agent_outbox_poll_interval <= 0
    ):
        raise ValueError("agent outbox polling interval must be positive and finite")
    static_token = StaticCacheToken()
    live_reports = None
    static = (
        WorkbenchStaticFiles(config.web_dir, cache_token=static_token)
        if config.web_dir is not None
        else None
    )

    def generation_ready():
        worker = getattr(application.state, "research_worker", None)
        return (
            not config.maintenance
            and not (config.data_dir / RECOVERY_GENERATION_BLOCK).exists()
            and not getattr(application.state, "maintenance_failed", False)
            and worker is not None
            and worker.ready()
            and _generation_storage_ready(config)
        )

    @asynccontextmanager
    async def lifespan(application):
        nonlocal live_reports
        with InstanceLock(config.data_dir):
            _prepare_directory(config)
            auth, store, worker, research = _services(
                config,
                auth_config,
                github,
                engine_client,
                dispatcher_factory,
                clock,
            )
            descriptor = os.open(
                config.data_dir / ".workbench-initialized",
                os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            os.close(descriptor)
            application.state.site_budget = store.site_budget
            application.state.workbench_auth = auth
            application.state.research_store = store
            application.state.research_worker = worker
            # A repeated controlled lifespan must not accumulate stale feature routes.
            application.router.routes = list(base_routes)
            application.include_router(auth.router)
            application.include_router(research.router)
            kb_store = runtime_router = outbox_task = maintenance_task = reports_task = None
            cold_scheduler = pull_runner = unstarted_reconciler = feedback_scheduler = None
            local_files_task = local_files_worker = None
            owned_clients = []
            application.state.v4 = False
            application.state.feedback_scheduler = None
            application.state.notes_pull_sync_runner = None
            application.state.agent_cold_retention = None
            application.state.agent_outbox_task = None
            application.state.agent_unstarted_reconciler = None
            application.state.skill_runs = None
            try:
                # The archive gate above verifies both legacy and workspace v4.
                # Detection itself is read-only; startup never upgrades a v3 DB.
                with closing(
                    sqlite3.connect(config.database.as_uri() + "?mode=ro", uri=True)
                ) as connection:
                    v4 = connection.execute(
                        "SELECT value FROM wb_runtime_meta WHERE key='workbench_schema_version'"
                    ).fetchone() == ("4",)
                application.state.v4 = v4
                if v4 and config.agent.enabled:
                    from .agent_notes import build_agent_notes_router
                    from .agent_runtime import build_agent_runtime_router
                    from .agent_runtime.public_daily import PublishedDailySearch
                    from .agent_runtime.sse import configure_lifecycle_logging
                    from .agent_skills import (
                        AgentOutboxWorker,
                        ResearchSkillBridge,
                        build_agent_skills_router,
                    )
                    from .agent_storage import ControlPlaneStore, UserKBStore

                    configure_lifecycle_logging()
                    control_options, kb_options = dict(clock=clock), dict(clock=clock)
                    for store_type, options in (
                        (ControlPlaneStore, control_options),
                        (UserKBStore, kb_options),
                    ):
                        parameters = inspect.signature(store_type).parameters
                        if "revocation_dir" in parameters or any(
                            item.kind == item.VAR_KEYWORD for item in parameters.values()
                        ):
                            options["revocation_dir"] = config.revocation_dir
                    control_store = ControlPlaneStore(config.database, **control_options)
                    control_store.site_budget = application.state.site_budget
                    kb_store = UserKBStore(config.data_dir, **kb_options)
                    if (
                        config.agent.seed_default_quotas
                        and not (config.data_dir / RECOVERY_GENERATION_BLOCK).exists()
                    ):
                        seed_default_agent_quotas = default_quota_seeder()
                        if seed_default_agent_quotas is not None:
                            seed_default_agent_quotas(
                                config.database, config.agent.quota_defaults(), clock=clock
                            )
                        else:
                            seed_default_quotas(
                                control_store, defaults=config.agent.quota_defaults(), clock=clock
                            )
                    decision_client = agent_systemone_client
                    answer_generator = agent_answer_generator
                    if decision_client is None and config.systemone.configured:
                        from .retrieval.systemone_client import AsyncSystemOneDecisionClient

                        decision_client = AsyncSystemOneDecisionClient(
                            config.systemone.api_key.value, config=config.systemone.client_config()
                        )
                        owned_clients.append(decision_client)
                    if answer_generator is None and config.answer_llm.configured:
                        from .agent_runtime.answer_llm import (
                            OpenAICompatibleAnswerLLMClient,
                            build_answer_generator,
                        )

                        answer_client = OpenAICompatibleAnswerLLMClient(config.answer_llm)
                        owned_clients.append(answer_client)
                        answer_generator = build_answer_generator(answer_client)
                    resolver = integration_secret_resolver
                    if resolver is None and config.notes.configured:
                        resolver = build_notes_secret_resolver(config.notes)
                    from .retrieval.tree_cache import KBTreeCache

                    tree_cache = (
                        agent_tree_cache
                        if agent_tree_cache is not None
                        else KBTreeCache(
                            max_bytes=config.agent.tree_cache_max_bytes,
                            max_entries=config.agent.tree_cache_max_entries,
                        )
                    )
                    application.state.agent_tree_cache = tree_cache
                    shared = dict(
                        member_dependency=require_agent_member,
                        control_store=control_store,
                        kb_store=kb_store,
                        research_store=store,
                        auth_config=auth_config,
                        clock=clock,
                    )
                    skills_router = build_agent_skills_router(
                        **shared, readiness_check=generation_ready
                    )
                    # Bridges are stateless: both use the same canonical private
                    # drafts. Runtime keyword arguments and callId match directly.
                    skills_bridge = ResearchSkillBridge(control_store, kb_store, store, clock=clock)
                    from .agent_runtime.memory_extraction import create_client

                    memory_client = create_client(config.answer_llm, config.memory_extraction)
                    if memory_client is not None:
                        owned_clients.append(memory_client)
                    runtime_router = build_agent_runtime_router(
                        **shared,
                        systemone_client=decision_client,
                        answer_generator=answer_generator,
                        memory_config=config.memory_extraction,
                        memory_client=memory_client,
                        tree_cache=tree_cache,
                        public_daily_provider=PublishedDailySearch(static)
                        if static is not None
                        else None,
                        skill_registry=agent_skill_registry,
                        research_draft_creator=skills_bridge.create_draft,
                        heartbeat_seconds=agent_heartbeat_seconds,
                        disconnect_grace_seconds=agent_disconnect_grace_seconds,
                    )
                    runtime_router.service.revocation_dir = config.revocation_dir
                    notes_router = build_agent_notes_router(
                        **shared, integration_secret_resolver=resolver
                    )
                    notes_router.service.public_source_resolver = PublicSourceResolver(
                        static, live_manager=lambda: live_reports
                    )
                    runtime_router.service.public_source_resolver = (
                        notes_router.service.public_source_resolver
                    )
                    runtime_router.service.feedback_store = FeedbackStore(
                        config.data_dir, config.revocation_dir
                    )
                    from dataclasses import replace

                    from .agent_runtime.answer_llm import OpenAICompatibleAnswerLLMClient
                    from .feedback_ai import FeedbackAI

                    feedback_client = None
                    if config.answer_llm.configured:
                        feedback_client = OpenAICompatibleAnswerLLMClient(
                            replace(config.answer_llm, max_tokens=4096)
                        )
                        owned_clients.append(feedback_client)
                    feedback_ai = FeedbackAI(
                        runtime_router.service.feedback_store,
                        notes_router.service.public_source_resolver,
                        feedback_client,
                        application.state.site_budget,
                    )
                    from .feedback_scheduler import FeedbackScheduler

                    feedback_scheduler = FeedbackScheduler(
                        config,
                        feedback_ai,
                        runtime_router.service,
                        auth.config,
                        clock=clock,
                        blocked=lambda: getattr(application.state, "maintenance_failed", False),
                    )
                    application.state.feedback_scheduler = feedback_scheduler
                    feedback_scheduler.start()
                    feedback_router = build_feedback_router(
                        runtime_router.service.feedback_store,
                        notes_router.service.public_source_resolver,
                        config.feedback_reviewer_ids,
                        ai=feedback_ai,
                    )
                    from .local_files.api import build_local_files_router
                    from .local_files.worker import LocalFileWorker

                    local_files_router = build_local_files_router(
                        runtime_router=runtime_router,
                        member_dependency=require_agent_member,
                        control_store=control_store,
                        kb_store=kb_store,
                        clock=clock,
                        tree_cache=tree_cache,
                    )
                    local_files_worker = LocalFileWorker(
                        local_files_router.service,
                        concurrency=config.local_files.concurrency,
                        timeout=config.local_files.timeout_seconds,
                        options=config.local_files.parser_options(),
                    )
                    local_files_worker.maintenance = config.maintenance
                    application.state.local_files_service = local_files_router.service
                    application.state.local_files_worker = local_files_worker
                    application.include_router(local_files_router)
                    from .project_evidence import build_project_evidence_router

                    application.include_router(
                        build_project_evidence_router(
                            runtime_router=runtime_router,
                            member_dependency=require_agent_member,
                            research_store=store,
                            public_resolver=notes_router.service.public_source_resolver,
                            clock=clock,
                        )
                    )
                    from .project_judgments import build_project_judgments_router

                    application.include_router(
                        build_project_judgments_router(
                            runtime_router=runtime_router,
                            member_dependency=require_agent_member,
                            research_store=store,
                            public_resolver=notes_router.service.public_source_resolver,
                            clock=clock,
                        )
                    )
                    from .agent_skills.material_manifest_api import build_material_manifest_router

                    application.include_router(
                        build_material_manifest_router(
                            runtime_router=runtime_router,
                            member_dependency=require_agent_member,
                            research_store=store,
                            public_resolver=notes_router.service.public_source_resolver,
                            clock=clock,
                        )
                    )
                    from .agent_skills.skill_run_api import build_skill_run_router

                    skill_runs_router = build_skill_run_router(
                        runtime_router=runtime_router,
                        member_dependency=require_agent_member,
                        research_store=store,
                        public_resolver=notes_router.service.public_source_resolver,
                        clock=clock,
                        executor=None
                        if agent_skill_stage_executor is False
                        else agent_skill_stage_executor,
                    )
                    if agent_skill_stage_executor is None and config.answer_llm.configured:
                        from .agent_skills.nature_skill_executor import NatureSkillExecutor

                        skill_runs_router.runner.executor = NatureSkillExecutor(
                            skill_runs_router.service, config.answer_llm
                        )
                    application.state.skill_runs = skill_runs_router
                    application.include_router(skill_runs_router)
                    await asyncio.to_thread(local_files_worker.recover, startup=True)
                    local_files_task = asyncio.create_task(local_files_worker.loop())
                    outbox = AgentOutboxWorker(
                        control_store,
                        kb_store,
                        store,
                        clock=clock,
                        max_retries=config.agent.outbox_max_retries,
                    )
                    application.state.control_store = control_store
                    application.state.user_kb_store = kb_store
                    application.state.agent_runtime = runtime_router.service
                    application.state.agent_skills = skills_bridge
                    application.state.agent_outbox_worker = outbox
                    for router in (skills_router, runtime_router, notes_router, feedback_router):
                        application.include_router(router)
                    outbox_task = asyncio.create_task(
                        _agent_outbox_loop(config, outbox, agent_outbox_poll_interval)
                    )
                    application.state.agent_outbox_task = outbox_task
                    unstarted_reconciler = UnstartedTurnReconciler(runtime_router.service.ledger)
                    application.state.agent_unstarted_reconciler = unstarted_reconciler
                    unstarted_reconciler.start()
                    cold_scheduler = ColdRetentionScheduler(
                        config,
                        kb_store,
                        clock=clock,
                        interval_seconds=agent_cold_retention_interval_seconds,
                    )
                    application.state.agent_cold_retention = cold_scheduler
                    cold_scheduler.start()
                    pull_runner = notes_pull_sync_runner
                    if pull_runner is None and config.notes.pull_enabled:
                        pull_runner = build_notes_pull_runner(
                            config.notes,
                            control_store,
                            kb_store,
                            resolver,
                            notes_service=getattr(notes_router, "service", None),
                            clock=clock,
                        )
                    if pull_runner is not None:
                        pull_runner = NotesPullSupervisor(pull_runner, config, clock=clock)
                        application.state.notes_pull_sync_runner = pull_runner
                        await lifecycle_call(pull_runner, "start")
                if config.feedback_cycle.enabled and feedback_scheduler is None:
                    raise ValueError("Feedback automation requires an initialized v4 agent backend")
                if static is not None:
                    application.mount("/", static, name="workbench-static")
                _maintenance(config, store, clock)
                application.state.maintenance_failed = False
                if not (config.data_dir / RECOVERY_GENERATION_BLOCK).exists():
                    worker.start()
                maintenance_task = asyncio.create_task(
                    _maintenance_loop(application, config, store, clock)
                )
                if config.reports_dir is not None:
                    live_reports = LiveReportsManager(config.reports_dir)
                    if static is not None:
                        static.live_reports = live_reports
                    await asyncio.to_thread(live_reports.reload_if_changed)
                    reports_task = asyncio.create_task(
                        _live_reports_loop(live_reports, live_reports_poll_interval)
                    )
                yield
            finally:
                if feedback_scheduler is not None:
                    await feedback_scheduler.stop()
                if local_files_worker is not None:
                    local_files_worker.stop()
                if local_files_task is not None:
                    local_files_task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await local_files_task
                if reports_task is not None:
                    reports_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await reports_task
                if live_reports is not None:
                    await asyncio.to_thread(live_reports.close)
                if pull_runner is not None:
                    try:
                        await lifecycle_call(pull_runner, "stop")
                    except Exception:
                        LOG.error("notes_pull_failed")
                if cold_scheduler is not None:
                    try:
                        await cold_scheduler.stop()
                    except Exception:
                        LOG.error("cold_retention_failed")
                if unstarted_reconciler is not None:
                    try:
                        await unstarted_reconciler.stop()
                    except Exception:
                        LOG.error("unstarted_reconciliation_failed")
                for task in (maintenance_task, outbox_task):
                    if task is not None:
                        task.cancel()
                        with suppress(asyncio.CancelledError, Exception):
                            await task
                if runtime_router is not None:
                    try:
                        await runtime_router.service.aclose()
                    except Exception:
                        LOG.error("agent_worker_failed")
                cache = getattr(application.state, "agent_tree_cache", None)
                if cache is not None:
                    cache.close()
                for client in reversed(owned_clients):
                    try:
                        await client.aclose()
                    except Exception:
                        LOG.error("agent_worker_failed")
                if kb_store is not None:
                    await asyncio.to_thread(kb_store.pool.close_all)
                await asyncio.to_thread(worker.stop)
                application.state.workbench_auth = None
                application.state.research_worker = None
                application.state.research_store = None
                for name in (
                    "local_files_service",
                    "local_files_worker",
                    "control_store",
                    "user_kb_store",
                    "agent_runtime",
                    "agent_skills",
                    "skill_runs",
                    "agent_outbox_worker",
                    "agent_outbox_task",
                    "agent_cold_retention",
                    "agent_unstarted_reconciler",
                    "feedback_scheduler",
                    "notes_pull_sync_runner",
                    "agent_tree_cache",
                ):
                    setattr(application.state, name, None)

    application = _BoundaryFastAPI(
        boundary_config=config,
        static_token=static_token,
        title="Private research workbench",
        version="4.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    application.state.workbench_config = config
    if config.chat_socket is not None:
        application.include_router(chat_router(config.chat_socket))

    def notes_path(path):
        return path.rstrip("/") == "/notes/export" or any(
            path.rstrip("/") == prefix or path.startswith(prefix + "/")
            for prefix in ("/api/notes", "/api/integrations/notes")
        )

    def notes_error(status, code, message, headers=None):
        return JSONResponse(
            {"error": {"code": code, "message": message, "requestId": str(uuid4())}},
            status_code=status,
            headers=headers,
        )

    @application.exception_handler(HTTPException)
    async def safe_http_error(request: Request, exc):
        detail = exc.detail
        if notes_path(request.url.path) and getattr(application.state, "control_store", None):
            from .agent_notes.validation import MESSAGES

            code = detail.get("code") if isinstance(detail, dict) else None
            if code not in MESSAGES:
                code = {404: "not_found", 422: "validation_failed"}.get(
                    exc.status_code, "invalid_request"
                )
            return notes_error(exc.status_code, code, MESSAGES[code], exc.headers)
        if (
            isinstance(detail, dict)
            and isinstance(detail.get("code"), str)
            and isinstance(detail.get("message"), str)
        ):
            return JSONResponse(
                {"detail": detail}, status_code=exc.status_code, headers=exc.headers
            )
        if exc.status_code == 404:
            return error_response(404, "not_found", "内容不存在、已到期或当前账号无法访问。")
        return error_response(
            exc.status_code, "request_rejected", "请求未完成，请检查输入或重新登录。"
        )

    @application.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, exc):
        # Pydantic error details can contain the original private input.
        if notes_path(request.url.path) and getattr(application.state, "control_store", None):
            return notes_error(422, "validation_failed", "输入内容无效，请检查后重试。")
        return error_response(422, "invalid_input", "输入内容无效，请检查后重试。")

    @application.get("/healthz")
    async def health():
        result = {"status": "ok", "service": "private-research-workbench"}
        if live_reports is not None:
            result["liveReports"] = live_reports.summary()
        return result

    def worker_health():
        outbox = getattr(application.state, "agent_outbox_worker", None)
        cold = getattr(application.state, "agent_cold_retention", None)
        pull = getattr(application.state, "notes_pull_sync_runner", None)
        unstarted = getattr(application.state, "agent_unstarted_reconciler", None)
        feedback = getattr(application.state, "feedback_scheduler", None)
        workers = {
            "unstartedTurns": safe_health(unstarted.health())
            if unstarted
            else dict(enabled=False, running=False),
            "feedbackAI": safe_health(feedback.health())
            if feedback
            else dict(enabled=config.feedback_cycle.enabled, running=False),
            "outbox": safe_health(outbox.health())
            if outbox
            else dict(enabled=False, running=False),
            "coldRetention": safe_health(cold.health())
            if cold
            else dict(enabled=False, running=False),
            "notesPullSync": dict(
                enabled=bool(
                    config.agent.enabled and config.notes.pull_enabled or pull is not None
                ),
                running=False,
            ),
        }
        if pull is not None:
            try:
                workers["notesPullSync"].update(safe_health(pull.health()))
            except Exception:
                workers["notesPullSync"]["last_error_code"] = "internal_error"
        elif workers["notesPullSync"]["enabled"]:
            workers["notesPullSync"]["last_error_code"] = "unavailable"
        task = getattr(application.state, "agent_outbox_task", None)
        if task is not None:
            workers["outbox"]["enabled"] = True
            workers["outbox"]["running"] = not task.done()
            if task.done():
                workers["outbox"]["last_error_code"] = "worker_stopped"
        return workers

    @application.get("/api/admin/workers/health")
    def workers_health(user=Depends(require_admin)):
        cache = getattr(application.state, "agent_tree_cache", None)
        return JSONResponse(
            dict(
                v4=bool(getattr(application.state, "v4", False)),
                workers=worker_health(),
                retrievalCache=cache.stats() if cache else {"available": False},
                sqliteWriter=writer_metrics_snapshot(),
            ),
            headers={"Cache-Control": "no-store"},
        )

    control_ready_lock = threading.Lock()
    last_control_ready = None

    def control_readiness():
        nonlocal last_control_ready
        identity = None
        try:
            info = config.database.stat(follow_symlinks=False)
            identity = (info.st_dev, info.st_ino)
            with closing(
                sqlite3.connect(config.database.as_uri() + "?mode=ro", uri=True, timeout=0.02)
            ) as connection:
                marker = connection.execute(
                    "SELECT value FROM wb_runtime_meta WHERE key='audience'"
                ).fetchone()
                if marker != ("private-workbench",):
                    raise sqlite3.OperationalError("invalid database role")
        except (sqlite3.Error, OSError) as exc:
            # Keep a verified service-role marker through the former one-second
            # busy window. Account/source authorization always reads fresh state.
            with control_ready_lock:
                if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) in {5, 6}:
                    return bool(
                        last_control_ready
                        and last_control_ready[0] == identity
                        and monotonic() - last_control_ready[1] < 1
                    )
                last_control_ready = None
            return False
        with control_ready_lock:
            last_control_ready = (identity, monotonic())
        return True

    @application.get("/readyz")
    async def ready():
        if not generation_ready() or not await asyncio.to_thread(control_readiness):
            return error_response(503, "not_ready", "研究服务暂不可接收新的生成。")
        result = {"status": "ready", "service": "private-research-workbench"}
        if getattr(application.state, "v4", False):
            recovery_ready = optional_attribute(
                "research_workbench.agent_storage.revocation_log",
                "recovery_ready",
                legacy_modules=("research_workbench.agent_storage",),
            )
            if recovery_ready is not None:
                status = await asyncio.to_thread(
                    recovery_ready,
                    config.data_dir,
                    revocation_dir=config.revocation_dir,
                    artifact_root=config.artifact_root,
                )
                if not status["ready"]:
                    return error_response(503, "not_ready", "研究服务暂不可接收新的生成。")
            result["workers"] = await asyncio.to_thread(worker_health)
            if any(
                value.get("enabled") and not value.get("running")
                for value in result["workers"].values()
            ):
                result["status"] = "degraded"
                return JSONResponse(result, status_code=503, headers={"Cache-Control": "no-store"})
        return result

    async def generation_readiness(request):
        path = request.url.path.rstrip("/")
        v4 = getattr(application.state, "control_store", None) is not None
        if (
            v4
            and (config.data_dir / RECOVERY_GENERATION_BLOCK).exists()
            and request.method not in {"GET", "HEAD", "OPTIONS"}
            and notes_path(path)
        ):
            return notes_error(503, "storage_unavailable", "研究服务暂不可修改，请稍后重试。")
        if (config.data_dir / RECOVERY_GENERATION_BLOCK).exists() and (
            (
                request.method not in {"GET", "HEAD", "OPTIONS"}
                and (
                    path.startswith(("/api/research/", "/api/admin/"))
                    or (v4 and path.startswith(("/api/agent/", "/api/feedback/")))
                )
            )
            or (
                v4
                and request.method == "GET"
                and path.startswith("/api/agent/turns/")
                and path.endswith("/events")
            )
        ):
            return error_response(503, "not_ready", "研究服务暂不可修改，请稍后重试。")
        generation = (
            request.method == "POST"
            and path.startswith(("/api/research/studies/", "/api/research/conversations/"))
            and (path.endswith("/jobs") or path.endswith("/retry"))
        )
        if generation and not generation_ready():
            return error_response(503, "not_ready", "研究服务暂不可接收新的生成，请稍后重试。")
        return None

    @application.get("/api/admin/site-budget")
    def site_budget_summary(user=Depends(require_admin)):
        return application.state.site_budget.summary()

    class GenerationReadinessMiddleware:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                response = await generation_readiness(Request(scope))
                if response is not None:
                    return await response(scope, receive, send)
            await self.app(scope, receive, send)

    @application.get("/api/admin/audit")
    def audit(
        user=Depends(require_admin),
        limit: int = Query(default=50, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=1000000),
        action: str | None = Query(
            default=None, min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_.]*$"
        ),
        actor: str | None = Query(default=None, min_length=1, max_length=81),
        target: str | None = Query(default=None, min_length=1, max_length=81),
        result: str | None = Query(
            default=None, pattern=r"^(success|failed|denied|unchanged|unknown)$"
        ),
        from_time: datetime | None = Query(default=None, alias="from"),
        until_time: datetime | None = Query(default=None, alias="until"),
    ):
        dates = (from_time, until_time)
        if any(value is not None and value.utcoffset() is None for value in dates) or (
            from_time is not None and until_time is not None and from_time >= until_time
        ):
            return error_response(422, "invalid_filter", "请选择有效且先后正确的起止日期。")
        return audit_page(
            config.database,
            limit=limit,
            offset=offset,
            action=action,
            actor=actor,
            target=target,
            result=result,
            from_at=from_time.timestamp() if from_time is not None else None,
            until_at=until_time.timestamp() if until_time is not None else None,
        )

    @application.get("/research", include_in_schema=False)
    async def research_page():
        return RedirectResponse("/#/research", status_code=303)

    application.add_middleware(AuthSecurityMiddleware, config=auth_config)
    application.add_middleware(GenerationReadinessMiddleware)
    base_routes = list(application.router.routes)
    return application
