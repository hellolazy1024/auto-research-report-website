"""The six independent PR 155 reproductions, now asserting fail-closed behavior."""

import asyncio
import json
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import test_agent_conversation_history as original

from research_workbench.agent_notes.memories_api import MemoriesService
from research_workbench.agent_runtime import answer_llm
from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    OpenAICompatibleAnswerLLMClient,
    build_answer_generator,
)
from research_workbench.agent_storage.user_kb_store import SourceDeletedError

env = original.env
no_network = original.no_network
harness = original.harness
OWNER = original.OWNER


@pytest.mark.parametrize("kind", ["message", "turn"])
def test_revoked_history_identity_after_load_is_never_sent(env, monkeypatch, kind):
    async def scenario():
        sent = []
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        prior = original.seed(env, session, answer="SECRET_REVOKED_HISTORY")
        identity = prior if kind == "turn" else f"{prior}:assistant"
        context, _ = harness.context_for(env, runtime, session=session)
        load = answer_llm.conversation_history

        def load_then_revoke(*args, **kwargs):
            messages = load(*args, **kwargs)
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "INSERT INTO kb_tombstones VALUES(?,?,1,1,?)", (kind, identity, env.clock())
                )
            return messages

        monkeypatch.setattr(answer_llm, "conversation_history", load_then_revoke)

        def model(request):
            sent.append(json.loads(request.content))
            return original.response("SECRET_REVOKED_HISTORY repeated")

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"), transport=httpx.MockTransport(model)
        ) as client:
            with pytest.raises(harness.AgentRuntimeError):
                await anext(
                    build_answer_generator(client)(
                        context=context,
                        query="repeat the prior answer",
                        evidence=harness.SkillOutput({}),
                    )
                )
        assert sent == []
        detail = runtime.session_detail(OWNER, session)
        old = next(m for m in detail["messages"] if m["messageId"] == f"{prior}:assistant")
        assert old["sourceRedacted"] and old["body"] == ""
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "body",
    [" " * 150000, "\n" * 90000, "🧪" * 50000, '\\"' * 90000],
    ids=["spaces", "escaped-newlines", "unicode", "escaped-quotes"],
)
@pytest.mark.parametrize("evidence_size", [0, 100000])
def test_history_byte_budget_reserves_current_evidence(env, body, evidence_size):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        for _ in range(8):
            original.seed(env, session, "question", "answer" + body)
        context, _ = harness.context_for(env, runtime, session=session)
        sent = []

        def model(request):
            assert len(request.content) <= 128 * 1024
            payload = json.loads(request.content)
            sent.append(payload)
            assert "[History truncated]" in json.dumps(payload)
            assert (
                len(json.loads(payload["messages"][-1]["content"])["evidence"]["text"])
                == evidence_size
            )
            return original.response("bounded")

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"), transport=httpx.MockTransport(model)
        ) as client:
            result = [
                chunk
                async for chunk in build_answer_generator(client)(
                    context=context,
                    query="followup",
                    evidence=harness.SkillOutput({"text": "E" * evidence_size}),
                )
            ]
            assert result[0]["text"] == "bounded" and len(sent) == 1
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("mutation", ["delete", "replace"])
def test_history_identity_detects_deleted_or_replaced_message(env, mutation):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        prior = original.seed(env, session, answer="versioned secret")
        context, _ = harness.context_for(env, runtime, session=session)
        original.history(runtime, context)
        with env.kb.transaction(OWNER) as db:
            if mutation == "delete":
                db.execute("DELETE FROM agent_messages WHERE message_id=?", (f"{prior}:assistant",))
            else:
                db.execute(
                    "UPDATE agent_messages SET body='replacement' WHERE message_id=?",
                    (f"{prior}:assistant",),
                )
        with pytest.raises(harness.AgentRuntimeError):
            runtime.verify_sources(context.state, context.state.source_ids)
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("mutation", ["missing", "mismatch", "malformed"])
def test_session_index_requires_matching_history_manifest(env, mutation):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        original.seed(env, session)
        context, _ = harness.context_for(env, runtime, session=session)
        runtime._index_session(context.state)
        with env.kb.transaction(OWNER) as db:
            if mutation == "missing":
                db.execute(
                    "DELETE FROM agent_tool_calls WHERE call_id=?", (f"{session}:history-index",)
                )
            else:
                body = (
                    json.dumps({"version": "different", "sources": []})
                    if mutation == "mismatch"
                    else "[]"
                )
                db.execute(
                    "UPDATE agent_tool_calls SET output_json=? WHERE call_id=?",
                    (body, f"{session}:history-index"),
                )
        with pytest.raises(harness.AgentRuntimeError):
            runtime.journal.verify_sources(OWNER, (f"session:{session}",), session_id=session)
        await runtime.aclose()

    asyncio.run(scenario())


