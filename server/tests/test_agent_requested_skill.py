"""Selected skills are immutable, allowlisted owner-only request metadata."""

import asyncio
import json
from contextlib import closing
from uuid import uuid4

import httpx
import pytest
import test_agent_runtime_and_sse as harness
import test_agent_turn_recovery as recovery

from research_workbench.agent_runtime.engine import SkillSpec
from research_workbench.agent_storage.cold_retention import (
    archive_inactive_sessions,
    load_cold_session,
)

env, runtime, no_network = recovery.env, recovery.runtime, recovery.no_network
OWNER, OTHER, ADMIN = harness.OWNER, harness.OTHER, harness.ADMIN
SKILLS = (
    "kb_decision_search",
    "report_section_reader",
    "note_lookup",
    "public_daily_search",
    "research_query",
    "decompose_report",
    "compare_reports",
)


def reserve(env, *, skill=None, session=None):
    body = dict(message="Selected request")
    if skill is not None:
        body.update(tool=skill, arguments={})
    return env.ledger.reserve_turn(
        OWNER,
        session or env.kb.create_session(OWNER, study_id=env.studies[OWNER]),
        body,
        idempotency_key=str(uuid4()),
        authz_version=1,
    )


@pytest.mark.parametrize("skill", [None, *SKILLS])
@pytest.mark.parametrize(
    "state", ["prepared", "running", "completed", "failed", "cancelled", "timeout"]
)
def test_skill_survives_all_states_and_service_restart(env, runtime, skill, state):
    row = reserve(env, skill=skill)
    identity = row["turn_id"]
    if state == "timeout":
        env.clock.now += 120
        assert env.ledger.release_if_unstarted(identity, expired_only=True, min_age_seconds=60)
    elif state != "prepared":
        env.control.mark_turn_running(identity)
        with env.kb.transaction(OWNER) as db:
            db.execute("UPDATE agent_turns SET state='running' WHERE turn_id=?", (identity,))
        if state != "running":
            env.ledger.settle_turn_if_reconciled(identity)
            if state == "failed":
                runtime.journal.update_metadata(OWNER, identity, errorCode="tool_failed")
            runtime.journal.append(
                OWNER, identity, "turn.completed", dict(status=state, settlementState="settled")
            )
    restored = harness.service(env)
    try:
        dto = restored.turn_payload(OWNER, identity)
        assert dto["requestedSkill"] == skill
        assert dto["state"] == ("cancelled" if state == "timeout" else state)
        assert "arguments" not in dto and "request" not in dto
        detail = restored.session_detail(OWNER, row["session_id"])
        assert detail["turns"][0]["requestedSkill"] == skill
        assert detail["messages"][0]["requestedSkill"] == skill
        assert restored.states == {}
        with env.kb.connection(OWNER) as db:
            assert restored.journal.metadata(db, identity)["request"].get("tool") == skill
    finally:
        asyncio.run(restored.aclose())


@pytest.mark.parametrize("skill", [None, *SKILLS])
def test_create_refresh_and_cancel_routes_keep_selected_skill(env, skill):
    app, api = harness.app_for(env)
    session = env.kb.create_session(OWNER, study_id=env.studies[OWNER])
    body = dict(message="Skill request" if skill else "@检索笔记 remains ordinary text")
    if skill:
        body.update(tool=skill, arguments={})
    try:
        with harness.OfflineClient(
            app, base_url=harness.ORIGIN, headers=harness.headers(env)
        ) as client:
            created = client.post(
                f"/api/agent/sessions/{session}/turns",
                json=body,
                headers={"Idempotency-Key": str(uuid4())},
            )
            assert created.status_code == 201
            identity = created.json()["turnId"]
            assert created.json()["requestedSkill"] == skill
            assert client.get(f"/api/agent/turns/{identity}").json()["requestedSkill"] == skill
            detail = client.get(f"/api/agent/sessions/{session}").json()
            assert detail["turns"][0]["requestedSkill"] == skill
            assert detail["messages"][0]["requestedSkill"] == skill
            cancelled = client.post(f"/api/agent/turns/{identity}/cancel")
            assert cancelled.status_code in {200, 202}
            assert cancelled.json()["requestedSkill"] == skill
            assert client.get(f"/api/agent/turns/{identity}").json()["requestedSkill"] == skill
    finally:
        asyncio.run(api.aclose())


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "unknown",
        "research_query_draft",
        "internal_secret_tool",
        "__proto__",
        1,
        True,
        [],
        {"private": "secret"},
    ],
)
def test_untrusted_or_internal_metadata_is_filtered(env, runtime, value):
    row = reserve(env)
    runtime.skills.registry.register(SkillSpec("internal_secret_tool", lambda: None))
    runtime.journal.update_metadata(OWNER, row["turn_id"], request=dict(message="safe", tool=value))
    dto = runtime.turn_payload(OWNER, row["turn_id"])
    detail = runtime.session_detail(OWNER, row["session_id"])
    assert dto["requestedSkill"] is None
    assert detail["turns"][0]["requestedSkill"] is None
    assert detail["messages"][0]["requestedSkill"] is None
    assert dto["retryInput"] is None
    assert "internal_secret_tool" not in json.dumps(detail)


