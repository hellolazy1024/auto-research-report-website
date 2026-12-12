"""Application-hosted feedback schedules retain real auth/budget/source checks."""

# ruff: noqa: F811
import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
import test_agent_runtime_and_sse as runtime_fixtures
from test_feedback_ai_cycle import rows, supplier
from test_feedback_cycle import START, cycle_world  # noqa: F401
from test_public_content_source import sealed  # noqa: F401

from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    OpenAICompatibleAnswerLLMClient,
)
from research_workbench.archive_backup import RECOVERY_GENERATION_BLOCK
from research_workbench.config import FeedbackCycleConfig, WorkbenchConfig
from research_workbench.feedback_ai import FeedbackAI
from research_workbench.feedback_scheduler import FeedbackScheduler
from research_workbench.site_budget import SiteBudget

env = runtime_fixtures.env
OWNER = runtime_fixtures.OWNER


def scheduler(env, cycle_world, client=None, **changes):
    store, resolver, _, clock, _, _ = cycle_world
    options = FeedbackCycleConfig(
        enabled=True, reviewer_id=OWNER, first_due=START.isoformat(), **changes
    )
    config = WorkbenchConfig(
        runtime_fixtures.ORIGIN,
        env.kb.data_dir,
        feedback_reviewer_ids=frozenset({OWNER}),
        feedback_cycle=options,
    )
    runtime = runtime_fixtures.service(env)
    worker = FeedbackScheduler(
        config,
        FeedbackAI(store, resolver, client, SiteBudget(env.control)),
        runtime,
        SimpleNamespace(read_only_user_ids=frozenset()),
        clock=lambda: clock[0].timestamp(),
    )
    return worker


@pytest.mark.parametrize(
    "changes",
    [
        {"interval_days": 5},
        {"interval_days": True},
        {"poll_seconds": 0},
        {"max_jobs": 21},
        {"enabled": True},
        {"enabled": True, "reviewer_id": OWNER, "first_due": "2026-12-08T03:00:00"},
    ],
)
def test_invalid_schedule_rejected(changes):
    with pytest.raises(ValueError):
        FeedbackCycleConfig(**changes)


def test_enabled_config_requires_explicit_reviewer(env):
    config = FeedbackCycleConfig(enabled=True, reviewer_id=OWNER, first_due=START.isoformat())
    with pytest.raises(ValueError):
        WorkbenchConfig(runtime_fixtures.ORIGIN, env.kb.data_dir, feedback_cycle=config)
    assert FeedbackCycleConfig().enabled is False


def test_due_model_tick_and_restart_skip_saved_work(env, cycle_world):
    store, _, _, clock, add, _ = cycle_world
    add("pending", accepted=False)
    calls = []

    async def run():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test"),
            transport=httpx.MockTransport(
                lambda request: (calls.append(request), supplier(request))[1]
            ),
        ) as client:
            worker = scheduler(env, cycle_world, client)
            await worker.tick()
            assert rows(store) == []
            clock[0] = START
            await worker.tick()
            assert worker.health()["processed_total"] == 1
            assert worker.health()["last_error_code"] is None
            await scheduler(env, cycle_world, client).tick()
            assert len(calls) == 1

    asyncio.run(run())
    assert rows(store)[0]["state"] == "evaluated"


@pytest.mark.parametrize("gate", ["readonly", "maintenance", "recovery", "role"])
def test_runtime_gates_prevent_collection_and_model_calls(env, cycle_world, gate):
    store, _, _, clock, add, _ = cycle_world
    add("pending", accepted=False)
    clock[0] = START
    worker = scheduler(env, cycle_world)
    if gate == "readonly":
        worker.auth_config = SimpleNamespace(read_only_user_ids=frozenset({OWNER}))
    if gate == "maintenance":
        worker.config = replace(worker.config, maintenance=True)
    if gate == "recovery":
        (worker.config.data_dir / RECOVERY_GENERATION_BLOCK).touch()
    if gate == "role":
        with env.control.transaction() as db:
            db.execute("UPDATE wb_auth_members SET role='viewer' WHERE user_id=?", (OWNER,))
    asyncio.run(worker.tick())
    assert rows(store) == []
    assert worker.health()["last_error_code"] in {"auth_failed", "unavailable"}


