"""Durable owner-only recovery DTOs; no provider, reservation, or execution on reads."""

import asyncio
import json
from uuid import uuid4

import pytest
import test_agent_runtime_and_sse as harness
import test_phase2c_backend_glue as glue

from research_workbench.agent_runtime import AgentRuntimeError, AgentRuntimeService
from research_workbench.agent_runtime import engine as runtime_module
from research_workbench.agent_runtime.sse import REPLAY_EVENTS, safe_error_payload
from research_workbench.agent_storage import ControlPlaneStore, UserKBStore
from research_workbench.agent_storage.cold_retention import archive_inactive_sessions
from research_workbench.agent_storage.revocation_log import record_revocation

env = harness.env
no_network = harness.no_network
templates, worlds, published_env = glue.templates, glue.worlds, glue.env
OWNER, OTHER, ADMIN = harness.OWNER, harness.OTHER, harness.ADMIN

TURN_FIELDS = {
    "turnId",
    "sessionId",
    "state",
    "errorCode",
    "retryable",
    "settlementState",
    "lastEventId",
    "eventsUrl",
    "createdAt",
    "completedAt",
    "userMessageId",
    "references",
    "referencesUnavailable",
    "replayStartSeq",
    "retryInput",
    "requestedSkill",
    "excludedFileIds",
    "sourceNotices",
}


@pytest.fixture
def runtime(env):
    value = harness.service(env)
    yield value
    asyncio.run(value.aclose())


def failed(
    env,
    runtime,
    *,
    body=None,
    code="provider_unavailable",
    settled=True,
    state="failed",
    session=None,
):
    session = session or env.kb.create_session(OWNER, study_id=env.studies[OWNER])
    row = env.ledger.reserve_turn(
        OWNER,
        session,
        body or {"message": "Original question"},
        idempotency_key=str(uuid4()),
        authz_version=1,
    )
    runtime.journal.update_metadata(OWNER, row["turn_id"], errorCode=code)
    if settled:
        env.ledger.settle_turn_if_reconciled(
            row["turn_id"],
            error_code="cancelled" if state == "cancelled" else "provider_unavailable",
        )
    runtime.journal.append(
        OWNER,
        row["turn_id"],
        "turn.completed",
        dict(status=state, settlementState="settled" if settled else "pending"),
    )
    return row


def many_turns(env, runtime, count=123):
    """One transaction seeds tied timestamps without spending quota on 123 API writes."""
    first = failed(env, runtime, state="cancelled", code="cancelled")
    template = env.ledger.turn(first["turn_id"])
    columns = list(template)
    identities = [first["turn_id"]]
    with env.control.transaction() as control, env.kb.transaction(OWNER):
        for index in range(1, count):
            identity = str(uuid4())
            values = template | dict(
                turn_id=identity, idempotency_digest=identity, created_at=env.clock() + index // 4
            )
            control.execute(
                f"INSERT INTO wb_agent_usage_ledger({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",
                [values[key] for key in columns],
            )
            env.kb.create_turn(
                OWNER, first["session_id"], identity, state="completed", now=values["created_at"]
            )
            env.kb.append_message(
                OWNER,
                first["session_id"],
                "private pagination body",
                role="user",
                turn_id=identity,
                message_id=identity + ":user",
                now=values["created_at"],
            )
            identities.append(identity)
    return first["session_id"], identities


def test_single_dto_and_bounded_stable_session_pages(env, runtime, monkeypatch):
    session, identities = many_turns(env, runtime)
    app, api = harness.app_for(env)
    monkeypatch.setattr(
        api.ledger, "reserve_turn", lambda *_a, **_k: pytest.fail("read reserved a turn")
    )
    monkeypatch.setattr(api, "start_turn", lambda *_a, **_k: pytest.fail("read started execution"))
    with harness.OfflineClient(
        app, base_url=harness.ORIGIN, headers=harness.headers(env)
    ) as client:
        single = client.get(f"/api/agent/turns/{identities[0]}")
        assert single.status_code == 200
        assert set(single.json()) == TURN_FIELDS and "turns" not in single.json()
        detail = client.get(f"/api/agent/sessions/{session}").json()
        assert len(detail["turns"]) == 50 and detail["turnsNextCursor"]
        seen, cursor = list(detail["turns"]), detail["turnsNextCursor"]
        while cursor:
            page = client.get(
                f"/api/agent/sessions/{session}", params={"turns_cursor": cursor}
            ).json()
            assert 0 < len(page["turns"]) <= 50
            seen.extend(page["turns"])
            cursor = page["turnsNextCursor"]
        assert len(seen) == len({turn["turnId"] for turn in seen}) == 123
        assert {turn["turnId"] for turn in seen} == set(identities)
        assert [(turn["createdAt"], turn["turnId"]) for turn in seen] == sorted(
            [(turn["createdAt"], turn["turnId"]) for turn in seen], reverse=True
        )
        capped = client.get(f"/api/agent/sessions/{session}", params={"turns_limit": 500}).json()
        assert len(capped["turns"]) == 100
        assert (
            len(
                client.get(f"/api/agent/sessions/{session}", params={"turns_limit": 7}).json()[
                    "turns"
                ]
            )
            == 7
        )
    assert api.states == {}
    asyncio.run(api.aclose())


