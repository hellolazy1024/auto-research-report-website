"""Real private stores and a mock answer provider: no live network or paid calls."""

import asyncio
import json
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
import test_agent_runtime_and_sse as harness

from research_workbench.agent_runtime import answer_llm
from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    AnswerLLMError,
    OpenAICompatibleAnswerLLMClient,
    build_answer_generator,
)
from research_workbench.agent_runtime.conversation_history import (
    MESSAGE_TOKENS,
    TRUNCATED,
    conversation_history,
)
from research_workbench.config import WorkbenchConfig
from research_workbench.retrieval.tree_builder import estimate_tokens
from research_workbench.runner import CONFIG_KEYS

env = harness.env
no_network = harness.no_network
OWNER, OTHER = harness.OWNER, harness.OTHER


def seed(
    env, session, question="question", answer="answer", *, owner=OWNER, status="completed", refs=()
):
    turn = env.kb.create_turn(owner, session, state=status)
    for role, body in (("user", question), ("assistant", answer)):
        env.kb.append_message(
            owner,
            session,
            body,
            role=role,
            turn_id=turn,
            message_id=f"{turn}:{role}",
            source_ids=refs if role == "assistant" else (),
        )
    return turn


def history(runtime, context, **options):
    return conversation_history(
        runtime, context.state, **(dict(max_turns=8, max_tokens=6000) | options)
    )


def cost(messages):
    return sum(MESSAGE_TOKENS + estimate_tokens(message["content"]) for message in messages)


def test_history_order_turn_limit_current_future_and_other_sessions(env):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        # Same timestamps for every row must still preserve insertion and role order.
        for i in range(10):
            seed(env, session, f"question {i}", f"answer {i}")
        other_session = env.kb.create_session(OWNER)
        seed(env, other_session, "other session secret", "other answer")
        context, _ = harness.context_for(env, runtime, session=session)
        seed(env, session, "future question", "future answer")
        result = history(runtime, context)
        assert result == [
            dict(role=role, content=f"{body} {i}")
            for i in range(2, 10)
            for role, body in (("user", "question"), ("assistant", "answer"))
        ]
        assert history(runtime, context, max_turns=1) == result[-2:]
        assert history(runtime, context, max_turns=0) == []
        assert history(runtime, context, max_tokens=0) == []
        await runtime.aclose()

    asyncio.run(scenario())


def test_same_session_and_turn_identifiers_in_another_owner_database_are_isolated(env):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        turn = seed(env, session, "owner question", "owner answer")
        env.kb.create_session(OTHER, session_id=session)
        env.kb.create_turn(OTHER, session, turn, state="completed")
        env.kb.append_message(OTHER, session, "foreign private secret", role="user", turn_id=turn)
        context, _ = harness.context_for(env, runtime, session=session)
        assert [m["content"] for m in history(runtime, context)] == [
            "owner question",
            "owner answer",
        ]
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("status", ["failed", "cancelled", "prepared", "running"])
def test_incomplete_turns_keep_only_the_question(env, status):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        turn = seed(env, session, "unfinished question", "partial answer", status=status)
        env.kb.append_message(OWNER, session, "private tool payload", role="tool", turn_id=turn)
        env.kb.append_message(
            OWNER, session, "old system instructions", role="system", turn_id=turn
        )
        context, _ = harness.context_for(env, runtime, session=session)
        assert history(runtime, context) == [dict(role="user", content="unfinished question")]
        await runtime.aclose()

    asyncio.run(scenario())


def test_deleted_messages_and_orphan_answers_are_not_replayed(env):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        deleted = seed(env, session, "deleted question", "deleted answer")
        orphan = seed(env, session, "removed question", "orphan answer")
        with env.kb.transaction(OWNER) as db:
            db.execute("DELETE FROM agent_messages WHERE turn_id=?", (deleted,))
            db.execute("DELETE FROM agent_messages WHERE message_id=?", (f"{orphan}:user",))
        context, _ = harness.context_for(env, runtime, session=session)
        assert history(runtime, context) == []
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["turn", "message"])
def test_revoked_turn_or_message_body_is_not_replayed(env, kind):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        turn = seed(env, session, answer="revoked answer")
        context, _ = harness.context_for(env, runtime, session=session)
        identity = turn if kind == "turn" else f"{turn}:assistant"
        with env.kb.transaction(OWNER) as db:
            db.execute("INSERT INTO kb_tombstones VALUES(?,?,1,1,?)", (kind, identity, env.clock()))
        assert history(runtime, context) == (
            [] if kind == "turn" else [dict(role="user", content="question")]
        )
        await runtime.aclose()

    asyncio.run(scenario())


