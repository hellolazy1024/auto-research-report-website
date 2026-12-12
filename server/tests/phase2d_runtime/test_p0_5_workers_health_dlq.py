"""Real v4 worker isolation, lifecycle drain, admin boundary and recovery fences."""

import asyncio
import importlib
import json
import sys
import time
from dataclasses import replace
from pathlib import Path
from threading import Event, get_ident
from types import ModuleType
from uuid import uuid4

import pytest

from research_workbench.agent_runtime import workers
from research_workbench.agent_runtime.workers import ColdRetentionScheduler, seed_default_quotas
from research_workbench.agent_skills import AgentOutboxWorker
from research_workbench.archive_backup import RECOVERY_GENERATION_BLOCK
from research_workbench.config import NotesConfig

# Share the existing real-store harnesses when this nested suite runs alone.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
matrix = importlib.import_module("test_phase2b_fault_matrix_e2e")

OWNER, OTHER, ADMIN = matrix.OWNER, matrix.OTHER, matrix.ADMIN
env, templates, worlds = matrix.env, matrix.templates, matrix.worlds


def test_poison_event_quarantines_without_blocking_good_event(env, monkeypatch):
    poison_id, good_id = str(uuid4()), str(uuid4())
    poison = env.event(poison_id, "source_deleted", event_key=f"source_deleted:report:{poison_id}")
    good = env.event(good_id, "source_deleted", event_key=f"source_deleted:report:{good_id}")
    worker = AgentOutboxWorker(env.control, env.kb, env.research, clock=env.clock, max_retries=2)
    original = worker._prepare

    def prepare(event):
        if event["event_id"] == poison:
            raise RuntimeError("secret-poison-report-title")
        return original(event)

    monkeypatch.setattr(worker, "_prepare", prepare)
    result = worker.run_once()
    assert result["failed"] == 1 and result["acked"] == 1
    env.clock.value += 6
    result = worker.run_once()
    assert result["results"][0]["state"] == "quarantined"
    row = env.rows("SELECT * FROM wb_agent_outbox WHERE event_id=?", (poison,))[0]
    assert row["state"] == "done" and row["error_code"] == "quarantined:internal_error"
    assert row["attempts"] == 2
    env.clock.value += 99999
    assert worker.run_once()["claimed"] == 0
    assert (
        env.rows("SELECT state FROM wb_agent_outbox WHERE event_id=?", (good,))[0]["state"]
        == "done"
    )
    health = worker.health()
    assert health["quarantined_count"] == health["quarantined_total"] == 1
    assert health["retried_total"] == 1 and health["pending_count"] == 0
    assert "secret-poison" not in json.dumps(health)


def test_outbox_health_failure_and_recovery(env, monkeypatch):
    report = str(uuid4())
    event = env.event(report, "source_deleted", event_key=f"source_deleted:report:{report}")
    worker = AgentOutboxWorker(env.control, env.kb, env.research, clock=env.clock)
    original = env.control.claim_agent_outbox
    monkeypatch.setattr(
        env.control,
        "claim_agent_outbox",
        lambda **_: (_ for _ in ()).throw(RuntimeError("PRIVATE")),
    )
    with pytest.raises(RuntimeError):
        worker.run_once()
    assert worker.health()["consecutive_failures"] == 1
    monkeypatch.setattr(env.control, "claim_agent_outbox", original)
    worker.run_once()
    assert worker.health()["consecutive_failures"] == 0
    assert worker.health()["processed_total"] == 1
    assert (
        env.rows("SELECT state FROM wb_agent_outbox WHERE event_id=?", (event,))[0]["state"]
        == "done"
    )


def test_quota_seeding_is_idempotent_preserves_custom_limits(env):
    before = env.rows("SELECT * FROM wb_agent_meta WHERE owner_user_id=?", (OWNER,))[0]
    with env.control.transaction() as db:
        db.execute("DELETE FROM wb_agent_meta WHERE owner_user_id=?", (OTHER,))
    seed_default_quotas(env.control, clock=env.clock)
    assert env.rows("SELECT * FROM wb_agent_meta WHERE owner_user_id=?", (OWNER,))[0] == before
    seeded = env.rows("SELECT * FROM wb_agent_meta WHERE owner_user_id=?", (OTHER,))[0]
    assert tuple(
        seeded[key]
        for key in (
            "daily_turn_limit",
            "daily_token_limit",
            "daily_cost_nusd_limit",
            "execution_limit",
            "stream_limit",
            "burst_60s_limit",
        )
    ) == (100, 1000000, 5000000000, 1, 2, 30)
    seed_default_quotas(env.control, clock=env.clock)
    assert env.rows("SELECT * FROM wb_agent_meta WHERE owner_user_id=?", (OTHER,))[0] == seeded