@pytest.mark.parametrize("limit", [1, 50, 100])
def test_old_active_turn_is_pinned_on_first_page_without_losing_history(env, runtime, limit):
    session, identities = many_turns(env, runtime)
    active = identities[0]
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_turns SET state='running',completed_at=NULL,created_at=? WHERE turn_id=?",
            (env.clock() - 100, active),
        )
    with env.control.transaction() as db:
        db.execute(
            "UPDATE wb_agent_usage_ledger SET state='running',started=1 WHERE turn_id=?", (active,)
        )
    detail = runtime.session_detail(OWNER, session, turns_limit=limit)
    assert len(detail["turns"]) == limit
    assert active in {turn["turnId"] for turn in detail["turns"]}
    seen = [turn["turnId"] for turn in detail["turns"]]
    cursor = detail["turnsNextCursor"]
    # The pinned turn may finish between pages; the cursor still excludes it.
    with env.kb.transaction(OWNER) as db:
        db.execute("UPDATE agent_turns SET state='completed' WHERE turn_id=?", (active,))
    while cursor:
        page = runtime.session_detail(OWNER, session, turns_cursor=cursor, turns_limit=100)
        seen.extend(turn["turnId"] for turn in page["turns"])
        cursor = page["turnsNextCursor"]
    assert len(seen) == len(set(seen)) == 123
    assert set(seen) == set(identities)


@pytest.mark.parametrize(
    "params",
    [
        [("turns_limit", "0")],
        [("turns_limit", "-1")],
        [("turns_limit", "no")],
        [("turns_limit", "2"), ("turns_limit", "3")],
        [("turns_cursor", "broken")],
        [("turns_cursor", "")],
        [("unrecognized", "1")],
    ],
)
def test_bad_turn_pagination_is_rejected(env, params):
    row = harness.reserve(env)
    app, api = harness.app_for(env)
    with harness.OfflineClient(
        app, base_url=harness.ORIGIN, headers=harness.headers(env)
    ) as client:
        assert (
            client.get(f"/api/agent/sessions/{row['session_id']}", params=params).status_code == 400
        )
    asyncio.run(api.aclose())


def test_cursor_is_bound_to_session(env, runtime):
    session, _ = many_turns(env, runtime, count=3)
    cursor = runtime.session_detail(OWNER, session, turns_limit=1)["turnsNextCursor"]
    other = env.kb.create_session(OWNER)
    with pytest.raises(AgentRuntimeError, match="invalid_request"):
        runtime.session_detail(OWNER, other, turns_cursor=cursor)


def test_summary_never_loads_turns_or_request_bodies(env, runtime, monkeypatch):
    row = failed(env, runtime)
    statements = []
    monkeypatch.setattr(
        runtime, "turn_payload", lambda *_a, **_k: pytest.fail("index loaded a turn")
    )
    monkeypatch.setattr(
        runtime.journal, "metadata", lambda *_a, **_k: pytest.fail("index loaded request metadata")
    )
    with env.kb.connection(OWNER) as db:
        db.set_trace_callback(statements.append)
        try:
            from starlette.datastructures import QueryParams

            result = runtime.sessions.list(OWNER, QueryParams())
        finally:
            db.set_trace_callback(None)
    assert result["sessions"][0]["sessionId"] == row["session_id"]
    assert "turns" not in result["sessions"][0]
    assert not any(
        "agent_turns" in sql or "agent_tool_calls" in sql or "SELECT * FROM agent_messages" in sql
        for sql in statements
    )


