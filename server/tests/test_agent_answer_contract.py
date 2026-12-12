"""Offline SSE answer contracts against real private stores and usage ledgers."""

import asyncio
import json
import logging

import httpx
import pytest
import test_agent_runtime_and_sse as harness

from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    AnswerLLMError,
    OpenAICompatibleAnswerLLMClient,
    build_answer_generator,
)
from research_workbench.agent_runtime.conversation_history import conversation_history
from research_workbench.agent_runtime.sse import fail
from research_workbench.config import WorkbenchConfig
from research_workbench.logging import MetadataOnlyFormatter
from research_workbench.runner import CONFIG_KEYS

env = harness.env
no_network = harness.no_network
OWNER = harness.OWNER
SECRET = "sk-secret-test-999"
THOUGHT = "private-reasoning-do-not-save"


def sse(*frames, done=True):
    body = "".join("data: " + json.dumps(frame) + "\n\n" for frame in frames)
    return (body + ("data: [DONE]\n\n" if done else "")).encode()


def usage_frame(*, reasoning=2048):
    return dict(
        choices=[],
        usage=dict(
            prompt_tokens=10,
            completion_tokens=2048,
            completion_tokens_details={"reasoning_tokens": reasoning},
            opencode={"billing_source": "go", "list_cost": "0.000012"},
        ),
    )


async def execute(env, client=None, *, generator=None, allow_fallback=True):
    service = harness.service(
        env,
        answer_generator=generator
        if generator is not None
        else build_answer_generator(client, allow_fallback=allow_fallback),
    )
    try:
        row = harness.reserve(env)
        turn_id = row["turn_id"]
        state = service.state(OWNER, turn_id)
        stream = await service.streams.connect(
            state, auth_session_hash=harness.fingerprint(env.tokens[OWNER])
        )
        events = harness.frames(await asyncio.wait_for(harness.consume(stream), 10))
        await state.task
        with env.kb.connection(OWNER) as db:
            meta = service.journal.metadata(db, turn_id)
            turn = dict(
                db.execute("SELECT * FROM agent_turns WHERE turn_id=?", (turn_id,)).fetchone()
            )
            answers = [
                r[0]
                for r in db.execute(
                    "SELECT body FROM agent_messages WHERE turn_id=? AND role='assistant'",
                    (turn_id,),
                )
            ]
        with env.control.connection() as db:
            calls = [
                dict(r)
                for r in db.execute("SELECT * FROM wb_agent_calls WHERE turn_id=?", (turn_id,))
            ]
        return events, meta, turn, answers, calls, service.ledger.turn(turn_id)
    finally:
        await service.aclose()


