"""Silent v2 through the real HTTP/lease/source/ledger completion path."""

import asyncio

import httpx
import pytest
import test_agent_runtime_and_sse as runtime_tests
from test_agent_runtime_and_sse import ORIGIN, OWNER, app_for, frames, headers  # noqa: F401

from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    AnswerLLMError,
    AnswerLLMStreamChunk,
)
from research_workbench.agent_runtime.memory_extraction import MemoryExtractionConfig


class Extractor:
    def __init__(self, response=None, *, error=None, delay=0, missing_usage=False):
        self.config = AnswerLLMConfig(
            api_key="offline", proxy="http://127.0.0.1:18081", max_tokens=256
        )
        self.response = (
            response
            or '{"candidates":[{"kind":"preference","assertion_id":"u1","slot":"response.language"}]}'
        )
        self.error, self.delay, self.missing_usage = error, delay, missing_usage
        self.requests = []

    def payload(self, messages):
        return dict(model=self.config.model, messages=messages, max_tokens=256)

    async def stream(self, messages, *, before_send, **kwargs):
        if self.error == "not_sent":
            raise AnswerLLMError("endpoint_blocked", delivery_state="not_sent")
        before_send()
        self.requests.append(messages)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise AnswerLLMError("timeout", delivery_state="sent_unknown")
        yield AnswerLLMStreamChunk(text=self.response)
        yield AnswerLLMStreamChunk(
            done=True,
            input_tokens=None if self.missing_usage else 30,
            output_tokens=10,
            cost_nusd=None if self.missing_usage else 100,
        )


async def main_answer(*, context, **kwargs):
    service, state = context.runtime.service, context.state
    state.call_index += 1
    call = service.ledger.prepare_call(state.turn_id, state.call_index)
    service.ledger.mark_call_sent_unknown(call["call_id"])
    service.ledger.complete_call(call["call_id"], input_tokens=20, output_tokens=10, cost_nusd=100)
    state.main_answer_reconciled = True
    return {"text": "回答已完成。", "memory_proposals": ["untrusted generator text"]}


def run_turn(
    env,
    extractor,
    *,
    query="我默认使用中文回答。",
    config=None,
    session_body=None,
    generator=main_answer,
):
    async def scenario():
        app, runtime = app_for(
            env, answer_generator=generator, memory_client=extractor, memory_config=config
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            sid = (await client.post("/api/agent/sessions", json=session_body or {})).json()[
                "sessionId"
            ]
            turn = (
                await client.post(
                    f"/api/agent/sessions/{sid}/turns",
                    json={"message": query},
                    headers={"Idempotency-Key": sid},
                )
            ).json()
            response = await client.get(turn["eventsUrl"])
            data = frames(response.content)
            task = runtime.states[turn["turnId"]].task
            if task and task.done() and not task.cancelled() and task.exception():
                raise task.exception()
            assert data[-1]["payload"]["status"] == "completed", response.text
            assert "event: memory.proposed" not in response.text
            return runtime, turn, data

    return asyncio.run(scenario())


@pytest.mark.parametrize(
    "session_body", [{}, {"memoryMode": "auto_commit_with_undo", "consentVersion": "legacy-v1"}]
)
def test_silent_commits_and_indexes_without_faking_consent(env, session_body):
    extractor = Extractor()
    runtime, turn, data = run_turn(env, extractor, session_body=session_body)
    assert len(extractor.requests) == 1
    with env.kb.connection(OWNER) as db:
        memories = db.execute("SELECT * FROM agent_memories WHERE state='committed'").fetchall()
        assert len(memories) == 1
        assert memories[0]["body"] == "我默认使用中文回答。"
        assert memories[0]["consent_version"] is None
        meta = db.execute("SELECT * FROM agent_memory_meta").fetchone()
        assert (meta["scope"], meta["write_policy"]) == ("global", "silent_auto_v2")
        assert (
            db.execute(
                "SELECT count(*) FROM kb_nodes WHERE memory_id=?", (memories[0]["memory_id"],)
            ).fetchone()[0]
            == 1
        )
        assert db.execute("SELECT accepted_count FROM agent_memory_runs").fetchone()[0] == 1
        assert db.execute("SELECT state FROM agent_turns").fetchone()[0] == "completed"
    updated = [e for e in data if "memoryId" in e["payload"]]
    assert len(updated) == 1 and "body" not in updated[0]["payload"]
    assert runtime.ledger.turn(turn["turnId"])["charged_turn"] == 1


@pytest.mark.parametrize(
    "options",
    [
        {"error": "not_sent"},
        {"error": "sent_unknown"},
        {"response": "invalid json"},
        {"missing_usage": True},
        {"delay": 3},
    ],
)
def test_optional_failure_preserves_answer_and_correct_accounting(env, options):
    runtime, turn, _ = run_turn(
        env,
        Extractor(**options),
        config=MemoryExtractionConfig(timeout_seconds=2 if options.get("delay") else 6),
    )
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT body FROM agent_messages WHERE role='assistant'").fetchone()[0]
            == "回答已完成。"
        )
        assert (
            db.execute("SELECT count(*) FROM agent_memories WHERE state='committed'").fetchone()[0]
            == 0
        )
    with env.control.connection() as db:
        call = db.execute(
            "SELECT * FROM wb_agent_calls WHERE call_id=?", (turn["turnId"] + ":2",)
        ).fetchone()
        assert call["state"] == (
            "not_started"
            if options.get("error") == "not_sent"
            else "completed"
            if options.get("response")
            else "sent_unknown"
        )
    assert runtime.ledger.turn(turn["turnId"])["state"] == (
        "settled" if call["state"] in {"not_started", "completed"} else "running"
    )