def test_restart_recovers_five_states_from_durable_data_without_hydrating_execution(
    env, runtime, monkeypatch
):
    rows = {}
    for state in ("prepared", "running", "completed", "failed", "cancelled"):
        row = harness.reserve(env)
        identity = row["turn_id"]
        if state != "prepared":
            runtime.journal.append(
                OWNER, identity, "turn.started", dict(sessionId=row["session_id"])
            )
            with env.kb.transaction(OWNER) as db:
                db.execute("UPDATE agent_turns SET state='running' WHERE turn_id=?", (identity,))
            env.control.mark_turn_running(identity)
        if state in {"completed", "failed", "cancelled"}:
            if state == "failed":
                runtime.journal.update_metadata(OWNER, identity, errorCode="provider_unavailable")
            env.ledger.settle_turn_if_reconciled(identity)
            runtime.journal.append(
                OWNER, identity, "turn.completed", dict(status=state, settlementState="settled")
            )
        rows[state] = row
    runtime.states.clear()
    env.kb.pool.close_all()
    control = ControlPlaneStore(env.control.database_path, clock=env.clock)
    kb = UserKBStore(env.kb.data_dir, clock=env.clock)
    recovered = AgentRuntimeService(control_store=control, kb_store=kb, clock=env.clock)
    for target, name in (
        (recovered, "state"),
        (recovered, "start_turn"),
        (recovered.ledger, "reserve_turn"),
        (recovered, "reconcile_disconnect_deadline"),
    ):
        monkeypatch.setattr(
            target, name, lambda *_a, **_k: pytest.fail("read entered execution/reconciliation")
        )
    try:
        for state, row in rows.items():
            payload = recovered.turn_payload(OWNER, row["turn_id"])
            assert set(payload) == TURN_FIELDS
            assert payload["state"] == state
            assert payload["settlementState"] == (
                "pending" if state in {"prepared", "running"} else "settled"
            )
            seq = 0 if state == "prepared" else 1 if state == "running" else 2
            assert payload["lastEventId"] == (f"{row['turn_id']}:{seq}" if seq else None)
            assert payload["replayStartSeq"] == 1
            assert payload["createdAt"].endswith("Z")
            assert (payload["completedAt"] is not None) == (
                state in {"completed", "failed", "cancelled"}
            )
            assert payload["userMessageId"] == row["turn_id"] + ":user"
            assert payload["errorCode"] == {
                "failed": "provider_unavailable",
                "cancelled": "cancelled",
            }.get(state)
            assert recovered.session_detail(OWNER, row["session_id"])["turns"] == [payload]
        assert recovered.states == {}
    finally:
        asyncio.run(recovered.aclose())
        kb.pool.close_all()


@pytest.mark.parametrize("source", ["metadata", "ledger", "journal"])
@pytest.mark.parametrize(
    "code", ["stream_start_timeout", "provider_unavailable", "traceback secret-api-key"]
)
def test_error_codes_are_durable_and_allowlisted(env, runtime, source, code):
    row = failed(env, runtime, code=None)
    identity = row["turn_id"]
    if source == "metadata":
        runtime.journal.update_metadata(OWNER, identity, errorCode=code)
    elif source == "ledger":
        with env.control.transaction() as db:
            db.execute(
                "UPDATE wb_agent_usage_ledger SET error_code=? WHERE turn_id=?", (code, identity)
            )
    else:
        with env.control.transaction() as db:
            db.execute(
                "UPDATE wb_agent_usage_ledger SET error_code=NULL WHERE turn_id=?", (identity,)
            )
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "INSERT INTO agent_turn_events VALUES(?,2,'error',?,'[]',?)",
                (
                    identity,
                    json.dumps(dict(code=code, message="never return this private error")),
                    env.clock(),
                ),
            )
        runtime.journal.update_metadata(OWNER, identity, lastSeq=2)
    payload = runtime.turn_payload(OWNER, identity)
    assert payload["errorCode"] == ("internal_error" if "secret" in code else code)
    assert "secret-api-key" not in json.dumps(payload)
    assert "private error" not in json.dumps(payload)


def test_old_cancelled_is_not_backfilled_and_reads_do_not_write(env, runtime, monkeypatch):
    row = failed(env, runtime, state="cancelled", code=None)
    with env.control.transaction() as db:
        db.execute(
            "UPDATE wb_agent_usage_ledger SET error_code=NULL WHERE turn_id=?", (row["turn_id"],)
        )
    with env.kb.connection(OWNER) as db:
        before = [tuple(value) for value in db.execute("SELECT * FROM agent_tool_calls")]
        events = [tuple(value) for value in db.execute("SELECT * FROM agent_turn_events")]
    monkeypatch.setattr(
        runtime, "state", lambda *_a, **_k: pytest.fail("read hydrated execution state")
    )
    for _ in range(2):
        assert asyncio.run(runtime.turn_status(OWNER, row["turn_id"]))["errorCode"] == "cancelled"
        runtime.session_detail(OWNER, row["session_id"])
    with env.kb.connection(OWNER) as db:
        assert [tuple(value) for value in db.execute("SELECT * FROM agent_tool_calls")] == before
        assert [tuple(value) for value in db.execute("SELECT * FROM agent_turn_events")] == events