def test_history_identity_cannot_claim_a_different_owner(env):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        original.seed(env, session)
        context, _ = harness.context_for(env, runtime, session=session)
        original.history(runtime, context)
        identity = json.loads(next(iter(context.state.source_ids)).removeprefix("history:"))
        identity[0] = original.OTHER
        with pytest.raises(harness.AgentRuntimeError):
            runtime.journal.verify_sources(
                OWNER, ("history:" + json.dumps(identity),), session_id=session
            )
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["confirm_first", "auto_commit_with_undo"])
@pytest.mark.parametrize("kind", ["message", "turn"])
def test_memory_confirmation_and_reading_inherit_history_revocation(env, mode, kind):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        prior = original.seed(env, session, answer="private memory basis")
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "UPDATE agent_sessions SET memory_mode=?,consent_version='consent-v1' WHERE session_id=?",
                (mode, session),
            )
        context, _ = harness.context_for(env, runtime, session=session)
        original.history(runtime, context)
        runtime._memories(context.state, ["derived private memory"])
        memories = MemoriesService(SimpleNamespace(kb=env.kb, clock=env.clock))
        with env.kb.transaction(OWNER) as db:
            memory = db.execute("SELECT * FROM agent_memories").fetchone()
            assert memory["state"] == ("proposed" if mode == "confirm_first" else "committed")
            assert memories._readable(db, OWNER, memory)
            db.execute(
                "INSERT INTO kb_tombstones VALUES(?,?,1,1,?)",
                (kind, prior if kind == "turn" else f"{prior}:assistant", env.clock()),
            )
            assert not memories._readable(db, OWNER, memory)
        if mode == "confirm_first":
            with pytest.raises(SourceDeletedError):
                env.kb.confirm_memory(OWNER, memory["memory_id"])
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("with_evidence", [False, True])
def test_history_identity_preserves_global_memory_evidence_scope(env, with_evidence):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        refs = ()
        if with_evidence:
            env.kb.upsert_kb_source(
                OWNER,
                "private-evidence",
                source_key="document:private-evidence",
                source_type="document",
                study_id=env.studies[OWNER],
            )
            refs = ("document:private-evidence",)
        original.seed(env, session, answer="memory basis", refs=refs)
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "UPDATE agent_sessions SET memory_mode='auto_commit_with_undo',consent_version='consent-v1' WHERE session_id=?",
                (session,),
            )
        context, _ = harness.context_for(env, runtime, session=session)
        original.history(runtime, context)
        runtime._memories(context.state, ["global preference"])
        with env.kb.connection(OWNER) as db:
            memory = db.execute("SELECT memory_id FROM agent_memories").fetchone()[0]
        other_study = str(uuid4())
        with env.control.transaction() as db:
            db.execute(
                "INSERT INTO wb_research_studies VALUES(?,?,?,?,?,?,1)",
                (other_study, OWNER, "Other study", "", env.clock(), env.clock()),
            )
        target = env.kb.create_session(OWNER, study_id=other_study)
        env.control.upsert_project_settings(OWNER, other_study, use_global_memory=True)
        if with_evidence:
            with pytest.raises(harness.AgentRuntimeError):
                runtime.journal.verify_sources(OWNER, (f"memory:{memory}",), session_id=target)
        else:
            verified, _ = runtime.journal.verify_sources(
                OWNER, (f"memory:{memory}",), session_id=target
            )
            assert f"memory:{memory}" in verified
        await runtime.aclose()

    asyncio.run(scenario())


def test_revoke_after_producer_scheduling_is_provably_unsent(env, monkeypatch):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        prior = original.seed(env, session, answer="producer secret")
        context, _ = harness.context_for(env, runtime, session=session)
        sent = []
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"),
            transport=httpx.MockTransport(
                lambda request: sent.append(request) or original.response("wrong")
            ),
        ) as client:
            produce = client._produce

            async def delayed_producer(*args, **kwargs):
                await asyncio.sleep(0)
                with env.kb.transaction(OWNER) as db:
                    db.execute(
                        "INSERT INTO kb_tombstones VALUES('message',?,1,1,?)",
                        (f"{prior}:assistant", env.clock()),
                    )
                await produce(*args, **kwargs)

            monkeypatch.setattr(client, "_produce", delayed_producer)
            with pytest.raises(harness.AgentRuntimeError):
                await anext(
                    build_answer_generator(client)(
                        context=context, query="followup", evidence=harness.SkillOutput({})
                    )
                )
            assert sent == []
            assert (
                runtime.ledger.get_call(runtime.ledger.call_identity(context.turn_id, 1))["state"]
                == "not_started"
            )
        await runtime.aclose()

    asyncio.run(scenario())


