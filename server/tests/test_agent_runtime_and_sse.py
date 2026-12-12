"""Offline Phase 2B contracts against SQLite 3.42 and the real Phase 2A stores.

No live HTTP, provider, Engine, or production database is used. HTTP authentication
uses create_v4_session cookies even when the member dependency is injected. The
stream iterator is also exercised directly: ASGITransport buffers an entire SSE
response and cannot model two browsers disconnecting an unfinished response.
"""

import asyncio
import hashlib
import io
import json
import logging
import socket
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from research_workbench.agent_runtime import (
    AgentLedgerManager,
    AgentRuntimeError,
    AgentRuntimeService,
    build_agent_runtime_router,
)
from research_workbench.agent_runtime.engine import (
    SkillContext,
    SkillNotAllowedError,
    SkillOutput,
    SkillRegistry,
    SkillSpec,
    public_url,
)
from research_workbench.agent_runtime.ledger import request_digests
from research_workbench.agent_runtime.sse import (
    MAX_FRAME_BYTES,
    SAFE_ERROR_MESSAGES,
    SSE_HEADERS,
    EventJournal,
    encode_sse_frame,
    split_message_delta_chunks,
)
from research_workbench.agent_runtime.workers import UnstartedTurnReconciler, safe_health
from research_workbench.agent_storage import (
    ControlPlaneStore,
    UserKBStore,
    migrate_control_plane_to_v4,
    purge_deleted_report,
)
from research_workbench.agent_storage.control_schema import ControlStoreError
from research_workbench.auth import AuthStore
from research_workbench.auth.models import AuthConfig, CurrentMember
from research_workbench.auth.security import csrf_token, fingerprint
from research_workbench.research.config import ResearchConfig
from research_workbench.research.schema import CATALOG_SCHEMA
from research_workbench.research.storage import ResearchStore
from research_workbench.retrieval.systemone_client import (
    AsyncSystemOneDecisionClient,
    ChoiceResult,
    NoulResult,
    SystemOneTransportError,
    SystemOneUsage,
)

OWNER = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
ADMIN = "33333333-3333-4333-8333-333333333333"


def baseline(path):
    fixtures = Path(__file__).parent / "fixtures"
    with closing(sqlite3.connect(path)) as db:
        db.executescript((fixtures / "auth/legacy-auth-v1.sql").read_text())
        db.executescript((fixtures / "archive_v2.sql").read_text())
        db.executescript(CATALOG_SCHEMA)
        db.execute("DROP TABLE migration_unrelated_private_sentinel")
        db.execute("CREATE TABLE wb_runtime_meta(key TEXT PRIMARY KEY,value TEXT)")
        db.execute("UPDATE wb_research_meta SET version=3")
        db.commit()
    AuthStore(path).initialize()


class OfflineClient:
    """Sync convenience for completed responses; transport remains fully ASGI."""

    def __init__(self, app, *, base_url, headers=None):
        self.app, self.base_url, self.headers = app, base_url, headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def request(self, method, path, **kwargs):
        async def send():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app),
                base_url=self.base_url,
                headers=self.headers,
            ) as client:
                return await client.request(method, path, **kwargs)

        return asyncio.run(send())

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, **kwargs):
        return self.request("POST", path, **kwargs)

    def patch(self, path, **kwargs):
        return self.request("PATCH", path, **kwargs)


ORIGIN = "https://workbench.sage.org.ai"
PRIVATE = "private-query-unpublished-89137"
REPORT = str(uuid4())
VIEWER = "55555555-5555-4555-8555-555555555555"


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 1, 17, tzinfo=timezone.utc).timestamp()

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("Live networking is forbidden")

    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(socket, "getaddrinfo", denied)


@pytest.fixture
def env(tmp_path):
    assert sqlite3.sqlite_version_info >= (3, 42, 0)
    clock = Clock()
    path = tmp_path / "workbench.sqlite3"
    baseline(path)
    migrate_control_plane_to_v4(path)
    control = ControlPlaneStore(path, clock=clock)
    members, tokens = {}, {}
    with control.transaction() as db:
        for index, (owner, role) in enumerate(
            ((OWNER, "researcher"), (OTHER, "researcher"), (ADMIN, "admin"), (VIEWER, "viewer"))
        ):
            db.execute(
                "INSERT INTO wb_auth_members(user_id,github_id,github_login,is_admin,status,daily_generation_limit,active_job_limit,created_at,role) VALUES(?,?,?,?,'active',10,2,?,?)",
                (owner, 9001 + index, f"member{index}", int(role == "admin"), clock(), role),
            )
            members[owner] = CurrentMember(
                owner, 9001 + index, f"member{index}", role == "admin", "active", 10, 2
            )
    for owner in members:
        control.configure_agent_meta(
            owner,
            daily_turn_limit=200,
            daily_token_limit=100_000_000,
            daily_cost_nusd_limit=100_000_000_000,
            execution_limit=200,
            stream_limit=2,
            burst_60s_limit=1000,
        )
        tokens[owner] = control.create_v4_session(owner)
    kb = UserKBStore(tmp_path, clock=clock)

    def resolver(user_id, *, connection):
        return dict(
            connection.execute(
                "SELECT * FROM wb_auth_members WHERE user_id=?", (user_id,)
            ).fetchone()
        )

    research = ResearchStore(
        path,
        clock=clock,
        member_resolver=resolver,
        config=ResearchConfig(
            artifact_root=tmp_path / "artifacts",
            deletion_journal=tmp_path / "research-deletions.jsonl",
        ),
    )
    studies = {}
    for owner in members:
        study = str(uuid4())
        with control.transaction() as db:
            db.execute(
                "INSERT INTO wb_research_studies VALUES(?,?,?,?,?,?,1)",
                (study, owner, "Study", "", clock(), clock()),
            )
        studies[owner] = study
    ledger = AgentLedgerManager(control, kb, clock=clock)
    yield SimpleNamespace(
        clock=clock,
        control=control,
        kb=kb,
        research=research,
        members=members,
        tokens=tokens,
        ledger=ledger,
        studies=studies,
    )
    kb.pool.close_all()


def limits(env, **values):
    with env.control.transaction() as db:
        current = dict(
            db.execute("SELECT * FROM wb_agent_meta WHERE owner_user_id=?", (OWNER,)).fetchone()
        )
    names = (
        "daily_turn_limit",
        "daily_token_limit",
        "daily_cost_nusd_limit",
        "execution_limit",
        "stream_limit",
        "burst_60s_limit",
    )
    env.control.configure_agent_meta(OWNER, **({key: current[key] for key in names} | values))


def reserve(env, *, owner=OWNER, session=None, key=None, **kwargs):
    session = session or env.kb.create_session(owner, study_id=env.studies[owner])
    return env.ledger.reserve_turn(
        owner,
        session,
        {"message": PRIVATE},
        idempotency_key=key or str(uuid4()),
        authz_version=env.control.get_member_authz(owner)["authz_version"],
        **kwargs,
    )


def service(env, **options):
    return AgentRuntimeService(
        control_store=env.control,
        kb_store=env.kb,
        research_store=env.research,
        clock=env.clock,
        heartbeat_seconds=0.03,
        **options,
    )


def app_for(env, *, owner=OWNER, config=True, **options):
    app = FastAPI()
    router = build_agent_runtime_router(
        member_dependency=lambda: env.members[owner],
        control_store=env.control,
        kb_store=env.kb,
        research_store=env.research,
        clock=env.clock,
        auth_config=AuthConfig(ORIGIN) if config else None,
        heartbeat_seconds=0.03,
        **options,
    )
    app.include_router(router)
    return app, router.service


def headers(env, owner=OWNER):
    return {
        "Cookie": f"__Host-workbench_session={env.tokens[owner]}",
        "Origin": ORIGIN,
        "X-CSRF-Token": csrf_token(env.tokens[owner]),
    }


def assert_unstarted_subscription(env, row):
    with env.control.connection() as db:
        assert [
            tuple(record)
            for record in db.execute("SELECT turn_id,state,started FROM wb_agent_usage_ledger")
        ] == [(row["turn_id"], "reserved", 0)]
        assert db.execute("SELECT COUNT(*) FROM wb_agent_calls").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM wb_agent_stream_leases").fetchone()[0] == 0
    with env.kb.connection(OWNER) as db:
        assert [record[0] for record in db.execute("SELECT turn_id FROM agent_turns")] == [
            row["turn_id"]
        ]
        assert db.execute("SELECT COUNT(*) FROM agent_messages").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM agent_turn_events").fetchone()[0] == 0


def terminal(env, row, *, text="hello", source_ids=()):
    journal = EventJournal(env.kb, clock=env.clock)
    journal.append(OWNER, row["turn_id"], "turn.started", {"sessionId": row["session_id"]})
    journal.append(
        OWNER,
        row["turn_id"],
        "message.delta",
        {"messageId": "m", "text": text},
        source_ids=source_ids,
    )
    env.ledger.settle_turn_if_reconciled(row["turn_id"])
    journal.append(
        OWNER,
        row["turn_id"],
        "turn.completed",
        {"status": "completed", "settlementState": "settled"},
    )
    return journal


def add_report(env, identity=REPORT, *, cutoff=None):
    cutoff = env.clock() + 30 * 86400 if cutoff is None else cutoff
    env.kb.upsert_kb_source(
        OWNER, identity, readable_until=cutoff, title="Evidence", study_id=env.studies[OWNER]
    )
    env.kb.upsert_kb_node(
        OWNER,
        f"{identity}:leaf",
        identity,
        source_version=1,
        level=3,
        body=PRIVATE + " evidence",
        study_id=env.studies[OWNER],
    )
    return identity


def frames(content):
    return [
        json.loads(line[6:]) for line in content.decode().splitlines() if line.startswith("data: ")
    ]


async def consume(iterator):
    result = []
    async for item in iterator:
        result.append(item)
    return b"".join(result)


def assert_research_confirmation_events(env, runtime, turn_id, card):
    events = runtime.journal.page(OWNER, turn_id, 0)
    called = next(event for event in events if event["event_type"] == "tool.called")
    result = next(event for event in events if event["event_type"] == "tool.result")
    assert json.loads(called["payload_json"]) == dict(
        tool="research_query",
        status="pending_confirmation",
        **{
            key: card[key]
            for key in (
                "callId",
                "confirmationHash",
                "argumentsDigest",
                "projectId",
                "query",
                "days",
                "confirmationExpiresAt",
            )
        },
    )
    assert called["seq"] < result["seq"]
    assert json.loads(result["payload_json"])["callId"] == card["callId"]
    assert json.loads(result["payload_json"])["result"] == card
    for event in events:
        assert len(event["payload_json"].encode()) <= 60_000
        assert len(runtime.journal.frame(OWNER, turn_id, event)) <= MAX_FRAME_BYTES
    with env.control.connection() as db:
        assert PRIVATE not in "\n".join(db.iterdump())


class FakeSystemOne(AsyncSystemOneDecisionClient):
    def __init__(self, *, failure=False, gate=None):
        super().__init__(
            "offline-placeholder",
            transport=httpx.MockTransport(lambda request: httpx.Response(500)),
        )
        self.calls = 0
        self.failure, self.gate = failure, gate
        self.entered = asyncio.Event()
        self.aborted = False

    async def _before(self):
        self.calls += 1
        self.entered.set()
        if self.failure:
            raise SystemOneTransportError("timeout", delivery_state="sent_unknown")
        try:
            if self.gate:
                await self.gate.wait()
        except asyncio.CancelledError:
            self.aborted = True
            raise

    async def noul(self, state, questions, **kwargs):
        await self._before()
        return NoulResult(self.model, {key: 0.9 for key in questions}, SystemOneUsage(7, 0, 294))

    async def choice(self, state, criteria, **kwargs):
        await self._before()
        first = next(iter(criteria))
        return ChoiceResult(
            self.model,
            "best_evidence",
            first,
            0.9,
            {key: 1 / len(criteria) for key in criteria},
            SystemOneUsage(7, 0, 294),
        )


@pytest.mark.parametrize(
    "budget", ["daily_turn_limit", "daily_token_limit", "daily_cost_nusd_limit", "execution_limit"]
)
def test_100_concurrent_reservations_exact_budget(env, budget):
    limits(env, **{budget: 7 if budget in {"daily_turn_limit", "execution_limit"} else 70})
    session = env.kb.create_session(OWNER)
    gate = threading.Barrier(100)

    def worker(index):
        gate.wait()
        try:
            return reserve(
                env, session=session, key=str(index), reserved_tokens=10, reserved_cost_nusd=10
            )
        except AgentRuntimeError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=100) as pool:
        result = list(pool.map(worker, range(100)))
    assert sum(isinstance(row, dict) for row in result) == 7
    assert result.count("quota_exceeded") == 93
    assert env.control.get_daily_usage_summary(OWNER) == dict(turns=7, tokens=70, cost_nusd=70)


def test_100_same_key_one_turn_and_private_message(env, monkeypatch):
    session = env.kb.create_session(OWNER)
    original = env.control.reserve_agent_turn
    attempts = 0

    def transient(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            raise sqlite3.OperationalError("database is locked")
        return original(*args, **kwargs)

    monkeypatch.setattr(env.control, "reserve_agent_turn", transient)
    with ThreadPoolExecutor(max_workers=100) as pool:
        rows = list(pool.map(lambda _: reserve(env, session=session, key="same"), range(100)))
    assert len({row["turn_id"] for row in rows}) == 1
    assert sum(row["created"] for row in rows) == 1
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT COUNT(*) FROM agent_turns").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM agent_messages").fetchone()[0] == 1


@pytest.mark.parametrize("change", ["body", "session"])
def test_idempotency_conflict_never_calls_model(env, change):
    async def scenario():
        model = FakeSystemOne()
        app, runtime = app_for(env, systemone_client=model)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            sid = (await client.post("/api/agent/sessions", json={})).json()["sessionId"]
            path = f"/api/agent/sessions/{sid}/turns"
            first = await client.post(
                path, json={"message": PRIVATE}, headers={"Idempotency-Key": "one"}
            )
            assert first.status_code == 201
            if change == "session":
                sid = (await client.post("/api/agent/sessions", json={})).json()["sessionId"]
                path = f"/api/agent/sessions/{sid}/turns"
            second = await client.post(
                path,
                json={"message": "changed" if change == "body" else PRIVATE},
                headers={"Idempotency-Key": "one"},
            )
            assert second.status_code == 409
            assert second.json()["detail"]["code"] == "idempotency_conflict"
            assert model.calls == 0
        await runtime.aclose()
        await model.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("state", ["missing", "blocked", "deleting"])
def test_fail_closed_agent_meta(env, state):
    with env.control.transaction() as db:
        if state == "missing":
            db.execute("DELETE FROM wb_agent_meta WHERE owner_user_id=?", (OWNER,))
        else:
            db.execute("UPDATE wb_agent_meta SET state=? WHERE owner_user_id=?", (state, OWNER))
    with pytest.raises(AgentRuntimeError) as caught:
        reserve(env)
    assert (caught.value.status_code, caught.value.code) == (403, "forbidden")


@pytest.mark.parametrize("value", [True, False, 1.0, -1, 2**63])
def test_strict_integer_ledger(env, value):
    with pytest.raises(AgentRuntimeError) as caught:
        reserve(env, reserved_cost_nusd=value)
    assert caught.value.code == "invalid_request"


@pytest.mark.parametrize("key", ["", "has space", "line\n", "\t", "é", "x" * 129, ["a", "b"], True])
def test_strict_idempotency_keys(env, key):
    with pytest.raises(AgentRuntimeError):
        reserve(env, key=key if key != "" else " ")


def test_crash_between_control_and_private_reuses_turn_then_orphan_release(env, monkeypatch):
    session = env.kb.create_session(OWNER)
    materialize = env.ledger._materialize

    def crash(*_):
        raise RuntimeError("simulated crash")

    monkeypatch.setattr(env.ledger, "_materialize", crash)
    with pytest.raises(RuntimeError):
        reserve(env, session=session, key="crash")
    with env.control.connection() as db:
        tid = db.execute(
            "SELECT turn_id FROM wb_agent_usage_ledger WHERE owner_user_id=?", (OWNER,)
        ).fetchone()[0]
    monkeypatch.setattr(env.ledger, "_materialize", materialize)
    row = reserve(env, session=session, key="crash")
    assert row["turn_id"] == tid and row["created"] is False
    assert reserve(env, session=session, key="crash")["turn_id"] == tid
    assert env.ledger.release_if_unstarted(tid)
    orphan = str(uuid4())
    digest = request_digests(session, {"message": PRIVATE}, "orphan")
    env.control.reserve_agent_turn(
        OWNER,
        session,
        idempotency_digest=digest[0],
        request_digest=digest[1],
        authz_version=1,
        reserved_tokens=10,
        reserved_cost_nusd=100,
        price_version="v1",
        turn_id=orphan,
    )
    assert env.ledger.reconcile_unstarted_turns(OWNER) == [orphan]
    assert env.ledger.turn(orphan)["state"] == "released"


def test_unknown_send_and_late_usage_exactly_once(env, monkeypatch):
    row = reserve(env, reserved_tokens=20, reserved_cost_nusd=1000)
    call = env.ledger.prepare_call(row["turn_id"], 1)
    assert not env.ledger.release_if_unstarted(row["turn_id"])
    assert env.ledger.settle_turn_if_reconciled(row["turn_id"])["settlement_state"] == "pending"
    env.ledger.mark_call_sent_unknown(call["call_id"])
    assert env.ledger.prepare_call(row["turn_id"], 1)["created"] is False
    with pytest.raises(AgentRuntimeError):
        env.ledger.mark_call_not_started(call["call_id"])
    assert env.ledger.settle_turn_if_reconciled(row["turn_id"])["settlement_state"] == "pending"
    assert env.ledger.turn(row["turn_id"])["state"] == "running"
    original, calls = env.control.settle_agent_turn, []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(env.control, "settle_agent_turn", counted)
    for _ in range(3):
        result = env.ledger.reconcile_call_usage(
            call["call_id"], input_tokens=10, output_tokens=2, cached_tokens=5, cost_nusd=420
        )
        assert result["settlement_state"] == "settled"
    assert calls == [1]
    assert env.control.get_daily_usage_summary(OWNER) == dict(turns=1, tokens=12, cost_nusd=420)
    with pytest.raises(AgentRuntimeError) as caught:
        env.ledger.reconcile_call_usage(
            call["call_id"], input_tokens=11, output_tokens=2, cost_nusd=420
        )
    assert caught.value.code == "idempotency_conflict"
    with pytest.raises(AgentRuntimeError):
        env.ledger.settle_turn_if_reconciled(row["turn_id"], error_code="cancelled")


def test_prepared_can_be_not_started_but_not_completed(env):
    row = reserve(env)
    call = env.ledger.prepare_call(row["turn_id"], 0)
    with pytest.raises(AgentRuntimeError):
        env.ledger.complete_call(call["call_id"], input_tokens=1, output_tokens=0, cost_nusd=42)
    env.ledger.mark_call_not_started(call["call_id"])
    env.ledger.mark_call_not_started(call["call_id"])
    assert env.ledger.settle_turn_if_reconciled(row["turn_id"])["settlement_state"] == "settled"


def test_dual_track_http_and_direct_shanghai_vs_utc(env):
    reserve(env, reserved_tokens=10, reserved_cost_nusd=42)
    with env.control.transaction() as db:
        db.execute(
            "INSERT INTO wb_research_usage VALUES(?,?,?,?,?,1,0,'complete')",
            (str(uuid4()), OWNER, env.studies[OWNER], "2026-12-02", env.clock()),
        )
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        response = client.get("/api/agent/usage")
    assert response.status_code == 200
    data = response.json()
    assert data["track1"]["timezone"] == "Asia/Shanghai"
    assert data["track1"]["day"] == "2026-12-02"
    assert data["track1"]["resetsAt"] == "2026-12-02T16:00:00Z"
    assert data["track1"]["charged"] == data["track1"]["succeeded"] == 1
    assert data["track2"]["day"] == "2026-12-01"
    assert data["track2"]["resetsAt"] == "2026-12-02T00:00:00Z"
    assert data["track2"]["used"]["activeExecutions"] == 1
    direct = env.ledger.get_dual_track_usage(env.members[OWNER])
    for key in direct["track1"]:
        assert direct["track1"][key] == data["track1"][key]


def test_sse_exact_wire_utf8_chunks_and_unique_terminal(env):
    row = reserve(env)
    text = "研究😀\n\r\u2028\u2029" * 12_000
    assert len(text.encode()) > 150 * 1024
    journal = EventJournal(env.kb, clock=env.clock)
    chunks = list(
        split_message_delta_chunks(text, turn_id=row["turn_id"], message_id="m", at=env.clock())
    )
    assert "".join(chunk["text"] for chunk in chunks) == text
    for seq, chunk in enumerate(chunks, 1):
        frame = encode_sse_frame(row["turn_id"], seq, "message.delta", chunk, at=env.clock())
        assert len(frame) <= MAX_FRAME_BYTES
        assert frame.startswith(
            f"id: {row['turn_id']}:{seq}\nevent: message.delta\ndata: ".encode()
        )
        assert len(frame.splitlines()) == 4
        journal.append(OWNER, row["turn_id"], "message.delta", chunk)
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT MAX(length(CAST(payload_json AS BLOB))) FROM agent_turn_events"
            ).fetchone()[0]
            <= 60_000
        )
    journal.append(
        OWNER, row["turn_id"], "turn.completed", dict(status="completed", settlementState="settled")
    )
    for event in ("turn.completed", "message.delta"):
        with pytest.raises(AgentRuntimeError):
            journal.append(
                OWNER,
                row["turn_id"],
                event,
                dict(status="completed", settlementState="settled")
                if event == "turn.completed"
                else {"text": "later"},
            )