def test_admin_worker_health_is_safe_and_member_denied(env):
    assert env.request("GET", "/api/admin/workers/health", owner=OWNER).status_code == 403
    response = env.request("GET", "/api/admin/workers/health", owner=ADMIN)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    health = response.json()
    assert health["v4"] is True
    assert set(health["workers"]) == {
        "outbox",
        "coldRetention",
        "notesPullSync",
        "unstartedTurns",
        "feedbackAI",
    }
    unstarted = health["workers"]["unstartedTurns"]
    assert unstarted["enabled"] and unstarted["running"]
    assert unstarted["interval_seconds"] == 15
    assert unstarted["pending_backlog"] == 0
    assert not health["workers"]["feedbackAI"]["enabled"]
    assert not health["workers"]["notesPullSync"]["enabled"]
    assert health["retrievalCache"]["max_bytes"] <= 512 * 1024 * 1024
    metrics = health["sqliteWriter"]
    assert set(metrics) == {
        "count",
        "busy_count",
        "busy_rate",
        "wait_ms_p50",
        "wait_ms_p95",
        "wait_ms_max",
    }
    assert metrics["count"] > 0 and 0 <= metrics["busy_rate"] <= 1
    assert 0 <= metrics["wait_ms_p50"] <= metrics["wait_ms_p95"] <= metrics["wait_ms_max"]
    assert OWNER not in response.text and env.session not in response.text
    ready = env.client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["status"] == "ready"


def test_readyz_v3_contract_and_failed_critical_worker(worlds):
    legacy = worlds(version=3)
    assert legacy.client.get("/readyz").json() == {
        "status": "ready",
        "service": "private-research-workbench",
    }
    current = worlds()
    current.client.portal.call(current.app.state.agent_cold_retention.stop)
    response = current.client.get("/readyz")
    assert response.status_code == 503 and response.json()["status"] == "degraded"


def test_readyz_primed_no_proc_watch_survives_exhaustion(env, monkeypatch):
    from research_workbench.agent_storage import control_schema as control

    monkeypatch.setattr(control, "_proc_fd_available", lambda: False)
    assert env.client.get("/readyz").status_code == 200

    def forbidden():
        raise AssertionError("primed control watch must not allocate another instance")

    monkeypatch.setattr(control, "_inotify_functions", forbidden)
    worker = AgentOutboxWorker(env.control, env.kb, env.research, clock=env.clock)
    for _ in range(10):
        assert env.client.get("/readyz").status_code == 200
        worker.run_once()
    assert worker.health()["consecutive_failures"] == 0


def test_b2_real_lifespan_restart_reaps_without_request_and_stops_worker(env):
    turn = env.reserve()
    old_worker = env.app.state.agent_unstarted_reconciler
    assert old_worker.health()["running"]
    env.client.__exit__(None, None, None)
    assert not old_worker.health()["running"]
    assert env.app.state.agent_unstarted_reconciler is None
    env.clock.value += 60
    env.client.__enter__()
    runtime = env.app.state.agent_runtime
    worker = env.app.state.agent_unstarted_reconciler
    until = time.monotonic() + 5
    while worker.health()["processed_total"] != 1 and time.monotonic() < until:
        time.sleep(0.01)
    assert worker.health()["processed_total"] == 1
    assert runtime.states == {}  # No HTTP status read, connect or execution was needed.
    row = runtime.ledger.turn(turn["turnId"])
    assert (row["state"], row["charged_turn"], row["error_code"]) == (
        "released",
        0,
        "stream_start_timeout",
    )
    with runtime.kb_store.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT state FROM agent_turns WHERE turn_id=?", (turn["turnId"],)
            ).fetchone()[0]
            == "cancelled"
        )


