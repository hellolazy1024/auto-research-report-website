from concurrent.futures import ThreadPoolExecutor

import pytest
import test_agent_runtime_and_sse as runtime_tests
from test_agent_runtime_and_sse import OWNER, limits, reserve  # noqa: F401

from research_workbench.agent_runtime.sse import AgentRuntimeError
from research_workbench.site_budget import SiteBudget, SiteBudgetConfig


def prepare(env, turn, **kwargs):
    return env.ledger.prepare_optional_call(
        turn["turn_id"],
        site_tokens=1000,
        site_cost_nusd=10000,
        model_id="deepseek-v4.1-flash",
        canonical_id="opencode/deepseek-v4.1-flash",
        **kwargs,
    )


def test_optional_reservation_is_idempotent_and_unsent_releases_personal(env):
    turn = reserve(env, reserved_tokens=100, reserved_cost_nusd=100)
    call = prepare(env, turn)
    assert call["created"]
    assert not prepare(env, turn)["created"]
    assert env.ledger.turn(turn["turn_id"])["reserved_tokens"] == 1100
    env.ledger.mark_call_sent_unknown(call["call_id"])
    env.ledger.mark_call_provably_unsent(call["call_id"])
    env.ledger.mark_call_provably_unsent(call["call_id"])
    assert env.ledger.turn(turn["turn_id"])["reserved_tokens"] == 100
    assert env.ledger.turn(turn["turn_id"])["charged_turn"] == 1


def test_optional_personal_failure_is_atomic(env):
    turn = reserve(env, reserved_tokens=100)
    limits(env, daily_token_limit=200)
    with pytest.raises(AgentRuntimeError):
        prepare(env, turn)
    assert env.ledger.turn(turn["turn_id"])["reserved_tokens"] == 100
    with env.control.connection() as db:
        assert db.execute("SELECT count(*) FROM wb_agent_calls").fetchone()[0] == 0
        assert not db.execute(
            "SELECT 1 FROM wb_runtime_meta WHERE key LIKE 'memory_call:v2:%'"
        ).fetchone()


def test_optional_uses_next_index_and_unknown_stays_reserved(env):
    turn = reserve(env)
    first = env.ledger.prepare_call(turn["turn_id"], 7)
    env.ledger.mark_call_not_started(first["call_id"])
    call = prepare(env, turn)
    assert call["call_id"].endswith(":8")
    env.ledger.mark_call_sent_unknown(call["call_id"])
    assert env.ledger.settle_turn_if_reconciled(turn["turn_id"])["settlement_state"] == "pending"
    assert env.ledger.turn(turn["turn_id"])["reserved_tokens"] == 1000


env = runtime_tests.env


@pytest.mark.parametrize("sent", [False, True])
def test_terminal_recovery_releases_only_provably_unsent_optional_work(env, sent):
    env.control.site_budget = wallet = SiteBudget(
        env.control, SiteBudgetConfig("30", 1000000), clock=env.clock
    )
    turn = reserve(env, reserved_tokens=100, reserved_cost_nusd=100)
    call = prepare(env, turn)
    if sent:
        env.ledger.mark_call_sent_unknown(call["call_id"])
    result = env.ledger.settle_turn_if_reconciled(turn["turn_id"], finalize_optional=True)
    assert result["settlement_state"] == ("pending" if sent else "settled")
    assert env.ledger.get_call(call["call_id"])["state"] == (
        "sent_unknown" if sent else "not_started"
    )
    assert wallet.summary()["reserved"]["cost_nusd"] == (10000 if sent else 0)
    assert env.ledger.turn(turn["turn_id"])["reserved_tokens"] == (1100 if sent else 100)
    env.ledger.settle_turn_if_reconciled(turn["turn_id"], finalize_optional=True)
    assert wallet.summary()["reserved"]["cost_nusd"] == (10000 if sent else 0)


def test_terminal_cleanup_rolls_back_both_wallets_on_failure(env, monkeypatch):
    env.control.site_budget = wallet = SiteBudget(
        env.control, SiteBudgetConfig("30", 1000000), clock=env.clock
    )
    turn = reserve(env, reserved_tokens=100, reserved_cost_nusd=100)
    call = prepare(env, turn)
    original = env.ledger._release_optional

    def interrupted(db, call_id):
        original(db, call_id)
        raise RuntimeError("interrupted local settlement")

    monkeypatch.setattr(env.ledger, "_release_optional", interrupted)
    with pytest.raises(RuntimeError):
        env.ledger.settle_turn_if_reconciled(turn["turn_id"], finalize_optional=True)
    assert env.ledger.get_call(call["call_id"])["state"] == "prepared"
    assert wallet.summary()["reserved"]["cost_nusd"] == 10000
    assert env.ledger.turn(turn["turn_id"])["reserved_tokens"] == 1100
    monkeypatch.setattr(env.ledger, "_release_optional", original)
    assert (
        env.ledger.settle_turn_if_reconciled(turn["turn_id"], finalize_optional=True)[
            "settlement_state"
        ]
        == "settled"
    )
    assert wallet.summary()["reserved"]["cost_nusd"] == 0