@pytest.mark.parametrize(
    "payload",
    [
        {"phase": "private thought", "status": "started"},
        {"phase": "planning", "status": "unknown"},
        {"phase": "planning", "status": "started", "text": PRIVATE},
    ],
)
def test_thinking_never_accepts_free_text(env, payload):
    row = reserve(env)
    with pytest.raises(AgentRuntimeError):
        EventJournal(env.kb).append(OWNER, row["turn_id"], "thinking.delta", payload)


def test_sse_headers_and_resume_http(env):
    row = reserve(env)
    terminal(env, row)
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        response = client.get(
            f"/api/agent/turns/{row['turn_id']}/events",
            headers={"Last-Event-ID": f"{row['turn_id']}:1"},
        )
    assert response.status_code == 200
    for key, value in SSE_HEADERS.items():
        assert response.headers[key] == value
    data = frames(response.content)
    assert [entry["seq"] for entry in data] == [2, 3]
    assert data[-1]["payload"]["status"] == "completed"


def test_same_origin_get_without_origin_is_still_forbidden(env):
    row = reserve(env)
    answer = Mock(return_value="must not execute")
    app, _ = app_for(env, answer_generator=answer)
    # Model the actual same-origin browser GET: Cookie and CSRF, but no Origin.
    values = {
        "Cookie": f"__Host-workbench_session={env.tokens[OWNER]}",
        "X-CSRF-Token": csrf_token(env.tokens[OWNER]),
        "Sec-Fetch-Site": "same-origin",
        "Accept": "text/event-stream",
    }
    with OfflineClient(app, base_url=ORIGIN, headers=values) as client:
        response = client.get(f"/api/agent/turns/{row['turn_id']}/events")
    assert "Origin" not in response.request.headers
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "forbidden"
    answer.assert_not_called()
    assert_unstarted_subscription(env, row)


def test_post_events_starts_existing_turn_and_resumes_without_reserving(env, monkeypatch):
    async def scenario():
        answer = Mock(return_value="offline streamed answer")
        app, runtime = app_for(env, answer_generator=answer)
        reserve_call = Mock(wraps=runtime.ledger.reserve_turn)
        monkeypatch.setattr(runtime.ledger, "reserve_turn", reserve_call)
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            created = await client.post(
                f"/api/agent/sessions/{session}/turns",
                json={"message": PRIVATE},
                headers={"Idempotency-Key": str(uuid4())},
            )
            assert created.status_code == 201
            turn = created.json()
            assert_unstarted_subscription(env, {"turn_id": turn["turnId"]})
            response = await client.post(turn["eventsUrl"])
            assert response.status_code == 200, response.text
            for key, value in SSE_HEADERS.items():
                assert response.headers[key] == value
            data = frames(response.content)
            assert b"event: turn.started\n" in response.content
            assert b"event: message.delta\n" in response.content
            assert b"event: turn.completed\n" in response.content
            assert {entry["turnId"] for entry in data} == {turn["turnId"]}
            assert "".join(entry["payload"].get("text", "") for entry in data) == (
                "offline streamed answer"
            )
            assert data[-1]["payload"] == {"status": "completed", "settlementState": "settled"}
            replay = await client.post(
                turn["eventsUrl"], headers={"Last-Event-ID": f"{turn['turnId']}:{data[0]['seq']}"}
            )
            assert replay.status_code == 200
            for key, value in SSE_HEADERS.items():
                assert replay.headers[key] == value
            assert frames(replay.content) == data[1:]
            assert b"event: turn.started\n" not in replay.content
        answer.assert_called_once()
        reserve_call.assert_called_once()
        with env.control.connection() as db:
            assert [
                tuple(record)
                for record in db.execute(
                    "SELECT turn_id,state,started,charged_turn FROM wb_agent_usage_ledger"
                )
            ] == [(turn["turnId"], "settled", 1, 1)]
        with env.kb.connection(OWNER) as db:
            assert db.execute("SELECT COUNT(*) FROM agent_turns").fetchone()[0] == 1
            assert (
                db.execute("SELECT COUNT(*) FROM agent_messages WHERE role='user'").fetchone()[0]
                == 1
            )
            assert (
                db.execute("SELECT COUNT(*) FROM agent_messages WHERE role='assistant'").fetchone()[
                    0
                ]
                == 1
            )
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("location", "key"),
    [
        (location, key)
        for location in ("body", "query")
        for key in (
            "token",
            "csrf",
            "csrf_token",
            "session",
            "access_token",
            "api_key",
            "authorization",
        )
    ]
    + [("body", key) for key in ("message", "tool", "arguments", "references")],
)
def test_post_events_rejects_sensitive_payloads_without_starting(env, key, location):
    row = reserve(env)
    answer = Mock(return_value="must not execute")
    app, _ = app_for(env, answer_generator=answer)
    kwargs = {"json": {key: PRIVATE}} if location == "body" else {"params": {key: PRIVATE}}
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        response = client.post(f"/api/agent/turns/{row['turn_id']}/events", **kwargs)
    assert response.status_code == 400
    assert PRIVATE not in response.text
    answer.assert_not_called()
    assert_unstarted_subscription(env, row)


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ("missing_cookie", 401),
        ("revoked_session", 401),
        ("expired_session", 401),
        ("authz_stale", 401),
        ("disabled_member", 403),
    ],
)
def test_post_events_rejects_invalid_sessions_without_starting(env, change, status):
    row = reserve(env)
    values = headers(env)
    if change == "missing_cookie":
        values.pop("Cookie")
    elif change == "authz_stale":
        env.control.bump_authz_version(OWNER)
    else:
        with env.control.transaction() as db:
            if change == "revoked_session":
                db.execute(
                    "UPDATE wb_auth_sessions SET revoked_at=? WHERE user_id=?", (env.clock(), OWNER)
                )
            elif change == "expired_session":
                db.execute(
                    "UPDATE wb_auth_sessions SET expires_at=? WHERE user_id=?", (env.clock(), OWNER)
                )
            else:
                db.execute("UPDATE wb_auth_members SET status='disabled' WHERE user_id=?", (OWNER,))
    answer = Mock(return_value="must not execute")
    app, _ = app_for(env, answer_generator=answer)
    with OfflineClient(app, base_url=ORIGIN, headers=values) as client:
        response = client.post(f"/api/agent/turns/{row['turn_id']}/events")
    assert response.status_code == status
    answer.assert_not_called()
    assert_unstarted_subscription(env, row)


def test_post_events_unknown_turn_cannot_create_or_reserve(env, monkeypatch):
    row = reserve(env)
    answer = Mock(return_value="must not execute")
    app, runtime = app_for(env, answer_generator=answer)
    reserve_call = Mock(wraps=runtime.ledger.reserve_turn)
    monkeypatch.setattr(runtime.ledger, "reserve_turn", reserve_call)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        response = client.post(f"/api/agent/turns/{uuid4()}/events")
    assert response.status_code == 404
    reserve_call.assert_not_called()
    answer.assert_not_called()
    assert_unstarted_subscription(env, row)


@pytest.mark.parametrize(
    "suffix", ["0", "01", "+1", " 1", "1 ", "1.0", "999", "9999999999999999999", "-1", "1\n"]
)
def test_invalid_resume_is_preheader_409(env, suffix):
    row = reserve(env)
    journal = terminal(env, row)
    with pytest.raises(AgentRuntimeError) as caught:
        journal.validate_replay(OWNER, row["turn_id"], f"{row['turn_id']}:{suffix}")
    assert (caught.value.status_code, caught.value.code) == (409, "stream_resume_unavailable")
    with pytest.raises(AgentRuntimeError):
        journal.validate_replay(OWNER, row["turn_id"], f"{uuid4()}:1")
    assert env.control.get_daily_usage_summary(OWNER)["turns"] == 1


def test_replay_pages_trimming_expiration_and_gap(env, monkeypatch):
    row = reserve(env)
    journal = EventJournal(env.kb, clock=env.clock, page_size=17)
    for i in range(1002):
        journal.append(
            OWNER, row["turn_id"], "thinking.delta", dict(phase="planning", status="in_progress")
        )
    with env.kb.connection(OWNER) as db:
        assert tuple(
            db.execute("SELECT MIN(seq),MAX(seq),COUNT(*) FROM agent_turn_events").fetchone()
        ) == (3, 1002, 1000)
    pages, queries = [], []
    page = journal.page

    def bounded(*args):
        result = page(*args)
        pages.append(len(result))
        return result

    monkeypatch.setattr(journal, "page", bounded)
    with env.kb.connection(OWNER) as db:
        db.set_trace_callback(queries.append)
    assert journal.validate_replay(OWNER, row["turn_id"], f"{row['turn_id']}:3") == 3
    assert max(pages) <= 17 and len(pages) >= 59
    assert all(
        "LIMIT 17" in q
        for q in queries
        if q.startswith("SELECT * FROM agent_turn_events") and "ORDER BY" in q
    )
    assert journal.validate_replay(OWNER, row["turn_id"]) == 2
    with pytest.raises(AgentRuntimeError):
        journal.validate_replay(OWNER, row["turn_id"], f"{row['turn_id']}:1")
    with env.kb.transaction(OWNER) as db:
        db.execute("DELETE FROM agent_turn_events WHERE turn_id=? AND seq=500", (row["turn_id"],))
    assert journal.validate_replay(OWNER, row["turn_id"], f"{row['turn_id']}:600") == 600
    with pytest.raises(AgentRuntimeError):
        journal.validate_replay(OWNER, row["turn_id"], f"{row['turn_id']}:400")
    with env.kb.connection(OWNER) as db:
        db.set_trace_callback(None)
    other = reserve(env)
    journal2 = terminal(env, other)
    env.clock.now += 600.01
    with pytest.raises(AgentRuntimeError):
        journal2.validate_replay(OWNER, other["turn_id"], f"{other['turn_id']}:1")


@pytest.mark.parametrize(
    "revocation",
    [
        "deleted",
        "blocked",
        "tombstone",
        "expired",
        "null",
        "infinite",
        "summary_only",
        "purged",
        "cascade",
    ],
)
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_replay_denies_revoked_sources_before_headers(env, revocation, method):
    source = add_report(env)
    row = reserve(env)
    terminal(env, row, text=PRIVATE, source_ids=(source,))
    if revocation == "cascade":
        purge_deleted_report(env.kb, OWNER, source, now=env.clock())
    else:
        with env.kb.transaction(OWNER) as db:
            if revocation in {"deleted", "blocked", "summary_only"}:
                db.execute("UPDATE kb_sources SET state=? WHERE source_key=?", (revocation, source))
            elif revocation == "tombstone":
                db.execute(
                    "INSERT INTO kb_tombstones VALUES('report',?,1,1,?)", (source, env.clock())
                )
            elif revocation == "purged":
                db.execute(
                    "DELETE FROM agent_turn_events WHERE turn_id=? AND seq=2", (row["turn_id"],)
                )
            else:
                db.execute("PRAGMA ignore_check_constraints=ON")
                value = {"expired": env.clock(), "null": None, "infinite": float("inf")}[revocation]
                db.execute(
                    "UPDATE kb_sources SET readable_until=? WHERE source_key=?", (value, source)
                )
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        response = client.request(
            method,
            f"/api/agent/turns/{row['turn_id']}/events",
            headers={"Last-Event-ID": f"{row['turn_id']}:1"},
        )
    assert response.status_code == 409
    assert PRIVATE not in response.text
    assert response.headers["content-type"].startswith("application/json")


async def live(env, *, runtime=None, generator=None):
    entered, finish = asyncio.Event(), asyncio.Event()

    async def blocked(**_):
        entered.set()
        await finish.wait()
        return "finished"

    runtime = runtime or service(env, answer_generator=generator or blocked)
    row = reserve(env)
    state = runtime.state(OWNER, row["turn_id"])
    iterator = await runtime.streams.connect(
        state, auth_session_hash=fingerprint(env.tokens[OWNER])
    )
    first = await anext(iterator)
    return runtime, row, state, iterator, first, entered, finish


def test_heartbeat_takeover_fence_and_stream_quota(env):
    async def scenario():
        limits(env, stream_limit=1)
        runtime, row, state, first, frame, entered, finish = await live(env)
        await asyncio.wait_for(entered.wait(), 2)
        old_fence = state.fence
        old_signal = state.superseded_event
        second = await runtime.streams.connect(
            state,
            auth_session_hash=fingerprint(env.tokens[OWNER]),
            last_event_id=f"{row['turn_id']}:1",
        )
        assert old_signal.is_set() and state.fence > old_fence
        with pytest.raises(StopAsyncIteration):
            await anext(first)
        with env.control.connection() as db:
            lease = db.execute("SELECT * FROM wb_agent_stream_leases").fetchone()
            assert lease["fence"] == state.fence
            assert db.execute("SELECT COUNT(*) FROM wb_agent_stream_leases").fetchone()[0] == 1
        other = reserve(env)
        with pytest.raises(AgentRuntimeError) as caught:
            await runtime.streams.connect(
                runtime.state(OWNER, other["turn_id"]),
                auth_session_hash=fingerprint(env.tokens[OWNER]),
            )
        assert caught.value.code == "stream_conflict"
        before = env.control.get_daily_usage_summary(OWNER)
        while await asyncio.wait_for(anext(second), 2) != b": ping\n\n":
            pass
        assert env.control.get_daily_usage_summary(OWNER) == before
        finish.set()
        content = await asyncio.wait_for(consume(second), 3)
        assert b"event: turn.completed" in content
        assert env.control.get_daily_usage_summary(OWNER)["turns"] == 2
        await runtime.aclose()

    asyncio.run(scenario())


def test_stream_burst_includes_reconnects(env):
    async def scenario():
        limits(env, burst_60s_limit=2)
        row = reserve(env)
        terminal(env, row)
        runtime = service(env)
        state = runtime.state(OWNER, row["turn_id"])
        for _ in range(2):
            stream = await runtime.streams.connect(
                state, auth_session_hash=fingerprint(env.tokens[OWNER])
            )
            await consume(stream)
        with pytest.raises(AgentRuntimeError) as caught:
            await runtime.streams.connect(state, auth_session_hash=fingerprint(env.tokens[OWNER]))
        assert (caught.value.status_code, caught.value.code) == (429, "rate_limited")
        await runtime.aclose()

    asyncio.run(scenario())


def test_disconnect_at_14_seconds_resumes_same_turn(env):
    async def scenario():
        runtime, row, state, iterator, _, entered, finish = await live(env)
        await asyncio.wait_for(entered.wait(), 2)
        await iterator.aclose()
        assert not state.allow_new_side_effects
        assert state.disconnect_deadline == env.clock() + 15
        with pytest.raises(AgentRuntimeError):
            runtime.check_side_effects(state)
        env.clock.now += 14
        resumed = await runtime.streams.connect(
            state,
            auth_session_hash=fingerprint(env.tokens[OWNER]),
            last_event_id=f"{row['turn_id']}:1",
        )
        assert state.allow_new_side_effects and state.disconnect_deadline is None
        finish.set()
        result = await asyncio.wait_for(consume(resumed), 3)
        assert frames(result)[-1]["payload"]["status"] == "completed"
        assert env.control.get_daily_usage_summary(OWNER)["turns"] == 1
        assert env.ledger.turn(row["turn_id"])["actual_tokens"] == 0
        await runtime.aclose()

    asyncio.run(scenario())


def test_disconnect_deadline_cancels_unknown_paid_io_then_late_usage(env):
    async def scenario():
        add_report(env)
        model = FakeSystemOne(gate=asyncio.Event())
        runtime = service(env, systemone_client=model)
        row = reserve(env)
        state = runtime.state(OWNER, row["turn_id"])
        iterator = await runtime.streams.connect(
            state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        await anext(iterator)
        await asyncio.wait_for(model.entered.wait(), 2)
        await iterator.aclose()
        env.clock.now += 15
        await runtime.reconcile_disconnect_deadline(state.turn_id)
        await asyncio.gather(state.task, return_exceptions=True)
        assert (
            state.cancelled and state.cancel_event.is_set() and state.thread_cancel_event.is_set()
        )
        assert model.aborted and model.calls == 1
        assert env.ledger.turn(row["turn_id"])["state"] == "running"
        with env.control.connection() as db:
            calls = db.execute(
                "SELECT * FROM wb_agent_calls WHERE turn_id=?", (state.turn_id,)
            ).fetchall()
        assert len(calls) == 1 and calls[0]["state"] == "sent_unknown"
        assert not env.ledger.release_if_unstarted(state.turn_id)
        # Reconnect only replays terminal cancellation; it never revives execution.
        reconnect = await runtime.streams.connect(
            state,
            auth_session_hash=fingerprint(env.tokens[OWNER]),
            last_event_id=f"{state.turn_id}:1",
        )
        replay = await consume(reconnect)
        assert frames(replay)[-1]["payload"] == dict(status="cancelled", settlementState="pending")
        assert not state.allow_new_side_effects and model.calls == 1
        for _ in range(2):
            settled = env.ledger.reconcile_call_usage(
                calls[0]["call_id"], input_tokens=7, output_tokens=0, cost_nusd=294
            )
            assert settled["settlement_state"] == "settled"
        assert env.control.get_daily_usage_summary(OWNER) == dict(turns=1, tokens=7, cost_nusd=294)
        assert not await runtime.cancel_turn(state.turn_id)
        await runtime.aclose()
        await model.aclose()

    asyncio.run(scenario())


def test_short_real_timer_disconnect_watcher(env):
    async def scenario():
        import time

        start, original = time.monotonic(), env.clock()

        def clock():
            return original + time.monotonic() - start

        runtime = AgentRuntimeService(
            control_store=env.control,
            kb_store=env.kb,
            clock=clock,
            heartbeat_seconds=0.01,
            disconnect_grace_seconds=0.05,
            answer_generator=lambda **_: asyncio.Event().wait(),
        )
        runtime, _, state, iterator, *_ = await live(env, runtime=runtime)
        await iterator.aclose()
        await asyncio.wait_for(state.cancel_event.wait(), 1)
        await asyncio.wait_for(state.watcher, 1)
        assert state.terminal and state.cancelled
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("revocation", ["epoch", "disabled", "viewer", "logout", "hook"])
def test_authz_revoked_stream_stops_without_explanation(env, revocation):
    async def scenario():
        runtime, _, state, iterator, _, entered, _ = await live(env)
        await asyncio.wait_for(entered.wait(), 2)
        if revocation == "epoch":
            env.control.bump_authz_version(OWNER)
        elif revocation == "disabled":
            env.control.set_member_status(OWNER, "disabled")
        elif revocation == "viewer":
            env.control.set_member_role(OWNER, "viewer")
        elif revocation == "logout":
            with env.control.transaction() as db:
                db.execute(
                    "UPDATE wb_auth_sessions SET revoked_at=? WHERE token_hash=?",
                    (env.clock(), fingerprint(env.tokens[OWNER])),
                )
        else:
            await asyncio.gather(*runtime.notify_authz_revoked(OWNER))
        assert await consume(iterator) == b""
        assert state.cancelled
        await runtime.aclose()

    asyncio.run(scenario())


def test_source_revoked_between_individual_stream_yields(env):
    async def scenario():
        add_report(env)
        row = reserve(env)
        terminal(env, row, text=PRIVATE, source_ids=(REPORT,))
        runtime = service(env)
        stream = await runtime.streams.connect(
            runtime.state(OWNER, row["turn_id"]), auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        assert b"turn.started" in await anext(stream)
        env.clock.now += 30 * 86400
        assert await consume(stream) == b""
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "key", ["token", "csrf", "csrf_token", "session", "access_token", "api_key", "authorization"]
)
def test_query_tokens_rejected(env, key):
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        response = client.get("/api/agent/usage", params={key: PRIVATE})
    assert response.status_code == 400
    assert PRIVATE not in response.text


@pytest.mark.parametrize(
    "change",
    [
        "missing_csrf",
        "bad_csrf",
        "missing_origin",
        "bad_origin",
        "null_origin",
        "duplicate_origin",
        "mixed_origins",
        "same_site_subdomain",
        "cross_site",
    ],
)
def test_csrf_and_origin_on_writes_and_sse(env, change):
    row = reserve(env)
    answer = Mock(return_value="must not execute")
    app, _ = app_for(env, answer_generator=answer)
    values = headers(env)
    if change == "missing_csrf":
        values.pop("X-CSRF-Token")
    elif change == "bad_csrf":
        values["X-CSRF-Token"] = "0" * 64
    elif change == "missing_origin":
        values.pop("Origin")
    elif change == "bad_origin":
        values["Origin"] = "https://evil.example"
    elif change == "null_origin":
        values["Origin"] = "null"
    elif change == "same_site_subdomain":
        values["Origin"] = "https://other.sage.org.ai"
        values["Sec-Fetch-Site"] = "same-site"
    elif change in {"duplicate_origin", "mixed_origins"}:
        values = list(values.items()) + [
            ("Origin", ORIGIN if change == "duplicate_origin" else "https://evil.example")
        ]
    else:
        values["Sec-Fetch-Site"] = "cross-site"
    with OfflineClient(app, base_url=ORIGIN, headers=values) as client:
        for response in (
            client.post("/api/agent/sessions", json={}),
            client.get(f"/api/agent/turns/{row['turn_id']}/events"),
            client.post(f"/api/agent/turns/{row['turn_id']}/events"),
        ):
            assert response.status_code == 403
            assert response.json()["detail"]["message"] == SAFE_ERROR_MESSAGES["forbidden"]
    answer.assert_not_called()
    assert_unstarted_subscription(env, row)


@pytest.mark.parametrize("mode", ["cors", "same-origin"])
def test_browser_same_origin_get_sse_without_origin_keeps_csrf_and_write_checks(env, mode):
    row = reserve(env)
    terminal(env, row)
    app, _ = app_for(env)
    values = headers(env)
    values.pop("Origin")
    values.update(
        {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": mode, "Sec-Fetch-Dest": "empty"}
    )
    with OfflineClient(app, base_url=ORIGIN, headers=values) as client:
        response = client.get(f"/api/agent/turns/{row['turn_id']}/events")
        assert response.status_code == 200 and "turn.completed" in response.text
        assert client.post("/api/agent/sessions", json={}).status_code == 403


@pytest.mark.parametrize(
    "patch",
    [
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "none"},
        {"Sec-Fetch-Mode": "navigate"},
        {"Sec-Fetch-Mode": "no-cors"},
        {"Sec-Fetch-Dest": "document"},
        {"Origin": "null"},
        {"Origin": "https://evil.example"},
        {"X-CSRF-Token": "bad"},
        {"X-CSRF-Token": None},
        {"Sec-Fetch-Site": None},
        {"Sec-Fetch-Mode": None},
        {"Sec-Fetch-Dest": None},
    ],
)
def test_browser_sse_metadata_never_replaces_token_or_accepts_cross_origin(env, patch):
    row = reserve(env)
    terminal(env, row)
    app, _ = app_for(env)
    values = headers(env)
    values.pop("Origin")
    values.update(
        {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"}
    )
    for name, value in patch.items():
        if value is None:
            values.pop(name, None)
        else:
            values[name] = value
    with OfflineClient(app, base_url=ORIGIN, headers=values) as client:
        assert client.get(f"/api/agent/turns/{row['turn_id']}/events").status_code == 403


@pytest.mark.parametrize(
    "payload",
    [
        '{"title":"one","title":"two"}',
        '{"title":NaN}',
        '{"title":Infinity}',
        '{"title":1e999}',
        '{"title":"\\ud800"}',
        '{"unknown":1}',
        "[]",
        '{"title":{"x":1,"x":2}}',
    ],
)
def test_strict_rfc8259_json_unknown_fields(env, payload):
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        response = client.post(
            "/api/agent/sessions", content=payload, headers={"Content-Type": "application/json"}
        )
    assert response.status_code == 400


def test_body_limit_content_type_and_strict_settings_bool(env):
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        assert (
            client.post(
                "/api/agent/sessions",
                content=b" " * (128 * 1024 + 1),
                headers={"Content-Type": "application/json"},
            ).status_code
            == 413
        )
        assert (
            client.post(
                "/api/agent/sessions", content="{}", headers={"Content-Type": "text/plain"}
            ).status_code
            == 400
        )
        for value in (1, 0, "true", None):
            assert (
                client.patch(
                    f"/api/agent/projects/{env.studies[OWNER]}/settings",
                    json={"use_reports": value},
                ).status_code
                == 400
            )
        response = client.patch(
            f"/api/agent/projects/{env.studies[OWNER]}/settings", json={"use_reports": False}
        )
        assert response.status_code == 200 and response.json()["use_reports"] is False


@pytest.mark.parametrize("owner", [OTHER, ADMIN])
def test_cross_owner_uniform_404_all_content_routes(env, owner):
    row = reserve(env)
    answer = Mock(return_value="must not execute")
    app, _ = app_for(env, owner=owner, answer_generator=answer)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env, owner)) as client:
        paths = [
            ("GET", f"/api/agent/sessions/{row['session_id']}"),
            ("POST", f"/api/agent/sessions/{row['session_id']}/turns"),
            ("GET", f"/api/agent/turns/{row['turn_id']}"),
            ("GET", f"/api/agent/turns/{row['turn_id']}/events"),
            ("POST", f"/api/agent/turns/{row['turn_id']}/events"),
            ("POST", f"/api/agent/turns/{row['turn_id']}/cancel"),
            ("GET", f"/api/agent/projects/{env.studies[OWNER]}/settings"),
            ("PATCH", f"/api/agent/projects/{env.studies[OWNER]}/settings"),
        ]
        for method, path in paths:
            response = client.request(method, path, json={})
            assert response.status_code == 404, (method, path, response.text)
            assert response.json() == {
                "detail": {"code": "not_found", "message": SAFE_ERROR_MESSAGES["not_found"]}
            }
        assert client.get("/api/agent/sessions").json() == {"sessions": []}
    answer.assert_not_called()
    assert_unstarted_subscription(env, row)