@pytest.mark.parametrize("window", ["count", "time", "removed", "tail", "gap"])
def test_replay_bounds_use_persistent_high_water_and_retention(env, runtime, window):
    row = harness.reserve(env)
    identity = row["turn_id"]
    high = REPLAY_EVENTS + 20 if window == "count" else 6
    with env.kb.transaction(OWNER) as db:
        for seq in range(1, high + 1):
            at = env.clock() - 601 if window == "time" else env.clock()
            db.execute(
                "INSERT INTO agent_turn_events VALUES(?,?,'thinking.delta',?,'[]',?)",
                (identity, seq, json.dumps(dict(phase="planning", status="in_progress")), at),
            )
        if window in {"removed", "tail"}:
            db.execute("DELETE FROM agent_turn_events WHERE turn_id=? AND seq<=3", (identity,))
        if window == "tail":
            db.execute("DELETE FROM agent_turn_events WHERE turn_id=? AND seq=?", (identity, high))
        if window == "gap":
            db.execute("DELETE FROM agent_turn_events WHERE turn_id=? AND seq=3", (identity,))
    runtime.journal.update_metadata(OWNER, identity, lastSeq=high, firstSeq=1)
    payload = runtime.turn_payload(OWNER, identity)
    assert payload["lastEventId"] == f"{identity}:{high}"
    assert (
        payload["replayStartSeq"]
        == {"count": 21, "time": high + 1, "removed": 4, "tail": high + 1, "gap": 4}[window]
    )


@pytest.mark.parametrize(
    "settled,code,expected",
    [
        (True, "provider_unavailable", True),
        (True, "stream_start_timeout", True),
        (True, "cancelled", True),
        (False, "provider_unavailable", False),
        (True, "forbidden", False),
        (True, "version_conflict", False),
        (True, "not_found", False),
    ],
)
def test_retry_needs_terminal_settlement_and_allowed_error(env, runtime, settled, code, expected):
    row = failed(
        env,
        runtime,
        code=code,
        settled=settled,
        body={
            "message": "metadata question",
            "tool": "note_lookup",
            "arguments": {"query": "lookup"},
            "_runtime": {"secret": "never return"},
        },
    )
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_messages SET body='Preferred linked question' WHERE message_id=?",
            (row["turn_id"] + ":user",),
        )
    payload = runtime.turn_payload(OWNER, row["turn_id"])
    assert payload["retryable"] is expected
    if expected:
        assert payload["retryInput"] == dict(
            message="Preferred linked question",
            tool="note_lookup",
            arguments={"query": "lookup"},
            references=[],
        )
    else:
        assert payload["retryInput"] is None
    assert "_runtime" not in json.dumps(payload)
    assert "never return" not in json.dumps(payload)


@pytest.mark.parametrize(
    "body",
    [
        {"tool": "_runtime", "arguments": {}},
        {"tool": "note_lookup", "arguments": {"owner": OTHER}},
        {"tool": "note_lookup", "arguments": {"query": {"bypass": True}}},
        {"tool": "note_lookup", "arguments": {"unrecognized": "secret"}},
        {"arguments": {"query": "orphan argument"}},
    ],
)
def test_retry_reapplies_the_tool_allowlist(env, runtime, body):
    row = failed(env, runtime, body=dict(message="Question", **body))
    result = runtime.turn_payload(OWNER, row["turn_id"])
    assert result["retryable"] is False and result["retryInput"] is None


@pytest.mark.parametrize("owner", [OTHER, ADMIN])
def test_other_owner_and_admin_cannot_read_private_recovery(env, runtime, owner):
    row = failed(env, runtime)
    app, api = harness.app_for(env, owner=owner)
    with harness.OfflineClient(
        app, base_url=harness.ORIGIN, headers=harness.headers(env, owner)
    ) as client:
        assert client.get(f"/api/agent/turns/{row['turn_id']}").status_code == 404
        assert client.get(f"/api/agent/sessions/{row['session_id']}").status_code == 404
    asyncio.run(api.aclose())


def failed_published(env, chips):
    turn = env.reserve(
        "Question about original section", tool="decompose_report", arguments={}, references=chips
    )
    runtime = env.runtime
    runtime.journal.update_metadata(OWNER, turn["turnId"], errorCode="provider_unavailable")
    runtime.ledger.settle_turn_if_reconciled(turn["turnId"], error_code="provider_unavailable")
    runtime.journal.append(
        OWNER, turn["turnId"], "turn.completed", dict(status="failed", settlementState="settled")
    )
    return turn


