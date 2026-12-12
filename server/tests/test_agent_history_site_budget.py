"""History-bearing HTTP requests use the real shared wallet and agent ledger."""

import asyncio
import json
from dataclasses import replace
from decimal import Decimal

import httpx
import pytest
import test_agent_conversation_history as original

from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    OpenAICompatibleAnswerLLMClient,
    build_answer_generator,
)
from research_workbench.retrieval.tree_builder import estimate_tokens
from research_workbench.site_budget import SiteBudget, SiteBudgetConfig

env = original.env
no_network = original.no_network
harness = original.harness
OWNER = original.OWNER
ZERO = dict(tokens=0, cost_nusd=0)


def wallet(env):
    env.control.site_budget = result = SiteBudget(env.control, clock=env.clock)
    return result


def call_for(env, turn_id):
    with env.control.connection() as db:
        rows = db.execute("SELECT * FROM wb_agent_calls WHERE turn_id=?", (turn_id,)).fetchall()
    assert len(rows) == 1
    return dict(rows[0])


async def generate(client, context):
    return [
        chunk
        async for chunk in build_answer_generator(client, allow_fallback=False)(
            context=context, query="Expand the second point", evidence=harness.SkillOutput({})
        )
    ]


def provider_response(messages):
    # The mock provider meters ALL supplied messages, including history, and
    # returns definitive usage just as the production adapter expects.
    prompt = sum(4 + estimate_tokens(m["content"]) for m in messages)
    usage = dict(input_tokens=prompt, output_tokens=5, cost_nusd=(prompt + 5) * 100)
    chunks = [
        dict(choices=[dict(delta=dict(content="The second point was replication"))]),
        dict(choices=[dict(delta={}, finish_reason="stop")]),
        dict(
            choices=[],
            usage=dict(
                prompt_tokens=prompt,
                completion_tokens=5,
                opencode=dict(
                    billing_source="go", list_cost=str(Decimal(usage["cost_nusd"]) / 10**9)
                ),
            ),
        ),
    ]
    wire = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks)
    return httpx.Response(
        200,
        content=(wire + "data: [DONE]\n\n").encode(),
        headers={"content-type": "text/event-stream"},
    ), usage