def test_viewer_reads_but_no_writes_or_paid_execution(env):
    session = env.kb.create_session(VIEWER, study_id=env.studies[VIEWER])
    app, _ = app_for(env, owner=VIEWER)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env, VIEWER)) as client:
        for path in (
            "/api/agent/sessions",
            f"/api/agent/sessions/{session}",
            "/api/agent/usage",
            f"/api/agent/projects/{env.studies[VIEWER]}/settings",
        ):
            assert client.get(path).status_code == 200
        for path in ("/api/agent/sessions", f"/api/agent/sessions/{session}/turns"):
            assert client.post(path, json={}).status_code == 403
        assert (
            client.patch(
                f"/api/agent/projects/{env.studies[VIEWER]}/settings", json={"use_notes": False}
            ).status_code
            == 403
        )
    with pytest.raises(AgentRuntimeError):
        reserve(env, owner=VIEWER, session=session)


def test_cookie_required_without_config_and_stale_zero_epoch(env):
    app, _ = app_for(env, config=False)
    with OfflineClient(app, base_url=ORIGIN) as client:
        assert client.get("/api/agent/usage", headers={"X-Test-User": OWNER}).status_code == 401
        assert client.get("/api/agent/usage", headers=headers(env)).status_code == 200
        with env.control.transaction() as db:
            db.execute(
                "UPDATE wb_auth_sessions SET authz_version=0 WHERE token_hash=?",
                (fingerprint(env.tokens[OWNER]),),
            )
        response = client.get("/api/agent/usage", headers=headers(env))
        assert response.status_code == 401 and response.json()["detail"]["code"] == "authz_stale"


def test_current_member_with_new_epoch_fields_is_also_checked(env):
    app, _ = app_for(env)
    env.members[OWNER] = SimpleNamespace(user_id=OWNER, role="admin", authz_version=0)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        response = client.get("/api/agent/usage")
        assert response.status_code == 401
    env.members[OWNER].authz_version = 1
    env.control.bump_authz_version(OWNER)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        assert client.get("/api/agent/usage").status_code == 401


def test_explicit_cancel_http_idempotent_and_no_memory_commit(env):
    async def scenario():
        entered = asyncio.Event()

        async def answer(**_):
            yield {"text": "draft", "memory_proposals": [PRIVATE]}
            entered.set()
            await asyncio.Event().wait()

        app, runtime = app_for(env, legacy_memory_proposals=True, answer_generator=answer)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            session = (
                await client.post(
                    "/api/agent/sessions",
                    json={"memoryMode": "auto_commit_with_undo", "consentVersion": "v1"},
                )
            ).json()["sessionId"]
            row = (
                await client.post(
                    f"/api/agent/sessions/{session}/turns",
                    json={"message": PRIVATE},
                    headers={"Idempotency-Key": "cancel"},
                )
            ).json()
            state = runtime.state(OWNER, row["turnId"])
            stream = await runtime.streams.connect(
                state, auth_session_hash=fingerprint(env.tokens[OWNER])
            )
            await anext(stream)
            await asyncio.wait_for(entered.wait(), 2)
            for expected in (202, 200):
                response = await client.post(f"/api/agent/turns/{state.turn_id}/cancel")
                assert response.status_code == expected
            assert frames(await consume(stream))[-1]["payload"]["status"] == "cancelled"
            with env.kb.connection(OWNER) as db:
                assert db.execute("SELECT COUNT(*) FROM agent_memories").fetchone()[0] == 0
        await runtime.aclose()

    asyncio.run(scenario())


def context_for(env, runtime, *, session=None):
    row = reserve(env, session=session)
    state = runtime.state(OWNER, row["turn_id"])
    state.allow_new_side_effects = True
    state.connected.set()
    state.auth_session_hash = fingerprint(env.tokens[OWNER])
    return SkillContext(runtime.skills, state), row


@pytest.mark.parametrize(
    "name,args",
    [
        ("shell", {}),
        ("kb_decision_search;exec", {}),
        ("KB_DECISION_SEARCH", {}),
        ("kb_decision_search", {"query": "q", "auto_confirm": True}),
        ("kb_decision_search", {"query": {"role": "admin"}}),
        ("kb_decision_search", {"query": {"project_settings": {"use_reports": True}}}),
    ],
)
def test_skill_allowlist_rejects_spoofing_and_privilege_overrides(env, name, args):
    runtime = service(env)
    with pytest.raises(SkillNotAllowedError):
        runtime.skills.registry.resolve(name, args)


def test_registered_skill_arguments_and_private_audit(env):
    async def scenario():
        calls = []

        async def skill(context, query):
            calls.append(context.owner_user_id)
            return SkillOutput({"text": query})

        registry = SkillRegistry([SkillSpec("read_only", skill, frozenset({"query"}))])
        runtime = service(env, skill_registry=registry)
        context, _ = context_for(env, runtime)
        output = await runtime.skills.call(context.state, "read_only", {"query": PRIVATE})
        assert output.data["text"] == PRIVATE and calls == [OWNER]
        with env.kb.connection(OWNER) as db:
            row = db.execute(
                "SELECT * FROM agent_tool_calls WHERE tool_name='read_only'"
            ).fetchone()
            assert PRIVATE in row["input_json"] and PRIVATE in row["output_json"]
        env.control.set_member_role(OWNER, "viewer")
        with pytest.raises(AgentRuntimeError):
            await runtime.skills.call(context.state, "read_only", {"query": PRIVATE})
        assert calls == [OWNER]
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", [False, True])
def test_real_decision_rag_fts_notepad_and_metered_client(env, failure):
    async def scenario():
        add_report(env)
        model = FakeSystemOne(failure=failure)
        runtime = service(env, systemone_client=model)
        context, row = context_for(env, runtime)
        output = await runtime.skills.call(context.state, "kb_decision_search", {"query": PRIVATE})
        assert output.data["hits"][0]["text"] == PRIVATE + " evidence"
        assert output.data["mode"] == ("fts5_fallback" if failure else "decision_rag")
        assert model.calls >= 1
        with env.control.connection() as db:
            calls = db.execute(
                "SELECT * FROM wb_agent_calls WHERE turn_id=?", (row["turn_id"],)
            ).fetchall()
        assert len(calls) == model.calls
        assert all(call["state"] == ("sent_unknown" if failure else "completed") for call in calls)
        assert all(call["price_version"] and call["provider"] == "opencode" for call in calls)
        assert all(call["cost_nusd"] == (0 if failure else 294) for call in calls)
        session = runtime.session(OWNER, row["session_id"])
        assert json.loads(session["notepad_json"])["pages"]
        await runtime.aclose()
        await model.aclose()

    asyncio.run(scenario())


def test_zdr_never_switches_provider_and_budget_blocks_send(env):
    async def scenario():
        add_report(env)
        model = FakeSystemOne()
        runtime = service(env, systemone_client=model)
        context, _ = context_for(env, runtime)
        limits(env, daily_token_limit=1)
        with pytest.raises(AgentRuntimeError) as caught:
            await runtime.skills.kb_decision_search(context, PRIVATE)
        assert caught.value.code == "quota_exceeded" and model.calls == 0
        await runtime.aclose()
        await model.aclose()
        limits(env, daily_token_limit=100_000_000)
        from research_workbench.retrieval.systemone_client import SystemOneConfig

        model2 = FakeSystemOne()
        model2.config = SystemOneConfig(
            model="gpt-6-luna-decision", strict_zdr=False, allow_non_zdr_models=True
        )
        runtime2 = service(env, systemone_client=model2)
        context2, _ = context_for(env, runtime2)
        output = await runtime2.skills.kb_decision_search(context2, PRIVATE)
        assert output.data["mode"] == "fts5_fallback" and model2.calls == 0
        await runtime2.aclose()
        await model2.aclose()

    asyncio.run(scenario())


def test_project_settings_filter_sources_and_cached_notepad(env):
    async def scenario():
        add_report(env)
        runtime = service(env)
        context, row = context_for(env, runtime)
        first = await runtime.skills.kb_decision_search(context, PRIVATE)
        assert first.data["hits"]
        env.control.upsert_project_settings(
            OWNER,
            env.studies[OWNER],
            use_reports=False,
            use_notes=False,
            use_global_memory=False,
            use_public_daily=False,
        )
        second = await runtime.skills.kb_decision_search(context, PRIVATE)
        assert second.data["hits"] == []
        assert json.loads(runtime.session(OWNER, row["session_id"])["notepad_json"])["pages"] == []
        for fn, arguments in (
            (runtime.skills.report_section_reader, {"resourceId": REPORT}),
            (runtime.skills.note_lookup, {}),
            (runtime.skills.public_daily_search, {"query": PRIVATE}),
        ):
            with pytest.raises(SkillNotAllowedError):
                await fn(context, **arguments)
        await runtime.aclose()

    asyncio.run(scenario())


def test_report_and_note_30day_retention_and_deletion(env):
    async def scenario():
        add_report(env)
        env.kb.upsert_kb_node(
            OWNER,
            "summary",
            REPORT,
            source_version=1,
            retention_class="user_summary",
            body="bounded summary",
        )
        env.kb.upsert_highlight_note(
            OWNER,
            source_app="reader",
            external_note_id="note",
            source_id=REPORT,
            version=1,
            highlight_text="original excerpt",
            note_markdown="my own note",
        )
        runtime = service(env)
        context, _ = context_for(env, runtime)
        online = await runtime.skills.report_section_reader(context, REPORT)
        assert any(PRIVATE in row["text"] for row in online.data["sections"])
        env.clock.now += 30 * 86400
        # Keep the authentication lifetime independent of report expiry.
        with env.control.transaction() as db:
            db.execute("UPDATE wb_auth_sessions SET expires_at=?", (env.clock() + 86400,))
        archived = await runtime.skills.report_section_reader(context, REPORT)
        assert archived.source_archived
        assert [row["text"] for row in archived.data["sections"]] == [
            "bounded summary",
            "my own note",
        ]
        notes = await runtime.skills.note_lookup(context)
        assert notes.data["notes"][0]["note_markdown"] == "my own note"
        assert notes.data["notes"][0]["highlight_text"] == ""
        assert notes.data["notes"][0]["sourceArchived"]
        # Safe retained summaries/notes can be returned as tools; no raw excerpt.
        safe = await runtime.skills.call(
            context.state, "report_section_reader", {"resourceId": REPORT}
        )
        assert safe.source_archived
        purge_deleted_report(env.kb, OWNER, REPORT, now=env.clock())
        with pytest.raises(AgentRuntimeError):
            await runtime.skills.report_section_reader(context, REPORT)
        assert (await runtime.skills.note_lookup(context)).data["notes"] == []
        await runtime.aclose()

    asyncio.run(scenario())


def test_research_draft_requires_confirmation_and_never_enqueues(env, caplog):
    async def scenario():
        runtime = service(env)
        context, row = context_for(env, runtime)
        with env.control.connection() as db:
            before = db.execute("SELECT COUNT(*) FROM wb_research_jobs").fetchone()[0]
        output = await runtime.skills.call(
            context.state,
            "research_query_draft",
            dict(studyId=env.studies[OWNER], query=PRIVATE, days=30),
        )
        assert output.data["confirmationHash"]
        with env.kb.connection(OWNER) as db:
            tool = db.execute(
                "SELECT * FROM agent_tool_calls WHERE tool_name='research_query'"
            ).fetchone()
            draft = json.loads(tool["output_json"])
            assert json.loads(tool["input_json"])["query"] == PRIVATE
            assert draft["confirmationHash"] == output.data["confirmationHash"]
            assert (
                draft["confirmationExpiresAt"] > env.clock()
                and draft["status"] == "pending_confirmation"
            )
            events = db.execute(
                "SELECT * FROM agent_turn_events WHERE turn_id=? ORDER BY seq", (row["turn_id"],)
            ).fetchall()
        assert events[0]["event_type"] == "tool.called"
        assert json.loads(events[0]["payload_json"])["status"] == "pending_confirmation"
        with env.control.connection() as db:
            assert db.execute("SELECT COUNT(*) FROM wb_research_jobs").fetchone()[0] == before
            assert PRIVATE not in "\n".join(db.iterdump())
        assert PRIVATE not in caplog.text
        with pytest.raises(AgentRuntimeError) as caught:
            await runtime.skills.research_query_draft(
                context, PRIVATE, 30, studyId=env.studies[OTHER]
            )
        assert caught.value.code == "not_found"
        for query, days in (("a", 30), ("q" * 121, 30), ("query", True), ("query", 14)):
            with pytest.raises(AgentRuntimeError):
                await runtime.skills.research_query_draft(
                    context, query, days, studyId=env.studies[OWNER]
                )
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/plain,x",
        "http://localhost/x",
        "http://127.0.0.1/x",
        "http://10.0.0.1",
        "http://[::1]",
        "https://user:pass@example.com",
        "https://example.com/\nsecret",
        "http://2130706433",
        "http://0x7f000001",
        "http://127.1",
        "https://example.com/%0d%0aX",
    ],
)
def test_citations_reject_non_public_urls(url):
    with pytest.raises(AgentRuntimeError):
        public_url(url)


def test_public_daily_skill_never_reads_private_sources(env):
    async def scenario():
        add_report(env)
        env.kb.upsert_kb_source(
            OWNER, "daily", source_type="public_daily", title="https://example.com/paper"
        )
        env.kb.upsert_kb_node(OWNER, "daily:leaf", "daily", source_version=1, body="public topic")
        runtime = service(env)
        context, _ = context_for(env, runtime)
        result = await runtime.skills.public_daily_search(context, "topic")
        assert result.data["results"] == [
            {"text": "public topic", "url": "https://example.com/paper"}
        ]
        assert not (await runtime.skills.public_daily_search(context, PRIVATE)).data["results"]
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("auto", [False, True])
def test_completion_indexes_session_but_respects_memory_consent(env, auto):
    async def scenario():
        memory = "memoryproposalunique39182"

        async def answer(**_):
            return dict(text="grounded answer", memory_proposals=[memory])

        app, runtime = app_for(env, legacy_memory_proposals=True, answer_generator=answer)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            body = (
                {"memoryMode": "auto_commit_with_undo", "consentVersion": "consent-v1"}
                if auto
                else {}
            )
            sid = (await client.post("/api/agent/sessions", json=body)).json()["sessionId"]
            turn = (
                await client.post(
                    f"/api/agent/sessions/{sid}/turns",
                    json={"message": PRIVATE},
                    headers={"Idempotency-Key": "memory"},
                )
            ).json()
            response = await client.get(turn["eventsUrl"])
            assert response.status_code == 200
            data = frames(response.content)
            assert data[-1]["payload"]["status"] == "completed", response.text
            assert response.text.count("event: turn.completed") == 1
            assert ("event: memory.updated" in response.text) == auto
            assert ("event: memory.proposed" in response.text) == (not auto)
            with env.kb.connection(OWNER) as db:
                stored = db.execute("SELECT * FROM agent_memories").fetchone()
                assert stored["state"] == ("committed" if auto else "proposed")
                assert stored["consent_version"] == ("consent-v1" if auto else None)
                assert db.execute(
                    "SELECT 1 FROM kb_sources WHERE source_type='session' AND source_id=?", (sid,)
                ).fetchone()
                assert (
                    bool(
                        db.execute(
                            "SELECT 1 FROM kb_nodes_fts WHERE kb_nodes_fts MATCH ?", (memory,)
                        ).fetchone()
                    )
                    == auto
                )
            if auto:
                env.kb.undo_memory(OWNER, stored["memory_id"])
                with env.kb.connection(OWNER) as db:
                    assert not db.execute(
                        "SELECT 1 FROM kb_nodes_fts WHERE kb_nodes_fts MATCH ?", (memory,)
                    ).fetchone()
        await runtime.aclose()

    asyncio.run(scenario())