def test_valid_section_reference_keeps_original_version_and_safe_retry(published_env):
    env = published_env
    identity, tree, chip = glue.published(env)
    node = tree.at_level(3)[0]
    chip.update(kind="section", jsonPointer=node.source_path)
    turn = failed_published(env, [chip])
    payload = env.request("GET", f"/api/agent/turns/{turn['turnId']}").json()
    assert payload["references"][0]["reportId"] == identity
    assert payload["references"][0]["reportVersion"] == chip["reportVersion"]
    assert payload["references"][0]["jsonPointer"] == node.source_path
    assert payload["referencesUnavailable"] is False
    assert payload["retryInput"]["references"] == payload["references"]
    assert set(payload["retryInput"]) == {"message", "tool", "arguments", "references"}
    assert "nodeIds" not in payload["references"][0]


@pytest.mark.parametrize(
    "tool,key",
    [
        ("decompose_report", "reportId"),
        ("decompose_report", "resourceId"),
        ("report_section_reader", "resourceId"),
        ("compare_reports", "reportIds"),
        ("compare_reports", "resourceIds"),
    ],
)
@pytest.mark.parametrize("fault", [None, "version", "deleted", "owner", "archived", "legacy"])
def test_direct_report_arguments_pin_original_versions_after_unstarted_timeout(
    published_env, tool, key, fault
):
    env = published_env
    identity, tree, chip = glue.published(env)
    # A source identity survives publication of a new tree; old node IDs need not.
    resource = identity if fault == "version" else tree.at_level(3)[0].node_id
    if key in {"reportIds", "resourceIds"}:
        other_id, other_tree, _ = glue.published(env)
        values = (
            [identity, other_id]
            if key == "reportIds"
            else [resource, other_id if fault == "version" else other_tree.at_level(3)[0].node_id]
        )
        arguments = {key: values}
    else:
        arguments = {key: identity if key == "reportId" else resource}
    turn = env.reserve("Direct report question", tool=tool, arguments=arguments, references=[])
    turn_id = turn["turnId"]
    with env.kb.connection(OWNER) as db:
        snapshots = env.runtime.journal.metadata(db, turn_id)["reportArgumentVersions"]
    assert snapshots[0]["reportId"] == identity
    assert snapshots[0]["reportVersion"] == chip["reportVersion"]
    assert len(snapshots) == (2 if tool == "compare_reports" else 1)
    env.clock.value += 61
    assert env.runtime.ledger.release_if_unstarted(turn_id, expired_only=True)
    if fault == "legacy":
        env.runtime.journal.update_metadata(OWNER, turn_id, reportArgumentVersions=None)
    elif fault:
        change = {
            "version": "report_version='replacement-version'",
            "deleted": "delete_requested_at=1",
            "owner": f"owner_user_id='{OTHER}'",
            "archived": "archive_state='archived'",
        }[fault]
        # For comparison, invalidate the second target to verify every argument is pinned.
        changed_id = other_id if tool == "compare_reports" else identity
        with env.control.transaction() as db:
            db.execute(f"UPDATE wb_research_reports SET {change} WHERE report_id=?", (changed_id,))
        if fault == "version":
            env.event(changed_id, "report_ready")
            assert env.outbox.run_once()["failed"] == 0
            # The vulnerable unversioned path really can resolve the healthy new index.
            current = env.runtime.references.report(OWNER, report_id=changed_id)
            assert current["report"]["report_version"] == "replacement-version"
    for path in (f"/api/agent/turns/{turn_id}", f"/api/agent/sessions/{env.session}"):
        response = env.request("GET", path)
        assert response.status_code == 200, response.text
        payload = response.json()
        if "turns" in payload:
            payload = next(item for item in payload["turns"] if item["turnId"] == turn_id)
        assert set(payload) == TURN_FIELDS
        assert payload["errorCode"] == "stream_start_timeout"
        assert payload["settlementState"] == "settled"
        assert payload["references"] == []
        assert payload["referencesUnavailable"] is (fault is not None)
        assert payload["retryable"] is (fault is None)
        assert payload["retryInput"] == (
            dict(message="Direct report question", tool=tool, arguments=arguments, references=[])
            if fault is None
            else None
        )
        assert "reportArgumentVersions" not in json.dumps(payload)
        assert "replacement-version" not in json.dumps(payload)
    row = env.runtime.ledger.turn(turn_id)
    assert row["started"] == row["charged_turn"] == row["actual_tokens"] == 0