def test_auth_epoch_change_requires_operator_restart(env, cycle_world):
    _, _, _, clock, _, _ = cycle_world
    clock[0] = START
    worker = scheduler(env, cycle_world)
    asyncio.run(worker.tick())
    with env.control.transaction() as db:
        db.execute(
            "UPDATE wb_auth_members SET authz_version=authz_version+1 WHERE user_id=?", (OWNER,)
        )
    asyncio.run(worker.tick())
    assert worker.health()["last_error_code"] == "auth_failed"
    restarted = scheduler(env, cycle_world)
    asyncio.run(restarted.tick())
    assert restarted.health()["last_error_code"] is None


def test_lifecycle_no_overlap_and_cancellation_preserves_lease(env, cycle_world):
    store, _, _, clock, add, _ = cycle_world
    add("pending", accepted=False)
    clock[0] = START

    async def run():
        entered = asyncio.Event()

        async def slow(request):
            entered.set()
            await asyncio.Event().wait()

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test"), transport=httpx.MockTransport(slow)
        ) as client:
            worker = scheduler(env, cycle_world, client)
            worker.start()
            task = worker.task
            worker.start()
            assert worker.task is task
            await asyncio.wait_for(entered.wait(), 3)
            await worker.tick()  # no parallel tick while the first is awaiting a provider
            await worker.stop()
            assert not worker.health()["running"]
            assert rows(store)[0]["state"] == "running"
            assert worker.service.budget.summary()["reserved"]["tokens"] > 0

    asyncio.run(run())


def test_blocked_jobs_remain_visible_after_empty_tick(env, cycle_world):
    store, _, _, clock, add, _ = cycle_world
    add("pending", accepted=False)
    clock[0] = START

    async def run():
        def timeout(request):
            raise httpx.ReadTimeout("PRIVATE_SUPPLIER_BODY")

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test"), transport=httpx.MockTransport(timeout)
        ) as client:
            worker = scheduler(env, cycle_world, client)
            await worker.tick()
            await worker.tick()
            health = worker.health()
            assert health["quarantined_count"] == 1 and health["last_error_code"] is not None
            assert OWNER not in json.dumps(health) and "PRIVATE" not in json.dumps(health)

    asyncio.run(run())


def test_missing_configuration_recovers_at_next_tick(env, cycle_world):
    _, _, _, clock, add, _ = cycle_world
    add("pending", accepted=False)
    clock[0] = START

    async def run():
        worker = scheduler(env, cycle_world)
        await worker.tick()
        assert worker.health()["pending_count"] == 1
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test"), transport=httpx.MockTransport(supplier)
        ) as client:
            worker.service.client = client
            clock[0] += timedelta(minutes=5)
            await worker.tick()
            assert worker.health()["processed_total"] == 1

    asyncio.run(run())


def test_environment_schedule_mapping(tmp_path):
    cfg = WorkbenchConfig.from_env(
        {
            "WORKBENCH_ORIGIN": "https://workbench.example.test",
            "WORKBENCH_DATA_DIR": str(tmp_path),
            "WORKBENCH_FEEDBACK_REVIEWER_IDS": OWNER,
            "WORKBENCH_FEEDBACK_CYCLE_ENABLED": "1",
            "WORKBENCH_FEEDBACK_CYCLE_REVIEWER_ID": OWNER,
            "WORKBENCH_FEEDBACK_CYCLE_FIRST_DUE": START.isoformat(),
            "WORKBENCH_FEEDBACK_CYCLE_INTERVAL_DAYS": "14",
            "WORKBENCH_FEEDBACK_CYCLE_POLL_SECONDS": "60",
            "WORKBENCH_FEEDBACK_CYCLE_MAX_JOBS": "2",
            "WORKBENCH_FEEDBACK_CYCLE_COLLECT_LIMIT": "10",
        }
    )
    assert cfg.feedback_cycle.interval_days == 14 and cfg.feedback_cycle.poll_seconds == 60
    assert cfg.feedback_cycle.max_jobs == 2 and cfg.feedback_cycle.collect_limit == 10


def test_health_survives_storage_unavailability_without_private_errors(
    env, cycle_world, monkeypatch
):
    worker = scheduler(env, cycle_world)

    def broken(*args, **kwargs):
        raise OSError("private-path-and-error")

    monkeypatch.setattr(worker.service.store, "transaction", broken)
    health = worker.health()
    assert health["last_error_code"] == "storage_unavailable" and health["pending_count"] is None
    assert "private-path" not in json.dumps(health)