def test_consent_revoked_before_final_output_restores_confirm_first(env):
    async def scenario():
        async def answer(context, **_):
            env.kb.set_session_memory_mode(OWNER, context.session_id, "confirm_first")
            return dict(text="safe answer", memory_proposals=["pending memory"])

        runtime = service(env, legacy_memory_proposals=True, answer_generator=answer)
        session = env.kb.create_session(OWNER)
        env.kb.set_session_memory_mode(
            OWNER, session, "auto_commit_with_undo", consent_version="v1"
        )
        row = reserve(env, session=session)
        stream = await runtime.streams.connect(
            runtime.state(OWNER, row["turn_id"]), auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        result = await consume(stream)
        assert b"event: memory.proposed" in result and b"event: memory.updated" not in result
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("revoke", ["delete", "expire"])
def test_source_reverification_after_retrieval_before_answer_and_message(env, revoke):
    async def scenario():
        add_report(env)

        async def answer(**_):
            with env.kb.transaction(OWNER) as db:
                if revoke == "delete":
                    db.execute(
                        "UPDATE kb_sources SET state='deleted' WHERE source_key=?", (REPORT,)
                    )
                else:
                    db.execute(
                        "UPDATE kb_sources SET readable_until=? WHERE source_key=?",
                        (env.clock(), REPORT),
                    )
            return PRIVATE

        runtime = service(env, answer_generator=answer)
        row = reserve(env)
        stream = await runtime.streams.connect(
            runtime.state(OWNER, row["turn_id"]), auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        output = await consume(stream)
        assert PRIVATE.encode() not in output
        await runtime.states[row["turn_id"]].task
        with env.kb.connection(OWNER) as db:
            assert (
                db.execute("SELECT COUNT(*) FROM agent_messages WHERE role='assistant'").fetchone()[
                    0
                ]
                == 0
            )
        detail = runtime.session_detail(OWNER, row["session_id"])
        assert all(
            PRIVATE not in message["body"]
            for message in detail["messages"]
            if message["role"] == "assistant"
        )
        await runtime.aclose()

    asyncio.run(scenario())


def test_no_private_control_db_or_exception_logging(env, caplog):
    async def scenario():
        async def answer(**_):
            raise RuntimeError(PRIVATE)

        app, runtime = app_for(env, answer_generator=answer)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            sid = (await client.post("/api/agent/sessions", json={"title": PRIVATE})).json()[
                "sessionId"
            ]
            turn = (
                await client.post(
                    f"/api/agent/sessions/{sid}/turns",
                    json={"message": PRIVATE},
                    headers={"Idempotency-Key": "privacy"},
                )
            ).json()
            response = await client.get(turn["eventsUrl"])
            assert PRIVATE not in response.text
            errors = [
                frame["payload"] for frame in frames(response.content) if "code" in frame["payload"]
            ]
            assert errors[0]["message"] == SAFE_ERROR_MESSAGES["internal_error"]
        with env.control.connection() as db:
            assert PRIVATE not in "\n".join(db.iterdump())
        assert PRIVATE not in caplog.text
        await runtime.aclose()

    asyncio.run(scenario())


def test_leading_purged_event_and_completed_row_purge_cannot_reset_sequence(env):
    row = reserve(env)
    journal = terminal(env, row)
    with env.kb.transaction(OWNER) as db:
        db.execute("DELETE FROM agent_turn_events WHERE turn_id=? AND seq=1", (row["turn_id"],))
    assert journal.validate_replay(OWNER, row["turn_id"], f"{row['turn_id']}:2") == 2
    with pytest.raises(AgentRuntimeError):
        journal.validate_replay(OWNER, row["turn_id"])
    with env.kb.transaction(OWNER) as db:
        db.execute("DELETE FROM agent_turn_events WHERE turn_id=?", (row["turn_id"],))
    with pytest.raises(AgentRuntimeError):
        journal.append(OWNER, row["turn_id"], "message.delta", {"text": "never"})


def test_cancel_from_suspended_heartbeat_still_delivers_terminal(env):
    async def scenario():
        runtime, _, state, iterator, _, entered, _ = await live(env)
        await asyncio.wait_for(entered.wait(), 2)
        while await asyncio.wait_for(anext(iterator), 2) != b": ping\n\n":
            pass
        await runtime.cancel_turn(state.turn_id)
        result = frames(await consume(iterator))
        assert result[-1]["payload"]["status"] == "cancelled"
        await runtime.aclose()

    asyncio.run(scenario())


def test_completed_private_transaction_recovers_settlement_without_reexecution(env, monkeypatch):
    async def scenario():
        calls = []

        async def answer(**_):
            calls.append(1)
            return dict(text="answer", memory_proposals=["consented memory"])

        runtime = service(env, answer_generator=answer, legacy_memory_proposals=True)
        session = env.kb.create_session(OWNER)
        env.kb.set_session_memory_mode(
            OWNER, session, "auto_commit_with_undo", consent_version="v1"
        )
        row = reserve(env, session=session)
        original = runtime.ledger.settle_turn_if_reconciled

        def crash(*args, **kwargs):
            raise RuntimeError("simulated settlement outage")

        monkeypatch.setattr(runtime.ledger, "settle_turn_if_reconciled", crash)
        state = runtime.state(OWNER, row["turn_id"])
        iterator = await runtime.streams.connect(
            state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        content = await consume(iterator)
        assert b"event: turn.completed" not in content
        with env.kb.connection(OWNER) as db:
            assert (
                db.execute(
                    "SELECT state FROM agent_turns WHERE turn_id=?", (state.turn_id,)
                ).fetchone()[0]
                == "completed"
            )
            assert db.execute("SELECT state FROM agent_memories").fetchone()[0] == "committed"
        assert env.ledger.turn(state.turn_id)["state"] == "running"
        monkeypatch.setattr(runtime.ledger, "settle_turn_if_reconciled", original)
        recovered = service(env, answer_generator=answer, legacy_memory_proposals=True)
        restored = recovered.state(OWNER, state.turn_id)
        assert restored.terminal
        assert env.ledger.turn(state.turn_id)["state"] == "settled"
        replay = await recovered.streams.connect(
            restored,
            auth_session_hash=fingerprint(env.tokens[OWNER]),
            last_event_id=f"{state.turn_id}:1",
        )
        await consume(replay)
        assert calls == [1]
        await runtime.aclose()
        await recovered.aclose()

    asyncio.run(scenario())


def test_paid_completed_usage_is_charged_on_cancel(env):
    async def scenario():
        add_report(env)
        ready = asyncio.Event()

        async def answer(**_):
            ready.set()
            await asyncio.Event().wait()

        model = FakeSystemOne()
        runtime = service(env, systemone_client=model, answer_generator=answer)
        row = reserve(env)
        state = runtime.state(OWNER, row["turn_id"])
        iterator = await runtime.streams.connect(
            state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        await anext(iterator)
        await asyncio.wait_for(ready.wait(), 3)
        calls = model.calls
        assert calls > 0
        await runtime.cancel_turn(state.turn_id)
        await consume(iterator)
        assert env.control.get_daily_usage_summary(OWNER) == dict(
            turns=1, tokens=7 * calls, cost_nusd=294 * calls
        )
        assert env.ledger.turn(state.turn_id)["error_code"] == "cancelled"
        await runtime.aclose()
        await model.aclose()

    asyncio.run(scenario())


def test_deadline_race_cannot_revive_and_status_reconciles(env):
    async def scenario():
        runtime, row, state, iterator, _, entered, _ = await live(env)
        await asyncio.wait_for(entered.wait(), 2)
        await iterator.aclose()
        env.clock.now += 15
        results = await asyncio.gather(
            runtime.reconcile_disconnect_deadline(state.turn_id),
            runtime.streams.connect(
                state,
                auth_session_hash=fingerprint(env.tokens[OWNER]),
                last_event_id=f"{row['turn_id']}:1",
            ),
            runtime.cancel_turn(state.turn_id),
        )
        await consume(results[1])
        assert state.cancelled and not state.allow_new_side_effects
        with env.kb.connection(OWNER) as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM agent_turn_events WHERE turn_id=? AND event_type='turn.completed'",
                    (state.turn_id,),
                ).fetchone()[0]
                == 1
            )
        await runtime.aclose()

    asyncio.run(scenario())


def test_circuit_open_still_uses_local_fts_without_network(env):
    async def scenario():
        add_report(env)
        model = FakeSystemOne(failure=True)
        runtime = service(env, systemone_client=model)
        for _ in range(4):
            context, _ = context_for(env, runtime)
            result = await runtime.skills.kb_decision_search(context, PRIVATE)
            assert result.data["mode"] == "fts5_fallback" and result.data["hits"]
        assert runtime.circuit_breaker.state == "open"
        assert model.calls == 3
        await runtime.aclose()
        await model.aclose()

    asyncio.run(scenario())


def test_engine_automatically_chunks_large_unicode_answer(env):
    async def scenario():
        text = "研究😀" * 16000

        async def answer(**_):
            return text

        runtime = service(env, answer_generator=answer)
        row = reserve(env)
        iterator = await runtime.streams.connect(
            runtime.state(OWNER, row["turn_id"]), auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        content = await consume(iterator)
        wire = [part + b"\n\n" for part in content.split(b"\n\n") if part.startswith(b"id: ")]
        assert all(len(frame) <= MAX_FRAME_BYTES for frame in wire)
        assert "".join(frame["payload"].get("text", "") for frame in frames(content)) == text
        await runtime.aclose()

    asyncio.run(scenario())


def test_at_research_query_handoff_is_only_a_private_draft(env, caplog):
    async def scenario():
        runtime = service(env)
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        row = env.ledger.reserve_turn(
            OWNER,
            session,
            {"message": "@研究查询 " + PRIVATE},
            idempotency_key="handoff",
            authz_version=1,
        )
        iterator = await runtime.streams.connect(
            runtime.state(OWNER, row["turn_id"]), auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        content = await consume(iterator)
        assert b'"tool":"research_query"' in content
        assert b'"status":"pending_confirmation"' in content
        card = next(f["payload"]["result"] for f in frames(content) if "result" in f["payload"])
        assert_research_confirmation_events(env, runtime, row["turn_id"], card)
        assert PRIVATE not in caplog.text
        await runtime.aclose()

    asyncio.run(scenario())


def test_unknown_send_blocks_fresh_paid_attempts_on_same_turn(env):
    async def scenario():
        add_report(env)
        model = FakeSystemOne(failure=True)
        runtime = service(env, systemone_client=model)
        context, row = context_for(env, runtime)
        for _ in range(2):
            output = await runtime.skills.kb_decision_search(context, PRIVATE)
            assert output.data["mode"] == "fts5_fallback"
        assert model.calls == 1
        with env.control.connection() as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM wb_agent_calls WHERE turn_id=?", (row["turn_id"],)
                ).fetchone()[0]
                == 1
            )
        assert env.ledger.turn(row["turn_id"])["state"] == "running"
        await runtime.aclose()
        await model.aclose()

    asyncio.run(scenario())


def test_chunked_cancel_body_without_json_content_type_is_rejected(env):
    async def scenario():
        app, runtime = app_for(env)
        row = reserve(env)

        async def body():
            yield b'{"unexpected":true}'

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            response = await client.post(
                f"/api/agent/turns/{row['turn_id']}/cancel", content=body()
            )
            assert response.status_code == 400
            assert not runtime.states[row["turn_id"]].cancelled
        await runtime.aclose()

    asyncio.run(scenario())


def test_report_linked_notes_honor_both_source_switches(env):
    async def scenario():
        add_report(env)
        env.kb.upsert_highlight_note(
            OWNER,
            source_app="reader",
            external_note_id="independent",
            source_id=REPORT,
            version=1,
            note_markdown="independentnote",
            highlight_text="highlight",
        )
        env.control.upsert_project_settings(
            OWNER, env.studies[OWNER], use_reports=False, use_notes=True
        )
        runtime = service(env)
        context, _ = context_for(env, runtime)
        assert not (await runtime.skills.note_lookup(context)).data["notes"]
        result = await runtime.skills.kb_decision_search(context, "independentnote")
        assert not result.data["hits"]
        assert all(PRIVATE not in row["text"] for row in result.data["hits"])
        await runtime.aclose()

    asyncio.run(scenario())


def test_revocation_observed_by_generator_cancels_without_output(env):
    async def scenario():
        async def answer(**_):
            env.control.bump_authz_version(OWNER)
            return PRIVATE

        runtime = service(env, answer_generator=answer)
        row = reserve(env)
        state = runtime.state(OWNER, row["turn_id"])
        iterator = await runtime.streams.connect(
            state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        output = await consume(iterator)
        await state.task
        assert PRIVATE.encode() not in output
        assert state.cancelled
        await runtime.aclose()

    asyncio.run(scenario())


def test_durable_cancel_intent_recovered_by_status_lock(env):
    async def scenario():
        row = reserve(env)
        journal = EventJournal(env.kb, clock=env.clock)
        journal.update_metadata(OWNER, row["turn_id"], cancelRequested=True, errorCode="cancelled")
        runtime = service(env)
        state = runtime.state(OWNER, row["turn_id"])
        await runtime.reconcile_disconnect_deadline(state.turn_id)
        assert state.cancelled and state.terminal
        assert env.ledger.turn(state.turn_id)["error_code"] == "cancelled"
        await runtime.aclose()

    asyncio.run(scenario())


def test_public_runtime_exports():
    import research_workbench.agent_runtime as runtime

    for name in (
        "SkillRegistry",
        "SkillSpec",
        "SkillContext",
        "SkillRuntime",
        "SkillOutput",
        "SkillNotAllowedError",
        "AgentOrchestrator",
        "SSEStreamManager",
        "AgentRuntimeASGI",
        "AgentRuntimeService",
        "AgentLedgerManager",
        "AgentRuntimeError",
        "build_agent_runtime_router",
    ):
        assert name in runtime.__all__ and getattr(runtime, name) is not None


@pytest.mark.parametrize("session_epoch", [0, 1])
def test_new_member_epoch_cannot_launder_old_session(env, session_epoch):
    env.control.bump_authz_version(OWNER)
    env.members[OWNER] = SimpleNamespace(user_id=OWNER, authz_version=2)
    with env.control.transaction() as db:
        db.execute(
            "UPDATE wb_auth_sessions SET authz_version=? WHERE user_id=?", (session_epoch, OWNER)
        )
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        response = client.get("/api/agent/usage")
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "authz_stale"


def test_orphan_status_retry_and_execution_keep_original_identity(env, monkeypatch):
    async def scenario():
        calls = []
        app, runtime = app_for(env, answer_generator=lambda **_: calls.append(1) or "answer")
        session = env.kb.create_session(OWNER)
        materialize = runtime.ledger._materialize

        def crash(*_):
            raise RuntimeError("crash before private transaction")

        monkeypatch.setattr(runtime.ledger, "_materialize", crash)
        with pytest.raises(RuntimeError):
            runtime.ledger.reserve_turn(
                OWNER, session, {"message": PRIVATE}, idempotency_key="orphan-api", authz_version=1
            )
        with env.control.connection() as db:
            tid = db.execute("SELECT turn_id FROM wb_agent_usage_ledger").fetchone()[0]
        monkeypatch.setattr(runtime.ledger, "_materialize", materialize)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            status = await client.get(f"/api/agent/turns/{tid}")
            assert status.status_code == 200
            assert (
                status.json()["state"] == "prepared"
                and status.json()["settlementState"] == "pending"
            )
            env.members[OWNER] = env.members[OTHER]
            assert (
                await client.get(f"/api/agent/turns/{tid}", headers=headers(env, OTHER))
            ).status_code == 404
            env.members[OWNER] = SimpleNamespace(user_id=OWNER, authz_version=1)
            retry = await client.post(
                f"/api/agent/sessions/{session}/turns",
                json={"message": PRIVATE},
                headers={"Idempotency-Key": "orphan-api"},
            )
            assert retry.json()["turnId"] == tid
            assert (await client.get(retry.json()["eventsUrl"])).status_code == 200
            await client.get(retry.json()["eventsUrl"])
        assert calls == [1]
        await runtime.aclose()

    asyncio.run(scenario())


def test_api_response_cleanup_keeps_exact_takeover_handle(env, monkeypatch):
    async def scenario():
        row = reserve(env)
        terminal(env, row)
        app, runtime = app_for(env)
        original = runtime.streams.connect
        handles = []

        async def takeover(*args, **kwargs):
            first = await original(*args, **kwargs)
            second = await original(*args, **kwargs)
            handles.extend((first, second))
            with pytest.raises(AttributeError):
                first.fence = second.fence
            return first

        monkeypatch.setattr(runtime.streams, "connect", takeover)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            response = await client.get(f"/api/agent/turns/{row['turn_id']}/events")
        assert response.status_code == 200 and response.content == b""
        with env.control.connection() as db:
            lease = db.execute("SELECT * FROM wb_agent_stream_leases").fetchone()
        assert (lease["connection_id"], lease["fence"]) == (
            handles[1].connection_id,
            handles[1].fence,
        )
        assert lease["lease_until"] > env.clock()
        assert runtime.states[row["turn_id"]].disconnect_deadline is None
        await consume(handles[1])
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
def test_cancel_reports_actual_terminal_and_settlement(env, status):
    async def scenario():
        row = reserve(env)
        app, runtime = app_for(env)
        state = runtime.state(OWNER, row["turn_id"])
        if status == "completed":
            terminal(env, row)
        else:
            async with state.lock:
                await runtime._finish_locked(
                    state, status, "cancelled" if status == "cancelled" else "tool_failed"
                )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            for _ in range(2):
                result = await client.post(f"/api/agent/turns/{row['turn_id']}/cancel")
                assert result.status_code == 200
                assert result.json()["state"] == status
                assert result.json()["settlementState"] == "settled"
        await runtime.aclose()

    asyncio.run(scenario())


def test_viewer_cannot_cancel_own_existing_turn(env):
    row = reserve(env)
    env.control.set_member_role(OWNER, "viewer")
    env.tokens[OWNER] = env.control.create_v4_session(OWNER)
    env.members[OWNER] = replace(
        env.members[OWNER],
        role="viewer",
        authz_version=env.control.get_member_authz(OWNER)["authz_version"],
    )
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        result = client.post(f"/api/agent/turns/{row['turn_id']}/cancel")
    assert result.status_code == 403
    assert env.ledger.turn(row["turn_id"])["state"] == "reserved"


def test_no_config_does_not_disable_csrf(env):
    row = reserve(env)
    app, _ = app_for(env, config=False)
    with OfflineClient(app, base_url=ORIGIN, headers={"Cookie": headers(env)["Cookie"]}) as client:
        for path in ("/api/agent/sessions", f"/api/agent/turns/{row['turn_id']}/cancel"):
            assert client.post(path, json={}).status_code == 403


@pytest.mark.parametrize("status", ["cancelled", "failed"])
def test_terminal_intent_survives_settlement_crash(env, monkeypatch, status):
    async def scenario():
        runtime = service(env)
        row = reserve(env)
        state = runtime.state(OWNER, row["turn_id"])
        original = runtime.ledger.settle_turn_if_reconciled

        def crash(*_, **__):
            raise RuntimeError("settlement crash")

        monkeypatch.setattr(runtime.ledger, "settle_turn_if_reconciled", crash)
        with pytest.raises(RuntimeError):
            async with state.lock:
                await runtime._finish_locked(
                    state, status, "cancelled" if status == "cancelled" else "tool_failed"
                )
        with env.kb.connection(OWNER) as db:
            assert db.execute("SELECT state FROM agent_turns").fetchone()[0] == status
            assert runtime.journal.metadata(db, state.turn_id)["completionPending"]
        monkeypatch.setattr(runtime.ledger, "settle_turn_if_reconciled", original)
        recovered = service(env)
        restored = recovered.state(OWNER, state.turn_id)
        for _ in range(2):
            assert not await recovered.cancel_turn(state.turn_id)
        replay = await recovered.streams.connect(
            restored, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        result = frames(await consume(replay))
        assert result[-1]["payload"] == {"status": status, "settlementState": "settled"}
        assert len([f for f in result if "settlementState" in f["payload"]]) == 1
        await runtime.aclose()
        await recovered.aclose()

    asyncio.run(scenario())


def test_released_control_record_recovers_missing_private_terminal(env):
    async def scenario():
        row = reserve(env)
        env.control.release_unstarted_turn(row["turn_id"])
        runtime = service(env)
        state = runtime.state(OWNER, row["turn_id"])
        assert state.terminal and state.cancelled
        assert (await runtime.turn_status(OWNER, row["turn_id"]))["settlementState"] == "settled"
        await runtime.aclose()

    asyncio.run(scenario())


def test_orphan_reconciler_excludes_all_call_states_atomically(env):
    row = reserve(env)
    env.control.record_agent_call(
        row["turn_id"],
        call_id="prepared",
        provider="opencode",
        model_id="jev-1.14",
        canonical_id="typesafe/jev-1.14.0",
        usage_identity="prepared",
        state="prepared",
    )
    assert not env.ledger.release_if_unstarted(row["turn_id"])
    assert env.ledger.turn(row["turn_id"])["state"] == "reserved"


def test_idempotent_retry_does_not_resurrect_deleted_private_message(env):
    session = env.kb.create_session(OWNER)
    row = reserve(env, session=session, key="no-resurrection")
    terminal(env, row)
    with env.kb.transaction(OWNER) as db:
        db.execute("DELETE FROM agent_messages WHERE turn_id=?", (row["turn_id"],))
    assert reserve(env, session=session, key="no-resurrection")["turn_id"] == row["turn_id"]
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT COUNT(*) FROM agent_messages").fetchone()[0] == 0


@pytest.mark.parametrize("change", ["tool", "arguments", "internal_space"])
def test_request_digest_covers_execution_options_and_canonical_json(env, change):
    session = env.kb.create_session(OWNER)
    body = {
        "message": "two words",
        "tool": "kb_decision_search",
        "arguments": {"query": "x", "nested": {"a": 1, "b": 2}},
    }
    row = env.ledger.reserve_turn(OWNER, session, body, idempotency_key="digest", authz_version=1)
    reordered = {
        "arguments": {"nested": {"b": 2, "a": 1}, "query": "x"},
        "tool": "kb_decision_search",
        "message": "two words",
    }
    assert (
        env.ledger.reserve_turn(
            OWNER, session, reordered, idempotency_key="digest", authz_version=1
        )["turn_id"]
        == row["turn_id"]
    )
    changed = dict(body)
    changed[{"tool": "tool", "arguments": "arguments", "internal_space": "message"}[change]] = {
        "tool": "note_lookup",
        "arguments": {"query": "other"},
        "internal_space": "two  words",
    }[change]
    with pytest.raises(AgentRuntimeError, match="idempotency_conflict"):
        env.ledger.reserve_turn(OWNER, session, changed, idempotency_key="digest", authz_version=1)


def test_usage_rejects_overflow_and_conflicting_price_without_float_write(env):
    row = reserve(env)
    call = env.ledger.prepare_call(row["turn_id"], 1)
    env.ledger.mark_call_sent_unknown(call["call_id"])
    for amounts in (
        dict(input_tokens=2**63 - 1, output_tokens=1, cost_nusd=0),
        dict(input_tokens=1, output_tokens=0, cost_nusd=True),
        dict(input_tokens=1, output_tokens=0, cost_nusd=1.0),
        dict(input_tokens=1, output_tokens=0, cost_nusd=1, cached_tokens=2),
    ):
        with pytest.raises(AgentRuntimeError):
            env.ledger.complete_call(call["call_id"], **amounts)
    with pytest.raises(AgentRuntimeError, match="idempotency_conflict"):
        env.ledger.reconcile_call_usage(
            call["call_id"],
            input_tokens=1,
            output_tokens=0,
            cost_nusd=42,
            price_version="different",
        )
    assert env.ledger.get_call(call["call_id"])["state"] == "sent_unknown"


def test_usage_aggregate_overflow_across_turns_is_atomic(env):
    calls = []
    for _ in range(2):
        row = reserve(env)
        call = env.ledger.prepare_call(row["turn_id"], 1)
        env.ledger.mark_call_sent_unknown(call["call_id"])
        calls.append(call)
    env.ledger.complete_call(
        calls[0]["call_id"], input_tokens=2**62, output_tokens=0, cost_nusd=2**62
    )
    with pytest.raises(AgentRuntimeError):
        env.ledger.complete_call(
            calls[1]["call_id"], input_tokens=2**62, output_tokens=0, cost_nusd=2**62
        )
    assert env.ledger.get_call(calls[1]["call_id"])["state"] == "sent_unknown"
    assert env.control.get_daily_usage_summary(OWNER)["tokens"] == 2**62


def test_usage_callback_during_execution_does_not_settle_live_turn(env):
    row = reserve(env)
    with env.kb.transaction(OWNER) as db:
        db.execute("UPDATE agent_turns SET state='running'")
    call = env.ledger.prepare_call(row["turn_id"], 1)
    env.ledger.mark_call_sent_unknown(call["call_id"])
    result = env.ledger.reconcile_call_usage(
        call["call_id"], input_tokens=1, output_tokens=0, cost_nusd=42
    )
    assert result["settlement_state"] == "pending"
    assert env.ledger.prepare_call(row["turn_id"], 2)["created"]


def add_control_report(env):
    with env.control.transaction() as db:
        db.execute(
            "INSERT INTO wb_research_reports(report_id,job_id,owner_user_id,study_id,job_number,study_name_snapshot,query_snapshot,days,generation_config_identity,report_version,finished_at,user_readable_until,visibility_days,policy_version,archive_state,content_state,quality_summary_json,created_at,updated_at) VALUES(?,?,?,?,1,'','',30,'test','1',?,?,30,'1','online','ready','{}',?,?)",
            (
                REPORT,
                REPORT,
                OWNER,
                env.studies[OWNER],
                env.clock(),
                env.clock() + 30 * 86400,
                env.clock(),
                env.clock(),
            ),
        )


@pytest.mark.parametrize("with_research", [False, True])
@pytest.mark.parametrize(
    "change", ["tombstone", "deleted", "expired", "infinite", "unavailable", "archived"]
)
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_control_revocation_is_checked_on_fresh_and_resumed_sse(env, with_research, change, method):
    add_report(env)
    add_control_report(env)
    row = reserve(env)
    terminal(env, row, text=PRIVATE, source_ids=(REPORT,))
    with env.control.transaction() as db:
        if change == "tombstone":
            db.execute(
                "INSERT INTO wb_research_tombstones VALUES('report',?,?,?,?, 'deleted')",
                (REPORT, OWNER, env.studies[OWNER], env.clock()),
            )
        elif change == "deleted":
            db.execute("UPDATE wb_research_reports SET delete_requested_at=?", (env.clock(),))
        elif change in {"expired", "infinite"}:
            db.execute(
                "UPDATE wb_research_reports SET user_readable_until=?",
                (env.clock() if change == "expired" else float("inf"),),
            )
        elif change == "unavailable":
            db.execute("UPDATE wb_research_reports SET content_state='unavailable'")
        else:
            db.execute("UPDATE wb_research_reports SET archive_state='archived'")
    app = FastAPI()
    app.include_router(
        build_agent_runtime_router(
            member_dependency=lambda: env.members[OWNER],
            control_store=env.control,
            kb_store=env.kb,
            research_store=env.research if with_research else None,
            clock=env.clock,
            auth_config=AuthConfig(ORIGIN),
        )
    )
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        for cursor in ({}, {"Last-Event-ID": f"{row['turn_id']}:1"}):
            response = client.request(
                method, f"/api/agent/turns/{row['turn_id']}/events", headers=cursor
            )
            assert response.status_code == 409
            assert PRIVATE not in response.text


def test_control_only_revocation_between_stream_yields(env):
    async def scenario():
        add_report(env)
        add_control_report(env)
        row = reserve(env)
        terminal(env, row, source_ids=(REPORT,), text=PRIVATE)
        runtime = AgentRuntimeService(control_store=env.control, kb_store=env.kb, clock=env.clock)
        handle = await runtime.streams.connect(
            runtime.state(OWNER, row["turn_id"]), auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        await anext(handle)
        with env.control.transaction() as db:
            db.execute("UPDATE wb_research_reports SET user_readable_until=?", (env.clock(),))
        assert await consume(handle) == b""
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("tool", ["kb_decision_search", "note_lookup"])
def test_note_deleted_after_retrieval_never_emits_or_saves_excerpt(env, tool):
    async def scenario():
        add_report(env)
        note = env.kb.upsert_highlight_note(
            OWNER,
            source_app="reader",
            external_note_id="revoked",
            source_id=REPORT,
            version=1,
            note_markdown="noteonlyprivate987",
            highlight_text="noteonlyprivate987",
        )

        async def answer(**_):
            env.kb.delete_highlight_note(OWNER, note_id=note["note_id"], version=2)
            return "noteonlyprivate987"

        runtime = service(env, answer_generator=answer)
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        row = env.ledger.reserve_turn(
            OWNER,
            session,
            {
                "message": "noteonlyprivate987",
                "tool": tool,
                "arguments": {"query": "noteonlyprivate987"},
            },
            idempotency_key="note-revoke",
            authz_version=1,
        )
        state = runtime.state(OWNER, row["turn_id"])
        handle = await runtime.streams.connect(
            state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        output = await consume(handle)
        await state.task
        assert b"noteonlyprivate987" not in output
        with env.kb.connection(OWNER) as db:
            assert not db.execute("SELECT 1 FROM agent_messages WHERE role='assistant'").fetchone()
        with pytest.raises(AgentRuntimeError):
            runtime.journal.validate_replay(OWNER, state.turn_id)
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "scope", ["other_project", "reports_disabled", "ancestor_project", "ancestor_public_disabled"]
)
def test_citation_and_retrieval_enforce_project_and_ancestor_settings(env, scope):
    async def scenario():
        add_report(env)
        source = REPORT
        if scope in {"other_project", "ancestor_project"}:
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "UPDATE kb_sources SET study_id=? WHERE source_key=?",
                    (env.studies[OTHER], REPORT),
                )
        if scope == "reports_disabled":
            env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_reports=False)
        if scope == "ancestor_public_disabled":
            env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_public_daily=False)
            env.kb.upsert_kb_source(OWNER, "daily-parent", source_type="public_daily")
            source = "daily-parent"
        node = f"{REPORT}:leaf"
        if scope.startswith("ancestor_"):
            env.kb.upsert_kb_source(
                OWNER,
                "derived",
                source_type="session",
                study_id=env.studies[OWNER],
                source_refs=(source,),
            )
            env.kb.upsert_kb_node(OWNER, "derived-node", "derived", source_version=1, body=PRIVATE)
            node = "derived-node"
        runtime = service(env)
        context, _ = context_for(env, runtime)
        with pytest.raises(AgentRuntimeError, match="not_found"):
            runtime.validate_citation(context.state, {"resourceId": node})
        tree, _ = runtime.skills._tree(context)
        assert node not in {n.node_id for n in tree.nodes}
        await runtime.aclose()

    asyncio.run(scenario())


def test_public_daily_lineage_is_rechecked_before_output_and_replay(env):
    async def scenario():
        env.kb.upsert_kb_source(
            OWNER, "daily", source_type="public_daily", title="https://example.com/paper"
        )
        env.kb.upsert_kb_node(OWNER, "daily-leaf", "daily", source_version=1, body=PRIVATE)
        runtime = service(env)
        context, _ = context_for(env, runtime)
        output = await runtime.skills.call(context.state, "public_daily_search", {"query": PRIVATE})
        assert output.source_refs == ("daily",)
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "INSERT INTO kb_tombstones VALUES('public_daily','daily',1,1,?)", (env.clock(),)
            )
        with pytest.raises(AgentRuntimeError):
            runtime.journal.validate_replay(OWNER, context.turn_id)
        assert (await runtime.skills.public_daily_search(context, PRIVATE)).data["results"] == []
        await runtime.aclose()

    asyncio.run(scenario())


def test_fts_index_closes_on_retrieval_exception(env, monkeypatch):
    from research_workbench.agent_runtime import engine as module

    async def scenario():
        closed = []
        original = module.LocalFTS5Index.close

        def close(index):
            closed.append(index)
            original(index)

        async def crash(*_, **__):
            raise RuntimeError("retrieval failed")

        monkeypatch.setattr(module.LocalFTS5Index, "close", close)
        monkeypatch.setattr(module.DecisionRAGEngine, "retrieve", crash)
        runtime = service(env)
        context, _ = context_for(env, runtime)
        with pytest.raises(RuntimeError):
            await runtime.skills.kb_decision_search(context, "query")
        assert len(closed) == 1
        with pytest.raises(sqlite3.ProgrammingError):
            closed[0]._connection.execute("SELECT 1")
        await runtime.aclose()

    asyncio.run(scenario())


def test_provably_unsent_provider_failure_releases_usage_intent(env):
    class Unsent(FakeSystemOne):
        async def _before(self):
            self.calls += 1
            raise SystemOneTransportError("connect_failed", delivery_state="not_sent")

    async def scenario():
        add_report(env)
        model = Unsent()
        runtime = service(env, systemone_client=model)
        context, _ = context_for(env, runtime)
        result = await runtime.skills.kb_decision_search(context, PRIVATE)
        assert result.data["mode"] == "fts5_fallback"
        with env.control.connection() as db:
            assert {r[0] for r in db.execute("SELECT state FROM wb_agent_calls")} == {"not_started"}
        await runtime.aclose()
        assert env.control.get_daily_usage_summary(OWNER)["cost_nusd"] == 0
        await model.aclose()

    asyncio.run(scenario())


def test_auth_revocation_cancels_io_even_under_stream_backpressure(env):
    async def scenario():
        runtime, _, state, handle, _, entered, _ = await live(env)
        await asyncio.wait_for(entered.wait(), 2)
        with env.control.transaction() as db:
            db.execute(
                "UPDATE wb_auth_sessions SET revoked_at=? WHERE user_id=?", (env.clock(), OWNER)
            )
        # Deliberately do not request the next frame: socket send may be blocked.
        await asyncio.wait_for(state.cancel_event.wait(), 2)
        await asyncio.wait_for(state.monitor, 2)
        assert state.terminal and state.cancelled
        assert await consume(handle) == b""
        await runtime.aclose()

    asyncio.run(scenario())


def test_cross_service_fences_and_old_disconnect_do_not_cancel_new_lease(env):
    async def scenario():
        row = reserve(env)
        terminal(env, row)
        first, second = service(env), service(env)
        a, b = first.state(OWNER, row["turn_id"]), second.state(OWNER, row["turn_id"])
        handles = []
        for runtime, state in ((first, a), (second, b), (first, a), (second, b)):
            handle = await runtime.streams.connect(
                state, auth_session_hash=fingerprint(env.tokens[OWNER])
            )
            handles.append(handle)
            await runtime.streams.disconnect(state, handle.connection_id, handle.fence)
        assert [h.fence for h in handles] == [1, 2, 3, 4]
        old = await first.streams.connect(a, auth_session_hash=fingerprint(env.tokens[OWNER]))
        current = await second.streams.connect(b, auth_session_hash=fingerprint(env.tokens[OWNER]))
        await first.streams.disconnect(a, old.connection_id, old.fence)
        assert second.streams._lease_current(b, current.connection_id, current.fence)
        assert b.disconnect_deadline is None
        await consume(current)
        await first.aclose()
        await second.aclose()

    asyncio.run(scenario())


def test_superseded_stream_preserves_execution_side_effects(env):
    async def scenario():
        runtime, row, state, handle, _, entered, _ = await live(env)
        await asyncio.wait_for(entered.wait(), 2)
        lease = env.control.acquire_stream_lease(
            OWNER,
            row["turn_id"],
            auth_session_hash=fingerprint(env.tokens[OWNER]),
            connection_id=str(uuid4()),
            authz_version=1,
        )
        runtime.check_side_effects(state)
        assert state.superseded_event.is_set() and not state.cancel_event.is_set()
        await handle.aclose()
        assert state.allow_new_side_effects and state.disconnect_deadline is None
        with env.control.connection() as db:
            current = db.execute("SELECT * FROM wb_agent_stream_leases").fetchone()
        assert (
            current["connection_id"] == lease["connection_id"]
            and current["lease_until"] > env.clock()
        )
        assert env.ledger.turn(row["turn_id"])["state"] == "running"
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("character", ['"', "\\", "\n", "\x00", "😀", "研", "\u2028", "\u2029"])
def test_chunk_sizing_uses_encoded_json_bytes(character):
    text = character * 65000
    turn = str(uuid4())
    chunks = list(split_message_delta_chunks(text, turn_id=turn, message_id="m"))
    assert "".join(c["text"] for c in chunks) == text
    for seq, chunk in enumerate(chunks, 1):
        encoded = encode_sse_frame(turn, seq, "message.delta", chunk, at=0)
        assert len(encoded) <= 65536 and len(encoded.splitlines()) == 4
        assert (
            len(
                json.dumps(chunk, ensure_ascii=False, separators=(",", ":"))
                .replace("\u2028", "\\u2028")
                .replace("\u2029", "\\u2029")
                .encode()
            )
            <= 60000
        )


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_duplicate_and_non_ascii_resume_cursors_fail_before_headers(env, method):
    row = reserve(env)
    journal = terminal(env, row)
    with pytest.raises(AgentRuntimeError):
        journal.validate_replay(OWNER, row["turn_id"], f"{row['turn_id']}:١")
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        result = client.request(
            method,
            f"/api/agent/turns/{row['turn_id']}/events",
            headers=[
                ("Last-Event-ID", f"{row['turn_id']}:1"),
                ("Last-Event-ID", f"{row['turn_id']}:2"),
            ],
        )
    assert result.status_code == 409


def test_real_create_app_auth_boundaries_settings_and_sse_headers(env):
    from research_workbench.agent_runtime import AgentRuntimeASGI
    from research_workbench.app import create_app
    from research_workbench.auth import require_member
    from research_workbench.config import WorkbenchConfig

    class OfflineDispatcher:
        def __init__(self, *_, **__):
            pass

        def start(self):
            pass

        def stop(self):
            pass

    async def scenario():
        config = WorkbenchConfig(ORIGIN, env.kb.data_dir, minimum_free_bytes=0)
        auth = AuthConfig(ORIGIN, "offline-client", "offline-secret", bootstrap_github_id=9003)
        app = create_app(
            config=config,
            auth_config=auth,
            dispatcher_factory=OfflineDispatcher,
            engine_client=object(),
            clock=env.clock,
        )
        # The existing host lifespan rejects v4's extra tables. Exercise its
        # real request stack with the same AuthService state the lifespan installs.
        from research_workbench.auth import AuthService

        auth_service = AuthService(auth, AuthStore(env.control.database_path, clock=env.clock))
        auth_service.initialize()
        app.state.workbench_auth = auth_service
        router = build_agent_runtime_router(
            member_dependency=require_member,
            control_store=env.control,
            kb_store=env.kb,
            research_store=env.research,
            clock=env.clock,
        )
        app.include_router(router)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=AgentRuntimeASGI(app)),
            base_url=ORIGIN,
            headers=headers(env),
        ) as client:
            session = await client.post(
                "/api/agent/sessions",
                json={"memoryMode": "auto_commit_with_undo", "consentVersion": "v1"},
            )
            assert session.status_code == 201, session.text
            sid = session.json()["sessionId"]
            with env.kb.connection(OWNER) as db:
                assert tuple(
                    db.execute(
                        "SELECT memory_mode,consent_version FROM agent_sessions WHERE session_id=?",
                        (sid,),
                    ).fetchone()
                ) == ("auto_commit_with_undo", "v1")
            for study in (str(uuid4()), env.studies[OTHER]):
                path = f"/api/agent/projects/{study}/settings"
                assert (await client.get(path)).status_code == 404
                assert (await client.patch(path, json={"use_notes": False})).status_code == 404
            path = f"/api/agent/projects/{env.studies[OWNER]}/settings"
            updated = await client.patch(path, json={"use_notes": False})
            assert updated.status_code == 200
            assert (await client.get(path)).json() == updated.json()
            assert set(updated.json()) == {
                "use_reports",
                "use_notes",
                "use_global_memory",
                "use_public_daily",
            }
            row = (
                await client.post(
                    f"/api/agent/sessions/{sid}/turns",
                    json={"message": "hello"},
                    headers={"Idempotency-Key": "composed"},
                )
            ).json()
            response = await client.get(row["eventsUrl"])
            assert response.status_code == 200, response.text
            assert frames(response.content)[-1]["payload"]["status"] == "completed"
            for key, value in SSE_HEADERS.items():
                assert response.headers[key] == value
            assert (
                await client.get(row["eventsUrl"], headers={"Host": "other.example.test"})
            ).status_code == 400
            assert (
                await client.get(row["eventsUrl"], headers={"Origin": "https://other.example.test"})
            ).status_code == 403
        await router.service.aclose()

    asyncio.run(scenario())