@pytest.mark.parametrize("kind", ["reasoning_length", "whitespace", "citation_only"])
@pytest.mark.parametrize("known_usage", [True, False])
def test_empty_sse_fails_without_retry_and_preserves_billing(env, kind, known_usage, caplog):
    caplog.set_level(logging.INFO, logger="research_workbench.agent_runtime.answer_llm")

    async def scenario():
        finish = "length" if kind == "reasoning_length" else "stop"
        delta = (
            {"reasoning_content": THOUGHT}
            if kind == "reasoning_length"
            else {"content": " \n\t"}
            if kind == "whitespace"
            else {"citations": ["private-citation-do-not-save"]}
        )
        frames = [dict(choices=[dict(delta=delta, finish_reason=finish)])]
        if known_usage:
            frames.append(usage_frame())
        requests = []

        def upstream(request):
            requests.append(request)
            return httpx.Response(
                200, content=sse(*frames), headers={"content-type": "text/event-stream"}
            )

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET), transport=httpx.MockTransport(upstream)
        ) as client:
            events, meta, turn, answers, calls, ledger = await execute(env, client)
        assert turn["state"] == events[-1]["payload"]["status"] == "failed"
        assert not meta.get("answerPersisted") and answers == []
        assert len(requests) == len(calls) == 1
        error_kind = "truncated_empty_answer" if finish == "length" else "empty_answer"
        assert meta["answerDiagnostics"]["error_kind"] == error_kind
        assert meta["answerDiagnostics"]["finish_reason"] == finish
        assert any(e["payload"].get("code") == "answer_empty" for e in events)
        if known_usage:
            assert calls[0]["state"] == "completed"
            assert calls[0]["output_tokens"] == 2048 and calls[0]["cost_nusd"] == 12000
            assert ledger["actual_tokens"] == 2058 and ledger["actual_cost_nusd"] == 12000
            assert ledger["state"] == "settled"
            assert meta["answerDiagnostics"]["reasoning_tokens"] == 2048
            assert any(e["payload"].get("outputTokens") == 2048 for e in events)
        else:
            assert calls[0]["state"] == "sent_unknown" and ledger["state"] == "running"
            assert events[-1]["payload"]["settlementState"] == "pending"
        assert THOUGHT not in json.dumps(meta) + json.dumps(events) + caplog.text
        assert SECRET not in json.dumps(meta) + caplog.text
        record = next(r for r in caplog.records if r.msg == "answer_llm_failure")
        formatted = MetadataOnlyFormatter().format(record)
        logged = json.loads(formatted.partition("answer_llm_failure ")[2])
        assert logged["error_kind"] == error_kind and logged["finish_reason"] == finish
        assert logged["http_status"] == 200 and logged["call_id"] == calls[0]["call_id"]
        if known_usage:
            assert logged["output_tokens"] == logged["reasoning_tokens"] == 2048
        assert THOUGHT not in formatted and SECRET not in formatted

    asyncio.run(scenario())