def test_notes_runner_lifecycle_and_health_projection(worlds):
    class Runner:
        def __init__(self):
            self.running, self.starts, self.stops = False, 0, 0

        async def start(self):
            self.running = True
            self.starts += 1

        async def stop(self):
            self.running = False
            self.stops += 1

        def health(self):
            return dict(
                running=self.running,
                lag_seconds=3,
                last_error_code="SECRET-TEXT",
                body="SECRET-TEXT",
            )

    runner = Runner()
    world = worlds(notes_pull_sync_runner=runner)
    assert runner.starts == 1
    response = world.request("GET", "/api/admin/workers/health", owner=ADMIN)
    assert "SECRET-TEXT" not in response.text
    assert response.json()["workers"]["notesPullSync"]["last_error_code"] == "internal_error"
    world.client.__exit__(None, None, None)
    assert runner.stops == 1


@pytest.mark.parametrize("location", ["package", "submodule"])
@pytest.mark.parametrize("provider_json", [False, True])
def test_track3_exact_pull_constructor_and_threaded_lifecycle(
    worlds, monkeypatch, location, provider_json
):
    import research_workbench.agent_notes as notes

    secret = "notes-secret-must-stay-private"
    raw = '[{"integration_id":"provider","base_url":"https://notes.example.test"}]'
    original_config, original_create = matrix.WorkbenchConfig, matrix.create_app
    original_notes_router = notes.build_agent_notes_router
    seen = {}

    def resolved_secret_resolver(*_):
        return secret

    def config(*args, **kwargs):
        return replace(
            original_config(*args, **kwargs),
            notes=NotesConfig(
                hmac_secrets=json.dumps({"provider": {"v1": secret}}),
                pull_enabled=True,
                pull_providers_json=raw if provider_json else None,
                pull_base_url=None if provider_json else "https://notes.example.test",
                pull_source_app=None if provider_json else "provider",
                pull_key_id=None if provider_json else "v1",
                pull_batch_limit=17,
                pull_timeout_seconds=9,
                pull_interval_seconds=60,
            ),
        )

    def create_app(**kwargs):
        kwargs["integration_secret_resolver"] = None
        return original_create(**kwargs)

    def notes_router(**kwargs):
        router = original_notes_router(**kwargs)
        seen["notes_service"] = getattr(router, "service", None)
        return router

    class Resolver:
        @classmethod
        def from_env(cls, env, *, secrets_file):
            assert secrets_file is None
            assert json.loads(env["WORKBENCH_NOTES_SECRETS_JSON"])["provider"]["v1"] == secret
            return resolved_secret_resolver

    class Provider:
        def __init__(self, *, integration_id, base_url, key_id, page_limit, timeout_seconds):
            assert (integration_id, base_url, key_id, page_limit, timeout_seconds) == (
                "provider",
                "https://notes.example.test",
                "v1",
                17,
                9,
            )

    parsed_provider = object()

    def parse(raw_providers):
        assert provider_json and raw_providers == raw
        seen["parsed"] = True
        return (parsed_provider,)

    class Runner:
        def __init__(
            self,
            *,
            control_store,
            kb_store,
            notes_service,
            secret_resolver,
            providers,
            enabled,
            poll_interval_seconds,
            clock,
        ):
            assert notes_service is seen["notes_service"]
            assert secret_resolver is resolved_secret_resolver
            assert enabled is True and poll_interval_seconds == 60
            assert len(providers) == 1
            assert (
                providers[0] is parsed_provider
                if provider_json
                else isinstance(providers[0], Provider)
            )
            self.control_store, self.kb_store, self.clock = control_store, kb_store, clock
            self.running, self.starts, self.stops = False, 0, 0
            self.loop_thread = get_ident()
            seen["runner"] = self

        def start(self):
            assert get_ident() != self.loop_thread
            self.running = True
            self.starts += 1

        def stop(self, timeout_seconds=5.0):
            assert get_ident() != self.loop_thread and timeout_seconds == 5.0
            self.running = False
            self.stops += 1

        def health(self):
            return dict(running=self.running, lag_seconds=3, private=secret)

    module = notes
    if location == "package":
        original = workers.optional_module
        monkeypatch.setattr(
            workers,
            "optional_module",
            lambda name: None
            if name == "research_workbench.agent_notes.pull_sync"
            else original(name),
        )
    if location == "submodule":
        module = ModuleType("research_workbench.agent_notes.pull_sync")
        monkeypatch.setitem(sys.modules, module.__name__, module)
    for name, value in (
        ("NotesPullSyncRunner", Runner),
        ("PullSyncProviderConfig", Provider),
        ("parse_pull_sync_providers", parse),
    ):
        monkeypatch.setattr(module, name, value, raising=False)
    monkeypatch.setattr(notes, "EnvOrFileIntegrationSecretResolver", Resolver, raising=False)
    resolver_module = importlib.import_module("research_workbench.agent_notes.secret_resolver")
    monkeypatch.setattr(resolver_module, "EnvOrFileIntegrationSecretResolver", Resolver)
    monkeypatch.setattr(notes, "build_agent_notes_router", notes_router)
    monkeypatch.setattr(matrix, "WorkbenchConfig", config)
    monkeypatch.setattr(matrix, "create_app", create_app)
    world = worlds()
    runner = seen["runner"]
    assert runner.starts == 1 and runner.control_store is world.control
    assert runner.kb_store is world.kb and runner.clock is world.clock
    assert seen.get("parsed", False) == provider_json
    for response in (
        world.client.get("/readyz"),
        world.request("GET", "/api/admin/workers/health", owner=ADMIN),
    ):
        assert response.status_code == 200 and secret not in response.text
        assert response.json()["workers"]["notesPullSync"]["lag_seconds"] == 3
        assert response.json()["workers"]["notesPullSync"]["running"]
    world.client.__exit__(None, None, None)
    assert runner.stops == 1 and not runner.running