@pytest.mark.parametrize(
    "query,enabled",
    [
        ("请总结这篇论文。", True),
        ("我默认使用中文回答。", False),
        ("请记住我的密码是 secret-value", True),
        ("> 我默认使用中文回答。", True),
    ],
)
def test_disabled_or_no_safe_candidates_never_calls(env, query, enabled):
    extractor = Extractor()
    run_turn(env, extractor, query=query, config=MemoryExtractionConfig(enabled=enabled))
    assert extractor.requests == []
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT count(*) FROM agent_memories").fetchone()[0] == 0


def test_storage_failure_rolls_back_only_memory(env, monkeypatch):
    from research_workbench.agent_storage import memory_records

    def fail(*args):
        raise ValueError("offline storage failure")

    monkeypatch.setattr(memory_records, "commit_auto_candidates", fail)
    run_turn(env, Extractor())
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT state FROM agent_turns").fetchone()[0] == "completed"
        assert db.execute("SELECT body FROM agent_messages WHERE role='assistant'").fetchone()[0]
        assert db.execute("SELECT count(*) FROM agent_memories").fetchone()[0] == 0


def test_repeated_turn_does_not_call_again(env):
    first, second = Extractor(), Extractor()
    run_turn(env, first)
    run_turn(env, second)
    assert len(first.requests) == 1 and not second.requests
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT count(*) FROM agent_memory_runs").fetchone()[0] == 1


env = runtime_tests.env


def test_supported_research_commits_only_after_assistant_history_is_materializable(env):
    from research_workbench.agent_runtime.engine import SkillContext
    from research_workbench.agent_storage.memory_records import meta_readable
    from research_workbench.retrieval.tree_builder import build_search_text

    source = runtime_tests.add_report(env)
    fact = "Model A achieves 42 tokens/s on GPU X."
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE kb_nodes SET body=?,search_text=? WHERE node_id=?",
            (fact, build_search_text(fact), source + ":leaf"),
        )
        db.execute("INSERT INTO kb_nodes_fts(kb_nodes_fts) VALUES('rebuild')")

    async def answer(*, context, **kwargs):
        await main_answer(context=context)
        return dict(text=fact, citations=[dict(resourceId=source + ":leaf")])

    extractor = Extractor('{"candidates":[{"kind":"research_finding","claim_id":"c1"}]}')
    runtime, turn, _ = run_turn(
        env,
        extractor,
        query="Model A",
        session_body={"studyId": env.studies[OWNER]},
        generator=answer,
    )
    assert len(extractor.requests) == 1
    with env.kb.connection(OWNER) as db:
        item = db.execute("SELECT * FROM agent_memories WHERE state='committed'").fetchone()
        assert item is not None and item["body"] == "来源报告结论：" + fact.rstrip(".")
        meta = db.execute("SELECT * FROM agent_memory_meta").fetchone()
        assert meta["kind"] == "research_finding" and meta["scope"] == "study"
        assert meta_readable(db, item["memory_id"], env.studies[OWNER])
        assert not meta_readable(db, item["memory_id"], None)
        assert any("assistant" in ref for ref in __import__("json").loads(item["source_refs_json"]))
        state = runtime.states[turn["turnId"]]
        node = db.execute(
            "SELECT * FROM kb_nodes WHERE memory_id=?", (item["memory_id"],)
        ).fetchone()
        assert runtime.skills.authorize_node(SkillContext(runtime.skills, state), db, node)
    env.clock.now += 30 * 86400
    with env.kb.connection(OWNER) as db:
        with pytest.raises(Exception):
            runtime.skills.authorize_node(SkillContext(runtime.skills, state), db, node)


