"""Periodic preassessment with real quality storage, budget and model adapter."""

# ruff: noqa: F811
import asyncio
import json
import shutil
from datetime import timedelta

import httpx
import pytest
from test_feedback_ai import advice, response
from test_feedback_cycle import START, cycle_world  # noqa: F401
from test_public_content_source import sealed  # noqa: F401
from test_site_budget import control  # noqa: F401

from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    OpenAICompatibleAnswerLLMClient,
)
from research_workbench.feedback_ai import FeedbackAI
from research_workbench.feedback_ai_cycle import claim, queue_due, run_due
from research_workbench.feedback_store import FeedbackError, FeedbackStore
from research_workbench.site_budget import SiteBudget, SiteBudgetConfig


def rows(store):
    with store.transaction() as db:
        return [dict(row) for row in db.execute("SELECT * FROM feedback_ai_jobs ORDER BY id")]


def tick(service, schedule, clock, **kwargs):
    return run_due(
        service,
        schedule,
        actor="reviewer",
        authorize=lambda: None,
        now=clock[0],
        clock=lambda: clock[0],
        **kwargs,
    )


def supplier(request):
    fid = json.loads(json.loads(request.content)["messages"][1]["content"])["materials"][0][
        "feedbackId"
    ]
    return response(advice(fid))


def test_collect_unreviewed_without_auto_accepting_and_drain_backlog(cycle_world, control):
    store, resolver, schedule, clock, add, _ = cycle_world
    pending = [add(str(n), accepted=False) for n in range(3)]
    add("accepted")
    clock[0] = START
    boundary = add("boundary", accepted=False)
    budget = SiteBudget(control)
    calls = []

    async def run():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test"),
            transport=httpx.MockTransport(
                lambda request: (calls.append(request), supplier(request))[1]
            ),
        ) as client:
            service = FeedbackAI(store, resolver, client, budget)
            for _ in range(3):
                result = await tick(service, schedule, clock, collect_limit=1, max_jobs=1)
                assert result["collection"]["queued"] == 1
                assert result["jobs"][0]["state"] == "evaluated"
            assert (await tick(service, schedule, clock))["jobs"] == []
            assert len(calls) == 3
            clock[0] = START + timedelta(days=7)
            assert (await tick(service, schedule, clock))["jobs"][0]["state"] == "evaluated"
            assert len(calls) == 4

    asyncio.run(run())
    assert {r["feedback_id"] for r in rows(store)} == set(pending + [boundary])
    assert all(store.detail(fid, reviewer=True)["assessment"] == "pending" for fid in pending)


def test_not_due_and_authorization_do_not_collect(cycle_world, control):
    store, resolver, schedule, clock, add, _ = cycle_world
    add("pending", accepted=False)
    service = FeedbackAI(store, resolver, None, SiteBudget(control))
    assert asyncio.run(tick(service, schedule, clock))["collection"]["status"] == "not_due"
    assert rows(store) == []

    def forbidden():
        raise FeedbackError(403, "reviewer_required")

    with pytest.raises(FeedbackError):
        queue_due(store, schedule, now=START, actor="reviewer", authorize=forbidden)
    assert rows(store) == []


def test_two_workers_share_lease_and_one_model_request(cycle_world, control):
    store, resolver, schedule, clock, add, _ = cycle_world
    add("pending", accepted=False)
    clock[0] = START
    calls = []

    async def remote(request):
        calls.append(request)
        await asyncio.sleep(0.02)
        return supplier(request)

    async def run():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test"), transport=httpx.MockTransport(remote)
        ) as client:
            service = FeedbackAI(store, resolver, client, SiteBudget(control))
            results = await asyncio.gather(
                tick(service, schedule, clock), tick(service, schedule, clock)
            )
            assert sum(len(r["jobs"]) for r in results) == 1

    asyncio.run(run())
    assert len(calls) == 1 and rows(store)[0]["state"] == "evaluated"