@pytest.mark.parametrize("location", ["package", "submodule"])
def test_track1_frozen_storage_hooks_and_health(worlds, monkeypatch, location):
    import research_workbench.agent_storage as storage
    import research_workbench.agent_storage.control_schema as schema

    original_control, original_kb = storage.ControlPlaneStore, storage.UserKBStore
    seen, recovery = {}, {"ready": True}
    metrics = dict(
        count=100, busy_count=4, busy_rate=0.04, wait_ms_p50=1.5, wait_ms_p95=8, wait_ms_max=10
    )

    class Control(original_control):
        def __init__(self, database_path, *, clock, revocation_dir):
            super().__init__(database_path, clock=clock)
            self.revocation_dir = revocation_dir
            seen["control_dir"] = revocation_dir

    class KB(original_kb):
        def __init__(self, data_dir, *, clock, revocation_dir):
            super().__init__(data_dir, clock=clock)
            self.revocation_dir = revocation_dir
            seen["kb_dir"] = revocation_dir

    def seed(database_path, defaults=None, *, clock):
        seen["seed"] = database_path, clock
        seed_default_quotas(
            original_control(database_path, clock=clock), defaults=defaults, clock=clock
        )

    def ready(data_dir, *, revocation_dir, artifact_root):
        seen["recovery"] = data_dir, revocation_dir, artifact_root
        return recovery

    class RevocationError(ValueError):
        pass

    def record(data_dir, *, kind, owner_user_id, target_id, revocation_dir):
        assert world.runtime.live_session(owner_user_id, target_id)["deleted_at"] is None
        seen["revocation"] = data_dir, kind, owner_user_id, target_id, revocation_dir
        if seen.get("fail_revocation"):
            raise RevocationError("private-revocation-failure")

    revocations = writer_metrics = storage
    seeding = schema
    if location == "package":
        original = workers.optional_module
        monkeypatch.setattr(
            workers,
            "optional_module",
            lambda name: None
            if name
            in {
                "research_workbench.agent_storage.revocation_log",
                "research_workbench.agent_storage.writer_metrics",
            }
            else original(name),
        )
    if location == "submodule":
        seeding = schema
        native = importlib.import_module("research_workbench.agent_storage.revocation_log")
        revocations = ModuleType(native.__name__)
        revocations.__dict__.update(vars(native))
        native_metrics = importlib.import_module("research_workbench.agent_storage.writer_metrics")
        writer_metrics = ModuleType(native_metrics.__name__)
        writer_metrics.__dict__.update(vars(native_metrics))
        for module in (revocations, writer_metrics):
            monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(storage, "ControlPlaneStore", Control)
    monkeypatch.setattr(storage, "UserKBStore", KB)
    monkeypatch.setattr(seeding, "seed_default_agent_quotas", seed, raising=False)
    monkeypatch.setattr(revocations, "recovery_ready", ready, raising=False)
    monkeypatch.setattr(revocations, "record_revocation", record, raising=False)
    monkeypatch.setattr(
        writer_metrics,
        "get_writer_metrics_snapshot",
        lambda: metrics | {"owner_user_id": OWNER, "private": "private-writer-details"},
        raising=False,
    )
    world = worlds()
    config = world.host_config
    assert seen["control_dir"] == seen["kb_dir"] == config.revocation_dir
    assert seen["seed"] == (config.database, world.clock)
    assert world.client.get("/readyz").status_code == 200
    assert seen["recovery"] == (config.data_dir, config.revocation_dir, config.artifact_root)
    recovery["ready"] = False
    matrix.error(world.client.get("/readyz"), 503, "not_ready")
    health = world.request("GET", "/api/admin/workers/health", owner=ADMIN)
    assert health.json()["sqliteWriter"] == metrics
    assert OWNER not in health.text and "private-writer-details" not in health.text
    matrix.error(
        world.request("DELETE", f"/api/agent/sessions/{world.session}", owner=OTHER),
        404,
        "not_found",
    )
    assert "revocation" not in seen
    seen["fail_revocation"] = True
    response = world.request("DELETE", f"/api/agent/sessions/{world.session}")
    assert response.status_code == 500 and "private-revocation-failure" not in response.text
    assert world.runtime.live_session(OWNER, world.session)["deleted_at"] is None
    seen["fail_revocation"] = False
    assert world.request("DELETE", f"/api/agent/sessions/{world.session}").status_code == 200
    assert seen["revocation"] == (
        config.data_dir,
        "session",
        OWNER,
        world.session,
        config.revocation_dir,
    )