def test_recovered_materialization_never_invents_original_argument_versions(
    published_env, monkeypatch
):
    env = published_env
    identity, _, _ = glue.published(env)
    body = dict(
        message="Interrupted create", tool="decompose_report", arguments={"reportId": identity}
    )
    snapshots = env.runtime.references.snapshot_arguments(OWNER, body["tool"], body["arguments"])
    ledger = env.runtime.ledger
    materialize = ledger._materialize

    def crash(*_args):
        raise RuntimeError("simulated private materialization failure")

    monkeypatch.setattr(ledger, "_materialize", crash)
    with pytest.raises(RuntimeError, match="materialization failure"):
        ledger.reserve_turn(
            OWNER,
            env.session,
            body,
            idempotency_key="interrupted-report-create",
            authz_version=1,
            report_argument_versions=snapshots,
        )
    monkeypatch.setattr(ledger, "_materialize", materialize)
    row = ledger.reserve_turn(
        OWNER,
        env.session,
        body,
        idempotency_key="interrupted-report-create",
        authz_version=1,
        report_argument_versions=snapshots,
    )
    with env.kb.connection(OWNER) as db:
        assert env.runtime.journal.metadata(db, row["turn_id"])["reportArgumentVersions"] is None
    env.clock.value += 61
    assert ledger.release_if_unstarted(row["turn_id"], expired_only=True)
    payload = env.runtime.turn_payload(OWNER, row["turn_id"])
    assert payload["referencesUnavailable"] is True
    assert payload["retryInput"] is None and payload["retryable"] is False


@pytest.mark.parametrize(
    "fault",
    [
        "deleted",
        "revoked",
        "private_tombstone",
        "study",
        "owner",
        "version",
        "node",
        "disabled",
        "archived",
        "expired",
        "summary_only",
        "missing_version",
    ],
)
def test_reference_revalidation_drops_only_invalid_chips_without_leaking_old_labels(
    published_env, fault
):
    env = published_env
    identity, tree, chip = glue.published(env)
    _, _, safe = glue.published(env)
    chip.update(
        kind="section",
        jsonPointer=tree.at_level(3)[0].source_path,
        label="old-private-label-89137",
        sectionTitle="old-private-excerpt-89137",
    )
    turn = failed_published(env, [chip, safe])
    if fault in {"deleted", "owner", "version", "archived", "expired"}:
        change = {
            "deleted": "delete_requested_at=1",
            "owner": f"owner_user_id='{OTHER}'",
            "version": "report_version='new-version'",
            "archived": "archive_state='archived'",
            "expired": f"user_readable_until={env.clock()}",
        }[fault]
        with env.control.transaction() as db:
            db.execute(f"UPDATE wb_research_reports SET {change} WHERE report_id=?", (identity,))
    elif fault == "revoked":
        record_revocation(env.kb.data_dir, kind="report", owner_user_id=OWNER, target_id=identity)
    elif fault == "private_tombstone":
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "INSERT INTO kb_tombstones VALUES('report',?,1,1,?)", (identity, env.clock())
            )
    elif fault == "study":
        with env.control.transaction() as db:
            db.execute(
                "UPDATE wb_research_reports SET study_id=? WHERE report_id=?",
                (env.studies[OTHER]["id"], identity),
            )
    elif fault == "node":
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "INSERT INTO kb_tombstones VALUES('node',?,1,1,?)",
                (tree.at_level(3)[0].node_id, env.clock()),
            )
    elif fault == "summary_only":
        with env.kb.transaction(OWNER) as db:
            db.execute("UPDATE kb_sources SET state='summary_only' WHERE source_id=?", (identity,))
    elif fault == "disabled":
        env.control.upsert_project_settings(OWNER, env.study["id"], use_reports=False)
    elif fault == "missing_version":
        with env.kb.connection(OWNER) as db:
            request = env.runtime.journal.metadata(db, turn["turnId"])["request"]
        request["references"][0].pop("reportVersion")
        env.runtime.journal.update_metadata(OWNER, turn["turnId"], request=request)
    payload = env.request("GET", f"/api/agent/turns/{turn['turnId']}").json()
    assert payload["referencesUnavailable"] is True, payload
    assert payload["retryable"] is False and payload["retryInput"] is None
    # Native revocation erases the whole request. Do not revive erased chips.
    assert len(payload["references"]) == (0 if fault in {"disabled", "revoked"} else 1)
    assert "old-private-label" not in json.dumps(payload)
    assert "old-private-excerpt" not in json.dumps(payload)
    assert "new-version" not in json.dumps(payload)


