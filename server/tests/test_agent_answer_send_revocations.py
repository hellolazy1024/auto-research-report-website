"""Real deletion journals must not deadlock the final model-send admission."""

import asyncio
import signal
import subprocess
import sys
from contextlib import contextmanager
from uuid import uuid4

import httpx
import pytest
import test_agent_conversation_history as original

from research_workbench.agent_runtime import answer_send
from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    OpenAICompatibleAnswerLLMClient,
    build_answer_generator,
)
from research_workbench.agent_runtime.answer_send import authorize_answer_send
from research_workbench.agent_storage import revocation_log as log
from research_workbench.agent_storage.cold_retention import (
    _append_private_journal,
    purge_deleted_report,
)

env = original.env
no_network = original.no_network
harness = original.harness
OWNER = original.OWNER


@contextmanager
def watchdog(seconds=5):
    stalled = []

    def alarm(_signum, _frame):
        stalled.append(True)
        raise TimeoutError("external watchdog interrupted synchronous send admission")

    previous = signal.signal(signal.SIGALRM, alarm)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        assert not stalled, "send admission blocked the event loop beyond the external deadline"


@pytest.mark.parametrize(
    "kind", ["native", "private", "research", "research-both", "research-expired"]
)
def test_send_admission_with_already_replayed_deletion_finishes(env, kind):
    async def scenario():
        runtime = harness.service(env)
        session = env.kb.create_session(OWNER)
        original.seed(env, session)
        context, _ = harness.context_for(env, runtime, session=session)
        original.history(runtime, context)
        if kind == "private":
            _append_private_journal(env.kb, OWNER, str(uuid4()), env.clock())
        elif kind.startswith("research"):
            with env.control.transaction() as db:
                if kind == "research-expired":
                    # The runtime fixture has minimal job columns; expiry uses
                    # these nullable fields from the production research schema.
                    columns = {
                        row["name"] for row in db.execute("PRAGMA table_info(wb_research_jobs)")
                    }
                    for column in {"report_id", "report_json", "html", "pdf"} - columns:
                        db.execute(f"ALTER TABLE wb_research_jobs ADD COLUMN {column} TEXT")
                env.research._journal_fact(
                    db,
                    "report",
                    str(uuid4()),
                    OWNER,
                    env.studies[OWNER],
                    "expired" if kind == "research-expired" else "deleted",
                )
            if kind == "research-both":
                journal = env.research.journal
                env.research.journal = env.kb.data_dir / "revocations" / journal.name
                try:
                    with env.control.transaction() as db:
                        env.research._journal_fact(
                            db, "report", str(uuid4()), OWNER, env.studies[OWNER], "deleted"
                        )
                finally:
                    env.research.journal = journal
        else:
            log.record_revocation(
                env.kb.data_dir, kind="report", owner_user_id=OWNER, target_id=str(uuid4())
            )
        with env.control.connection(), env.kb.connection(OWNER):
            pass
        try:
            with watchdog():
                authorize_answer_send(runtime, context.state, "test-call")
        finally:
            await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["native", "private", "research"])