def test_normal_sse_persists_complete_body_and_safe_diagnostics(env):
    async def scenario():
        frames = [
            dict(choices=[dict(delta={"content": "hello "})]),
            dict(choices=[dict(delta={"content": "world"}, finish_reason="stop")]),
            usage_frame(reasoning=0),
        ]
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET),
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200, content=sse(*frames), headers={"content-type": "text/event-stream"}
                )
            ),
        ) as client:
            events, meta, turn, answers, calls, ledger = await execute(env, client)
        assert turn["state"] == events[-1]["payload"]["status"] == "completed"
        assert answers == ["hello world"] and meta["answerPersisted"]
        assert calls[0]["output_tokens"] == 2048 and ledger["actual_tokens"] == 2058
        assert meta["answerDiagnostics"]["finish_reason"] == "stop"
        assert meta["answerDiagnostics"]["http_status"] == 200

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "failure", ["deadline", "read_timeout", "read_error", "eof", "invalid_response"]
)
@pytest.mark.parametrize("known_usage", [True, False])
def test_partial_body_failure_keeps_category_and_known_or_pending_usage(env, failure, known_usage):
    async def scenario():
        closed, requests = [], []

        class Interrupted(httpx.AsyncByteStream):
            async def __aiter__(self):
                frames = [dict(choices=[dict(delta={"content": "partial body"})])]
                if known_usage:
                    frames.extend(
                        [dict(choices=[dict(delta={}, finish_reason="stop")]), usage_frame()]
                    )
                yield sse(*frames, done=False)
                if failure == "deadline":
                    await asyncio.Event().wait()
                elif failure == "read_timeout":
                    raise httpx.ReadTimeout("Bearer fake-token " + SECRET + THOUGHT)
                elif failure == "read_error":
                    raise httpx.ReadError("prompt private-query " + SECRET + THOUGHT)
                elif failure == "invalid_response":
                    yield ("data: " + SECRET + THOUGHT + "\n\n").encode()

            async def aclose(self):
                closed.append(True)

        def upstream(request):
            requests.append(request)
            return httpx.Response(
                200, stream=Interrupted(), headers={"content-type": "text/event-stream"}
            )

        async with OpenAICompatibleAnswerLLMClient(
            # Exercise the same total-deadline path as the default 45s without waiting 45s.
            AnswerLLMConfig(api_key=SECRET, timeout_s=0.25),
            transport=httpx.MockTransport(upstream),
        ) as client:
            events, meta, turn, answers, calls, ledger = await execute(env, client)
        assert turn["state"] == events[-1]["payload"]["status"] == "failed"
        assert any(e["payload"].get("text") == "partial body" for e in events)
        code = (
            "answer_timeout"
            if failure in {"deadline", "read_timeout"}
            else "answer_invalid_response"
            if failure == "invalid_response"
            else "answer_stream_interrupted"
        )
        assert not meta.get("answerPersisted") and meta.get("answerPartialPersisted")
        assert answers == ["未完成草稿（流式中断，不可作为最终结论）\n\npartial body"]
        assert meta["answerDraft"] == dict(state="incomplete", errorCode=code)
        assert any(e["payload"].get("code") == code for e in events)
        assert len(requests) == len(calls) == 1 and closed
        assert meta["answerDiagnostics"]["error_kind"] == (
            "timeout"
            if failure in {"deadline", "read_timeout"}
            else "invalid_response"
            if failure == "invalid_response"
            else "stream_error"
        )
        assert meta["answerDiagnostics"]["http_status"] == 200
        if known_usage:
            assert calls[0]["state"] == "completed" and calls[0]["output_tokens"] == 2048
            assert ledger["state"] == "settled" and ledger["actual_tokens"] == 2058
        else:
            assert calls[0]["state"] == "sent_unknown" and ledger["state"] == "running"
        assert SECRET not in json.dumps(meta) + json.dumps(events) + json.dumps(answers)
        assert THOUGHT not in json.dumps(meta) + json.dumps(events) + json.dumps(answers)
        recovered = harness.service(env)
        try:
            payload = recovered.turn_payload(OWNER, turn["turn_id"])
            assert payload["errorCode"] == code
            assert payload["settlementState"] == ("settled" if known_usage else "pending")
            assert payload["retryable"] is known_usage
            if not known_usage:
                assert payload["retryInput"] is None
                assert events[-1]["payload"]["settlementState"] == "pending"
                assert not any("usageId" in e["payload"] for e in events)
            saved = recovered.session_detail(OWNER, turn["session_id"])
            assert [m["body"] for m in saved["messages"] if m["role"] == "assistant"] == answers
            context, _ = harness.context_for(env, recovered, session=turn["session_id"])
            history = conversation_history(recovered, context.state, max_turns=8, max_tokens=6000)
            assert all(message["role"] != "assistant" for message in history)
            assert "partial body" not in json.dumps(history)
            with env.control.connection() as db:
                assert db.execute("SELECT count(*) FROM wb_agent_calls").fetchone()[0] == 1
        finally:
            await recovered.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("value", ["", " \n\t"])
def test_engine_rejects_empty_custom_generator_before_persisting(env, value):
    async def generate(**_):
        yield {"text": value, "citations": []}

    async def scenario():
        events, meta, turn, answers, calls, ledger = await execute(env, generator=generate)
        assert turn["state"] == events[-1]["payload"]["status"] == "failed"
        assert not meta.get("answerPersisted") and answers == [] and calls == []
        assert meta["answerDiagnostics"]["error_kind"] == "empty_answer"
        assert ledger["actual_tokens"] == 0 and ledger["state"] == "settled"

    asyncio.run(scenario())


@pytest.mark.parametrize("effort", ["none", "low", "medium", "high"])
def test_reasoning_effort_allowlist_and_configuration(tmp_path, effort):
    key = "WORKBENCH_ANSWER_LLM_REASONING_EFFORT"
    assert key in CONFIG_KEYS
    config = WorkbenchConfig.from_env(
        dict(
            WORKBENCH_ORIGIN=harness.ORIGIN,
            WORKBENCH_DATA_DIR=str(tmp_path / "data"),
            **{key: effort},
        )
    )
    assert config.answer_llm.reasoning_effort == effort


@pytest.mark.parametrize("effort", ["unknown", "", "HIGH", SECRET, True, ["none"]])
def test_invalid_reasoning_effort_is_rejected(effort):
    with pytest.raises(AnswerLLMError, match="^invalid_configuration$"):
        AnswerLLMConfig(reasoning_effort=effort)