@pytest.mark.parametrize("value", ["unknown", "__proto__", [], {}, 1])
def test_unknown_skill_is_rejected_before_creating_turn(env, value):
    app, api = harness.app_for(env)
    session = env.kb.create_session(OWNER)
    try:
        with harness.OfflineClient(
            app, base_url=harness.ORIGIN, headers=harness.headers(env)
        ) as client:
            response = client.post(
                f"/api/agent/sessions/{session}/turns",
                json=dict(message="Question", tool=value),
                headers={"Idempotency-Key": str(uuid4())},
            )
            assert response.status_code == 403
            assert api.session_detail(OWNER, session)["turns"] == []
    finally:
        asyncio.run(api.aclose())


@pytest.mark.parametrize(
    "stored_request", [None, [], "private raw input", {"arguments": {"tool": "note_lookup"}}]
)
def test_missing_or_malformed_request_cannot_invent_a_skill(env, runtime, stored_request):
    row = reserve(env, skill="note_lookup")
    runtime.journal.update_metadata(OWNER, row["turn_id"], request=stored_request)
    assert runtime.turn_payload(OWNER, row["turn_id"])["requestedSkill"] is None
    assert runtime.session_detail(OWNER, row["session_id"])["messages"][0]["requestedSkill"] is None


@pytest.mark.parametrize("state", ["completed", "failed", "cancelled"])
@pytest.mark.parametrize(
    "request_state",
    ["intact", "erased", "missing", "unreadable", "malformed", "nonobject", "unlisted", "partial"],
)
def test_final_skill_check_reloads_current_request(env, runtime, state, request_state):
    row = reserve(env, skill="note_lookup")
    identity = row["turn_id"]
    # An authorization failure is settled but cannot be retried; completion is also final.
    code = "authz_stale" if state == "failed" else None
    env.ledger.settle_turn_if_reconciled(identity, error_code=code)
    if code:
        runtime.journal.update_metadata(OWNER, identity, errorCode=code)
    runtime.journal.append(
        OWNER, identity, "turn.completed", dict(status=state, settlementState="settled")
    )
    payload = runtime.turn_payload(OWNER, identity)
    assert payload["requestedSkill"] == "note_lookup"
    assert payload["retryable"] is (state == "cancelled")
    if request_state != "intact":
        with env.kb.transaction(OWNER) as db:
            if request_state == "missing":
                db.execute("DELETE FROM agent_tool_calls WHERE call_id=?", (identity + ":runtime",))
            else:
                output = {
                    "erased": "{}",
                    "unreadable": "{",
                    "malformed": json.dumps(dict(request=[])),
                    "nonobject": "[]",
                    "unlisted": json.dumps(
                        dict(request=dict(message="Selected request", tool="internal_secret_tool"))
                    ),
                    "partial": json.dumps(dict(request=dict(tool="note_lookup"))),
                }[request_state]
                db.execute(
                    "UPDATE agent_tool_calls SET output_json=? WHERE call_id=?",
                    (output, identity + ":runtime"),
                )
    runtime.revalidate_turn_payload(OWNER, payload)
    assert payload["requestedSkill"] == ("note_lookup" if request_state == "intact" else None)
    if state == "cancelled" and request_state != "intact":
        assert payload["retryable"] is False and payload["retryInput"] is None