def test_cold_scheduler_round_robin_cutoff_and_symlink_skip(env, monkeypatch):
    config = replace(
        env.host_config,
        cold_retention=replace(env.host_config.cold_retention, max_owners_per_tick=1),
    )
    for owner in (OWNER, OTHER, ADMIN):
        env.kb.create_session(owner)
    root = config.data_dir / "private-agents"
    (root / str(uuid4())).symlink_to(root / OWNER, target_is_directory=True)
    (root / "invalid-owner").mkdir(mode=0o700)
    scanned = []

    def archive(kb, owner, *, now, inactive_seconds):
        assert kb is env.kb and inactive_seconds == 180 * 86400
        scanned.append(owner)
        return 2

    monkeypatch.setattr(workers, "archive_inactive_sessions", archive)
    scheduler = ColdRetentionScheduler(config, env.kb, clock=env.clock)
    for _ in range(4):
        scheduler.run_once()
    assert set(scanned[:3]) == {OWNER, OTHER, ADMIN} and scanned[3] == scanned[0]
    health = scheduler.health()
    assert health["owners_scanned_total"] == 4 and health["sessions_archived_total"] == 8
    marker = config.data_dir / RECOVERY_GENERATION_BLOCK
    marker.touch()
    scheduler.run_once()
    assert len(scanned) == 4
    marker.unlink()


def test_cold_scheduler_archives_at_exact_cutoff(env):
    session = env.kb.create_session(OWNER, now=env.clock() - 180 * 86400)
    env.kb.append_message(OWNER, session, "cold-private-body", now=env.clock() - 180 * 86400)
    fresh = env.kb.create_session(OWNER, now=env.clock() - 180 * 86400 + 1)
    scheduler = ColdRetentionScheduler(env.host_config, env.kb, clock=env.clock)
    scheduler.run_once()
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT archived_at FROM agent_sessions WHERE session_id=?", (session,)
            ).fetchone()[0]
            == env.clock()
        )
        assert (
            db.execute(
                "SELECT archived_at FROM agent_sessions WHERE session_id=?", (fresh,)
            ).fetchone()[0]
            is None
        )
        assert (
            db.execute(
                "SELECT COUNT(*) FROM agent_messages WHERE session_id=?", (session,)
            ).fetchone()[0]
            == 0
        )
    assert scheduler.health()["sessions_archived_total"] == 1


def test_shutdown_drains_cold_owner_checkout(env, monkeypatch):
    entered, release, finished = Event(), Event(), Event()

    def archive(kb, owner, **_):
        with kb.connection(owner):
            entered.set()
            assert release.wait(5)
        finished.set()
        return 0

    monkeypatch.setattr(workers, "archive_inactive_sessions", archive)
    scheduler = ColdRetentionScheduler(env.host_config, env.kb, clock=env.clock)

    async def scenario():
        scheduler.start()
        assert await asyncio.to_thread(entered.wait, 5)
        shutdown = asyncio.create_task(scheduler.stop())
        await asyncio.sleep(0.02)
        assert not shutdown.done() and not finished.is_set()
        release.set()
        await shutdown
        assert finished.is_set() and not scheduler.health()["running"]

    asyncio.run(scenario())