@pytest.mark.parametrize("boundary", ["turn", "session"])
@pytest.mark.parametrize("revocation", ["reference", "session", "member", "message"])
def test_final_serialization_rechecks_concurrent_revocation(
    published_env, monkeypatch, boundary, revocation
):
    env = published_env
    identity, _, chip = glue.published(env)
    chip["label"] = "late-private-reference"
    turn = failed_published(env, [chip])
    runtime = env.runtime
    name = "turn_payload" if boundary == "turn" else "session_detail"
    original = getattr(runtime, name)
    fired = False

    def race(*args, **kwargs):
        nonlocal fired
        result = original(*args, **kwargs)
        if not fired:
            fired = True
            if revocation == "reference":
                record_revocation(
                    env.kb.data_dir, kind="report", owner_user_id=OWNER, target_id=identity
                )
            elif revocation == "session":
                with env.kb.transaction(OWNER) as db:
                    db.execute(
                        "UPDATE agent_sessions SET deleted_at=? WHERE session_id=?",
                        (env.clock(), env.session),
                    )
            elif revocation == "member":
                with env.control.transaction() as db:
                    db.execute(
                        "UPDATE wb_auth_members SET status='disabled',authz_version=authz_version+1 WHERE user_id=?",
                        (OWNER,),
                    )
            else:
                with env.kb.transaction(OWNER) as db:
                    db.execute(
                        "INSERT INTO kb_tombstones VALUES('message',?,1,1,?)",
                        (turn["turnId"] + ":user", env.clock()),
                    )
        return result

    monkeypatch.setattr(runtime, name, race)
    path = (
        f"/api/agent/turns/{turn['turnId']}"
        if boundary == "turn"
        else f"/api/agent/sessions/{env.session}"
    )
    response = env.request("GET", path)
    if revocation in {"session", "member"}:
        assert response.status_code in {401, 403, 404}
        assert "Question about original section" not in response.text
    else:
        assert response.status_code == 200, response.text
        payload = response.json() if boundary == "turn" else response.json()["turns"][0]
        assert payload["retryable"] is False and payload["retryInput"] is None
        if revocation == "reference":
            assert payload["references"] == [] and payload["referencesUnavailable"] is True
            assert "late-private-reference" not in response.text
        elif boundary == "session":
            assert response.json()["messages"][0]["sourceRedacted"] is True


def test_cold_turn_dtos_use_redacted_archive_and_disable_retry(published_env):
    env = published_env
    identity, _, chip = glue.published(env)
    chip["label"] = "cold-private-label"
    turn = failed_published(env, [chip])
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 1
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT COUNT(*) FROM agent_turns").fetchone()[0] == 0
    payload = env.request("GET", f"/api/agent/turns/{turn['turnId']}").json()
    assert payload["state"] == "failed" and payload["retryInput"] is None
    detail = env.request("GET", f"/api/agent/sessions/{env.session}").json()
    assert detail["turns"] == [payload]
    with env.control.transaction() as db:
        db.execute(
            "UPDATE wb_research_reports SET archive_state='archived' WHERE report_id=?", (identity,)
        )
    payload = env.request("GET", f"/api/agent/turns/{turn['turnId']}").json()
    assert payload["referencesUnavailable"] is True and payload["references"] == []
    assert "cold-private-label" not in json.dumps(payload)
    assert payload["retryInput"] is None


def test_cold_summary_streams_a_count_without_materializing_recovery(env, runtime, monkeypatch):
    row = failed(env, runtime)
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 1
    monkeypatch.setattr(
        runtime_module,
        "load_cold_session",
        lambda *_a, **_k: pytest.fail("summary materialized an archive"),
    )
    monkeypatch.setattr(
        runtime, "turn_payload", lambda *_a, **_k: pytest.fail("summary projected a turn")
    )
    result = runtime.sessions.summary(OWNER, row["session_id"])
    assert result["messageCount"] == 1 and "turns" not in result


def test_error_event_fallback_uses_safe_code_only(env, runtime):
    row = harness.reserve(env)
    runtime.journal.append(
        OWNER, row["turn_id"], "error", safe_error_payload("provider_unavailable")
    )
    assert runtime.turn_payload(OWNER, row["turn_id"])["errorCode"] == "provider_unavailable"


def test_pending_completion_is_not_settled_by_a_read(env, runtime, monkeypatch):
    row = failed(env, runtime, settled=False)
    runtime.journal.update_metadata(OWNER, row["turn_id"], completionPending=True)
    before = env.ledger.turn(row["turn_id"])
    monkeypatch.setattr(
        runtime.ledger,
        "settle_turn_if_reconciled",
        lambda *_a, **_k: pytest.fail("read settled accounting"),
    )
    payload = runtime.turn_payload(OWNER, row["turn_id"])
    assert payload["settlementState"] == "pending" and payload["retryInput"] is None
    assert env.ledger.turn(row["turn_id"]) == before
    with env.kb.connection(OWNER) as db:
        assert runtime.journal.metadata(db, row["turn_id"])["completionPending"] is True


def test_missing_revoked_user_message_cannot_fall_back_to_metadata(env, runtime):
    row = failed(env, runtime)
    with env.kb.transaction(OWNER) as db:
        db.execute("DELETE FROM agent_messages WHERE turn_id=?", (row["turn_id"],))
        db.execute(
            "INSERT INTO kb_tombstones VALUES('message',?,1,1,?)",
            (row["turn_id"] + ":user", env.clock()),
        )
    result = runtime.turn_payload(OWNER, row["turn_id"])
    assert result["retryable"] is False and result["retryInput"] is None


