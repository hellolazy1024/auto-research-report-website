"""Live-path replay work stays bounded without caching authorization decisions."""

import asyncio
from contextlib import contextmanager
from uuid import uuid4

import pytest
import test_agent_runtime_and_sse as runtime_tests
from test_agent_runtime_and_sse import OWNER

from research_workbench.agent_runtime import AgentRuntimeError
from research_workbench.agent_runtime.sse import EventJournal
from research_workbench.agent_storage import revocation_log as log
from research_workbench.auth.security import fingerprint

runtime_env = runtime_tests.env


@pytest.mark.parametrize("revoke", [False, True])
def test_connected_checkpoint_services_heartbeat_and_rechecks_revocation(runtime_env, revoke):
    env = runtime_env

    async def scenario():
        runtime = runtime_tests.service(env)
        row = runtime_tests.reserve(env)
        state = runtime.state(OWNER, row["turn_id"])
        state.auth_session_hash = fingerprint(env.tokens[OWNER])
        lease = env.control.acquire_stream_lease(
            OWNER,
            state.turn_id,
            auth_session_hash=state.auth_session_hash,
            connection_id=str(uuid4()),
            authz_version=state.authz_version,
            lease_seconds=runtime.streams.lease_seconds,
        )
        state.connection_id, state.fence = lease["connection_id"], lease["fence"]
        runtime.streams.refresh_execution_connection(state)
        env.clock.now += 1

        async def heartbeat():
            assert runtime.streams._lease_current(
                state, state.connection_id, state.fence, renew=True
            )
            if revoke:
                env.control.bump_authz_version(OWNER)

        task = asyncio.create_task(heartbeat())
        try:
            if revoke:
                with pytest.raises(AgentRuntimeError, match="authz_stale"):
                    await runtime.wait_connected(state)
            else:
                await runtime.wait_connected(state)
            assert task.done(), "synchronous checkpoints starved the queued SSE heartbeat"
            await task
            with env.control.connection() as db:
                current = db.execute("SELECT * FROM wb_agent_stream_leases").fetchone()
            if revoke:
                assert current is None
            else:
                assert current["lease_until"] > lease["lease_until"]
                assert current["fence"] == lease["fence"]
        finally:
            await task
            await runtime.aclose()

    asyncio.run(scenario())


def test_source_validation_gates_once_and_rereads_settings_and_revocations(
    runtime_env, monkeypatch
):
    env = runtime_env
    reports = [str(uuid4()), str(uuid4())]
    for report in reports:
        runtime_tests.add_report(env, report)
    session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
    journal = EventJournal(env.kb, clock=env.clock, control_store=env.control)
    connection = env.control.connection
    opened = []

    @contextmanager
    def counted():
        opened.append(True)
        with connection() as db:
            yield db

    monkeypatch.setattr(env.control, "connection", counted)
    assert journal.verify_sources(OWNER, reports, session_id=session)[0] == set(reports)
    assert len(opened) == 1
    env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_reports=False)
    with pytest.raises(AgentRuntimeError, match="stream_resume_unavailable"):
        journal.verify_sources(OWNER, reports, session_id=session)
    env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_reports=True)
    log.record_revocation(
        env.kb.data_dir, kind="report", owner_user_id=OWNER, target_id=reports[-1]
    )
    with pytest.raises(AgentRuntimeError, match="stream_resume_unavailable"):
        journal.verify_sources(OWNER, reports, session_id=session)


def test_session_summary_counts_without_loading_bodies_and_keeps_header_redaction(runtime_env):
    env = runtime_env
    report = str(uuid4())
    runtime_tests.add_report(env, report)
    session = env.kb.create_session(OWNER, study_id=env.studies[OWNER], title="private title")
    for _ in range(3):
        env.kb.append_message(OWNER, session, "private message", source_ids=(report,))
    with env.kb.transaction(OWNER) as db:
        env.kb._refs(db, (report,), "session", session, env.clock())
    runtime = runtime_tests.service(env)
    try:
        detail = runtime.session_detail(OWNER, session)
        statements = []
        with env.kb.connection(OWNER) as db:
            db.set_trace_callback(statements.append)
            try:
                summary = runtime.sessions.summary(OWNER, session)
            finally:
                db.set_trace_callback(None)
        assert summary == {
            key: value
            for key, value in detail.items()
            if key not in {"messages", "turns", "turnsNextCursor"}
        }
        assert summary["messageCount"] == 3
        assert any("SELECT count(*) FROM agent_messages" in sql for sql in statements)
        assert not any("SELECT * FROM agent_messages" in sql for sql in statements)
        with env.kb.transaction(OWNER) as db:
            db.execute("UPDATE kb_sources SET state='deleted' WHERE source_key=?", (report,))
        redacted = runtime.sessions.summary(OWNER, session)
        assert redacted["title"] == "" and redacted["messageCount"] == 3
        with pytest.raises(AgentRuntimeError, match="not_found"):
            runtime.sessions.summary(runtime_tests.OTHER, session)
    finally:
        asyncio.run(runtime.aclose())


def test_control_gate_validates_once_but_rechecks_pending_facts_under_writer(enrolled, monkeypatch):
    data = enrolled.database_path.parent
    snapshot = log._snapshot
    captured = []
    append_during_snapshot = False

    @contextmanager
    def observed(*args, **kwargs):
        nonlocal append_during_snapshot
        with snapshot(*args, **kwargs) as value:
            captured.append(True)
            if append_during_snapshot:
                append_during_snapshot = False
                log.record_revocation(
                    data,
                    kind="role_epoch",
                    owner_user_id=OWNER,
                    target_id=OWNER,
                    min_epoch=3,
                    role="viewer",
                    status="active",
                )
            yield value

    monkeypatch.setattr(log, "_snapshot", observed)
    assert enrolled.get_member_authz(OWNER)["authz_version"] == 1
    assert len(captured) == 1
    log.record_revocation(
        data,
        kind="role_epoch",
        owner_user_id=OWNER,
        target_id=OWNER,
        min_epoch=2,
        role="researcher",
        status="active",
    )
    append_during_snapshot = True
    member = enrolled.get_member_authz(OWNER)
    assert (member["authz_version"], member["role"]) == (3, "viewer")
    captured.clear()
    assert enrolled.get_member_authz(OWNER)["authz_version"] == 3
    assert len(captured) == 1
    # An unchanged checkpoint must not hide corruption on the next read.
    path = data / "revocations" / "control" / "revocations.jsonl"
    with path.open("ab") as stream:
        stream.write(b"corrupt frame\n")
    with pytest.raises(log.RevocationIntegrityError):
        enrolled.get_member_authz(OWNER)