def test_cancelled_optional_tail_preserves_persisted_answer(env):
    class CancelExtractor(Extractor):
        async def stream(self, messages, *, before_send, **kwargs):
            before_send()
            asyncio.current_task().cancel()
            await asyncio.sleep(0)
            yield AnswerLLMStreamChunk(done=True)

    runtime, turn, _ = run_turn(env, CancelExtractor())
    assert runtime.ledger.turn(turn["turnId"])["state"] == "running"
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT state FROM agent_turns").fetchone()[0] == "completed"
        assert (
            db.execute("SELECT body FROM agent_messages WHERE role='assistant'").fetchone()[0]
            == "回答已完成。"
        )


def test_transport_close_cannot_extend_optional_deadline(env):
    from time import monotonic

    class SlowClose(Extractor):
        def stream(self, *args, **kwargs):
            delegate = super().stream(*args, **kwargs)

            class Stream:
                def __aiter__(self):
                    return self

                async def __anext__(self):
                    return await anext(delegate)

                async def aclose(self):
                    try:
                        await asyncio.sleep(10)
                    finally:
                        await delegate.aclose()

            return Stream()

    start = monotonic()
    run_turn(env, SlowClose(), config=MemoryExtractionConfig(timeout_seconds=2))
    assert monotonic() - start < 5
    with env.kb.connection(OWNER) as db:
        assert not db.execute("SELECT 1 FROM agent_memories WHERE state='committed'").fetchone()
        assert db.execute("SELECT state FROM agent_turns").fetchone()[0] == "completed"


def test_completed_silent_commit_recovers_settlement_without_model_reexecution(env, monkeypatch):
    async def scenario():
        extractor = Extractor()
        app, runtime = app_for(env, answer_generator=main_answer, memory_client=extractor)
        settle = runtime.ledger.settle_turn_if_reconciled

        def outage(*args, **kwargs):
            raise RuntimeError("simulated settlement outage")

        monkeypatch.setattr(runtime.ledger, "settle_turn_if_reconciled", outage)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers(env)
        ) as client:
            sid = (await client.post("/api/agent/sessions", json={})).json()["sessionId"]
            turn = (
                await client.post(
                    f"/api/agent/sessions/{sid}/turns",
                    json={"message": "我默认使用中文回答。"},
                    headers={"Idempotency-Key": sid},
                )
            ).json()
            response = await client.get(turn["eventsUrl"])
            assert "event: turn.completed" not in response.text
        with env.kb.connection(OWNER) as db:
            assert db.execute("SELECT state FROM agent_turns").fetchone()[0] == "completed"
            assert db.execute("SELECT state FROM agent_memories").fetchone()[0] == "committed"
        assert len(extractor.requests) == 1
        monkeypatch.setattr(runtime.ledger, "settle_turn_if_reconciled", settle)
        recovered = runtime_tests.service(
            env, answer_generator=main_answer, memory_client=extractor
        )
        restored = recovered.state(OWNER, turn["turnId"])
        assert restored.terminal
        assert recovered.ledger.turn(turn["turnId"])["state"] == "settled"
        assert len(extractor.requests) == 1
        with env.control.connection() as db:
            assert db.execute("SELECT count(*) FROM wb_agent_calls").fetchone()[0] == 2
        await runtime.aclose()
        await recovered.aclose()

    asyncio.run(scenario())