def test_final_retry_check_does_not_invent_options_after_request_erasure(env, runtime):
    row = failed(
        env,
        runtime,
        body=dict(message="Question", tool="note_lookup", arguments={"query": "original options"}),
    )
    payload = runtime.turn_payload(OWNER, row["turn_id"])
    assert payload["retryable"] is True
    assert payload["requestedSkill"] == "note_lookup"
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_tool_calls SET output_json='{}' WHERE call_id=?",
            (row["turn_id"] + ":runtime",),
        )
    runtime.revalidate_turn_payload(OWNER, payload)
    assert payload["retryable"] is False and payload["retryInput"] is None
    assert payload["referencesUnavailable"] is True
    assert payload["requestedSkill"] is None


@pytest.mark.parametrize("kind", ["note", "daily_report"])
@pytest.mark.parametrize("fault", ["valid", "blocked", "foreign_study"])
def test_nonreport_references_are_also_reauthorized(env, runtime, kind, fault):
    if kind == "note":
        source = harness.add_report(env)
        note = env.kb.upsert_highlight_note(
            OWNER,
            source_app="reader",
            external_note_id="recovery",
            source_id=source,
            version=1,
            note_markdown="private note",
        )
        chip = dict(
            id="reference", kind=kind, label="private reference label", noteId=note["note_id"]
        )
    else:
        source = "daily-recovery"
        env.kb.upsert_kb_source(
            OWNER, source, source_type="public_daily", study_id=env.studies[OWNER]
        )
        chip = dict(
            id="reference", kind=kind, label="private reference label", dailyReportId=source
        )
    chip["studyId"] = env.studies[OTHER] if fault == "foreign_study" else env.studies[OWNER]
    row = failed(env, runtime, body=dict(message="Question", references=[chip]))
    if fault == "blocked":
        with env.kb.transaction(OWNER) as db:
            db.execute("UPDATE kb_sources SET state='blocked' WHERE source_key=?", (source,))
    payload = runtime.turn_payload(OWNER, row["turn_id"])
    assert payload["referencesUnavailable"] is (fault != "valid")
    assert payload["retryable"] is (fault == "valid")
    assert payload["references"] == ([chip] if fault == "valid" else [])
    if fault != "valid":
        assert "private reference label" not in json.dumps(payload)


@pytest.mark.parametrize("fault", ["viewer", "foreign_project", "deleted_project"])
def test_retry_rechecks_current_owner_write_and_project_access(env, runtime, fault):
    body = dict(
        message="Question",
        tool="research_query",
        arguments=dict(
            projectId=env.studies[OTHER] if fault == "foreign_project" else env.studies[OWNER],
            query="Research",
            days=7,
        ),
    )
    row = failed(env, runtime, body=body)
    with env.control.transaction() as db:
        if fault == "viewer":
            db.execute("UPDATE wb_auth_members SET role='viewer' WHERE user_id=?", (OWNER,))
        elif fault == "deleted_project":
            db.execute(
                "INSERT INTO wb_research_tombstones VALUES('study',?,?,?,?, 'deleted')",
                (env.studies[OWNER], OWNER, env.studies[OWNER], env.clock()),
            )
    if fault == "deleted_project":
        with pytest.raises(AgentRuntimeError, match="not_found"):
            runtime.turn_payload(OWNER, row["turn_id"])
    else:
        payload = runtime.turn_payload(OWNER, row["turn_id"])
        assert payload["retryable"] is False and payload["retryInput"] is None


def test_legacy_private_turn_without_accounting_is_pending(env, runtime):
    session = env.kb.create_session(OWNER)
    identity = env.kb.create_turn(OWNER, session, state="failed")
    result = runtime.session_detail(OWNER, session)["turns"][0]
    assert result["turnId"] == identity and result["state"] == "failed"
    assert result["settlementState"] == "pending" and result["retryInput"] is None
    assert runtime.turn_payload(OWNER, identity) == result


def test_cold_turn_pagination_remains_bounded_and_stable(env, runtime):
    session, identities = many_turns(env, runtime)
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 100, inactive_seconds=0) == 1
    first = runtime.session_detail(OWNER, session)
    assert len(first["turns"]) == 50
    second = runtime.session_detail(
        OWNER, session, turns_limit=1000, turns_cursor=first["turnsNextCursor"]
    )
    assert len(second["turns"]) == 73 and second["turnsNextCursor"] is None
    assert {turn["turnId"] for turn in first["turns"] + second["turns"]} == set(identities)
    assert all(
        not turn["retryable"] and turn["retryInput"] is None
        for turn in first["turns"] + second["turns"]
    )