def test_token_budget_discards_oldest_whole_turns(env):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        for i in range(3):
            seed(env, session, f"问题{i}", f"答案{i}")
        context, _ = harness.context_for(env, runtime, session=session)
        all_messages = history(runtime, context)
        budget = cost(all_messages[-4:])
        assert history(runtime, context, max_tokens=budget) == all_messages[-4:]
        assert history(runtime, context, max_tokens=budget - 1) == all_messages[-2:]
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "body", ["很长的消息🧪" * 1000, "longword" * 1000], ids=["unicode", "ascii"]
)
def test_oversized_newest_messages_are_marked_and_within_token_budget(env, body):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        seed(env, session, "older", "older answer")
        seed(env, session, body, body)
        context, _ = harness.context_for(env, runtime, session=session)
        result = history(runtime, context, max_tokens=100)
        assert [m["role"] for m in result] == ["user", "assistant"]
        assert all(m["content"].endswith(TRUNCATED) for m in result)
        assert cost(result) <= 100
        assert history(runtime, context, max_tokens=1) == []
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "change", ["deleted", "blocked", "summary_only", "expired", "tombstone", "missing", "disabled"]
)
def test_hidden_source_bodies_match_session_view_and_never_enter_history(env, change):
    async def scenario():
        runtime = harness.service(env)
        source = harness.add_report(env)
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        turn = seed(env, session, answer="hidden private answer", refs=(source,))
        context, _ = harness.context_for(env, runtime, session=session)
        with env.kb.transaction(OWNER) as db:
            if change in {"deleted", "blocked", "summary_only"}:
                db.execute("UPDATE kb_sources SET state=? WHERE source_key=?", (change, source))
            elif change == "expired":
                db.execute(
                    "UPDATE kb_sources SET readable_until=? WHERE source_key=?",
                    (env.clock(), source),
                )
            elif change == "tombstone":
                db.execute(
                    "INSERT INTO kb_tombstones VALUES('report',?,1,1,?)", (source, env.clock())
                )
            elif change == "missing":
                db.execute(
                    "UPDATE agent_messages SET source_refs_json=? WHERE message_id=?",
                    (json.dumps(["report:missing"]), f"{turn}:assistant"),
                )
        if change == "disabled":
            env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_reports=False)
        result = history(runtime, context)
        assert result == [dict(role="user", content="question")]
        detail = runtime.session_detail(OWNER, session)
        hidden = next(m for m in detail["messages"] if m["messageId"] == f"{turn}:assistant")
        assert hidden["sourceRedacted"] and not hidden["body"]
        assert source not in context.state.source_ids
        assert len(context.state.source_ids) == 1  # The visible question's identity.
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["deleted", "archived", "revoked"])
def test_unavailable_current_session_cannot_load_history(env, change):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        seed(env, session)
        context, _ = harness.context_for(env, runtime, session=session)
        with env.kb.transaction(OWNER) as db:
            if change == "revoked":
                db.execute(
                    "INSERT INTO kb_tombstones VALUES('session',?,1,1,?)", (session, env.clock())
                )
            else:
                column = "deleted_at" if change == "deleted" else "archived_at"
                db.execute(
                    f"UPDATE agent_sessions SET {column}=? WHERE session_id=?",
                    (env.clock(), session),
                )
        with pytest.raises(harness.AgentRuntimeError):
            history(runtime, context)
        context.state.terminal = True  # Raw fixture mutation bypassed normal cancellation.
        await runtime.aclose()

    asyncio.run(scenario())


def test_retained_summary_and_history_provenance_remain_revocable(env):
    async def scenario():
        runtime = harness.service(env)
        source = harness.add_report(env)
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        turn = seed(env, session, answer="retained summary only", refs=(source,))
        runtime.journal.update_metadata(
            OWNER, turn, retainedMessages={f"{turn}:assistant": [source]}
        )
        with env.kb.transaction(OWNER) as db:
            db.execute("UPDATE kb_sources SET state='summary_only' WHERE source_key=?", (source,))
        context, _ = harness.context_for(env, runtime, session=session)
        result = history(runtime, context)
        assert result[-1]["content"] == "retained summary only"
        assert context.state.retained_source_ids == {source}
        assert {ref for ref in context.state.source_ids if not ref.startswith("history:")} == {
            source
        }
        assert len(context.state.source_ids) == 3
        runtime.verify_sources(context.state, context.state.source_ids)
        assert harness.PRIVATE not in json.dumps(result)
        with env.kb.transaction(OWNER) as db:
            db.execute("INSERT INTO kb_tombstones VALUES('report',?,1,1,?)", (source, env.clock()))
        with pytest.raises(harness.AgentRuntimeError):
            runtime.verify_sources(context.state, context.state.source_ids)
        assert history(runtime, context) == [dict(role="user", content="question")]
        await runtime.aclose()

    asyncio.run(scenario())


