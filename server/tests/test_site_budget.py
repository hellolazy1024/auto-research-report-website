"""Real SQLite wallet concurrency and configuration/admission regression tests."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import test_agent_runtime_and_sse as runtime_tests
import test_phase2b_fault_matrix_e2e as matrix
from test_agent_v4_storage_and_kb import OWNER, baseline

from research_workbench.agent_storage import ControlPlaneStore, migrate_control_plane_to_v4
from research_workbench.auth import AuthStore
from research_workbench.auth.models import AuthConfig
from research_workbench.config import AgentConfig, WorkbenchConfig
from research_workbench.quota_sync import sync_quotas
from research_workbench.runner import CONFIG_KEYS
from research_workbench.site_budget import SiteBudget, SiteBudgetConfig, SiteBudgetError
from research_workbench.site_budget_api import SiteBudgetBoundary

runtime_env = runtime_tests.env
templates = matrix.templates
worlds = matrix.worlds


@pytest.fixture
def control(tmp_path):
    path = tmp_path / "workbench.sqlite3"
    baseline(path)
    migrate_control_plane_to_v4(path)
    store = ControlPlaneStore(path)
    with store.transaction() as db:
        for i in range(3):
            db.execute(
                "INSERT INTO wb_auth_members(user_id,github_id,github_login,is_admin,status,daily_generation_limit,active_job_limit,created_at,role) VALUES(?,?,?,0,'active',10,2,1,'researcher')",
                (OWNER if i == 0 else str(i), i + 10, "member"),
            )
    return store


def wallet(control, **kw):
    return SiteBudget(control, SiteBudgetConfig("0.0000001", 100), **kw)


def test_agent_paid_calls_share_research_wallet_and_settle(runtime_env):
    env = runtime_env
    env.control.site_budget = w = wallet(env.control)
    w.reserve("research", tokens=70, cost_nusd=70, track="research")
    turn = runtime_tests.reserve(env)
    call = env.ledger.prepare_call(turn["turn_id"], 1, site_tokens=30, site_cost_nusd=30)
    env.ledger.mark_call_sent_unknown(call["call_id"])
    with pytest.raises(runtime_tests.AgentRuntimeError) as caught:
        env.ledger.prepare_call(turn["turn_id"], 2, site_tokens=1, site_cost_nusd=1)
    assert caught.value.code == "site_budget_exhausted"
    env.ledger.complete_call(call["call_id"], input_tokens=5, output_tokens=5, cost_nusd=10)
    assert w.summary()["used"] == dict(tokens=10, cost_nusd=10)
    assert w.summary()["reserved"] == dict(tokens=70, cost_nusd=70)
    call2 = env.ledger.prepare_call(turn["turn_id"], 2, site_tokens=20, site_cost_nusd=20)
    env.ledger.mark_call_not_started(call2["call_id"])
    assert w.summary()["reserved"] == dict(tokens=70, cost_nusd=70)


def test_failed_agent_intent_refunds_site_reservation(runtime_env, monkeypatch):
    env = runtime_env
    env.control.site_budget = w = wallet(env.control)
    turn = runtime_tests.reserve(env)

    def fail(*args, **kw):
        raise RuntimeError("injected failure")

    monkeypatch.setattr(env.control, "record_agent_call", fail)
    with pytest.raises(RuntimeError):
        env.ledger.prepare_call(turn["turn_id"], 1, site_tokens=30, site_cost_nusd=30)
    assert w.summary()["reserved"] == dict(tokens=0, cost_nusd=0)


def test_admin_summary_and_new_turn_rejection_preserve_idempotency(worlds):
    world = worlds()
    assert world.request("GET", "/api/admin/site-budget").status_code == 403
    assert world.request("GET", "/api/admin/site-budget", owner=matrix.ADMIN).status_code == 200
    first = world.turn(key="same-turn")
    assert first.status_code == 201
    w = world.control.site_budget
    summary = w.summary()
    w.reserve(
        "research",
        tokens=summary["limits"]["tokens"],
        cost_nusd=summary["limits"]["cost_nusd"],
        track="research",
    )
    replay = world.turn(key="same-turn")
    assert replay.status_code == 201 and replay.json()["turnId"] == first.json()["turnId"]
    denied = world.turn(key="new-turn")
    assert denied.status_code == 429
    assert denied.json()["detail"]["code"] == "site_budget_exhausted"


def test_atomic_competing_tracks_and_restart(control):
    def reserve(i):
        try:
            wallet(control).reserve(
                str(i), tokens=10, cost_nusd=10, track="agent" if i % 2 else "research"
            )
            return True
        except SiteBudgetError as exc:
            assert exc.code == "site_budget_exhausted"
            return False

    with ThreadPoolExecutor(max_workers=12) as pool:
        assert sum(pool.map(reserve, range(30))) == 10
    assert wallet(control).summary()["reserved"] == dict(tokens=100, cost_nusd=100)


@pytest.mark.parametrize("tokens,cost", [(101, 1), (1, 101)])
def test_each_limit_rejects_without_mutation(control, tokens, cost):
    w = wallet(control)
    with pytest.raises(SiteBudgetError, match="site_budget_exhausted"):
        w.reserve("call", tokens=tokens, cost_nusd=cost, track="research")
    assert w.summary()["reserved"] == dict(tokens=0, cost_nusd=0)


def test_release_definitive_failure_idempotence_and_breach(control):
    w = wallet(control)
    values = dict(tokens=30, cost_nusd=50, track="agent")
    assert w.reserve("a", **values) == w.reserve("a", **values)
    w.sent("a")
    w.settle("a", tokens=0, cost_nusd=0, not_sent=True)
    w.settle("a", tokens=0, cost_nusd=0, not_sent=True)
    assert w.summary()["reserved"] == dict(tokens=0, cost_nusd=0)
    with pytest.raises(SiteBudgetError, match="idempotency_conflict"):
        w.sent("a")
    w.reserve("b", **values)
    w.sent("b")
    w.settle("b", tokens=10, cost_nusd=51)
    assert w.summary()["used"] == dict(tokens=10, cost_nusd=51)
    with pytest.raises(SiteBudgetError):
        w.reserve("c", tokens=1, cost_nusd=1, track="research")


def test_beijing_midnight_keeps_unknown_liability_then_settles_original_day(control):
    now = [datetime(2026, 12, 3, 15, 59, 59, tzinfo=timezone.utc).timestamp()]
    w = wallet(control, clock=lambda: now[0])
    w.reserve("old", tokens=100, cost_nusd=100, track="research")
    w.sent("old")
    now[0] += 2
    assert w.summary()["day"] == "2026-12-04"
    with pytest.raises(SiteBudgetError):
        w.reserve("new", tokens=1, cost_nusd=1, track="agent")
    w.settle("old", tokens=20, cost_nusd=30)
    assert w.summary()["used"] == dict(tokens=0, cost_nusd=0)
    w.reserve("new", tokens=100, cost_nusd=100, track="agent")
    now[0] -= 2
    assert w.summary()["used"] == dict(tokens=20, cost_nusd=30)


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-1", "0.0000000001", True, "1000001"])
def test_invalid_money(value):
    with pytest.raises(ValueError):
        SiteBudgetConfig(value)
    with pytest.raises(ValueError):
        AgentConfig(default_usd_limit=value)


@pytest.mark.parametrize("value", [True, -1, "1.5", "NaN", 1.5, 10**16])
def test_invalid_tokens(value):
    with pytest.raises(ValueError):
        SiteBudgetConfig(daily_token_limit=value)
    with pytest.raises(ValueError):
        AgentConfig(default_token_limit=value)


def test_config_and_default_sync_preserves_concurrency_and_blocked_state(control, tmp_path):
    env = {
        "WORKBENCH_ORIGIN": "https://research.example",
        "WORKBENCH_DATA_DIR": str(tmp_path / "data"),
        "WORKBENCH_SITE_DAILY_USD_LIMIT": "30",
        "WORKBENCH_SITE_DAILY_TOKEN_LIMIT": "10000000",
        "WORKBENCH_AGENT_DEFAULT_TURN_LIMIT": "10000",
        "WORKBENCH_AGENT_DEFAULT_TOKEN_LIMIT": "100000000",
        "WORKBENCH_AGENT_DEFAULT_USD_LIMIT": "1000",
    }
    assert set(env) <= CONFIG_KEYS
    config = WorkbenchConfig.from_env(env)
    defaults = config.agent.quota_defaults()
    args = dict(daily_limit=1000, active_limit=1)
    assert sync_quotas(control, defaults, **args)["seeded"] == 7
    with control.transaction() as db:
        db.execute(
            "UPDATE wb_agent_meta SET execution_limit=3,daily_turn_limit=42 WHERE owner_user_id=?",
            (OWNER,),
        )
    assert sync_quotas(control, defaults, **args)["seeded"] == 0
    sync_quotas(control, defaults, reset_existing=True, **args)
    with control.connection() as db:
        assert tuple(
            db.execute(
                "SELECT daily_turn_limit,execution_limit FROM wb_agent_meta WHERE owner_user_id=?",
                (OWNER,),
            ).fetchone()
        ) == (10000, 3)
    with control.transaction() as db:
        db.execute(
            "UPDATE wb_agent_meta SET state='blocked',daily_turn_limit=0 WHERE owner_user_id=?",
            (OWNER,),
        )
    sync_quotas(control, defaults, reset_existing=True, **args)
    with control.connection() as db:
        assert (
            db.execute(
                "SELECT daily_turn_limit FROM wb_agent_meta WHERE owner_user_id=?", (OWNER,)
            ).fetchone()[0]
            == 0
        )


def test_new_registration_receives_current_defaults(control):
    defaults = AgentConfig(default_turn_limit=1234).quota_defaults()
    auth = AuthStore(control.database_path, agent_quota_defaults=defaults)
    config = AuthConfig(workbench_origin="https://research.example")
    auth.register_local("new_member", "hash", "New", config)
    with control.connection() as db:
        assert (
            db.execute(
                "SELECT daily_turn_limit FROM wb_agent_meta JOIN wb_auth_members ON user_id=owner_user_id WHERE username='new_member'"
            ).fetchone()[0]
            == 1234
        )


@pytest.mark.parametrize(
    "peer,headers,status",
    [
        ("127.0.0.1", [], 401),
        ("198.51.100.1", [(b"authorization", b"Bearer " + b"x" * 32)], 401),
        (
            "127.0.0.1",
            [(b"authorization", b"Bearer " + b"x" * 32), (b"origin", b"https://evil.test")],
            401,
        ),
        ("127.0.0.1", [(b"authorization", b"Bearer " + b"x" * 32)], 429),
    ],
)
def test_internal_callback_auth_and_exhausted_code(control, tmp_path, peer, headers, status):
    config = SimpleNamespace(
        engine=SimpleNamespace(token="x" * 32), maintenance=False, data_dir=tmp_path
    )
    owner = SimpleNamespace(state=SimpleNamespace(site_budget=wallet(control)))
    boundary = SiteBudgetBoundary(None, owner=owner, config=config)

    async def run():
        messages = []

        async def receive():
            return {
                "type": "http.request",
                "body": json.dumps(dict(identity="x", tokens=101, cost_nusd=1)).encode(),
            }

        async def send(message):
            messages.append(message)

        await boundary(
            dict(
                type="http",
                path="/internal/site-budget/reserve",
                method="POST",
                client=(peer, 1),
                headers=headers,
            ),
            receive,
            send,
        )
        assert messages[0]["status"] == status
        if status == 429:
            assert json.loads(messages[1]["body"])["detail"]["code"] == "site_budget_exhausted"

    asyncio.run(run())
