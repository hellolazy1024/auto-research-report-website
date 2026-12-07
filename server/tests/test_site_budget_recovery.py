"""PR 154 audit regressions: real SQLite wallets with injected commit/callback faults.

The cross-package tests import the engine source only here; neither production
wheel gains a dependency on the other package or the upstream producer.
"""

import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import test_agent_runtime_and_sse as runtime_tests
import test_site_budget as budget_tests

from research_workbench.site_budget import MESSAGE, SiteBudget, SiteBudgetConfig, SiteBudgetError

control = budget_tests.control
runtime_env = budget_tests.runtime_env


def agent_call(env):
    env.control.site_budget = wallet = SiteBudget(env.control, SiteBudgetConfig("0.0000001", 100))
    turn = runtime_tests.reserve(env)
    call = env.ledger.prepare_call(turn["turn_id"], 1, site_tokens=100, site_cost_nusd=100)
    return wallet, turn, call["call_id"]


def test_agent_usage_and_site_settlement_rollback_together(runtime_env, monkeypatch):
    env = runtime_env
    wallet, turn, identity = agent_call(env)
    env.ledger.mark_call_sent_unknown(identity)
    original = wallet.settle

    def fail_settle(*args, **kwargs):
        original(*args, **kwargs)
        raise sqlite3.OperationalError("injected settlement outage")

    monkeypatch.setattr(wallet, "settle", fail_settle)
    with pytest.raises(sqlite3.OperationalError):
        env.ledger.complete_call(identity, input_tokens=5, output_tokens=5, cost_nusd=10)
    assert env.ledger.get_call(identity)["state"] == "sent_unknown"
    assert env.ledger.settle_turn_if_reconciled(turn["turn_id"])["settlement_state"] == "pending"
    assert wallet.summary()["reserved"]["tokens"] == 100
    assert wallet.summary()["used"]["tokens"] == 0
    monkeypatch.setattr(wallet, "settle", original)
    for _ in range(2):
        env.ledger.complete_call(identity, input_tokens=5, output_tokens=5, cost_nusd=10)
        assert (
            env.ledger.settle_turn_if_reconciled(turn["turn_id"])["settlement_state"] == "settled"
        )
    assert wallet.summary()["reserved"]["tokens"] == 0
    assert wallet.summary()["used"]["tokens"] == 10
    wallet.reserve("new", tokens=90, cost_nusd=90, track="agent")


@pytest.mark.parametrize("process_exit", [False, True])
def test_agent_crash_after_reserve_cannot_leave_unlinked_hold(
    runtime_env, monkeypatch, process_exit
):
    env = runtime_env
    env.control.site_budget = wallet = SiteBudget(env.control, SiteBudgetConfig("0.0000001", 100))
    turn = runtime_tests.reserve(env)
    if process_exit:
        program = """
import os, sys
from research_workbench.agent_storage import ControlPlaneStore
from research_workbench.agent_runtime.ledger import AgentLedgerManager
from research_workbench.site_budget import SiteBudget, SiteBudgetConfig
store = ControlPlaneStore(sys.argv[1])
store.site_budget = wallet = SiteBudget(store, SiteBudgetConfig('0.0000001', 100))
reserve = wallet.reserve
def crash(*args, **kwargs):
    reserve(*args, **kwargs)
    os._exit(87)
wallet.reserve = crash
AgentLedgerManager(store, None).prepare_call(sys.argv[2], 1, site_tokens=100, site_cost_nusd=100)
"""
        result = subprocess.run(
            [sys.executable, "-c", program, str(env.control.database_path), turn["turn_id"]],
            capture_output=True,
            timeout=30,
        )
        assert result.returncode == 87, result.stderr.decode()
    else:
        original = wallet.reserve

        def crash(*args, **kwargs):
            original(*args, **kwargs)
            raise SystemExit("injected process exit")

        monkeypatch.setattr(wallet, "reserve", crash)
        with pytest.raises(SystemExit):
            env.ledger.prepare_call(turn["turn_id"], 1, site_tokens=100, site_cost_nusd=100)
    assert env.ledger.get_call(env.ledger.call_identity(turn["turn_id"], 1)) is None
    assert env.ledger.settle_turn_if_reconciled(turn["turn_id"])["settlement_state"] == "settled"
    assert wallet.summary()["reserved"]["tokens"] == 0