def test_evicted_turns_do_not_add_source_dependencies(env):
    async def scenario():
        runtime = harness.service(env)
        source = harness.add_report(env)
        session = env.kb.create_session(OWNER)
        seed(env, session, refs=(source,))
        selected = seed(env, session, "new question", "new answer")
        context, _ = harness.context_for(env, runtime, session=session)
        assert len(history(runtime, context, max_turns=1)) == 2
        assert source not in context.state.source_ids
        assert {
            json.loads(ref.removeprefix("history:"))[2] for ref in context.state.source_ids
        } == {selected}
        await runtime.aclose()

    asyncio.run(scenario())


def settings(tmp_path, **options):
    return WorkbenchConfig.from_env(
        dict(
            WORKBENCH_ORIGIN="https://workbench.example.test",
            WORKBENCH_DATA_DIR=str(tmp_path / "data"),
            **options,
        )
    )


def test_history_config_defaults_keys_and_overrides(tmp_path):
    config = settings(tmp_path).answer_llm
    assert config.history_max_turns == 8 and config.history_max_tokens == 6000
    assert config.strict_zdr and config.proxy is None
    values = dict(
        WORKBENCH_ANSWER_LLM_HISTORY_MAX_TURNS="3", WORKBENCH_ANSWER_LLM_HISTORY_MAX_TOKENS="700"
    )
    assert values.keys() <= CONFIG_KEYS
    config = settings(tmp_path, **values).answer_llm
    assert config.history_max_turns == 3 and config.history_max_tokens == 700
    assert replace(config, history_max_turns=0, history_max_tokens=0)


@pytest.mark.parametrize("key,limit", [("HISTORY_MAX_TURNS", 32), ("HISTORY_MAX_TOKENS", 24000)])
@pytest.mark.parametrize("invalid", ["-1", "1.5", "nan", "true", "", "above", True, 1.5])
def test_history_config_rejects_invalid_values(tmp_path, key, limit, invalid):
    invalid = str(limit + 1) if invalid == "above" else invalid
    with pytest.raises(AnswerLLMError, match="invalid_configuration"):
        settings(tmp_path, **{"WORKBENCH_ANSWER_LLM_" + key: invalid})


def response(text):
    chunks = [
        dict(choices=[dict(delta=dict(content=text))]),
        dict(choices=[dict(delta={}, finish_reason="stop")]),
        dict(
            choices=[],
            usage=dict(
                prompt_tokens=20,
                completion_tokens=5,
                opencode=dict(billing_source="go", list_cost="0.00001"),
            ),
        ),
    ]
    wire = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n"
    return httpx.Response(200, content=wire.encode(), headers={"content-type": "text/event-stream"})


async def run_turn(env, runtime, session, question, **options):
    row = env.ledger.reserve_turn(
        OWNER,
        session,
        dict(message=question, **options),
        idempotency_key=str(uuid4()),
        authz_version=1,
    )
    stream = await runtime.streams.connect(
        runtime.state(OWNER, row["turn_id"]),
        auth_session_hash=harness.fingerprint(env.tokens[OWNER]),
    )
    events = harness.frames(await harness.consume(stream))
    assert events[-1]["payload"]["status"] == "completed", events
    return row