@pytest.mark.parametrize("state", ["completed", "failed", "cancelled"])
@pytest.mark.parametrize("erased", [False, True])
def test_final_skill_check_uses_current_redacted_cold_request(env, runtime, state, erased):
    source = harness.add_report(env)
    row = recovery.failed(
        env,
        runtime,
        state=state,
        body=dict(message="Cold skill", tool="note_lookup", arguments={}),
    )
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_tool_calls SET source_refs_json=? WHERE call_id=?",
            (json.dumps([source]), row["turn_id"] + ":runtime"),
        )
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 1
    payload = runtime.turn_payload(OWNER, row["turn_id"])
    assert payload["requestedSkill"] == "note_lookup"
    assert payload["retryable"] is False and payload["retryInput"] is None
    if erased:
        # The raw archive still contains the skill; only the current loader view is safe.
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "INSERT INTO kb_tombstones VALUES('source',?,1,1,?)",
                (source, env.clock()),
            )
    with closing(load_cold_session(env.kb, OWNER, row["session_id"], now=env.clock())) as records:
        current = next(
            record["row"]
            for record in records
            if record["table"] == "agent_tool_calls"
            and record["row"]["call_id"] == row["turn_id"] + ":runtime"
        )
        assert current.get("source_redacted", False) is erased
        assert ("request" not in json.loads(current["output_json"])) is erased
    runtime.revalidate_turn_payload(OWNER, payload)
    assert payload["requestedSkill"] == (None if erased else "note_lookup")
    assert payload["retryable"] is False and payload["retryInput"] is None


@pytest.mark.parametrize("owner", [OTHER, ADMIN])
def test_selected_skill_is_not_visible_to_another_owner_or_admin(env, runtime, owner):
    row = reserve(env, skill="note_lookup")
    app, api = harness.app_for(env, owner=owner)
    try:
        with harness.OfflineClient(
            app, base_url=harness.ORIGIN, headers=harness.headers(env, owner)
        ) as client:
            for path in (
                f"/api/agent/turns/{row['turn_id']}",
                f"/api/agent/sessions/{row['session_id']}",
            ):
                response = client.get(path)
                assert response.status_code == 404
                assert "note_lookup" not in response.text
    finally:
        asyncio.run(api.aclose())


def test_old_message_retains_skill_outside_turn_page_and_in_cold_archive(env, runtime):
    row = recovery.failed(
        env, runtime, body=dict(message="Old skill", tool="note_lookup", arguments={})
    )
    recovery.failed(env, runtime, session=row["session_id"])
    # Pin ordering explicitly because both turns may share the test clock.
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_turns SET created_at=created_at-1 WHERE turn_id=?", (row["turn_id"],)
        )
    detail = runtime.session_detail(OWNER, row["session_id"], turns_limit=1)
    assert detail["turns"][0]["turnId"] != row["turn_id"]
    assert (
        next(m for m in detail["messages"] if m["turnId"] == row["turn_id"])["requestedSkill"]
        == "note_lookup"
    )
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 1
    archived = runtime.session_detail(OWNER, row["session_id"], turns_limit=1)
    assert (
        next(m for m in archived["messages"] if m["turnId"] == row["turn_id"])["requestedSkill"]
        == "note_lookup"
    )
    assert runtime.turn_payload(OWNER, row["turn_id"])["requestedSkill"] == "note_lookup"


def test_sse_selected_skill_is_explicit_and_plain_turn_does_not_adopt_runtime_tool(env):
    async def scenario():
        app, api = harness.app_for(env, answer_generator=lambda **_: "Offline answer")
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url=harness.ORIGIN,
                headers=harness.headers(env),
            ) as client:
                for skill in (None, "note_lookup"):
                    row = reserve(env, skill=skill)
                    response = await client.post(f"/api/agent/turns/{row['turn_id']}/events")
                    assert response.status_code == 200
                    frames = [
                        json.loads(line.removeprefix("data: "))
                        for line in response.text.splitlines()
                        if line.startswith("data: ")
                    ]
                    started = next(
                        frame for frame in frames if frame["payload"].get("reservationId")
                    )
                    assert started["payload"]["requestedSkill"] == skill
                    assert api.turn_payload(OWNER, row["turn_id"])["requestedSkill"] == skill
        finally:
            await api.aclose()

    asyncio.run(scenario())