@pytest.mark.parametrize(
    "action", ["mark_call_sent_unknown", "mark_call_not_started", "mark_call_provably_unsent"]
)
def test_agent_send_and_refund_transitions_are_atomic(runtime_env, monkeypatch, action):
    env = runtime_env
    wallet, _, identity = agent_call(env)
    before = "prepared"
    if action == "mark_call_provably_unsent":
        env.ledger.mark_call_sent_unknown(identity)
        before = "sent_unknown"
    method = "sent" if action == "mark_call_sent_unknown" else "settle"
    original = getattr(wallet, method)

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise sqlite3.OperationalError("injected transition failure")

    monkeypatch.setattr(wallet, method, fail)
    with pytest.raises((sqlite3.OperationalError, runtime_tests.AgentRuntimeError)):
        getattr(env.ledger, action)(identity)
    assert env.ledger.get_call(identity)["state"] == before
    assert wallet.summary()["reserved"]["tokens"] == 100
    with env.control.connection() as db:
        row = wallet._read(db, "call:" + identity)
    assert row["state"] == ("sent" if before == "sent_unknown" else "reserved")
    monkeypatch.setattr(wallet, method, original)
    getattr(env.ledger, action)(identity)
    if action == "mark_call_sent_unknown":
        env.ledger.mark_call_provably_unsent(identity)
    assert wallet.summary()["reserved"]["tokens"] == 0


@pytest.fixture
def engine_context(tmp_path, monkeypatch, control):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "engine" / "src"))
    from research_execution.budget_recovery import BudgetClient, BudgetJournal
    from research_execution.site_budget import BudgetTransport
    from research_execution.storage import EngineStore

    store = EngineStore(tmp_path / "engine")
    task = str(uuid4())
    with store.connection(write=True) as db:
        db.execute(
            "INSERT INTO executions(id,digest,config_id,status,created,updated) VALUES(?,?,?,'running',1,1)",
            (task, "0" * 64, "default"),
        )
    now = [1_800_000_000.0]
    wallet = SiteBudget(control, SiteBudgetConfig("1", 100000), clock=lambda: now[0])
    config = SimpleNamespace(
        provider="opencode-go",
        model="deepseek-v4.1-flash",
        base_url="https://opencode.ai/inference/go/openai/v1",
        proxy=None,
    )
    return SimpleNamespace(
        store=store,
        journal=BudgetJournal(store),
        task=task,
        now=now,
        wallet=wallet,
        config=config,
        Client=BudgetClient,
        Journal=BudgetJournal,
        Transport=BudgetTransport,
    )


def model_request(env, callback, provider):
    adapter = env.Transport(
        env.config,
        origin="http://127.0.0.1:8767",
        token="synthetic",
        progress=None,
        journal=env.journal,
        execution_id=env.task,
        callback=httpx.MockTransport(callback),
        upstream=httpx.MockTransport(provider),
    )
    with httpx.Client(transport=adapter) as client:
        return client.post(
            env.config.base_url + "/chat/completions",
            json=dict(
                model=env.config.model,
                messages=[dict(role="user", content="hello")],
                max_tokens=100,
                stream=False,
            ),
        )


def apply_callback(env, request):
    action = request.url.path.rsplit("/", 1)[1]
    getattr(env.wallet, action)(**json.loads(request.content), track="research")
    return httpx.Response(200, json={})


def recover_engine(env):
    journal = env.Journal(type(env.store)(env.store.directory))
    journal.recover_interrupted()
    client = env.Client(
        "http://127.0.0.1:8767",
        "synthetic",
        transport=httpx.MockTransport(lambda req: apply_callback(env, req)),
    )
    try:
        for _ in range(2):
            client.replay(journal)
    finally:
        client.close()
    return journal


@pytest.mark.parametrize(
    "fault", ["sent_503", "sent_response_lost", "reserve_response_lost", "reserve_before_commit"]
)
def test_engine_unsent_callback_failure_is_recovered_with_original_id(engine_context, fault):
    env = engine_context
    ids = set()

    def callback(request):
        action = request.url.path.rsplit("/", 1)[1]
        ids.add(json.loads(request.content)["identity"])
        if action == "settle" or action == "sent" and fault == "sent_503":
            return httpx.Response(503)
        if action == "reserve" and fault == "reserve_before_commit":
            raise httpx.ReadTimeout("lost callback")
        result = apply_callback(env, request)
        if fault == action + "_response_lost":
            raise httpx.ReadTimeout("lost callback")
        return result

    with pytest.raises((ValueError, httpx.ReadTimeout)):
        model_request(env, callback, lambda req: pytest.fail("provider must not be called"))
    assert len(ids) == 1
    assert len(env.journal.pending()) == 1
    env.now[0] += 86400
    journal = recover_engine(env)
    assert journal.pending() == []
    assert env.wallet.summary()["reserved"] == dict(tokens=0, cost_nusd=0)
    assert env.wallet.summary()["used"] == dict(tokens=0, cost_nusd=0)
    if fault == "reserve_before_commit":
        with pytest.raises(SiteBudgetError):
            env.wallet.reserve(next(iter(ids)), tokens=100, cost_nusd=100, track="research")