def test_follow_up_second_point_end_to_end_with_mock_provider(env):
    async def scenario():
        sent = []

        def model(request):
            messages = json.loads(request.content)["messages"]
            sent.append(messages)
            if len(sent) == 1:
                assert len(messages) == 2
                return response("1. First point\n2. Replication is the second point")
            assert messages[1:3] == [
                dict(role="user", content="Give me two points"),
                dict(
                    role="assistant", content="1. First point\n2. Replication is the second point"
                ),
            ]
            assert json.loads(messages[-1]["content"])["query"] == "Expand the second point"
            return response("The second point was replication")

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"), transport=httpx.MockTransport(model)
        ) as client:
            runtime = harness.service(env, answer_generator=build_answer_generator(client))
            session = env.kb.create_session(OWNER)
            await run_turn(env, runtime, session, "Give me two points")
            follow_up = await run_turn(env, runtime, session, "Expand the second point")
            assert len(sent) == 2
            assert (
                next(
                    m["body"]
                    for m in runtime.session_detail(OWNER, session)["messages"]
                    if m["messageId"] == f"{follow_up['turn_id']}:assistant"
                )
                == "The second point was replication"
            )
            await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "tool", ["research_query", "decompose_report", "compare_reports", "note_lookup"]
)
def test_all_skill_answers_receive_context_without_replaying_tool_payloads(env, tool):
    async def scenario():
        sent = []

        def model(request):
            sent.append(json.loads(request.content)["messages"])
            return response("answer")

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"), transport=httpx.MockTransport(model)
        ) as client:
            runtime = harness.service(env)
            session = env.kb.create_session(OWNER)
            turn = seed(env, session, "prior question", "prior answer [citation]")
            env.kb.append_message(
                OWNER, session, "expired raw tool evidence", role="tool", turn_id=turn
            )
            context, _ = harness.context_for(env, runtime, session=session)
            runtime.journal.update_metadata(OWNER, context.turn_id, request=dict(tool=tool))
            evidence = harness.SkillOutput(data={"fresh": "current evidence"})
            generate = build_answer_generator(client)
            _ = [
                item
                async for item in generate(context=context, query="follow up", evidence=evidence)
            ]
            assert sent[0][1:3] == [
                dict(role="user", content="prior question"),
                dict(role="assistant", content="prior answer [citation]"),
            ]
            assert "expired raw tool evidence" not in json.dumps(sent)
            assert json.loads(sent[0][-1]["content"])["evidence"] == evidence.data
            await runtime.aclose()

    asyncio.run(scenario())


def test_hidden_history_does_not_break_new_answer_or_reenter_retrieval(env):
    async def scenario():
        sent = []

        def model(request):
            sent.append(json.loads(request.content)["messages"])
            return response("new safe answer")

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"), transport=httpx.MockTransport(model)
        ) as client:
            runtime = harness.service(env, answer_generator=build_answer_generator(client))
            source = harness.add_report(env)
            session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
            seed(env, session, "safe question", "expired secret answer", refs=(source,))
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "UPDATE kb_sources SET readable_until=? WHERE source_key=?",
                    (env.clock(), source),
                )
            await run_turn(env, runtime, session, "follow up")
            assert sent[0][1] == dict(role="user", content="safe question")
            assert "expired secret answer" not in json.dumps(sent)
            with env.kb.connection(OWNER) as db:
                nodes = db.execute(
                    "SELECT body FROM kb_nodes WHERE source_id=?", (f"session:{session}",)
                ).fetchall()
                assert nodes and all("expired secret answer" not in row[0] for row in nodes)
            await runtime.aclose()

    asyncio.run(scenario())


