"""Conversation grouping is persisted without moving historical report sources."""

import json
from dataclasses import asdict
from uuid import uuid4

import pytest
import test_agent_runtime_and_sse as fixtures
from test_agent_runtime_and_sse import (
    ORIGIN,
    OTHER,
    OWNER,
    VIEWER,
    OfflineClient,
    add_report,
    app_for,
    headers,
    reserve,
)

from research_workbench.retrieval.decision_rag import NotepadPage

env = fixtures.env
no_network = fixtures.no_network


def client(env, owner=OWNER):
    app, _ = app_for(env, owner=owner)
    return OfflineClient(app, base_url=ORIGIN, headers=headers(env, owner))


def test_move_and_ungroup_persist_and_preserve_messages(env):
    api = client(env)
    sid = env.kb.create_session(OWNER, title="Keep title")
    env.kb.append_message(OWNER, sid, "Keep message", role="user")
    url = f"/api/agent/sessions/{sid}/project"
    body = {"studyId": env.studies[OWNER], "expectedStudyId": None}
    moved = api.patch(url, json=body)
    assert moved.status_code == 200 and moved.json()["studyId"] == env.studies[OWNER]
    assert api.patch(url, json=body).status_code == 200
    reopened = client(env).get(f"/api/agent/sessions/{sid}").json()
    assert reopened["studyId"] == env.studies[OWNER] and reopened["title"] == "Keep title"
    assert reopened["messages"][0]["body"] == "Keep message"
    assert api.patch(url, json={"studyId": None, "expectedStudyId": None}).status_code == 409
    assert (
        api.patch(url, json={"studyId": None, "expectedStudyId": env.studies[OWNER]}).status_code
        == 200
    )
    assert client(env).get(f"/api/agent/sessions/{sid}").json()["studyId"] is None


@pytest.mark.parametrize("ungroup", [False, True])
def test_project_move_removes_materialized_retrieval_pages_without_reparenting_evidence(
    env, ungroup
):
    original_project = env.studies[OWNER]
    source = add_report(env)
    sid = env.kb.create_session(OWNER, study_id=original_project)
    message = env.kb.append_message(OWNER, sid, "Historical answer", source_ids=[source])
    question = env.kb.append_message(OWNER, sid, "Historical question", role="user")
    destination = None if ungroup else str(uuid4())
    if destination:
        with env.control.transaction() as db:
            db.execute(
                "INSERT INTO wb_research_studies VALUES(?,?,?,?,?,?,1)",
                (destination, OWNER, "Destination", "", env.clock(), env.clock()),
            )
    page = NotepadPage(source + ":leaf", source, "1", env.clock(), "Evidence")
    env.kb.update_session_notepad(OWNER, sid, {"pages": [asdict(page)]}, source_ids=[source])

    with env.kb.connection(OWNER) as db:
        before = db.execute(
            "SELECT * FROM agent_messages WHERE message_id=?", (message,)
        ).fetchone()
        assert json.loads(
            db.execute(
                "SELECT notepad_json FROM agent_sessions WHERE session_id=?", (sid,)
            ).fetchone()[0]
        )["pages"] == [asdict(page)]
        assert db.execute(
            "SELECT 1 FROM agent_source_refs WHERE target_type='notepad' AND target_id=?",
            (sid,),
        ).fetchone()

    with client(env) as api:
        path = f"/api/agent/sessions/{sid}"
        original = {m["messageId"]: m for m in api.get(path).json()["messages"]}
        assert original[message]["sourceRefs"] == [source]
        response = api.patch(
            f"{path}/project", json={"studyId": destination, "expectedStudyId": original_project}
        )
        assert response.status_code == 200
        assert response.json()["studyId"] == destination
        messages = {m["messageId"]: m for m in api.get(path).json()["messages"]}
        assert messages[question]["body"] == "Historical question"
        # The old report remains in its original project. The new scope must
        # not promote it into usable evidence or expose an out-of-scope excerpt.
        assert messages[message]["sourceRedacted"] is True

    with env.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT notepad_json FROM agent_sessions WHERE session_id=?", (sid,)
            ).fetchone()[0]
            == "{}"
        )
        assert not db.execute(
            "SELECT 1 FROM agent_source_refs WHERE target_type='notepad' AND target_id=?",
            (sid,),
        ).fetchone()
        assert (
            db.execute("SELECT study_id FROM kb_sources WHERE source_key=?", (source,)).fetchone()[
                0
            ]
            == original_project
        )
        assert (
            db.execute(
                "SELECT study_id FROM kb_nodes WHERE node_id=?", (source + ":leaf",)
            ).fetchone()[0]
            == original_project
        )
        assert db.execute(
            "SELECT 1 FROM agent_source_refs WHERE target_type='message' AND target_id=? AND source_id=?",
            (message, source),
        ).fetchone()
        assert tuple(
            db.execute("SELECT * FROM agent_messages WHERE message_id=?", (message,)).fetchone()
        ) == tuple(before)


def test_foreign_target_foreign_session_and_viewer_are_rejected(env):
    sid = env.kb.create_session(OWNER)
    url = f"/api/agent/sessions/{sid}/project"
    assert (
        client(env)
        .patch(url, json={"studyId": env.studies[OTHER], "expectedStudyId": None})
        .status_code
        == 404
    )
    assert (
        client(env, OTHER)
        .patch(url, json={"studyId": env.studies[OTHER], "expectedStudyId": None})
        .status_code
        == 404
    )
    viewer = env.kb.create_session(VIEWER)
    assert (
        client(env, VIEWER)
        .patch(
            f"/api/agent/sessions/{viewer}/project",
            json={"studyId": env.studies[VIEWER], "expectedStudyId": None},
        )
        .status_code
        == 403
    )


def test_reserved_turn_and_archived_session_cannot_move(env):
    sid = env.kb.create_session(OWNER)
    reserve(env, session=sid)
    body = {"studyId": env.studies[OWNER], "expectedStudyId": None}
    assert client(env).patch(f"/api/agent/sessions/{sid}/project", json=body).status_code == 409
    archived = env.kb.create_session(OWNER)
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_sessions SET archived_at=? WHERE session_id=?", (env.clock(), archived)
        )
    assert (
        client(env).patch(f"/api/agent/sessions/{archived}/project", json=body).status_code == 409
    )


@pytest.mark.parametrize(
    "body",
    [
        {"studyId": None},
        {"studyId": "invalid"},
        {"studyId": None, "expectedStudyId": "not-a-uuid"},
        {"studyId": [], "expectedStudyId": None},
        {"studyId": "", "expectedStudyId": None},
    ],
)
def test_move_requires_strict_target_and_expected_context(env, body):
    sid = env.kb.create_session(OWNER)
    assert client(env).patch(f"/api/agent/sessions/{sid}/project", json=body).status_code == 400