@pytest.mark.parametrize(
    "options,expected",
    [
        ({}, "none"),
        ({"base_url": "https://opencode.ai/inference/go/v1"}, "none"),
        ({"reasoning_effort": "high"}, "high"),
        ({"model": "kimi-k2.5"}, None),
        ({"base_url": "https://other.example.test/v1", "strict_zdr": False}, None),
        (
            {
                "base_url": "https://other.example.test/v1",
                "strict_zdr": False,
                "reasoning_effort": "low",
            },
            "low",
        ),
    ],
)
def test_payload_reasoning_is_defaulted_only_for_reviewed_go_deepseek(options, expected):
    async def scenario():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET, **options),
            transport=httpx.MockTransport(lambda _: pytest.fail("No request expected")),
        ) as client:
            payload = client.payload([])
        assert payload.get("reasoning_effort") == expected
        if expected is None:
            assert "reasoning_effort" not in payload

    asyncio.run(scenario())


@pytest.mark.parametrize("model,default", [("glm-5.3", "low"), ("deepseek-v4.1-flash", "none")])
@pytest.mark.parametrize("effort", [None, "none", "low", "medium", "high"])
@pytest.mark.parametrize("json_mode", [False, True])
def test_model_reasoning_defaults_and_env_override(tmp_path, model, default, effort, json_mode):
    values = dict(
        WORKBENCH_ORIGIN=harness.ORIGIN,
        WORKBENCH_DATA_DIR=str(tmp_path / "data"),
        WORKBENCH_ANSWER_LLM_API_KEY=SECRET,
        WORKBENCH_ANSWER_LLM_MODEL=model,
    )
    if effort is not None:
        values["WORKBENCH_ANSWER_LLM_REASONING_EFFORT"] = effort
    config = WorkbenchConfig.from_env(values)

    async def scenario():
        payloads = []

        def upstream(request):
            payloads.append(json.loads(request.content))
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=sse(
                    dict(choices=[dict(delta={"content": "{}"}, finish_reason="stop")]),
                    usage_frame(reasoning=0),
                ),
            )

        async with OpenAICompatibleAnswerLLMClient(
            config.answer_llm, transport=httpx.MockTransport(upstream)
        ) as client:
            budgeted_payload = client.payload([], json_mode=json_mode)
            chunks = [chunk async for chunk in client.stream([], json_mode=json_mode)]
        assert payloads == [budgeted_payload]
        assert payloads[0]["reasoning_effort"] == (effort if effort is not None else default)
        assert payloads[0].get("response_format") == (
            {"type": "json_object"} if json_mode else None
        )
        assert chunks[-1].done and chunks[-1].cost_nusd == 12000

    asyncio.run(scenario())


@pytest.mark.parametrize("model,effort", [("glm-5.3", "low"), ("deepseek-v4.1-flash", "none")])
@pytest.mark.parametrize("finish", ["stop", "length"])
@pytest.mark.parametrize("text", [" \n\t" * 50, "evidence 😀" * 20 + " \n"])
def test_coalesced_answer_keeps_whitespace_guard_and_exact_billing(
    env, model, effort, finish, text
):
    async def scenario():
        requests = []

        def upstream(request):
            requests.append(json.loads(request.content))
            frames = [dict(choices=[dict(delta={"content": char})]) for char in text]
            frames += [
                dict(choices=[dict(delta={}, finish_reason=finish)]),
                usage_frame(reasoning=0),
            ]
            return httpx.Response(
                200, content=sse(*frames), headers={"content-type": "text/event-stream"}
            )

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET, model=model), transport=httpx.MockTransport(upstream)
        ) as client:
            events, meta, turn, answers, calls, ledger = await execute(env, client)
        assert len(requests) == len(calls) == 1
        assert requests[0]["reasoning_effort"] == effort
        fragments = [event["payload"]["text"] for event in events if "text" in event["payload"]]
        if text.strip():
            assert "".join(fragments) == text and fragments[0] == text[0]
        else:
            assert fragments == []  # Whitespace alone is not displayable paragraph text.
        if text.strip():
            assert any(len(fragment) > 1 for fragment in fragments)
        assert calls[0]["state"] == "completed"
        assert calls[0]["input_tokens"] == 10 and calls[0]["output_tokens"] == 2048
        assert calls[0]["cost_nusd"] == ledger["actual_cost_nusd"] == 12000
        assert ledger["actual_tokens"] == 2058 and ledger["state"] == "settled"
        assert sum("usageId" in event["payload"] for event in events) == 1
        assert meta["answerDiagnostics"]["finish_reason"] == finish
        if text.strip():
            assert turn["state"] == events[-1]["payload"]["status"] == "completed"
            assert answers == [text] and meta["answerPersisted"]
        else:
            assert turn["state"] == events[-1]["payload"]["status"] == "failed"
            assert answers == [] and not meta.get("answerPersisted")
            assert meta["answerDiagnostics"]["error_kind"] == (
                "truncated_empty_answer" if finish == "length" else "empty_answer"
            )

    asyncio.run(scenario())