def test_cancel_before_send_admission_is_provably_unsent(env, monkeypatch):
    async def scenario():
        runtime = harness.service(env)
        context, _ = harness.context_for(env, runtime)
        sent = []
        prepare = runtime.ledger.prepare_call

        def prepare_then_cancel(*args, **kwargs):
            call = prepare(*args, **kwargs)
            context.cancel_event.set()
            return call

        monkeypatch.setattr(runtime.ledger, "prepare_call", prepare_then_cancel)
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"),
            transport=httpx.MockTransport(
                lambda request: sent.append(request) or original.response("wrong")
            ),
        ) as client:
            with pytest.raises(asyncio.CancelledError):
                await anext(
                    build_answer_generator(client)(
                        context=context, query="followup", evidence=harness.SkillOutput({})
                    )
                )
            assert sent == []
            assert (
                runtime.ledger.get_call(runtime.ledger.call_identity(context.turn_id, 1))["state"]
                == "not_started"
            )
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["message", "turn"])
def test_history_identity_revoked_in_flight_cannot_emit(env, kind):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        prior = original.seed(env, session, answer="in-flight secret")
        context, _ = harness.context_for(env, runtime, session=session)
        sent = []

        def model(request):
            sent.append(request)
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "INSERT INTO kb_tombstones VALUES(?,?,1,1,?)",
                    (kind, prior if kind == "turn" else f"{prior}:assistant", env.clock()),
                )
            return original.response("in-flight secret")

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"),
            transport=httpx.MockTransport(model),
        ) as client:
            with pytest.raises(harness.AgentRuntimeError):
                await anext(
                    build_answer_generator(client)(
                        context=context, query="followup", evidence=harness.SkillOutput({})
                    )
                )
            assert len(sent) == 1
            assert (
                runtime.ledger.get_call(runtime.ledger.call_identity(context.turn_id, 1))["state"]
                == "sent_unknown"
            )
        await runtime.aclose()

    asyncio.run(scenario())


def test_send_admission_blocks_independent_revocation_writers(env, monkeypatch):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        original.seed(env, session)
        context, _ = harness.context_for(env, runtime, session=session)
        checked = []
        verify = runtime.journal.verify_sources

        def verify_under_fence(*args, **kwargs):
            result = verify(*args, **kwargs)
            control, db = kwargs.get("control"), kwargs.get("db")
            if control is not None and control.in_transaction and db.in_transaction:
                # This process has independent SQLite connections and flock descriptors.
                script = """
import fcntl, os, sqlite3, sys
for path in sys.argv[1:3]:
    db = sqlite3.connect(path, timeout=0)
    try:
        db.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError:
        print("db-locked")
    else:
        raise AssertionError("writer crossed admission")
    finally:
        db.close()
fd = os.open(sys.argv[3], os.O_RDONLY)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print("authority-locked")
else:
    raise AssertionError("revocation crossed admission")
finally:
    os.close(fd)
"""
                probe = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        script,
                        str(env.control.database_path),
                        str(env.kb.data_dir / "private-agents" / OWNER / "agent_kb.sqlite3"),
                        str(env.kb.data_dir / "revocations"),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert probe.returncode == 0, probe.stderr
                assert probe.stdout.splitlines() == ["db-locked", "db-locked", "authority-locked"]
                checked.append(True)
            return result

        monkeypatch.setattr(runtime.journal, "verify_sources", verify_under_fence)
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"),
            transport=httpx.MockTransport(lambda _: original.response("allowed")),
        ) as client:
            chunks = [
                chunk
                async for chunk in build_answer_generator(client)(
                    context=context, query="followup", evidence=harness.SkillOutput({})
                )
            ]
            assert chunks[0]["text"] == "allowed" and checked == [True]
        await runtime.aclose()

    asyncio.run(scenario())