def test_concurrent_cancel_and_success_never_append_after_terminal(env):
    async def scenario():
        runtime, _, state, handle, _, entered, finish = await live(env)
        await asyncio.wait_for(entered.wait(), 2)
        finish.set()
        await asyncio.gather(runtime.cancel_turn(state.turn_id), state.task)
        await consume(handle)
        with env.kb.connection(OWNER) as db:
            events = [
                r[0] for r in db.execute("SELECT event_type FROM agent_turn_events ORDER BY seq")
            ]
            private = db.execute("SELECT state FROM agent_turns").fetchone()[0]
        assert events[-1] == "turn.completed" and events.count("turn.completed") == 1
        assert private in {"completed", "cancelled"}
        with pytest.raises((AgentRuntimeError, asyncio.CancelledError)):
            await runtime.emit(state, "message.delta", {"text": "late"})
        await runtime.aclose()

    asyncio.run(scenario())


def test_unknown_usage_arriving_after_cancel_settles_without_extra_events(env):
    class Late(FakeSystemOne):
        async def _before(self):
            self.calls += 1
            self.entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return  # The trusted adapter has definitive usage despite abort.

    async def scenario():
        add_report(env)
        model = Late()
        runtime = service(env, systemone_client=model)
        row = reserve(env)
        state = runtime.state(OWNER, row["turn_id"])
        handle = await runtime.streams.connect(
            state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        await anext(handle)
        await asyncio.wait_for(model.entered.wait(), 2)
        await runtime.cancel_turn(state.turn_id)
        await asyncio.wait_for(state.task, 2)
        await consume(handle)
        assert env.ledger.turn(state.turn_id)["state"] == "settled"
        assert env.control.get_daily_usage_summary(OWNER)["cost_nusd"] == 294
        with env.kb.connection(OWNER) as db:
            events = [
                r[0] for r in db.execute("SELECT event_type FROM agent_turn_events ORDER BY seq")
            ]
        assert events[-1] == "turn.completed" and events.count("turn.completed") == 1
        await runtime.aclose()
        await model.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("operation", ["session", "turn", "settings", "cancel"])
def test_revocation_while_reading_body_blocks_mutations(env, monkeypatch, operation):
    from research_workbench.agent_runtime import api as module

    async def scenario():
        row = reserve(env)
        app, runtime = app_for(env)
        original = module.strict_body

        async def revoke(*args, **kwargs):
            body = await original(*args, **kwargs)
            env.control.bump_authz_version(OWNER)
            return body

        monkeypatch.setattr(module, "strict_body", revoke)
        paths = {
            "session": ("POST", "/api/agent/sessions", {}),
            "turn": (
                "POST",
                f"/api/agent/sessions/{row['session_id']}/turns",
                {"message": "new turn"},
            ),
            "settings": (
                "PATCH",
                f"/api/agent/projects/{env.studies[OWNER]}/settings",
                {"use_reports": False},
            ),
            "cancel": ("POST", f"/api/agent/turns/{row['turn_id']}/cancel", {}),
        }
        method, path, body = paths[operation]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            result = await client.request(
                method, path, json=body, headers={"Idempotency-Key": "stale-body"}
            )
        assert result.status_code == 401
        with env.kb.connection(OWNER) as db:
            assert db.execute("SELECT COUNT(*) FROM agent_sessions").fetchone()[0] == 1
            assert db.execute("SELECT COUNT(*) FROM agent_turns").fetchone()[0] == 1
        assert runtime.project_settings(OWNER, env.studies[OWNER])["use_reports"]
        assert env.ledger.turn(row["turn_id"])["state"] == "reserved"
        await runtime.aclose()

    asyncio.run(scenario())


def test_concurrent_settings_patches_merge_in_authorized_transaction(env, monkeypatch):
    from research_workbench.agent_runtime import api as module

    async def scenario():
        app, runtime = app_for(env)
        original = module.strict_body
        ready = asyncio.Event()
        count = 0

        async def gated(*args, **kwargs):
            nonlocal count
            body = await original(*args, **kwargs)
            count += 1
            if count == 2:
                ready.set()
            await ready.wait()
            return body

        monkeypatch.setattr(module, "strict_body", gated)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            path = f"/api/agent/projects/{env.studies[OWNER]}/settings"
            results = await asyncio.gather(
                client.patch(path, json={"use_reports": False}),
                client.patch(path, json={"use_notes": False}),
            )
            assert all(r.status_code == 200 for r in results)
            final = (await client.get(path)).json()
        assert not final["use_reports"] and not final["use_notes"]
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("proposals", ["accidental string", {"secret": "value"}, [123]])
def test_invalid_model_memory_output_never_auto_commits(env, proposals):
    async def scenario():
        runtime = service(
            env, answer_generator=lambda **_: {"text": "safe", "memory_proposals": proposals}
        )
        session = env.kb.create_session(OWNER)
        env.kb.set_session_memory_mode(
            OWNER, session, "auto_commit_with_undo", consent_version="v1"
        )
        row = reserve(env, session=session)
        state = runtime.state(OWNER, row["turn_id"])
        handle = await runtime.streams.connect(
            state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        result = frames(await consume(handle))
        assert result[-1]["payload"]["status"] == "failed"
        with env.kb.connection(OWNER) as db:
            assert not db.execute("SELECT 1 FROM agent_memories").fetchone()
        await runtime.aclose()

    asyncio.run(scenario())


def test_final_memory_transaction_rechecks_session_not_only_member(env, monkeypatch):
    async def scenario():
        runtime = service(
            env,
            answer_generator=lambda **_: {"text": "safe", "memory_proposals": ["private memory"]},
        )
        original = runtime.ledger.authorize
        checked = []

        def revoke_in_transaction(*args, **kwargs):
            if kwargs.get("db") is not None and not checked:
                checked.append(kwargs.get("auth_session_hash"))
                kwargs["db"].execute(
                    "UPDATE wb_auth_sessions SET revoked_at=? WHERE user_id=?", (env.clock(), OWNER)
                )
            return original(*args, **kwargs)

        session = env.kb.create_session(OWNER)
        env.kb.set_session_memory_mode(
            OWNER, session, "auto_commit_with_undo", consent_version="v1"
        )
        row = reserve(env, session=session)
        state = runtime.state(OWNER, row["turn_id"])

        # authorize recursively passes db for reads too; only intercept writer txs.
        def guarded(*args, **kwargs):
            if kwargs.get("db") is not None and kwargs["db"].in_transaction:
                return revoke_in_transaction(*args, **kwargs)
            return original(*args, **kwargs)

        monkeypatch.setattr(runtime.ledger, "authorize", guarded)
        handle = await runtime.streams.connect(
            state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        await consume(handle)
        await state.task
        assert checked == [fingerprint(env.tokens[OWNER])]
        with env.kb.connection(OWNER) as db:
            assert not db.execute("SELECT 1 FROM agent_memories").fetchone()
            assert not db.execute("SELECT 1 FROM agent_messages WHERE role='assistant'").fetchone()
        assert state.cancelled
        await runtime.aclose()

    asyncio.run(scenario())


def test_superseded_browser_cannot_emit_due_heartbeat(env):
    async def scenario():
        row = reserve(env)
        terminal(env, row)
        runtime = service(env)
        state = runtime.state(OWNER, row["turn_id"])
        handle = await runtime.streams.connect(
            state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        assert b"turn.started" in await anext(handle)
        await asyncio.sleep(0.04)
        env.control.acquire_stream_lease(
            OWNER,
            row["turn_id"],
            auth_session_hash=fingerprint(env.tokens[OWNER]),
            connection_id=str(uuid4()),
            authz_version=1,
        )
        assert await consume(handle) == b""
        await runtime.aclose()

    asyncio.run(scenario())


def test_corrupt_oversized_retained_payload_is_rejected_before_headers(env):
    row = reserve(env)
    terminal(env, row)
    with env.kb.transaction(OWNER) as db:
        db.execute("PRAGMA ignore_check_constraints=ON")
        db.execute(
            "UPDATE agent_turn_events SET payload_json=? WHERE seq=2",
            (json.dumps({"text": "x" * 60001}),),
        )
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        response = client.get(f"/api/agent/turns/{row['turn_id']}/events")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "stream_resume_unavailable"


def test_idempotent_retry_cannot_recreate_running_private_turn(env):
    session = env.kb.create_session(OWNER)
    row = reserve(env, session=session, key="running-purge")
    call = env.ledger.prepare_call(row["turn_id"], 1)
    env.ledger.mark_call_sent_unknown(call["call_id"])
    with env.kb.transaction(OWNER) as db:
        db.execute("DELETE FROM agent_turns WHERE turn_id=?", (row["turn_id"],))
    with pytest.raises(AgentRuntimeError, match="idempotency_conflict"):
        reserve(env, session=session, key="running-purge")
    with env.kb.connection(OWNER) as db:
        assert not db.execute("SELECT 1 FROM agent_turns").fetchone()
    assert env.ledger.get_call(call["call_id"])["state"] == "sent_unknown"


@pytest.mark.parametrize("deleted", [False, True])
def test_note_reader_honors_control_retention_before_returning_tool_output(env, deleted):
    async def scenario():
        add_report(env)
        add_control_report(env)
        env.kb.upsert_highlight_note(
            OWNER,
            source_app="reader",
            external_note_id="control-note",
            source_id=REPORT,
            version=1,
            highlight_text=PRIVATE,
            note_markdown="my annotation",
        )
        with env.control.transaction() as db:
            if deleted:
                db.execute("UPDATE wb_research_reports SET delete_requested_at=?", (env.clock(),))
            else:
                db.execute("UPDATE wb_research_reports SET user_readable_until=?", (env.clock(),))
        runtime = service(env)
        context, _ = context_for(env, runtime)
        output = await runtime.skills.note_lookup(context)
        if deleted:
            assert output.data["notes"] == []
        else:
            assert output.data["notes"][0]["highlight_text"] == ""
            assert output.data["notes"][0]["note_markdown"] == "my annotation"
            assert output.source_archived
        await runtime.aclose()

    asyncio.run(scenario())


def test_local_provider_validation_does_not_leave_unknown_paid_intent(env):
    from research_workbench.retrieval.systemone_client import SystemOneValidationError

    async def scenario():
        sends = []
        model = AsyncSystemOneDecisionClient(
            "offline-key",
            transport=httpx.MockTransport(
                lambda request: sends.append(request) or httpx.Response(500)
            ),
        )
        runtime = service(env, systemone_client=model)
        context, row = context_for(env, runtime)
        with pytest.raises(SystemOneValidationError):
            await runtime.skills.metered_client(context).noul("query", {})
        assert sends == []
        with env.control.connection() as db:
            assert (
                db.execute(
                    "SELECT state FROM wb_agent_calls WHERE turn_id=?", (row["turn_id"],)
                ).fetchone()[0]
                == "not_started"
            )
        await runtime.aclose()
        await model.aclose()

    asyncio.run(scenario())


def test_disconnect_grace_expires_even_if_wall_clock_stalls(env):
    async def scenario():
        runtime = service(
            env, disconnect_grace_seconds=0.03, answer_generator=lambda **_: asyncio.Event().wait()
        )
        runtime, _, state, handle, *_ = await live(env, runtime=runtime)
        frozen = env.clock()
        await handle.aclose()
        await asyncio.wait_for(state.cancel_event.wait(), 2)
        await asyncio.wait_for(state.watcher, 2)
        assert env.clock() == frozen and state.cancelled and state.terminal
        await runtime.aclose()

    asyncio.run(scenario())


def test_replay_does_not_rescan_all_payloads_per_frame(env, monkeypatch):
    async def scenario():
        row = reserve(env)
        journal = EventJournal(env.kb, clock=env.clock)
        for _ in range(100):
            journal.append(
                OWNER,
                row["turn_id"],
                "thinking.delta",
                {"phase": "planning", "status": "in_progress"},
            )
        env.ledger.settle_turn_if_reconciled(row["turn_id"])
        journal.append(
            OWNER,
            row["turn_id"],
            "turn.completed",
            {"status": "completed", "settlementState": "settled"},
        )
        runtime = AgentRuntimeService(
            control_store=env.control, kb_store=env.kb, clock=env.clock, heartbeat_seconds=60
        )
        original = runtime.journal.page
        pages = []

        def counted(*args):
            result = original(*args)
            pages.append(len(result))
            return result

        monkeypatch.setattr(runtime.journal, "page", counted)
        handle = await runtime.streams.connect(
            runtime.state(OWNER, row["turn_id"]), auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        output = frames(await consume(handle))
        assert len(output) == 101
        assert len(pages) == 6 and max(pages) <= 50
        await runtime.aclose()

    asyncio.run(scenario())


def test_terminal_state_cache_is_bounded_and_recoverable(env):
    async def scenario():
        runtime = service(env)
        runtime.max_terminal_states = 2
        active = reserve(env)
        active_state = runtime.state(OWNER, active["turn_id"])
        rows = []
        for _ in range(5):
            row = reserve(env)
            terminal(env, row)
            rows.append(row)
            runtime.state(OWNER, row["turn_id"])
        assert runtime.states[active["turn_id"]] is active_state
        assert len(runtime.states) == 3
        assert rows[0]["turn_id"] not in runtime.states
        assert not await runtime.cancel_turn(rows[0]["turn_id"])
        recovered = runtime.state(OWNER, rows[0]["turn_id"])
        handle = await runtime.streams.connect(
            recovered, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        assert frames(await consume(handle))[-1]["payload"]["status"] == "completed"
        assert len(runtime.states) == 3
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("expired", ["cutoff", "summary_only"])
@pytest.mark.parametrize("tool", ["report_section_reader", "kb_decision_search"])
def test_node_refs_expiration_and_transitive_closure(env, expired, tool):
    async def scenario():
        source = add_report(env)
        ancestor = add_report(env, str(uuid4()))
        env.kb.upsert_kb_source(
            OWNER, "derived-report", source_type="session", source_refs=(ancestor,)
        )
        env.kb.upsert_kb_node(
            OWNER,
            "linked-section",
            source,
            source_version=1,
            source_refs=("derived-report",),
            body="linkedprivateunique",
        )
        runtime = service(env)
        context, _ = context_for(env, runtime)
        with env.kb.transaction(OWNER) as db:
            if expired == "cutoff":
                db.execute(
                    "UPDATE kb_sources SET readable_until=? WHERE source_key=?",
                    (env.clock(), ancestor),
                )
            else:
                db.execute(
                    "UPDATE kb_sources SET state='summary_only' WHERE source_key=?", (ancestor,)
                )
        output = await runtime.skills.call(
            context.state,
            tool,
            {"resourceId": source}
            if tool == "report_section_reader"
            else {"query": "linkedprivateunique"},
        )
        assert "linkedprivateunique" not in json.dumps(output.data)
        with pytest.raises(AgentRuntimeError):
            runtime.validate_citation(context.state, {"resourceId": "linked-section"})
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "tool", ["report_section_reader", "kb_decision_search", "note_lookup", "public_daily_search"]
)
def test_node_refs_switches_apply_to_all_readers_and_citations(env, tool):
    async def scenario():
        source = add_report(env)
        env.kb.upsert_kb_source(OWNER, "disabled-daily", source_type="public_daily")
        env.kb.upsert_kb_source(
            OWNER, "middle", source_type="session", source_refs=("disabled-daily",)
        )
        if tool == "public_daily_search":
            env.kb.upsert_kb_source(
                OWNER, "daily-allowed", source_type="public_daily", title="https://example.com"
            )
            source = "daily-allowed"
            # Disable a report ancestor while allowing the reader itself.
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "DELETE FROM agent_source_refs WHERE target_type='source' AND target_id='middle'"
                )
                db.execute("INSERT INTO agent_source_refs VALUES(?,'source','middle')", (REPORT,))
            env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_reports=False)
        else:
            env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_public_daily=False)
        if tool == "note_lookup":
            note = env.kb.upsert_highlight_note(
                OWNER,
                source_app="reader",
                external_note_id="switch",
                source_id=source,
                version=1,
                note_markdown="disablednodeprivate",
            )
            node_id = f"note:{note['note_id']}:note"
            with env.kb.transaction(OWNER) as db:
                db.execute("INSERT INTO agent_source_refs VALUES('middle','node',?)", (node_id,))
        else:
            node_id = "disabled-node"
            env.kb.upsert_kb_node(
                OWNER,
                node_id,
                source,
                source_version=1,
                source_refs=("middle",),
                body="disablednodeprivate",
            )
        runtime = service(env)
        context, _ = context_for(env, runtime)
        output = await runtime.skills.call(
            context.state,
            tool,
            {"resourceId": source}
            if tool == "report_section_reader"
            else {"query": "disablednodeprivate"},
        )
        data = dict(output.data)
        if tool == "note_lookup":
            # Pagination echoes the caller's known filter, never a retrieved excerpt.
            assert data.pop("lookup") == {"query": "disablednodeprivate", "limit": 20}
        assert "disablednodeprivate" not in json.dumps(data)
        with pytest.raises(AgentRuntimeError):
            runtime.validate_citation(context.state, {"resourceId": node_id})
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("tool", ["report_section_reader", "kb_decision_search"])
@pytest.mark.parametrize("same_session", [False, True])
@pytest.mark.parametrize("revoke", ["undo", "disable"])
def test_report_linked_memory_identity_privacy_and_mid_generation_revocation(
    env, tool, same_session, revoke
):
    async def scenario():
        source = add_report(env)
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        memory_session = session if same_session else env.kb.create_session(OWNER)
        memory = env.kb.propose_memory(
            OWNER, memory_session, "revokedmemoryunique", source_ids=(source,)
        )
        env.kb.confirm_memory(OWNER, memory)
        key = "memory:" + memory
        with env.kb.connection(OWNER) as db:
            assert not db.execute("SELECT 1 FROM kb_sources WHERE source_key=?", (key,)).fetchone()
        seen = []

        async def answer(context, evidence, **_):
            seen.append(evidence)
            assert key in evidence.source_refs
            if revoke == "undo":
                env.kb.undo_memory(OWNER, memory)
            else:
                env.control.upsert_project_settings(
                    OWNER, env.studies[OWNER], use_global_memory=False
                )
            return "revokedmemoryunique"

        env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_global_memory=False)
        runtime = service(env, answer_generator=answer)
        context, initial = context_for(env, runtime, session=session)
        arguments = (
            {"resourceId": source}
            if tool == "report_section_reader"
            else {"query": "revokedmemoryunique"}
        )
        output = await runtime.skills.call(context.state, tool, arguments)
        assert "revokedmemoryunique" not in json.dumps(output.data)
        assert key not in output.source_refs
        tree, _ = runtime.skills._tree(context)
        assert all("revokedmemoryunique" not in node.body for node in tree.nodes)
        with pytest.raises(AgentRuntimeError):
            runtime.validate_citation(context.state, {"resourceId": key})
        with pytest.raises(AgentRuntimeError):
            await runtime.emit(
                context.state, "message.delta", {"text": "revokedmemoryunique"}, source_ids=(key,)
            )
        with env.kb.transaction(OWNER) as db, pytest.raises(AgentRuntimeError):
            runtime.journal.persist_refs(
                OWNER, db, (key,), "message", "forbidden-memory", session_id=session
            )
        env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_global_memory=True)
        output = await runtime.skills.call(context.state, tool, arguments)
        assert "revokedmemoryunique" in json.dumps(output.data)
        assert key in output.source_refs
        _, refs = runtime.validate_citation(context.state, {"resourceId": key})
        assert key in refs
        runtime.journal.validate_replay(OWNER, initial["turn_id"])
        env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_global_memory=False)
        with pytest.raises(AgentRuntimeError, match="stream_resume_unavailable"):
            runtime.journal.validate_replay(OWNER, initial["turn_id"])
        env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_global_memory=True)
        row = env.ledger.reserve_turn(
            OWNER,
            session,
            {"message": "revokedmemoryunique", "tool": tool, "arguments": arguments},
            idempotency_key=str(uuid4()),
            authz_version=1,
        )
        state = runtime.state(OWNER, row["turn_id"])
        handle = await runtime.streams.connect(
            state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        wire = await consume(handle)
        await state.task
        assert len(seen) == 1
        assert not any(f["payload"].get("text") == "revokedmemoryunique" for f in frames(wire))
        with env.kb.connection(OWNER) as db:
            assert not db.execute(
                "SELECT 1 FROM agent_messages WHERE turn_id=? AND role='assistant'",
                (state.turn_id,),
            ).fetchone()
            event = db.execute(
                "SELECT source_refs_json FROM agent_turn_events WHERE turn_id=? AND event_type='tool.result'",
                (state.turn_id,),
            ).fetchone()
            if revoke == "undo":
                # Public checkout replays durable erasure before exposing events.
                assert json.loads(event[0]) == []
                assert (
                    db.execute(
                        "SELECT payload_json FROM agent_turn_events WHERE turn_id=? AND event_type='tool.result'",
                        (state.turn_id,),
                    ).fetchone()[0]
                    == "{}"
                )
            else:
                assert key in json.loads(event[0])
        with pytest.raises(AgentRuntimeError, match="stream_resume_unavailable"):
            runtime.journal.validate_replay(OWNER, state.turn_id)
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "blocked_stage,abort_kind",
    [
        (stage, kind)
        for stage in ("start", "body")
        for kind in ("authz", "session", "takeover", "disconnect")
    ]
    + [("body", "source_deleted")],
)
def test_asgi_pending_send_is_cancelled_in_protocol_order(env, blocked_stage, abort_kind):
    async def scenario():
        add_report(env)
        app, runtime = app_for(env, answer_generator=lambda **_: "backpressured-private-answer")
        row = reserve(env)
        blocked, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        requests = asyncio.Queue()
        await requests.put({"type": "http.request", "body": b"", "more_body": False})
        delivered = []
        response_started = False
        bodies_before_start = []

        async def send(message):
            nonlocal response_started
            if message["type"] == "http.response.body" and not response_started:
                bodies_before_start.append(message)
                raise RuntimeError("ASGI body before response.start")
            if (blocked_stage == "start" and message["type"] == "http.response.start") or (
                blocked_stage == "body"
                and message["type"] == "http.response.body"
                and b"event: message.delta" in message.get("body", b"")
            ):
                blocked.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
            if message["type"] == "http.response.start":
                response_started = True
            delivered.append(message)

        scope = dict(
            type="http",
            asgi={"version": "3.0"},
            http_version="1.1",
            method="GET",
            scheme="https",
            path=f"/api/agent/turns/{row['turn_id']}/events",
            raw_path=b"/",
            query_string=b"",
            root_path="",
            server=("workbench.sage.org.ai", 443),
            client=("127.0.0.1", 1),
            headers=[(k.lower().encode(), v.encode()) for k, v in headers(env).items()],
        )
        task = asyncio.create_task(app(scope, requests.get, send))
        await asyncio.wait_for(blocked.wait(), 3)
        if abort_kind == "authz":
            with env.control.transaction() as db:
                db.execute(
                    "UPDATE wb_auth_members SET authz_version=authz_version+1 WHERE user_id=?",
                    (OWNER,),
                )
        elif abort_kind == "session":
            with env.control.transaction() as db:
                db.execute(
                    "UPDATE wb_auth_sessions SET revoked_at=? WHERE token_hash=?",
                    (env.clock(), fingerprint(env.tokens[OWNER])),
                )
        elif abort_kind == "takeover":
            env.control.acquire_stream_lease(
                OWNER,
                row["turn_id"],
                auth_session_hash=fingerprint(env.tokens[OWNER]),
                connection_id=str(uuid4()),
                authz_version=1,
            )
        elif abort_kind == "source_deleted":
            purge_deleted_report(env.kb, OWNER, REPORT, now=env.clock())
        else:
            await requests.put({"type": "http.disconnect"})
        await asyncio.wait_for(cancelled.wait(), 2)
        assert not release.is_set()
        await asyncio.wait_for(task, 3)
        assert not bodies_before_start
        assert response_started == (blocked_stage == "body")
        if blocked_stage == "start":
            assert delivered == []
        assert not any(b"backpressured-private-answer" in m.get("body", b"") for m in delivered)
        await runtime.aclose()

    asyncio.run(scenario())