def test_planning_receipt_settles_without_marking_main_answer_complete(env):
    async def scenario():
        plan = '{"queries":["KV cache"]}'
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET, model="glm-5.3"),
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    content=sse(
                        dict(choices=[dict(delta={"content": plan}, finish_reason="stop")]),
                        usage_frame(reasoning=0),
                    ),
                )
            ),
        ) as client:
            planner = build_answer_generator(client)

            async def generate(*, context, **_):
                assert await planner.plan_query(context=context, query="KV cache") == plan
                assert not getattr(context.state, "main_answer_reconciled", False)
                yield {"text": "answer from local evidence"}

            events, _, turn, answers, calls, ledger = await execute(env, generator=generate)
        assert turn["state"] == events[-1]["payload"]["status"] == "completed"
        assert answers == ["answer from local evidence"]
        assert len(calls) == 1 and calls[0]["state"] == "completed"
        assert ledger["actual_cost_nusd"] == 12000 and ledger["state"] == "settled"

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", [401, 429, 503, "connect"])
def test_failure_category_survives_public_error_mapping(env, failure):
    async def scenario():
        def upstream(_):
            if failure == "connect":
                raise httpx.ConnectError("https://example.test?key=" + SECRET)
            return httpx.Response(failure, text=SECRET + THOUGHT)

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key=SECRET), transport=httpx.MockTransport(upstream)
        ) as client:
            events, meta, turn, answers, calls, ledger = await execute(
                env, client, allow_fallback=False
            )
        assert turn["state"] == "failed" and answers == [] and not meta.get("answerPersisted")
        expected = (
            "answer_stream_interrupted"
            if failure == "connect"
            else "rate_limited"
            if failure == 429
            else "provider_unavailable"
        )
        assert any(e["payload"].get("code") == expected for e in events)
        assert meta["answerDiagnostics"]["error_kind"] == (
            "connection_error" if failure == "connect" else "upstream_http_error"
        )
        if failure == "connect":
            assert calls[0]["state"] == "not_started" and ledger["state"] == "settled"
        else:
            assert meta["answerDiagnostics"]["http_status"] == failure
            assert calls[0]["state"] == "sent_unknown" and ledger["state"] == "running"

    asyncio.run(scenario())


