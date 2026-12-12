"""Tiny provider tokens must not become one durable event per character."""

import asyncio
import json

import httpx
import test_agent_runtime_and_sse as runtime

from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    OpenAICompatibleAnswerLLMClient,
    build_answer_generator,
)

env = runtime.env


def test_fragmented_stream_preserves_text_usage_and_bounded_writes(env):
    text = "原文证据与结论😀" * 45
    chunks = [{"choices": [{"delta": {"content": char}}]} for char in text]
    chunks += [
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {
            "choices": [],
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 400,
                "opencode": {"billing_source": "go-plus", "list_cost": "0.0004"},
            },
        },
    ]
    wire = "".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n"

    async def run():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test", model="glm-5.3"),
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200, content=wire, headers={"content-type": "text/event-stream"}
                )
            ),
        ) as client:
            service = runtime.service(env, answer_generator=build_answer_generator(client))
            row = runtime.reserve(env)
            state = service.state(runtime.OWNER, row["turn_id"])
            handle = await service.streams.connect(
                state, auth_session_hash=runtime.fingerprint(env.tokens[runtime.OWNER])
            )
            events = runtime.frames(await runtime.consume(handle))
            fragments = [e["payload"]["text"] for e in events if "text" in e["payload"]]
            assert "".join(fragments) == text
            assert fragments[0] == text[0]
            assert len(fragments) <= 8
            assert events[-1]["payload"]["status"] == "completed"
            with env.control.connection() as db:
                call = db.execute(
                    "SELECT * FROM wb_agent_calls WHERE turn_id=?", (row["turn_id"],)
                ).fetchone()
                assert call["state"] == "completed" and call["cost_nusd"] == 400000
            await service.aclose()

    asyncio.run(run())


def test_terminal_unknown_usage_releases_execution_not_financial_liability(env):
    from research_workbench.site_budget import SiteBudget

    with env.control.transaction() as db:
        db.execute(
            "UPDATE wb_agent_meta SET execution_limit=1 WHERE owner_user_id=?", (runtime.OWNER,)
        )
    env.control.site_budget = SiteBudget(env.control)

    def upstream(request):
        raise httpx.ReadTimeout("uncertain delivery")

    async def run():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test"),
            transport=httpx.MockTransport(upstream),
        ) as client:
            service = runtime.service(env, answer_generator=build_answer_generator(client))
            row = runtime.reserve(env)
            assert not service.ledger.mark_execution_finished(row["turn_id"])
            state = service.state(runtime.OWNER, row["turn_id"])
            handle = await service.streams.connect(
                state, auth_session_hash=runtime.fingerprint(env.tokens[runtime.OWNER])
            )
            events = runtime.frames(await runtime.consume(handle))
            assert events[-1]["payload"]["settlementState"] == "pending"
            assert service.ledger.mark_execution_finished(row["turn_id"])
            with env.control.connection() as db:
                call = db.execute(
                    "SELECT state FROM wb_agent_calls WHERE turn_id=?", (row["turn_id"],)
                ).fetchone()
                assert call[0] == "sent_unknown"
            assert env.control.site_budget.summary()["reserved"]["cost_nusd"] > 0
            next_row = runtime.reserve(env)
            assert next_row["turn_id"] != row["turn_id"]
            assert env.control.site_budget.summary()["used"]["cost_nusd"] == 0
            await service.aclose()

    asyncio.run(run())


def test_reasoning_only_answer_fails_without_losing_settled_usage(env):
    chunks = [
        {"choices": [{"delta": {"reasoning_content": "private reasoning"}}]},
        {"choices": [{"delta": {}, "finish_reason": "length"}]},
        {
            "choices": [],
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 2048,
                "opencode": {"billing_source": "go-plus", "list_cost": "0.001"},
            },
        },
    ]
    wire = "".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n"
    requests = []

    def supplier(request):
        payload = json.loads(request.content)
        assert payload["reasoning_effort"] == "low"
        assert "response_format" not in payload
        requests.append(request)
        return httpx.Response(200, content=wire, headers={"content-type": "text/event-stream"})

    async def run():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test", model="glm-5.3"),
            transport=httpx.MockTransport(supplier),
        ) as client:
            service = runtime.service(env, answer_generator=build_answer_generator(client))
            row = runtime.reserve(env)
            state = service.state(runtime.OWNER, row["turn_id"])
            handle = await service.streams.connect(
                state, auth_session_hash=runtime.fingerprint(env.tokens[runtime.OWNER])
            )
            events = runtime.frames(await runtime.consume(handle))
            assert events[-1]["payload"]["status"] == "failed"
            assert len(requests) == 1
            assert "private reasoning" not in json.dumps(events)
            with env.control.connection() as db:
                call = db.execute(
                    "SELECT * FROM wb_agent_calls WHERE turn_id=?", (row["turn_id"],)
                ).fetchone()
                assert call["state"] == "completed" and call["cost_nusd"] == 1000000
            with env.kb.connection(runtime.OWNER) as db:
                assert not db.execute(
                    "SELECT 1 FROM agent_messages WHERE turn_id=? AND role='assistant'",
                    (row["turn_id"],),
                ).fetchone()
            await service.aclose()

    asyncio.run(run())