def test_crash_after_saved_advice_recovers_without_repeat_charge(cycle_world, control):
    store, resolver, schedule, clock, add, _ = cycle_world
    add("pending", accepted=False)
    clock[0] = START
    budget = SiteBudget(control)
    calls = []

    class CrashAfterSave(FeedbackAI):
        async def evaluate_item(self, *args, **kwargs):
            await super().evaluate_item(*args, **kwargs)
            raise RuntimeError("injected crash after result commit")

    async def run():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test"),
            transport=httpx.MockTransport(
                lambda request: (calls.append(request), supplier(request))[1]
            ),
        ) as client:
            with pytest.raises(RuntimeError, match="injected crash"):
                await tick(CrashAfterSave(store, resolver, client, budget), schedule, clock)
            restarted = FeedbackAI(FeedbackStore(store.path.parent.parent), resolver, None, budget)
            assert (await tick(restarted, schedule, clock))["jobs"] == []
            clock[0] += timedelta(seconds=601)
            assert (await tick(restarted, schedule, clock))["jobs"][0]["state"] == "evaluated"

    asyncio.run(run())
    assert len(calls) == 1 and budget.summary()["used"]["tokens"] == 90


def test_abandoned_claim_before_model_is_retryable(cycle_world, control):
    store, resolver, schedule, clock, add, _ = cycle_world
    add("pending", accepted=False)
    clock[0] = START
    queue_due(store, schedule, now=START, actor="reviewer", authorize=lambda: None)
    claim(store, "reviewer", schedule.identity, START.timestamp(), 30)
    clock[0] += timedelta(seconds=31)

    async def run():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test"), transport=httpx.MockTransport(supplier)
        ) as client:
            assert (
                await tick(
                    FeedbackAI(store, resolver, client, SiteBudget(control)), schedule, clock
                )
            )["jobs"][0]["state"] == "evaluated"

    asyncio.run(run())


def test_uncertain_call_blocks_without_starving_later_feedback(cycle_world, control):
    store, resolver, schedule, clock, add, _ = cycle_world
    add("first", accepted=False)
    add("second", accepted=False)
    clock[0] = START
    calls = []
    budget = SiteBudget(control)

    def timeout_first(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ReadTimeout("private provider message")
        return supplier(request)

    async def run():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test"), transport=httpx.MockTransport(timeout_first)
        ) as client:
            service = FeedbackAI(store, resolver, client, budget)
            result = await tick(service, schedule, clock)
            assert [j["state"] for j in result["jobs"]] == ["blocked", "evaluated"]
            assert "private provider" not in json.dumps(result)
            assert (await tick(service, schedule, clock))["jobs"] == []

    asyncio.run(run())
    assert len(calls) == 2 and budget.summary()["reserved"]["tokens"] > 0


@pytest.mark.parametrize("failure", ["key", "budget"])
def test_configuration_and_budget_recover_without_losing_job(cycle_world, control, failure):
    store, resolver, schedule, clock, add, _ = cycle_world
    add("first", accepted=False)
    clock[0] = START
    budget = SiteBudget(control)

    async def run():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test"), transport=httpx.MockTransport(supplier)
        ) as client:
            if failure == "budget":
                budget.config = SiteBudgetConfig("0", 0)
            service = FeedbackAI(store, resolver, None if failure == "key" else client, budget)
            assert (await tick(service, schedule, clock))["jobs"][0]["state"] == "queued"
            service.client = client
            budget.config = SiteBudgetConfig()
            assert (await tick(service, schedule, clock))["jobs"][0]["state"] == "evaluated"

    asyncio.run(run())
    assert budget.summary()["used"]["tokens"] == 90


def test_source_change_fences_worker_and_restored_backup(cycle_world, control, tmp_path):
    store, resolver, schedule, clock, add, _ = cycle_world
    fid = add("first", accepted=False)
    clock[0] = START
    queue_due(store, schedule, now=START, actor="reviewer", authorize=lambda: None)
    backup = tmp_path / "queued.db"
    shutil.copyfile(store.path, backup)

    def withdraw(request):
        store.change("owner", fid, 1, "withdraw")
        return supplier(request)

    async def run():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test"), transport=httpx.MockTransport(withdraw)
        ) as client:
            result = await tick(
                FeedbackAI(store, resolver, client, SiteBudget(control)), schedule, clock
            )
            assert result["jobs"][0]["state"] == "changed"

    asyncio.run(run())
    assert rows(store)[0]["state"] == "invalidated"
    shutil.copyfile(backup, store.path)
    assert rows(FeedbackStore(store.path.parent.parent))[0]["state"] == "invalidated"


def test_source_delete_removes_queue_and_actor_cannot_claim_others(cycle_world):
    store, _, schedule, _, add, _ = cycle_world
    fid = add("first", accepted=False)
    queue_due(store, schedule, now=START, actor="reviewer", authorize=lambda: None)
    assert claim(store, "other", schedule.identity, START.timestamp(), 30) is None
    store.change("owner", fid, 1, "delete")
    assert rows(store) == []