@pytest.mark.parametrize("revoke_before_save", [False, True])
def test_interrupted_draft_keeps_source_authorization_and_redacts_after_expiry(
    env, revoke_before_save
):
    source = harness.add_report(env)

    async def generate(*, context, **_):
        context.runtime.service.track_sources(context.state, (source,))
        yield {"text": "source-bound partial answer"}
        if revoke_before_save:
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "UPDATE kb_sources SET readable_until=? WHERE source_key=?",
                    (env.clock(), source),
                )
        raise fail("answer_stream_interrupted")

    async def scenario():
        _, meta, turn, answers, calls, _ = await execute(env, generator=generate)
        assert turn["state"] == "failed" and not calls and not meta.get("answerPersisted")
        if revoke_before_save:
            assert not answers and not meta.get("answerDraft")
            return
        assert (
            "source-bound partial answer" in answers[0]
            and meta["answerDraft"]["state"] == "incomplete"
        )
        recovered = harness.service(env)
        try:
            saved = recovered.session_detail(OWNER, turn["session_id"])
            assistant = next(m for m in saved["messages"] if m["role"] == "assistant")
            assert source in assistant["sourceRefs"] and not assistant["sourceRedacted"]
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "UPDATE kb_sources SET readable_until=? WHERE source_key=?",
                    (env.clock(), source),
                )
            saved = recovered.session_detail(OWNER, turn["session_id"])
            assistant = next(m for m in saved["messages"] if m["role"] == "assistant")
            assert (
                assistant["sourceRedacted"]
                and not assistant["body"]
                and not assistant["sourceRefs"]
            )
        finally:
            await recovered.aclose()

    asyncio.run(scenario())


def test_empty_optional_extraction_keeps_shared_stream_receipt_and_billing(env):
    from test_agent_memory_extraction import run_turn

    usage = usage_frame(reasoning=256)
    usage["usage"]["completion_tokens"] = 256
    requests = []

    def upstream(request):
        requests.append(request)
        return httpx.Response(
            200,
            content=sse(dict(choices=[dict(delta={}, finish_reason="length")]), usage),
            headers={"content-type": "text/event-stream"},
        )

    client = OpenAICompatibleAnswerLLMClient(
        AnswerLLMConfig(api_key=SECRET, proxy="http://127.0.0.1:18081", max_tokens=256),
        transport=httpx.MockTransport(upstream),
    )
    try:
        runtime, turn, events = run_turn(env, client)
        with env.control.connection() as db:
            calls = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM wb_agent_calls WHERE turn_id=?",
                    (turn["turnId"],),
                )
            ]
        assert len(requests) == 1 and len(calls) == 2
        assert sorted((r["state"], r["output_tokens"]) for r in calls) == [
            ("completed", 10),
            ("completed", 256),
        ]
        ledger = runtime.ledger.turn(turn["turnId"])
        assert ledger["state"] == "settled" and ledger["actual_tokens"] == 296
        assert ledger["actual_cost_nusd"] == 12100
        assert events[-1]["payload"]["status"] == "completed"
        with env.kb.connection(OWNER) as db:
            assert db.execute("SELECT COUNT(*) FROM agent_memories").fetchone()[0] == 0
    finally:
        asyncio.run(client.aclose())


def test_reconciled_interruption_fallback_cannot_start_paid_memory_tail(env):
    from test_agent_memory_extraction import Extractor, run_turn

    requests = []
    memory = Extractor()

    def upstream(request):
        requests.append(request)
        return httpx.Response(
            200,
            content=sse(
                dict(choices=[dict(delta={}, finish_reason="stop")]),
                usage_frame(),
                done=False,
            ),
            headers={"content-type": "text/event-stream"},
        )

    client = OpenAICompatibleAnswerLLMClient(
        AnswerLLMConfig(api_key=SECRET), transport=httpx.MockTransport(upstream)
    )
    try:
        runtime, turn, _ = run_turn(env, memory, generator=build_answer_generator(client))
        assert len(requests) == 1 and memory.requests == []
        with env.control.connection() as db:
            calls = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM wb_agent_calls WHERE turn_id=?", (turn["turnId"],)
                )
            ]
        assert len(calls) == 1 and calls[0]["output_tokens"] == 2048
        ledger = runtime.ledger.turn(turn["turnId"])
        assert ledger["state"] == "settled" and ledger["actual_tokens"] == 2058
        assert ledger["actual_cost_nusd"] == 12000
        with env.kb.connection(OWNER) as db:
            meta = runtime.journal.metadata(db, turn["turnId"])
        assert meta["answerDiagnostics"]["error_kind"] == "stream_error"
    finally:
        asyncio.run(client.aclose())