def test_engine_repeated_sent_callback_failures_refund_immediately(engine_context):
    env = engine_context

    def callback(request):
        if request.url.path.endswith("/sent"):
            return httpx.Response(503)
        return apply_callback(env, request)

    for _ in range(2):
        with pytest.raises(ValueError, match="budget_unavailable"):
            model_request(env, callback, lambda req: pytest.fail("provider must not be called"))
    assert env.journal.pending() == []
    assert env.wallet.summary()["reserved"]["tokens"] == 0


@pytest.mark.parametrize("lost_response", [False, True])
def test_engine_durable_receipt_replays_without_calling_provider_again(
    engine_context, lost_response
):
    env = engine_context
    paid = []

    def provider(request):
        paid.append(1)
        return httpx.Response(
            200,
            json={
                "usage": {
                    "prompt_tokens": 5,
                    "completion_tokens": 5,
                    "opencode": {"billing_source": "go", "list_cost": "0.00000001"},
                }
            },
        )

    def callback(request):
        if request.url.path.endswith("/settle"):
            if lost_response:
                apply_callback(env, request)
                raise httpx.ReadTimeout("lost acknowledgement")
            return httpx.Response(503)
        return apply_callback(env, request)

    assert model_request(env, callback, provider).status_code == 200
    assert len(env.journal.pending()) == 1
    recover_engine(env)
    assert paid == [1]
    assert env.wallet.summary()["used"] == dict(tokens=10, cost_nusd=10)
    assert env.wallet.summary()["reserved"] == dict(tokens=0, cost_nusd=0)


@pytest.mark.parametrize("sent", [False, True])
def test_engine_crash_recovers_preparing_but_never_refunds_unknown(engine_context, sent):
    env = engine_context
    identity = env.journal.create(env.task, tokens=100, cost_nusd=100)
    env.wallet.reserve(identity, tokens=100, cost_nusd=100, track="research")
    env.wallet.sent(identity, track="research")
    if sent:
        env.journal.sent(identity)
    env.now[0] += 86400
    recover_engine(env)
    assert env.wallet.summary()["reserved"]["tokens"] == (100 if sent else 0)


@pytest.mark.parametrize("breach", [False, True])
def test_next_day_unknown_or_frozen_budget_has_no_automatic_reset_promise(control, breach):
    now = [1_800_000_000.0]
    wallet = SiteBudget(control, SiteBudgetConfig("0.0000001", 100), clock=lambda: now[0])
    wallet.reserve("pending", tokens=100, cost_nusd=100, track="research")
    wallet.sent("pending")
    if breach:
        wallet.settle("pending", tokens=101, cost_nusd=101)
    now[0] += 86400
    with pytest.raises(SiteBudgetError, match="site_budget_exhausted"):
        wallet.reserve("next-day", tokens=1, cost_nusd=1, track="research")
    assert MESSAGE == "全站试用额度暂不可用，请稍后重试或联系管理员"


def test_zero_limit_and_clock_rollback_do_not_reopen_recorded_budget(control):
    with pytest.raises(SiteBudgetError):
        SiteBudget(control, SiteBudgetConfig("0", 100)).reserve(
            "zero", tokens=1, cost_nusd=0, track="research"
        )
    now = [datetime(2026, 12, 3, 15, 59, 59, tzinfo=timezone.utc).timestamp()]
    wallet = SiteBudget(control, SiteBudgetConfig("0.0000001", 100), clock=lambda: now[0])
    wallet.reserve("clock", tokens=100, cost_nusd=100, track="agent")
    wallet.sent("clock")
    wallet.settle("clock", tokens=100, cost_nusd=100)
    now[0] += 2
    assert wallet.summary()["used"]["tokens"] == 0
    now[0] -= 2
    assert wallet.summary()["used"]["tokens"] == 100
    with pytest.raises(SiteBudgetError):
        wallet.reserve("rollback", tokens=1, cost_nusd=1, track="agent")