def test_unreadable_existing_index_is_not_resurrected(env):
    async def scenario():
        runtime = harness.service(env)
        source = harness.add_report(env)
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        seed(env, session, answer="formerly authorized answer", refs=(source,))
        context, _ = harness.context_for(env, runtime, session=session)
        runtime._index_session(context.state)
        key = f"session:{session}"
        with env.kb.transaction(OWNER) as db:
            version = db.execute(
                "SELECT source_version FROM kb_sources WHERE source_key=?", (key,)
            ).fetchone()[0]
            db.execute(
                "UPDATE kb_sources SET readable_until=? WHERE source_key=?", (env.clock(), source)
            )
        runtime._index_session(context.state)
        with env.kb.connection(OWNER) as db:
            assert (
                db.execute(
                    "SELECT source_version FROM kb_sources WHERE source_key=?", (key,)
                ).fetchone()[0]
                == version
            )
            with pytest.raises(harness.AgentRuntimeError):
                runtime.journal.verify_sources(OWNER, (key,), session_id=session, db=db)
        assert history(runtime, context) == [dict(role="user", content="question")]
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["archived", "expired", "deleted", "foreign_owner"])
def test_authoritative_report_lifecycle_hides_history_even_with_live_private_cache(env, change):
    async def scenario():
        runtime = harness.service(env)
        source = harness.add_report(env)
        harness.add_control_report(env)
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        seed(env, session, answer="cached private answer", refs=(source,))
        context, _ = harness.context_for(env, runtime, session=session)
        with env.control.transaction() as db:
            if change == "archived":
                db.execute("UPDATE wb_research_reports SET archive_state='archived'")
            elif change == "expired":
                db.execute("UPDATE wb_research_reports SET user_readable_until=?", (env.clock(),))
            elif change == "deleted":
                db.execute("UPDATE wb_research_reports SET delete_requested_at=?", (env.clock(),))
            else:
                db.execute("UPDATE wb_research_reports SET owner_user_id=?", (OTHER,))
        assert history(runtime, context) == [dict(role="user", content="question")]
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("when", ["checkpoint", "stream"])
def test_history_is_checked_after_checkpoint_and_again_before_emitting(env, monkeypatch, when):
    async def scenario():
        source = harness.add_report(env)
        sent = []

        def revoke():
            with env.kb.transaction(OWNER) as db:
                db.execute("UPDATE kb_sources SET state='blocked' WHERE source_key=?", (source,))

        def model(request):
            sent.append(json.loads(request.content)["messages"])
            if when == "stream":
                revoke()
            return response("must not emit after revocation")

        original = harness.SkillContext.checkpoint

        async def checkpoint(context):
            await original(context)
            if when == "checkpoint":
                revoke()

        monkeypatch.setattr(harness.SkillContext, "checkpoint", checkpoint)
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"), transport=httpx.MockTransport(model)
        ) as client:
            runtime = harness.service(env)
            session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
            seed(env, session, answer="private history body", refs=(source,))
            context, _ = harness.context_for(env, runtime, session=session)
            stream = build_answer_generator(client)(
                context=context, query="follow up", evidence=harness.SkillOutput({})
            )
            if when == "stream":
                with pytest.raises(harness.AgentRuntimeError):
                    await anext(stream)
                assert sent[0][2]["content"] == "private history body"
            else:
                _ = [item async for item in stream]
                assert "private history body" not in json.dumps(sent)
            await stream.aclose()
            await runtime.aclose()

    asyncio.run(scenario())


def test_new_answer_retains_history_lineage_for_later_redaction(env):
    async def scenario():
        source = harness.add_report(env)
        sent = []

        def model(request):
            sent.append(json.loads(request.content)["messages"])
            return response("answer derived from history")

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"), transport=httpx.MockTransport(model)
        ) as client:
            runtime = harness.service(env, answer_generator=build_answer_generator(client))
            session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
            seed(env, session, answer="previous authorized answer", refs=(source,))
            row = await run_turn(env, runtime, session, "follow up")
            assert sent[0][2]["content"] == "previous authorized answer"
            with env.kb.connection(OWNER) as db:
                stored = db.execute(
                    "SELECT source_refs_json FROM agent_messages WHERE message_id=?",
                    (f"{row['turn_id']}:assistant",),
                ).fetchone()
                assert source in json.loads(stored[0])
            with env.kb.transaction(OWNER) as db:
                db.execute("UPDATE kb_sources SET state='blocked' WHERE source_key=?", (source,))
            messages = runtime.session_detail(OWNER, session)["messages"]
            answer = next(m for m in messages if m["messageId"] == f"{row['turn_id']}:assistant")
            assert answer["sourceRedacted"] and answer["body"] == ""
            await runtime.aclose()

    asyncio.run(scenario())


def test_revocation_during_history_loading_prevents_provider_send(env, monkeypatch):
    async def scenario():
        source = harness.add_report(env)
        original = answer_llm.conversation_history

        def load_then_revoke(*args, **kwargs):
            messages = original(*args, **kwargs)
            with env.kb.transaction(OWNER) as db:
                db.execute("UPDATE kb_sources SET state='blocked' WHERE source_key=?", (source,))
            return messages

        monkeypatch.setattr(answer_llm, "conversation_history", load_then_revoke)

        def model(_request):
            pytest.fail("revoked history must not be sent to the provider")

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"), transport=httpx.MockTransport(model)
        ) as client:
            runtime = harness.service(env)
            session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
            seed(env, session, refs=(source,))
            context, _ = harness.context_for(env, runtime, session=session)
            stream = build_answer_generator(client)(
                context=context, query="follow up", evidence=harness.SkillOutput({})
            )
            with pytest.raises(harness.AgentRuntimeError):
                await anext(stream)
            with env.control.connection() as db:
                assert not db.execute(
                    "SELECT 1 FROM wb_agent_calls WHERE turn_id=?", (context.turn_id,)
                ).fetchone()
            await stream.aclose()
            await runtime.aclose()

    asyncio.run(scenario())