def test_two_instances_reconnect_at_14_seconds_tails_one_execution(env):
    async def scenario():
        release = asyncio.Event()
        model_a, model_b = FakeSystemOne(gate=release), FakeSystemOne()

        async def single_decision(context):
            await context.runtime.metered_client(context).noul("evidence", {"q": "relevance"})
            return SkillOutput({"hits": [{"text": "cross-worker-result"}]})

        registry = SkillRegistry([SkillSpec("single_decision", single_decision)])
        service_a = service(env, systemone_client=model_a, skill_registry=registry)
        service_b = service(env, systemone_client=model_b, skill_registry=registry)
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        row = env.ledger.reserve_turn(
            OWNER,
            session,
            {"message": PRIVATE, "tool": "single_decision", "arguments": {}},
            idempotency_key=str(uuid4()),
            authz_version=1,
        )
        a = service_a.state(OWNER, row["turn_id"])
        first = await service_a.streams.connect(a, auth_session_hash=fingerprint(env.tokens[OWNER]))

        async def first_event():
            # SSE comments may precede turn.started when setup outlasts a heartbeat.
            while not (events := frames(await anext(first))):
                pass
            return events[0]

        first_frame = await asyncio.wait_for(first_event(), 3)
        await asyncio.wait_for(model_a.entered.wait(), 2)
        await first.aclose()
        env.clock.now += 14
        b = service_b.state(OWNER, row["turn_id"])
        second = await service_b.streams.connect(
            b,
            auth_session_hash=fingerprint(env.tokens[OWNER]),
            last_event_id=f"{row['turn_id']}:{first_frame['seq']}",
        )
        tail = asyncio.create_task(consume(second))
        env.clock.now += 1.1
        await service_a.reconcile_disconnect_deadline(a.turn_id)
        assert not a.cancelled and not a.cancel_event.is_set() and b.task is None
        release.set()
        wire = await asyncio.wait_for(tail, 3)
        await a.task
        output = frames(wire)
        assert [f["seq"] for f in output] == list(
            range(first_frame["seq"] + 1, output[-1]["seq"] + 1)
        )
        assert output[-1]["payload"]["status"] == "completed"
        assert b"cross-worker-result" in wire and model_a.calls + model_b.calls == 1
        assert env.ledger.turn(a.turn_id)["state"] == "settled"
        with env.control.connection() as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM wb_agent_calls WHERE turn_id=?", (a.turn_id,)
                ).fetchone()[0]
                == 1
            )
        await service_a.aclose()
        await service_b.aclose()
        await model_a.aclose()
        await model_b.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("after_expiry", [1, 15, 3615])