def test_terminal_cleanup_waits_for_settlement_lock_after_optional_deadline(env):
    import threading
    import time

    from research_workbench.agent_runtime.ledger import _LEDGER_LOCK
    from research_workbench.agent_storage.optional_work import bounded_work

    turn = reserve(env, reserved_tokens=100, reserved_cost_nusd=100)
    call = prepare(env, turn)
    with pytest.raises(TimeoutError):
        with bounded_work(time.monotonic() - 1):
            env.ledger.mark_call_provably_unsent(call["call_id"])
    entered, release = threading.Event(), threading.Event()

    def hold():
        with _LEDGER_LOCK:
            entered.set()
            assert release.wait(5)

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(hold)
        assert entered.wait(5)
        cleanup = pool.submit(
            env.ledger.settle_turn_if_reconciled, turn["turn_id"], finalize_optional=True
        )
        release.set()
        holder.result()
        assert cleanup.result()["settlement_state"] == "settled"
    assert env.ledger.get_call(call["call_id"])["state"] == "not_started"


def test_optional_site_failure_rolls_back_personal_and_call(env):
    env.control.site_budget = wallet = SiteBudget(
        env.control, SiteBudgetConfig("0.000001", 500), clock=env.clock
    )
    turn = reserve(env, reserved_tokens=100)
    with pytest.raises(AgentRuntimeError):
        prepare(env, turn)
    assert env.ledger.turn(turn["turn_id"])["reserved_tokens"] == 100
    assert wallet.summary()["reserved"] == dict(tokens=0, cost_nusd=0)
    with env.control.connection() as db:
        assert not db.execute("SELECT 1 FROM wb_agent_calls").fetchone()


def test_last_site_budget_is_reserved_by_only_one_optional_call(env):
    env.control.site_budget = wallet = SiteBudget(
        env.control, SiteBudgetConfig("0.00001", 1000), clock=env.clock
    )
    turns = [reserve(env), reserve(env)]

    def attempt(turn):
        try:
            return prepare(env, turn)
        except AgentRuntimeError as exc:
            assert exc.code == "site_budget_exhausted"
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = list(pool.map(attempt, turns))
    assert sum(call is not None for call in calls) == 1
    assert wallet.summary()["reserved"] == dict(tokens=1000, cost_nusd=10000)
    assert sum(env.ledger.turn(turn["turn_id"])["reserved_tokens"] for turn in turns) == 1000


def test_optional_work_never_waits_for_a_busy_ledger_lock():
    import threading
    from time import monotonic

    from research_workbench.agent_storage.optional_work import bounded_work, lock_scope

    lock = threading.Lock()
    lock.acquire()
    try:
        started = monotonic()
        with pytest.raises(TimeoutError), bounded_work(started + 6):
            with lock_scope(lock):
                pytest.fail("busy lock was admitted")
        assert monotonic() - started < 0.25
    finally:
        lock.release()


def test_connection_close_cannot_unlink_sidecars_during_another_open(env, monkeypatch):
    import threading

    from research_workbench.agent_storage import control_schema

    ready, close_requested, closed = (threading.Event() for _ in range(3))
    checking, release_check = threading.Event(), threading.Event()
    checker = []
    original = control_schema._check_sidecars

    def inspect(*args):
        if checker == [threading.get_ident()] and not checking.is_set():
            checking.set()
            assert release_check.wait(5)
        return original(*args)

    monkeypatch.setattr(control_schema, "_check_sidecars", inspect)

    def owner():
        with env.control.connection():
            ready.set()
            assert close_requested.wait(5)
        closed.set()

    def opener():
        checker.append(threading.get_ident())
        with env.control.connection() as db:
            assert db.execute("SELECT count(*) FROM wb_agent_meta").fetchone()[0] > 0

    with ThreadPoolExecutor(max_workers=2) as pool:
        holding = pool.submit(owner)
        assert ready.wait(5)
        opening = pool.submit(opener)
        try:
            assert checking.wait(5)
            close_requested.set()
            assert not closed.wait(0.1)
        finally:
            release_check.set()
            close_requested.set()
        holding.result(timeout=5)
        opening.result(timeout=5)
    assert closed.is_set()