def test_session_deletion_records_revocation_before_erasure(env):
    facts = []

    def record(data_dir, *, kind, owner_user_id, target_id, revocation_dir):
        with env.kb.connection(OWNER) as db:
            assert (
                db.execute(
                    "SELECT deleted_at FROM agent_sessions WHERE session_id=?", (env.session,)
                ).fetchone()[0]
                is None
            )
        facts.append(
            dict(
                data_dir=data_dir,
                kind=kind,
                owner_user_id=owner_user_id,
                target_id=target_id,
                revocation_dir=revocation_dir,
            )
        )

    env.runtime.sessions.revocation_recorder = record
    response = env.request("DELETE", f"/api/agent/sessions/{env.session}")
    assert response.status_code == 200
    assert len(facts) == 1
    assert facts[0]["owner_user_id"] == OWNER and facts[0]["target_id"] == env.session
    assert facts[0]["data_dir"] == env.host_config.data_dir
    assert facts[0]["revocation_dir"] == env.host_config.revocation_dir
    assert facts[0]["kind"] == "session"


def test_revocation_failure_prevents_erasure(env):
    def fail(data_dir, **_):
        raise OSError("PRIVATE-SECRET")

    env.runtime.sessions.revocation_recorder = fail
    response = env.request("DELETE", f"/api/agent/sessions/{env.session}")
    assert response.status_code == 500 and "PRIVATE-SECRET" not in response.text
    assert env.runtime.live_session(OWNER, env.session)["deleted_at"] is None


def test_notes_supervisor_obeys_recovery_marker(env):
    class Runner:
        def __init__(self):
            self.running = False

        def start(self):
            self.running = True

        def stop(self):
            self.running = False

        def health(self):
            return {"running": self.running}

    async def scenario():
        runner = Runner()
        supervisor = workers.NotesPullSupervisor(runner, env.host_config, clock=env.clock)
        marker = env.host_config.data_dir / RECOVERY_GENERATION_BLOCK
        marker.touch()
        await supervisor.start()
        try:
            assert not runner.running
            marker.unlink()
            await supervisor._tick()
            assert runner.running
            marker.touch()
            await supervisor._tick()
            assert not runner.running
        finally:
            marker.unlink(missing_ok=True)
            await supervisor.stop()

    asyncio.run(scenario())


def test_crashed_delivery_reclaim_does_not_exceed_attempt_budget(env, monkeypatch):
    identity = env.event(str(uuid4()), "source_deleted")
    with env.control.transaction() as db:
        db.execute("UPDATE wb_agent_outbox SET attempts=5 WHERE event_id=?", (identity,))
    worker = AgentOutboxWorker(env.control, env.kb, env.research, clock=env.clock)
    monkeypatch.setattr(worker, "_prepare", lambda _: pytest.fail("retry budget exhausted"))
    assert worker.run_once()["results"][0]["state"] == "quarantined"
    assert worker.health()["quarantined_count"] == 1


def test_feedback_worker_is_hosted_and_appears_in_admin_health(worlds, monkeypatch):
    from functools import partial

    from research_workbench.config import FeedbackCycleConfig

    monkeypatch.setattr(
        matrix,
        "WorkbenchConfig",
        partial(
            matrix.WorkbenchConfig,
            feedback_reviewer_ids=frozenset({OWNER}),
            feedback_cycle=FeedbackCycleConfig(
                enabled=True, reviewer_id=OWNER, first_due="2099-01-01T03:00:00+08:00"
            ),
        ),
    )
    api = worlds()
    worker = api.app.state.feedback_scheduler
    assert worker is not None and worker.task is not None
    result = api.request("GET", "/api/admin/workers/health", owner=ADMIN)
    assert result.status_code == 200
    assert result.json()["workers"]["feedbackAI"]["enabled"]
    assert result.json()["workers"]["feedbackAI"]["running"]
    api.client.portal.call(worker.stop)
    assert api.client.get("/readyz").status_code == 503
    api.client.portal.call(worker.start)
    assert api.client.get("/readyz").status_code == 200