@pytest.mark.parametrize("reconcile", ["explicit", "watchdog"])
def test_vanished_tailer_lease_starts_durable_grace_for_remote_unknown_call(
    env, after_expiry, reconcile
):
    async def scenario():
        add_report(env)
        gate = asyncio.Event()
        model = FakeSystemOne(gate=gate)
        a, b = service(env, systemone_client=model), service(env)
        b.streams.lease_seconds = 45
        row = reserve(env)
        sa = a.state(OWNER, row["turn_id"])
        first = await a.streams.connect(sa, auth_session_hash=fingerprint(env.tokens[OWNER]))
        await anext(first)
        await asyncio.wait_for(model.entered.wait(), 2)
        await first.aclose()
        env.clock.now += 14
        sb = b.state(OWNER, row["turn_id"])
        vanished = await b.streams.connect(sb, auth_session_hash=fingerprint(env.tokens[OWNER]))
        assert sb.task is None
        with env.control.connection() as db:
            lease = dict(db.execute("SELECT * FROM wb_agent_stream_leases").fetchone())
            call = dict(db.execute("SELECT * FROM wb_agent_calls").fetchone())
        assert lease["lease_until"] == env.clock() + 45
        assert lease["fence"] == vanished.fence > first.fence
        assert call["state"] == "sent_unknown"
        reserved = env.ledger.turn(sa.turn_id)
        # B vanishes: no iteration, heartbeat, disconnect, or service cleanup.
        env.clock.now = lease["lease_until"] + after_expiry
        a.streams.refresh_execution_connection(sa)
        assert not sa.allow_new_side_effects and not sa.connected.is_set()
        if reconcile == "explicit":
            await a.reconcile_disconnect_deadline(sa.turn_id)
        elif after_expiry == 1:

            async def wait_for_deadline():
                while sa.disconnect_deadline != lease["lease_until"] + 15:
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(wait_for_deadline(), 2)
        else:
            await asyncio.wait_for(sa.cancel_event.wait(), 2)
        if after_expiry == 1:
            with env.kb.connection(OWNER) as db:
                meta = a.journal.metadata(db, sa.turn_id)
            assert meta["disconnectDeadline"] == lease["lease_until"] + 15
            assert meta["disconnectFence"] == vanished.fence
            assert sa.disconnect_deadline == meta["disconnectDeadline"]
            assert not sa.allow_new_side_effects and not sa.cancel_event.is_set()
            c = service(env)
            sc = c.state(OWNER, sa.turn_id)
            resumed = await c.streams.connect(sc, auth_session_hash=fingerprint(env.tokens[OWNER]))
            assert resumed.fence > vanished.fence
            # Model the interval after acquiring a higher fence but before the
            # new worker clears the expired fence's private metadata.
            a.journal.update_metadata(
                OWNER,
                sa.turn_id,
                disconnectDeadline=lease["lease_until"] + 15,
                disconnectFence=vanished.fence,
            )
            # Even stale A must honor the higher fence beyond B's old deadline.
            c.streams.lease_seconds = 45
            assert c.streams._lease_current(sc, resumed.connection_id, resumed.fence, renew=True)
            env.clock.now = lease["lease_until"] + 16
            await a.reconcile_disconnect_deadline(sa.turn_id)
            with env.kb.connection(OWNER) as db:
                assert a.journal.metadata(db, sa.turn_id)["disconnectDeadline"] is None
            assert sa.allow_new_side_effects and sa.disconnect_deadline is None
            assert not sa.cancel_event.is_set()
            gate.set()
            wire = await asyncio.wait_for(consume(resumed), 3)
            await sa.task
            assert frames(wire)[-1]["payload"]["status"] == "completed"
            assert env.ledger.turn(sa.turn_id)["state"] == "settled"
            await c.aclose()
        else:
            await asyncio.wait_for(sa.task, 3)
            assert sa.terminal and sa.cancelled and sa.cancel_event.is_set()
            assert sa.thread_cancel_event.is_set() and model.aborted and model.calls == 1
            assert env.ledger.get_call(call["call_id"])["state"] == "sent_unknown"
            ledger = env.ledger.turn(sa.turn_id)
            assert ledger["state"] == "running"
            for key in ("reserved_tokens", "reserved_cost_nusd"):
                assert ledger[key] == reserved[key] > 0
            assert (await a.turn_status(OWNER, sa.turn_id))["settlementState"] == "pending"
            assert not env.ledger.release_if_unstarted(sa.turn_id)
            assert env.control.get_daily_usage_summary(OWNER)["turns"] == 1
            with env.kb.connection(OWNER) as db:
                assert db.execute("SELECT state FROM agent_turns").fetchone()[0] == "cancelled"
                terminal = db.execute(
                    "SELECT payload_json FROM agent_turn_events WHERE event_type='turn.completed'"
                ).fetchall()
            assert [json.loads(event[0]) for event in terminal] == [
                dict(status="cancelled", settlementState="pending")
            ]
        await vanished.aclose()
        await a.aclose()
        await b.aclose()
        await model.aclose()

    asyncio.run(scenario())


def test_tailer_disconnect_durably_cancels_remote_unknown_call(env):
    async def scenario():
        add_report(env)
        model = FakeSystemOne(gate=asyncio.Event())
        a, b = service(env, systemone_client=model), service(env)
        row = reserve(env)
        sa = a.state(OWNER, row["turn_id"])
        first = await a.streams.connect(sa, auth_session_hash=fingerprint(env.tokens[OWNER]))
        await anext(first)
        await asyncio.wait_for(model.entered.wait(), 2)
        sb = b.state(OWNER, row["turn_id"])
        second = await b.streams.connect(sb, auth_session_hash=fingerprint(env.tokens[OWNER]))
        await anext(second)
        await first.aclose()
        assert sa.allow_new_side_effects and not sa.cancel_event.is_set()
        await second.aclose()
        a.streams.refresh_execution_connection(sa)
        assert not sa.allow_new_side_effects and not sa.cancel_event.is_set()
        env.clock.now += 15.1
        await b.reconcile_disconnect_deadline(sb.turn_id)
        # Reconciliation can observe the remote terminal before A's monitor does.
        await a.reconcile_disconnect_deadline(sa.turn_id)
        assert sa.cancel_event.is_set() and sa.thread_cancel_event.is_set()
        await asyncio.wait_for(sa.task, 3)
        assert model.calls == 1 and model.aborted
        assert env.ledger.turn(sa.turn_id)["state"] == "running"
        assert (await a.turn_status(OWNER, sa.turn_id))["settlementState"] == "pending"
        await a.aclose()
        await b.aclose()
        await model.aclose()

    asyncio.run(scenario())


def test_http_cancel_unstarted_turn_releases_daily_turn_quota(env):
    app, runtime = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        session = client.post("/api/agent/sessions", json={}).json()["sessionId"]
        turn = client.post(
            f"/api/agent/sessions/{session}/turns",
            json={"message": PRIVATE},
            headers={"Idempotency-Key": "unstarted-cancel"},
        ).json()
        response = client.post(f"/api/agent/turns/{turn['turnId']}/cancel", json={})
        assert response.status_code == 202
        assert (
            response.json()["state"] == "cancelled"
            and response.json()["settlementState"] == "settled"
        )
        ledger = env.ledger.turn(turn["turnId"])
        assert (ledger["state"], ledger["started"], ledger["charged_turn"]) == ("released", 0, 0)
        assert client.get("/api/agent/usage").json()["track2"]["used"]["turns"] == 0
        wire = client.get(turn["eventsUrl"])
        assert frames(wire.content)[-1]["payload"]["status"] == "cancelled"
    asyncio.run(runtime.aclose())


def test_recent_resume_ignores_old_physical_seen_frames(env):
    row = reserve(env)
    journal = EventJournal(env.kb, clock=env.clock)
    t0 = env.clock()
    journal.append(OWNER, row["turn_id"], "turn.started", {"sessionId": row["session_id"]})
    env.clock.now = t0 + 500
    journal.append(OWNER, row["turn_id"], "message.delta", {"text": "recent"})
    env.clock.now = t0 + 550
    journal.append(
        OWNER,
        row["turn_id"],
        "turn.completed",
        {"status": "completed", "settlementState": "settled"},
    )
    env.clock.now = t0 + 700
    app, runtime = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        url = f"/api/agent/turns/{row['turn_id']}/events"
        recent = client.get(url, headers={"Last-Event-ID": f"{row['turn_id']}:2"})
        assert recent.status_code == 200
        assert [f["seq"] for f in frames(recent.content)] == [3]
        old = client.get(url, headers={"Last-Event-ID": f"{row['turn_id']}:1"})
        assert (
            old.status_code == 409 and old.json()["detail"]["code"] == "stream_resume_unavailable"
        )
        fresh = client.get(url)
        assert [f["seq"] for f in frames(fresh.content)] == [2, 3]
    asyncio.run(runtime.aclose())


@pytest.mark.parametrize("tool", ["report_section_reader", "kb_decision_search"])
def test_retained_summary_completes_replays_then_active_deletion_scrubs(env, tool):
    async def scenario():
        source = add_report(env)
        env.kb.upsert_kb_node(
            OWNER,
            "retained-summary",
            source,
            source_version=1,
            retention_class="user_summary",
            body="compliantretainedsummary",
        )
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "UPDATE kb_sources SET state='summary_only',readable_until=? WHERE source_key=?",
                (env.clock(), source),
            )
        calls = []

        async def answer(evidence, **_):
            calls.append(1)
            assert evidence.source_archived and source in evidence.retained_source_ids
            assert PRIVATE not in json.dumps(evidence.data)
            return {
                "text": "compliantretainedsummary",
                "citations": [{"resourceId": "retained-summary"}],
            }

        runtime = service(env, answer_generator=answer)
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        row = env.ledger.reserve_turn(
            OWNER,
            session,
            {
                "message": "compliantretainedsummary",
                "tool": tool,
                "arguments": {"resourceId": source}
                if tool == "report_section_reader"
                else {"query": "compliantretainedsummary"},
            },
            idempotency_key=str(uuid4()),
            authz_version=1,
        )
        state = runtime.state(OWNER, row["turn_id"])
        handle = await runtime.streams.connect(
            state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        wire = await asyncio.wait_for(consume(handle), 3)
        await state.task
        assert calls == [1] and frames(wire)[-1]["payload"]["status"] == "completed"
        assert any(f["payload"].get("sourceArchived") for f in frames(wire))
        replay = await runtime.streams.connect(
            state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        assert b"compliantretainedsummary" in await consume(replay)
        with env.kb.connection(OWNER) as db:
            message = db.execute("SELECT * FROM agent_messages WHERE role='assistant'").fetchone()
            assert message["body"] == "compliantretainedsummary" and source in json.loads(
                message["source_refs_json"]
            )
            assert db.execute(
                "SELECT 1 FROM agent_source_refs WHERE source_id=? AND target_type='message'",
                (source,),
            ).fetchone()
        assert (
            runtime.session_detail(OWNER, session)["messages"][-1]["body"]
            == "compliantretainedsummary"
        )
        purge_deleted_report(env.kb, OWNER, source, now=env.clock())
        with pytest.raises(AgentRuntimeError, match="stream_resume_unavailable"):
            runtime.journal.validate_replay(OWNER, state.turn_id)
        with env.kb.connection(OWNER) as db:
            assert not db.execute(
                "SELECT 1 FROM agent_messages WHERE role='assistant' AND body!=''"
            ).fetchone()
            assert not db.execute(
                "SELECT 1 FROM agent_turn_events WHERE payload_json LIKE '%compliantretainedsummary%'"
            ).fetchone()
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("character", ["a", "研", "\\", "\u2028"])
def test_large_report_tool_paginates_encoded_bytes_with_full_lineage(env, character):
    async def scenario():
        source = add_report(env)
        ancestor = add_report(env, str(uuid4()))
        for i in range(50):
            env.kb.upsert_kb_node(
                OWNER,
                f"large-{i}",
                source,
                source_version=1,
                source_refs=(ancestor,),
                body=character * 1500,
            )
        runtime = service(env)
        context, row = context_for(env, runtime)
        output = await runtime.skills.call(
            context.state, "report_section_reader", {"resourceId": source}
        )
        assert output.data["truncated"] and output.data["nextOffset"] > 0
        assert output.data["totalSections"] == 51
        assert len(json.dumps(output.data, ensure_ascii=False).encode()) <= 32_000
        assert {source, ancestor} <= set(output.source_refs)
        next_page = await runtime.skills.report_section_reader(
            context, source, offset=output.data["nextOffset"], limit=10
        )
        assert next_page.data["returnedSections"] > 0
        for event in runtime.journal.page(OWNER, row["turn_id"], 0):
            assert len(event["payload_json"].encode()) <= 60_000
            assert len(runtime.journal.frame(OWNER, row["turn_id"], event)) <= 65_536
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("accept_call_id", [True, False])
def test_injected_research_creator_owns_one_canonical_row_and_original_turn(
    env, accept_call_id, caplog
):
    async def scenario():
        received = []

        def create(user, session_id, project_id, query, days, *, turn_id, **kwargs):
            received.append(
                dict(
                    user=user,
                    session_id=session_id,
                    project_id=project_id,
                    query=query,
                    days=days,
                    turn_id=turn_id,
                    **kwargs,
                )
            )
            call_id = kwargs.get("call_id", str(uuid4()))
            card = dict(
                callId=call_id,
                projectId=project_id,
                query=query,
                days=days,
                argumentsDigest="digest",
                confirmationHash="hash",
                confirmationExpiresAt=env.clock() + 900,
                researchIdempotencyKey=f"agent-research:{call_id}:v1",
                status="pending_confirmation",
            )
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "INSERT INTO agent_tool_calls(call_id,turn_id,tool_name,input_json,output_json,created_at) VALUES(?,?,'research_query',?,?,?)",
                    (
                        call_id,
                        turn_id,
                        json.dumps({k: card[k] for k in ("projectId", "query", "days")}),
                        json.dumps(card),
                        env.clock(),
                    ),
                )
            return card

        def without_call_id(user, session_id, project_id, query, days, *, turn_id):
            return create(user, session_id, project_id, query, days, turn_id=turn_id)

        app, runtime = app_for(
            env, research_draft_creator=create if accept_call_id else without_call_id
        )
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        row = env.ledger.reserve_turn(
            OWNER,
            session,
            {"message": "@研究查询 " + PRIVATE},
            idempotency_key=str(uuid4()),
            authz_version=1,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            response = await client.get(f"/api/agent/turns/{row['turn_id']}/events")
        assert response.status_code == 200
        assert len(received) == 1 and received[0]["turn_id"] == row["turn_id"]
        assert received[0]["user"] == {"user_id": OWNER, "authz_version": 1}
        with env.kb.connection(OWNER) as db:
            assert db.execute("SELECT COUNT(*) FROM agent_turns").fetchone()[0] == 1
            calls = db.execute(
                "SELECT * FROM agent_tool_calls WHERE tool_name='research_query'"
            ).fetchall()
            assert len(calls) == 1
            if accept_call_id:
                assert calls[0]["call_id"] == received[0]["call_id"]
        assert_research_confirmation_events(
            env, runtime, row["turn_id"], json.loads(calls[0]["output_json"])
        )
        assert PRIVATE not in caplog.text
        await runtime.aclose()

    asyncio.run(scenario())


def test_fallback_research_draft_exact_track2_signature_and_no_control_leak(env, caplog):
    async def scenario():
        runtime = service(env)
        context, row = context_for(env, runtime)
        query = PRIVATE + "\u2028研究"
        output = await runtime.skills.call(
            context.state,
            "research_query_draft",
            {"projectId": env.studies[OWNER], "query": query, "days": 90},
        )
        with env.kb.connection(OWNER) as db:
            call = db.execute(
                "SELECT * FROM agent_tool_calls WHERE tool_name='research_query'"
            ).fetchone()
            args, saved = json.loads(call["input_json"]), json.loads(call["output_json"])

        def canonical(value):
            return json.dumps(
                value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
            )

        assert args == {"projectId": env.studies[OWNER], "query": query, "days": 90}
        assert saved["argumentsDigest"] == hashlib.sha256(canonical(args).encode()).hexdigest()
        assert saved["confirmationExpiresAt"] == env.clock() + 900
        assert saved["researchIdempotencyKey"] == f"agent-research:{call['call_id']}:v1"
        assert (
            saved["status"] == "pending_confirmation"
            and saved["draftVersion"] == saved["authzVersion"] == 1
        )
        signed = dict(
            callId=call["call_id"],
            ownerUserId=OWNER,
            sessionId=row["session_id"],
            **args,
            **{
                key: saved[key]
                for key in (
                    "argumentsDigest",
                    "draftVersion",
                    "authzVersion",
                    "confirmationNonce",
                    "confirmationExpiresAt",
                )
            },
        )
        assert saved["confirmationHash"] == hashlib.sha256(canonical(signed).encode()).hexdigest()
        assert "confirmationNonce" not in output.data and "confirmationToken" not in output.data
        assert_research_confirmation_events(env, runtime, row["turn_id"], output.data)
        assert PRIVATE not in caplog.text
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["disabled", "deleted"])
def test_report_section_reader_honors_note_identity(env, change):
    async def scenario():
        add_report(env)
        note = env.kb.upsert_highlight_note(
            OWNER,
            source_app="reader",
            external_note_id="report-node",
            source_id=REPORT,
            version=1,
            highlight_text="notesecret",
            note_markdown="noteprivate",
        )
        runtime = service(env)
        context, _ = context_for(env, runtime)
        before = await runtime.skills.report_section_reader(context, REPORT)
        assert f"note:{note['note_id']}" in before.source_refs
        if change == "disabled":
            env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_notes=False)
        else:
            # Keep stale nodes to prove authorization does not depend on purge success.
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "UPDATE highlight_notes SET deleted_at=? WHERE note_id=?",
                    (env.clock(), note["note_id"]),
                )
        after = await runtime.skills.report_section_reader(context, REPORT)
        assert "notesecret" not in json.dumps(after.data) and "noteprivate" not in json.dumps(
            after.data
        )
        with pytest.raises(AgentRuntimeError):
            runtime.verify_sources(
                context.state, before.source_refs, retained_source_ids=before.retained_source_ids
            )
        await runtime.aclose()

    asyncio.run(scenario())