@pytest.mark.parametrize("history_turns", [0, 8])
@pytest.mark.parametrize("cost_floor", [1, 250_000_000])
def test_complete_wire_request_is_reserved_and_actual_usage_settles_once(
    env, history_turns, cost_floor
):
    async def scenario():
        budget = wallet(env)
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        original.seed(env, session, "Give two points", "1. First\n2. Replication " * 100)
        context, _ = harness.context_for(env, runtime, session=session)
        before = env.ledger.turn(context.turn_id)
        config = AnswerLLMConfig(
            api_key="mock-key", history_max_turns=history_turns, max_cost_nusd=cost_floor
        )
        seen = []

        def model(request):
            messages = json.loads(request.content)["messages"]
            assert len(messages) == (4 if history_turns else 2)
            if history_turns:
                assert messages[1]["content"] == "Give two points"
                assert messages[2]["role"] == "assistant"
            # Inspect the durable reservation at the actual outbound HTTP boundary.
            assert (
                request.content
                == json.dumps(
                    json.loads(request.content), ensure_ascii=False, separators=(",", ":")
                ).encode()
            )
            encoded_size = len(request.content)
            bound = encoded_size + 1024 + config.max_tokens
            expected_cost = max(cost_floor, bound * 10_000)
            assert budget.summary()["reserved"] == dict(tokens=bound, cost_nusd=expected_cost)
            turn = env.ledger.turn(context.turn_id)
            # Both ledgers hold the complete input/framing/output upper bound;
            # neither hold is a substitute for the provider's actual receipt.
            assert turn["reserved_tokens"] - before["reserved_tokens"] == bound
            assert turn["reserved_cost_nusd"] - before["reserved_cost_nusd"] == expected_cost
            response, usage = provider_response(messages)
            seen.append(usage)
            return response

        async with OpenAICompatibleAnswerLLMClient(
            config, transport=httpx.MockTransport(model)
        ) as client:
            await generate(client, context)
        assert len(seen) == 1
        usage = seen[0]
        call = call_for(env, context.turn_id)
        assert call["state"] == "completed"
        assert all(call[key] == value for key, value in usage.items())
        # Repeated completion/turn settlement must not double charge either ledger.
        for _ in range(2):
            env.ledger.complete_call(call["call_id"], **usage)
            settled = env.ledger.settle_turn_if_reconciled(context.turn_id)
            assert settled["actual_tokens"] == usage["input_tokens"] + usage["output_tokens"]
            assert settled["actual_cost_nusd"] == usage["cost_nusd"]
            assert budget.summary()["used"] == dict(
                tokens=settled["actual_tokens"], cost_nusd=settled["actual_cost_nusd"]
            )
            assert budget.summary()["reserved"] == ZERO
        context.state.terminal = True  # This direct-generator test already settled the turn.
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("limit", ["tokens", "cost_nusd"])
def test_history_alone_crosses_shared_limit_and_is_blocked_before_http(env, limit):
    async def scenario():
        budget = wallet(env)
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        original.seed(env, session, "Give two points", "History adds billed input. " * 100)
        held = dict(tokens=100, cost_nusd=1000)
        budget.reserve("research-peer", **held, track="research")
        requests = []

        def model(request):
            requests.append(request.content)
            return provider_response(json.loads(request.content)["messages"])[0]

        config = AnswerLLMConfig(api_key="mock-key", history_max_turns=0, max_cost_nusd=1)
        async with OpenAICompatibleAnswerLLMClient(
            config, transport=httpx.MockTransport(model)
        ) as client:
            first, _ = harness.context_for(env, runtime, session=session)
            await generate(client, first)
            env.ledger.settle_turn_if_reconciled(first.turn_id)
        assert len(requests) == 1
        # Exactly one more history-free request fits after the other track's
        # reservation and actual usage. Adding history must exceed this limit.
        base_tokens = len(requests[0]) + 1024 + config.max_tokens
        allowance = dict(tokens=base_tokens, cost_nusd=base_tokens * 10_000)
        used = budget.summary()["used"]
        cap = held[limit] + used[limit] + allowance[limit]
        budget.config = SiteBudgetConfig(
            daily_token_limit=cap if limit == "tokens" else 10_000_000,
            daily_usd_limit=str(Decimal(cap) / 10**9) if limit == "cost_nusd" else "30",
        )
        second, _ = harness.context_for(env, runtime, session=session)
        async with OpenAICompatibleAnswerLLMClient(
            replace(config, history_max_turns=8), transport=httpx.MockTransport(model)
        ) as client:
            with pytest.raises(harness.AgentRuntimeError, match="site_budget_exhausted"):
                await generate(client, second)
        assert len(requests) == 1
        with env.control.connection() as db:
            assert not db.execute(
                "SELECT 1 FROM wb_agent_calls WHERE turn_id=?", (second.turn_id,)
            ).fetchone()
        settled = env.ledger.settle_turn_if_reconciled(
            second.turn_id, error_code="site_budget_exhausted"
        )
        assert settled["actual_tokens"] == settled["actual_cost_nusd"] == 0
        assert budget.summary()["used"] == used
        assert budget.summary()["reserved"] == held
        first.state.terminal = second.state.terminal = True
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["connect", "revoked_before_send", "read_unknown"])
def test_history_failure_releases_only_provably_unsent_calls(env, monkeypatch, failure):
    async def scenario():
        budget = wallet(env)
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        prior = original.seed(env, session, "Give two points", "1. First\n2. Replication")
        context, _ = harness.context_for(env, runtime, session=session)
        requests, reservations = [], []
        mark_sent = runtime.ledger.mark_call_sent_unknown

        def after_intent(call_id):
            result = mark_sent(call_id)
            reservations.append(budget.summary()["reserved"])
            if failure == "revoked_before_send":
                with env.kb.transaction(OWNER) as db:
                    db.execute(
                        "INSERT INTO kb_tombstones VALUES('turn',?,1,1,?)", (prior, env.clock())
                    )
            return result

        monkeypatch.setattr(runtime.ledger, "mark_call_sent_unknown", after_intent)

        def model(request):
            requests.append(json.loads(request.content)["messages"])
            assert len(requests[-1]) == 4
            if failure == "connect":
                raise httpx.ConnectError("mock connection failure", request=request)
            raise httpx.ReadError("mock unknown delivery", request=request)

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"), transport=httpx.MockTransport(model)
        ) as client:
            with pytest.raises(harness.AgentRuntimeError):
                await generate(client, context)
        assert len(requests) == (0 if failure == "revoked_before_send" else 1)
        assert len(reservations) == 1 and reservations[0]["tokens"] > 0
        call = call_for(env, context.turn_id)
        assert budget.summary()["used"] == ZERO
        if failure == "read_unknown":
            assert call["state"] == "sent_unknown"
            assert budget.summary()["reserved"] == reservations[0]
            assert env.ledger.settle_turn_if_reconciled(context.turn_id)["settlement_state"] == (
                "pending"
            )
            # Definitive delayed usage is the only way to release an unknown call.
            _, usage = provider_response(requests[0])
            env.ledger.complete_call(call["call_id"], **usage)
            settled = env.ledger.settle_turn_if_reconciled(context.turn_id)
            assert budget.summary()["used"] == dict(
                tokens=settled["actual_tokens"], cost_nusd=settled["actual_cost_nusd"]
            )
        else:
            assert call["state"] == "not_started"
            env.ledger.mark_call_provably_unsent(call["call_id"])
            settled = env.ledger.settle_turn_if_reconciled(context.turn_id)
            assert settled["actual_tokens"] == settled["actual_cost_nusd"] == 0
        assert budget.summary()["reserved"] == ZERO
        context.state.terminal = True
        await runtime.aclose()

    asyncio.run(scenario())