def test_source_revoked_after_ledger_preparation_is_never_sent(env, monkeypatch):
    async def scenario():
        sent = []
        runtime = harness.service(env)
        source = harness.add_report(env)
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        original.seed(env, session, answer="SECRET_REVOKED_SOURCE", refs=(source,))
        context, _ = harness.context_for(env, runtime, session=session)
        prepare = runtime.ledger.prepare_call

        def prepare_then_revoke(*args, **kwargs):
            result = prepare(*args, **kwargs)
            with env.kb.transaction(OWNER) as db:
                db.execute("UPDATE kb_sources SET state='blocked' WHERE source_key=?", (source,))
            return result

        monkeypatch.setattr(runtime.ledger, "prepare_call", prepare_then_revoke)

        def model(request):
            sent.append(json.loads(request.content))
            return original.response("must be blocked locally")

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"), transport=httpx.MockTransport(model)
        ) as client:
            stream = build_answer_generator(client)(
                context=context, query="follow up", evidence=harness.SkillOutput({})
            )
            with pytest.raises(harness.AgentRuntimeError):
                await anext(stream)
            await stream.aclose()
        assert sent == []
        call = runtime.ledger.get_call(runtime.ledger.call_identity(context.turn_id, 1))
        assert call["state"] == "not_started"
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["message", "turn"])
def test_derived_answer_inherits_history_identity_revocation(env, kind):
    async def scenario():
        def model(request):
            assert "SECRET_ORIGINAL" in request.content.decode()
            return original.response("SECRET_ORIGINAL copied to new answer")

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"), transport=httpx.MockTransport(model)
        ) as client:
            runtime = harness.service(env, answer_generator=build_answer_generator(client))
            session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
            prior = original.seed(env, session, answer="SECRET_ORIGINAL")
            row = await original.run_turn(env, runtime, session, "repeat the prior answer")
            descendant = await original.run_turn(env, runtime, session, "repeat once more")
            identity = prior if kind == "turn" else f"{prior}:assistant"
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "INSERT INTO kb_tombstones VALUES(?,?,1,1,?)", (kind, identity, env.clock())
                )
            detail = runtime.session_detail(OWNER, session)
            old = next(m for m in detail["messages"] if m["messageId"] == f"{prior}:assistant")
            new = next(
                m for m in detail["messages"] if m["messageId"] == f"{row['turn_id']}:assistant"
            )
            assert old["sourceRedacted"] and old["body"] == ""
            assert new["sourceRedacted"] and new["body"] == ""
            latest = next(
                m
                for m in detail["messages"]
                if m["messageId"] == f"{descendant['turn_id']}:assistant"
            )
            assert latest["sourceRedacted"] and latest["body"] == ""
            with pytest.raises(harness.AgentRuntimeError):
                runtime.journal.validate_replay(OWNER, row["turn_id"])
            context, _ = harness.context_for(env, runtime, session=session)
            assert "SECRET_ORIGINAL" not in json.dumps(original.history(runtime, context))
            with pytest.raises(harness.AgentRuntimeError):
                runtime.journal.verify_sources(OWNER, (f"session:{session}",), session_id=session)
            await runtime.aclose()

    asyncio.run(scenario())


def test_denied_send_releases_turn_reservation_end_to_end(env, monkeypatch):
    async def scenario():
        sent = []
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"),
            transport=httpx.MockTransport(
                lambda request: sent.append(request) or original.response("wrong")
            ),
        ) as client:
            runtime = harness.service(env, answer_generator=build_answer_generator(client))
            session = env.kb.create_session(OWNER)
            prior = original.seed(env, session, answer="private history")
            prepare = runtime.ledger.prepare_call

            def revoke_after_prepare(*args, **kwargs):
                call = prepare(*args, **kwargs)
                with env.kb.transaction(OWNER) as db:
                    db.execute(
                        "INSERT INTO kb_tombstones VALUES('message',?,1,1,?)",
                        (f"{prior}:assistant", env.clock()),
                    )
                return call

            monkeypatch.setattr(runtime.ledger, "prepare_call", revoke_after_prepare)
            turn = env.ledger.reserve_turn(
                OWNER,
                session,
                {"message": "followup"},
                idempotency_key=str(uuid4()),
                authz_version=1,
            )
            stream = await runtime.streams.connect(
                runtime.state(OWNER, turn["turn_id"]),
                auth_session_hash=harness.fingerprint(env.tokens[OWNER]),
            )
            events = harness.frames(await harness.consume(stream))
            assert events[-1]["payload"] == {"status": "failed", "settlementState": "settled"}
            assert sent == []
            assert (
                runtime.ledger.get_call(runtime.ledger.call_identity(turn["turn_id"], 1))["state"]
                == "not_started"
            )
            settled = runtime.ledger.turn(turn["turn_id"])
            assert settled["state"] == "settled"
            assert settled["actual_tokens"] == settled["actual_cost_nusd"] == 0
            await runtime.aclose()

    asyncio.run(scenario())


def test_default_history_budget_keeps_whitespace_followups_sendable(env):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        for _ in range(8):
            original.seed(env, session, "question", "answer" + " " * 20000)
        context, _ = harness.context_for(env, runtime, session=session)
        messages = original.history(runtime, context)
        assert original.cost(messages) < 200
        assert len(json.dumps(messages).encode()) <= 128 * 1024

        sent = []

        def model(request):
            sent.append(json.loads(request.content))
            assert len(request.content) <= 128 * 1024
            return original.response("followup succeeded")

        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="mock-key"), transport=httpx.MockTransport(model)
        ) as client:
            stream = build_answer_generator(client)(
                context=context, query="short followup", evidence=harness.SkillOutput({})
            )
            chunks = [chunk async for chunk in stream]
            assert any(chunk.get("text") == "followup succeeded" for chunk in chunks)
            assert len(sent) == 1
        await runtime.aclose()

    asyncio.run(scenario())