def test_disabled_node_ancestor_after_retrieval_blocks_generation_and_replay(env):
    async def scenario():
        source = add_report(env)
        env.kb.upsert_kb_source(OWNER, "switch-daily", source_type="public_daily")
        env.kb.upsert_kb_node(
            OWNER,
            "switch-node",
            source,
            source_version=1,
            source_refs=("switch-daily",),
            body="switchrevokedprivate",
        )

        async def answer(evidence, **_):
            assert "switch-daily" in evidence.source_refs
            env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_public_daily=False)
            return "switchrevokedprivate"

        runtime = service(env, answer_generator=answer)
        context, row = context_for(env, runtime)
        runtime.journal.update_metadata(
            OWNER,
            row["turn_id"],
            request={
                "message": "switchrevokedprivate",
                "tool": "report_section_reader",
                "arguments": {"resourceId": source},
            },
        )
        handle = await runtime.streams.connect(
            context.state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        wire = await consume(handle)
        await context.state.task
        assert not any(f["payload"].get("text") == "switchrevokedprivate" for f in frames(wire))
        with env.kb.connection(OWNER) as db:
            assert not db.execute("SELECT 1 FROM agent_messages WHERE role='assistant'").fetchone()
        with pytest.raises(AgentRuntimeError):
            runtime.journal.validate_replay(OWNER, row["turn_id"])
        await runtime.aclose()

    asyncio.run(scenario())


def test_mixed_retained_and_excerpt_refs_do_not_launder_expiration(env):
    async def scenario():
        source = add_report(env)
        archived = add_report(env, str(uuid4()))
        env.kb.upsert_kb_node(
            OWNER,
            "retained-linked",
            source,
            source_version=1,
            source_refs=(archived,),
            retention_class="user_summary",
            body="retainedsafe",
        )
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "UPDATE kb_sources SET readable_until=? WHERE source_key=?", (env.clock(), archived)
            )
        runtime = service(env)
        context, row = context_for(env, runtime)
        output = await runtime.skills.call(
            context.state, "report_section_reader", {"resourceId": source}
        )
        assert output.source_archived and archived in output.retained_source_ids
        assert source in output.excerpt_source_ids and source not in output.retained_source_ids
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "UPDATE kb_sources SET readable_until=? WHERE source_key=?", (env.clock(), source)
            )
        with pytest.raises(AgentRuntimeError):
            await runtime.emit(
                context.state,
                "message.delta",
                {"text": "must-not-stream"},
                source_ids=output.source_refs,
            )
        with pytest.raises(AgentRuntimeError):
            runtime.journal.validate_replay(OWNER, row["turn_id"])
        with env.kb.connection(OWNER) as db:
            assert not db.execute(
                "SELECT 1 FROM agent_turn_events WHERE event_type='message.delta'"
            ).fetchone()
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("tool", ["kb_decision_search", "note_lookup", "public_daily_search"])
def test_other_tool_results_are_bounded_by_encoded_json_bytes(env, tool):
    async def scenario():
        source = add_report(env)
        text = "largeuniqueterm " + "\u2028研\\" * 7000
        if tool == "note_lookup":
            for i in range(20):
                env.kb.upsert_highlight_note(
                    OWNER,
                    source_app="reader",
                    external_note_id=str(i),
                    source_id=source,
                    version=1,
                    note_markdown="largeuniqueterm " + "研\\" * 700,
                )
        else:
            if tool == "public_daily_search":
                source = "large-daily"
                env.kb.upsert_kb_source(
                    OWNER, source, source_type="public_daily", title="https://example.com"
                )
            for i in range(4):
                env.kb.upsert_kb_node(
                    OWNER, f"other-large-{i}", source, source_version=1, body=text
                )
        runtime = service(env)
        context, row = context_for(env, runtime)
        output = await runtime.skills.call(context.state, tool, {"query": "largeuniqueterm"})
        assert output.data["truncated"]
        assert len(json.dumps(output.data, ensure_ascii=False).encode()) <= 32_000
        for event in runtime.journal.page(OWNER, row["turn_id"], 0):
            assert len(runtime.journal.frame(OWNER, row["turn_id"], event)) <= 65_536
        await runtime.aclose()

    asyncio.run(scenario())


def test_replay_exact_count_boundary_requires_existing_cursor_and_contiguous_unseen(env):
    row = reserve(env)
    journal = EventJournal(env.kb, clock=env.clock)
    with env.kb.transaction(OWNER) as db:
        db.executemany(
            "INSERT INTO agent_turn_events VALUES(?,?,'thinking.delta',?,'[]',?)",
            (
                (row["turn_id"], seq, '{"phase":"planning","status":"started"}', env.clock())
                for seq in range(1, 1201)
            ),
        )
        journal.update_metadata(OWNER, row["turn_id"], lastSeq=1200, firstSeq=201)
    assert journal.validate_replay(OWNER, row["turn_id"], f"{row['turn_id']}:200") == 200
    with env.kb.transaction(OWNER) as db:
        db.execute("DELETE FROM agent_turn_events WHERE seq=200")
    with pytest.raises(AgentRuntimeError):
        journal.validate_replay(OWNER, row["turn_id"], f"{row['turn_id']}:200")
    assert journal.validate_replay(OWNER, row["turn_id"]) == 200
    with env.kb.transaction(OWNER) as db:
        db.execute("DELETE FROM agent_turn_events WHERE seq=1000")
    with pytest.raises(AgentRuntimeError):
        journal.validate_replay(OWNER, row["turn_id"])


def test_large_answer_with_provenance_reserves_wire_metadata_overhead(env):
    async def scenario():
        add_report(env)
        text = "研\u2028" * 18000
        runtime = service(env, answer_generator=lambda **_: text)
        row = reserve(env)
        handle = await runtime.streams.connect(
            runtime.state(OWNER, row["turn_id"]), auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        wire = await consume(handle)
        assert frames(wire)[-1]["payload"]["status"] == "completed"
        assert "".join(f["payload"]["text"] for f in frames(wire) if "text" in f["payload"]) == text
        assert all(len(part) + 2 <= 65_536 for part in wire.split(b"\n\n") if part)
        await runtime.aclose()

    asyncio.run(scenario())


def test_b2_timeout_boundary_and_100_idempotent_ticks(env):
    row = reserve(env, reserved_tokens=123, reserved_cost_nusd=456)
    worker = UnstartedTurnReconciler(env.ledger)
    env.clock.now += 59.999
    worker.run_once()
    assert env.ledger.turn(row["turn_id"])["state"] == "reserved"
    env.clock.now = row["created_at"] + 60
    worker.run_once()
    settled = env.ledger.turn(row["turn_id"])
    assert tuple(
        settled[key]
        for key in (
            "state",
            "started",
            "charged_turn",
            "reserved_tokens",
            "reserved_cost_nusd",
            "error_code",
        )
    ) == ("released", 0, 0, 0, 0, "stream_start_timeout")
    for _ in range(100):
        worker.run_once()
    assert env.ledger.turn(row["turn_id"]) == settled
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT state FROM agent_turns").fetchone()[0] == "cancelled"
        events = db.execute("SELECT event_type,payload_json FROM agent_turn_events").fetchall()
        assert [(r[0], json.loads(r[1])) for r in events] == [
            ("turn.completed", {"status": "cancelled", "settlementState": "settled"})
        ]
        assert EventJournal.metadata(db, row["turn_id"])["errorCode"] == "stream_start_timeout"
    health = safe_health(worker.health())
    assert health["processed_total"] == 1 and health["pending_backlog"] == 0
    assert health["last_tick_at"] == env.clock()
    assert SAFE_ERROR_MESSAGES["stream_start_timeout"] == "连接未能及时建立，请重新提交请求。"


@pytest.mark.parametrize(
    "guard", ["lease", "started", "prepared", "sent_unknown", "completed", "not_started"]
)
def test_b2_expiry_preserves_leases_started_and_every_call_state(env, guard):
    row = reserve(env, reserved_tokens=123, reserved_cost_nusd=456)
    tid = row["turn_id"]
    env.clock.now += 60
    if guard == "lease":
        env.control.acquire_stream_lease(
            OWNER,
            tid,
            auth_session_hash=fingerprint(env.tokens[OWNER]),
            connection_id=str(uuid4()),
            authz_version=1,
        )
    elif guard == "started":
        env.control.mark_turn_running(tid)
    else:
        env.control.record_agent_call(
            tid,
            call_id="guard",
            provider="opencode",
            model_id="jev-1.14",
            canonical_id="typesafe/jev-1.14.0",
            usage_identity="guard",
            state=guard,
            input_tokens=12 if guard == "completed" else 0,
            cost_nusd=34 if guard == "completed" else 0,
        )
    before = env.ledger.turn(tid)
    worker = UnstartedTurnReconciler(env.ledger)
    worker.run_once()
    # Direct invocation must also recheck all predicates, not just the scanner.
    assert not env.ledger.release_if_unstarted(tid, expired_only=True)
    assert env.ledger.turn(tid) == before
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT COUNT(*) FROM agent_turn_events").fetchone()[0] == 0


def test_b2_old_cancelled_is_not_relabelled(env):
    row = reserve(env)
    journal = EventJournal(env.kb, clock=env.clock)
    journal.append(
        OWNER, row["turn_id"], "turn.completed", dict(status="cancelled", settlementState="settled")
    )
    with env.kb.connection(OWNER) as db:
        metadata = journal.metadata(db, row["turn_id"])
        events = [tuple(r) for r in db.execute("SELECT * FROM agent_turn_events")]
    env.clock.now += 60
    worker = UnstartedTurnReconciler(env.ledger)
    worker.run_once()
    worker.run_once()
    assert env.ledger.turn(row["turn_id"])["error_code"] is None
    with env.kb.connection(OWNER) as db:
        assert journal.metadata(db, row["turn_id"]) == metadata
        assert [tuple(r) for r in db.execute("SELECT * FROM agent_turn_events")] == events


def test_b2_restart_background_cleanup_without_new_reservations(env, monkeypatch):
    row = reserve(env, reserved_tokens=19, reserved_cost_nusd=23)
    env.kb.pool.close_all()
    # New store/ledger instances have no in-memory state from the creating service.
    control = ControlPlaneStore(env.control.database_path, clock=env.clock)
    kb = UserKBStore(env.control.database_path.parent, clock=env.clock)
    ledger = AgentLedgerManager(control, kb, clock=env.clock)
    monkeypatch.setattr(ledger, "reserve_turn", Mock(side_effect=AssertionError("no new request")))
    worker = UnstartedTurnReconciler(ledger, interval_seconds=0.01)

    async def scenario():
        worker.start()
        try:
            async with asyncio.timeout(5):
                while worker.health()["last_tick_at"] is None:
                    await asyncio.sleep(0.01)
            assert ledger.turn(row["turn_id"])["state"] == "reserved"
            env.clock.now += 60
            async with asyncio.timeout(5):
                while worker.health()["processed_total"] != 1:
                    await asyncio.sleep(0.01)
            assert ledger.turn(row["turn_id"])["error_code"] == "stream_start_timeout"
            assert ledger.turn(row["turn_id"])["charged_turn"] == 0
        finally:
            await worker.stop()
            kb.pool.close_all()
        assert not worker.health()["running"]
        ledger.reserve_turn.assert_not_called()

    asyncio.run(scenario())


def test_b2_batch_bound_backlog_and_recovery_pause(env):
    from research_workbench.archive_backup import RECOVERY_GENERATION_BLOCK

    for _ in range(5):
        reserve(env)
    env.clock.now += 60
    worker = UnstartedTurnReconciler(env.ledger, batch_size=2)
    marker = env.control.database_path.parent / RECOVERY_GENERATION_BLOCK
    marker.touch()
    worker.run_once()
    assert worker.health()["processed_total"] == 0
    marker.unlink()
    for total, pending in ((2, 3), (4, 1), (5, 0)):
        worker.run_once()
        assert worker.health()["processed_total"] == total
        assert worker.health()["pending_backlog"] == pending
        assert worker.health()["processed_last_tick"] <= 2


@pytest.mark.parametrize("winner", ["expiry", "lease", "start"])
def test_b2_writer_transaction_race_has_only_one_winner(env, monkeypatch, winner):
    row = reserve(env)
    tid = row["turn_id"]
    env.clock.now += 60
    other_control = ControlPlaneStore(env.control.database_path, clock=env.clock)
    entered, proceed, contender_entered = threading.Event(), threading.Event(), threading.Event()
    gated = env.control if winner == "expiry" else other_control
    original = gated.transaction

    @contextmanager
    def held_transaction():
        with original() as db:
            yield db
            # Lease acquisition first records an attempt in a separate transaction.
            # Pause only its authoritative lease transaction, or the actual claim/release.
            eligible = (
                winner != "lease"
                or db.execute(
                    "SELECT 1 FROM wb_agent_stream_leases WHERE turn_id=?",
                    (tid,),
                ).fetchone()
            )
            if eligible:
                entered.set()
                assert proceed.wait(5)

    monkeypatch.setattr(gated, "transaction", held_transaction)
    worker = UnstartedTurnReconciler(env.ledger)

    def claim():
        other_control.acquire_stream_lease(
            OWNER,
            tid,
            auth_session_hash=fingerprint(env.tokens[OWNER]),
            connection_id=str(uuid4()),
            authz_version=1,
        )
        try:
            other_control.mark_turn_running(tid)
        except ControlStoreError as exc:
            assert exc.code == "turn_state_conflict"
            return False
        return True

    def start_only():
        other_control.mark_turn_running(tid)
        return True

    first = worker.run_once if winner == "expiry" else claim if winner == "lease" else start_only
    second = claim if winner == "expiry" else worker.run_once

    def contender():
        contender_entered.set()
        return second()

    with ThreadPoolExecutor(max_workers=2) as executor:
        a = executor.submit(first)
        assert entered.wait(5)
        b = executor.submit(contender)
        assert contender_entered.wait(5)
        assert not a.done()
        proceed.set()
        results = a.result(timeout=10), b.result(timeout=10)
    result = env.ledger.turn(tid)
    if winner == "expiry":
        assert results[1] is False
        assert (result["state"], result["started"], result["charged_turn"]) == ("released", 0, 0)
    else:
        assert results[0] is True
        assert (result["state"], result["started"], result["charged_turn"]) == ("running", 1, 1)
        assert result["error_code"] is None


def test_b2_stale_service_state_cannot_start_after_expiry(env):
    async def scenario():
        answer = Mock(return_value="must never answer")
        runtime = service(env, answer_generator=answer)
        row = reserve(env)
        state = runtime.state(OWNER, row["turn_id"])
        env.clock.now += 60
        await asyncio.to_thread(UnstartedTurnReconciler(env.ledger).run_once)
        # A request had already loaded state before the other thread settled it.
        handle = await runtime.streams.connect(
            state,
            auth_session_hash=fingerprint(env.tokens[OWNER]),
        )
        wire = await consume(handle)
        assert b"turn.completed" in wire and b"turn.started" not in wire
        assert state.terminal and state.task is None
        answer.assert_not_called()
        assert env.ledger.turn(row["turn_id"])["charged_turn"] == 0
        await runtime.aclose()

    asyncio.run(scenario())


def test_b2_expired_lease_releases_but_live_lease_at_exact_boundary_does_not(env):
    row = reserve(env)
    env.control.acquire_stream_lease(
        OWNER,
        row["turn_id"],
        auth_session_hash=fingerprint(env.tokens[OWNER]),
        connection_id=str(uuid4()),
        authz_version=1,
        lease_seconds=61,
    )
    env.clock.now += 60
    worker = UnstartedTurnReconciler(env.ledger)
    worker.run_once()
    assert env.ledger.turn(row["turn_id"])["state"] == "reserved"
    env.clock.now += 1
    worker.run_once()
    assert env.ledger.turn(row["turn_id"])["error_code"] == "stream_start_timeout"


def test_b2_private_commit_control_rollback_recovers_once(env, monkeypatch):
    row = reserve(env)
    env.clock.now += 60
    original = env.control.transaction

    @contextmanager
    def crash_after_private_commit():
        with original() as db:
            yield db
            raise RuntimeError("private-secret-crash")

    monkeypatch.setattr(env.control, "transaction", crash_after_private_commit)
    worker = UnstartedTurnReconciler(env.ledger)
    worker.run_once()
    assert worker.health()["last_error_code"] == "storage_unavailable"
    assert env.ledger.turn(row["turn_id"])["state"] == "reserved"
    monkeypatch.setattr(env.control, "transaction", original)
    worker.run_once()
    assert env.ledger.turn(row["turn_id"])["error_code"] == "stream_start_timeout"
    assert worker.health()["processed_total"] == 1
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT COUNT(*) FROM agent_turn_events").fetchone()[0] == 1


def test_b2_shutdown_drains_reconciliation_thread(env, monkeypatch):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    worker = UnstartedTurnReconciler(env.ledger)

    def batch(**_):
        with env.kb.connection(OWNER):
            entered.set()
            assert release.wait(5)
        finished.set()
        return [], 0

    monkeypatch.setattr(env.ledger, "expired_unstarted_batch", batch)

    async def scenario():
        worker.start()
        assert await asyncio.to_thread(entered.wait, 5)
        shutdown = asyncio.create_task(worker.stop())
        await asyncio.sleep(0.02)
        assert not shutdown.done() and not finished.is_set()
        release.set()
        await shutdown
        assert finished.is_set() and not worker.health()["running"]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "rejection,reason",
    [
        ("csrf", "csrf_rejected"),
        ("origin", "origin_mismatch"),
        ("cookie", "unauthenticated"),
        ("owner", "not_found"),
        ("body", "invalid_request"),
        ("query", "invalid_request"),
    ],
)
def test_b2_rejected_handshake_logs_never_include_unverified_identity(
    env, caplog, rejection, reason
):
    caplog.set_level("INFO", logger="research_workbench.agent_runtime.sse.lifecycle")
    row = reserve(env)
    caplog.clear()
    owner = OTHER if rejection == "owner" else OWNER
    app, _ = app_for(env, owner=owner)
    request_headers = headers(env, owner) | {"X-Request-ID": PRIVATE}
    if rejection == "csrf":
        request_headers["X-CSRF-Token"] = PRIVATE
    elif rejection == "origin":
        request_headers["Origin"] = "https://secret-origin.invalid"
    elif rejection == "cookie":
        request_headers.pop("Cookie")
    path = f"/api/agent/turns/{row['turn_id']}/events"
    if rejection == "query":
        path += "?token=" + PRIVATE
    with OfflineClient(app, base_url=ORIGIN) as client:
        response = client.post(
            path,
            headers=request_headers,
            **({"json": {"message": PRIVATE}} if rejection == "body" else {}),
        )
    assert response.status_code >= 400
    records = [json.loads(r.getMessage().removeprefix("agent_lifecycle ")) for r in caplog.records]
    assert len(records) == 1
    assert records[0]["event"] == "stream_handshake_rejected"
    assert records[0]["reason"] == reason
    assert "turn_id" not in records[0]
    assert records[0]["at"].endswith("Z")
    assert PRIVATE not in caplog.text and row["turn_id"] not in caplog.text
    for value in (env.tokens[owner], csrf_token(env.tokens[owner]), OWNER, OTHER, "secret-origin"):
        assert value not in caplog.text


def test_b2_lifecycle_logs_success_disconnect_and_timeout_are_content_free(env, caplog):
    caplog.set_level("INFO", logger="research_workbench.agent_runtime.sse.lifecycle")
    app, runtime = app_for(env, answer_generator=lambda **_: "model-output-private-sentinel")
    row = reserve(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        assert client.post(f"/api/agent/turns/{row['turn_id']}/events").status_code == 200

    async def disconnect():
        runtime = service(env, answer_generator=lambda **_: asyncio.Event().wait())
        pending = reserve(env)
        state = runtime.state(OWNER, pending["turn_id"])
        handle = await runtime.streams.connect(
            state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        await handle.aclose()
        await runtime.streams.disconnect(state, handle.connection_id, handle.fence)
        env.clock.now += 15
        await runtime.reconcile_disconnect_deadline(state.turn_id)
        assert state.cancelled
        await runtime.aclose()

    asyncio.run(disconnect())
    reserve(env)
    env.clock.now += 60
    UnstartedTurnReconciler(env.ledger).run_once()
    records = [
        json.loads(r.getMessage().removeprefix("agent_lifecycle "))
        for r in caplog.records
        if r.name.endswith(".lifecycle")
    ]
    assert {r["event"] for r in records} >= {
        "turn_created",
        "stream_handshake_accepted",
        "turn_started",
        "disconnect",
        "grace_expired",
        "terminal_settlement",
    }
    assert any(r.get("reason") == "stream_start_timeout" for r in records)
    for record in records:
        assert set(record) <= {
            "event",
            "at",
            "turn_id",
            "request_id",
            "status",
            "reason",
            "duration_ms",
        }
        assert record["at"].endswith("Z")
    for value in (
        PRIVATE,
        "model-output-private-sentinel",
        env.tokens[OWNER],
        csrf_token(env.tokens[OWNER]),
        OWNER,
    ):
        assert value not in caplog.text


def test_b2_production_logging_preserves_only_allowlisted_metadata(env, monkeypatch):
    from research_workbench.agent_runtime.sse import (
        LIFECYCLE_LOG,
        configure_lifecycle_logging,
        observe_lifecycle,
    )
    from research_workbench.logging import MetadataOnlyFormatter

    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(MetadataOnlyFormatter())
    monkeypatch.setattr(logging.getLogger(), "handlers", [handler])
    monkeypatch.setattr(LIFECYCLE_LOG, "handlers", [])
    monkeypatch.setattr(LIFECYCLE_LOG, "propagate", True)
    monkeypatch.setattr(LIFECYCLE_LOG, "level", logging.INFO)
    configure_lifecycle_logging()
    configure_lifecycle_logging()
    assert len(LIFECYCLE_LOG.handlers) == 1
    request_id = str(uuid4())
    observe_lifecycle(
        "stream_handshake_rejected",
        at=env.clock(),
        request_id=request_id,
        reason="csrf_rejected",
        status="rejected",
    )
    try:
        raise RuntimeError(PRIVATE)
    except RuntimeError:
        LIFECYCLE_LOG.exception("Cookie: %s", env.tokens[OWNER])
        LIFECYCLE_LOG.info(
            "agent_lifecycle %s",
            json.dumps(
                {
                    "event": "turn_started",
                    "at": "2026-12-01T00:00:00Z",
                    "headers": headers(env),
                    "body": PRIVATE,
                    "reason": PRIVATE,
                    "turn_id": PRIVATE,
                    "status": PRIVATE,
                }
            ),
        )
    lines = output.getvalue().splitlines()
    event = json.loads(lines[0].removeprefix("agent_lifecycle "))
    assert event["event"] == "stream_handshake_rejected"
    assert event["request_id"] == request_id and event["reason"] == "csrf_rejected"
    assert lines[1] == "agent_lifecycle internal_error"
    assert json.loads(lines[2].removeprefix("agent_lifecycle ")) == {
        "event": "turn_started",
        "at": "2026-12-01T00:00:00Z",
        "reason": "internal_error",
    }
    for value in (PRIVATE, env.tokens[OWNER], csrf_token(env.tokens[OWNER]), "Cookie", "Traceback"):
        assert value not in output.getvalue()