@pytest.mark.parametrize("existing", [False, True])
def test_independent_revocation_after_replay_prevents_send(env, monkeypatch, kind, existing):
    async def scenario():
        runtime = harness.service(env)
        source = harness.add_report(env)
        session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
        original.seed(env, session, answer="secret evidence", refs=(source,))
        context, _ = harness.context_for(env, runtime, session=session)
        script = """
import os, sys
from pathlib import Path
from types import SimpleNamespace
from research_workbench.agent_storage.revocation_log import record_revocation
from research_workbench.agent_storage.cold_retention import _append_private_journal
from research_workbench.research.journal import frame, locked
kind, data, owner, identity, study, journal, now = sys.argv[1:]
if kind == "native":
    record_revocation(data, kind="report", owner_user_id=owner, target_id=identity)
elif kind == "private":
    _append_private_journal(SimpleNamespace(data_dir=Path(data)), owner, identity, float(now))
else:
    fact = dict(kind="report", objectId=identity, ownerUserId=owner,
                studyId=study, at=float(now), reason="deleted")
    with locked(journal):
        fd = os.open(journal, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "ab") as stream:
            stream.write(frame(fact))
            stream.flush()
            os.fsync(stream.fileno())
"""

        def append(identity):
            probe = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    script,
                    kind,
                    str(env.kb.data_dir),
                    OWNER,
                    identity,
                    env.studies[OWNER],
                    str(env.research.journal),
                    str(env.clock()),
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert probe.returncode == 0, probe.stderr

        if existing:
            append(str(uuid4()))
        replay = answer_send.ensure_owner_revocations_replayed
        appended = []

        def replay_then_append(*args, **kwargs):
            result = replay(*args, **kwargs)
            append(source)
            appended.append(True)
            return result

        monkeypatch.setattr(answer_send, "ensure_owner_revocations_replayed", replay_then_append)
        sent = []
        try:
            async with OpenAICompatibleAnswerLLMClient(
                AnswerLLMConfig(api_key="mock-key"),
                transport=httpx.MockTransport(
                    lambda request: sent.append(request) or original.response("forbidden")
                ),
            ) as client:
                with watchdog(10), pytest.raises(harness.AgentRuntimeError):
                    await anext(
                        build_answer_generator(client)(
                            context=context, query="follow up", evidence=harness.SkillOutput({})
                        )
                    )
            assert appended == [True] and sent == []
            call = runtime.ledger.get_call(runtime.ledger.call_identity(context.turn_id, 1))
            assert call["state"] == "not_started"
        finally:
            await runtime.aclose()

    asyncio.run(scenario())


def test_compatibility_writers_are_fenced_until_send_grant(env, monkeypatch):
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
                script = """
import fcntl, os, sys
for path in sys.argv[1:]:
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("locked")
    else:
        raise AssertionError("compatibility writer crossed send admission")
    finally:
        os.close(fd)
"""
                probe = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        script,
                        str(env.kb.data_dir / "private-agents" / OWNER / "private-deletions.jsonl"),
                        str(env.research.journal) + ".lock",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                assert probe.returncode == 0, probe.stderr
                assert probe.stdout.splitlines() == ["locked", "locked"]
                checked.append(True)
            return result

        monkeypatch.setattr(runtime.journal, "verify_sources", verify_under_fence)
        try:
            with watchdog():
                authorize_answer_send(runtime, context.state, "test-call")
            assert checked == [True]
        finally:
            await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("history_max_turns", [0, 8])
@pytest.mark.parametrize("timeout_s", [0.1, 5])
def test_real_report_purge_does_not_deadlock_new_session_answer(env, history_max_turns, timeout_s):
    async def scenario():
        runtime = harness.service(env)
        source = harness.add_report(env)
        purge_deleted_report(env.kb, OWNER, source)
        session = env.kb.create_session(OWNER)
        original.seed(env, session)
        context, _ = harness.context_for(env, runtime, session=session)
        sent = []
        try:
            async with OpenAICompatibleAnswerLLMClient(
                AnswerLLMConfig(
                    api_key="mock-key", timeout_s=timeout_s, history_max_turns=history_max_turns
                ),
                transport=httpx.MockTransport(
                    lambda request: sent.append(request) or original.response("allowed")
                ),
            ) as client:
                with watchdog():
                    chunks = [
                        chunk
                        async for chunk in build_answer_generator(client)(
                            context=context, query="hello", evidence=harness.SkillOutput({})
                        )
                    ]
            if timeout_s == 0.1:
                # A busy runner may exhaust this intentionally tiny provider
                # budget. It must still return (success or the normal fallback)
                # without blocking the event loop or retrying the HTTP call.
                assert len(sent) <= 1
                assert chunks[0]["text"] in {
                    "allowed",
                    "No matching evidence was found in the enabled sources.",
                }
            else:
                assert len(sent) == 1 and chunks[0]["text"] == "allowed"
        finally:
            await runtime.aclose()

    asyncio.run(scenario())
