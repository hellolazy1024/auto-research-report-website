import json
from uuid import uuid4

import pytest
import test_agent_runtime_and_sse as runtime_tests
from test_agent_runtime_and_sse import (
    ORIGIN,
    OTHER,
    OWNER,
    VIEWER,
    OfflineClient,
    app_for,
    headers,
    reserve,
)

env = runtime_tests.env


def move(client, session_id, study_id):
    return client.patch(f"/api/agent/sessions/{session_id}/project", json={"studyId": study_id})


def test_moves_same_session_and_history_index_without_changing_message_sources(env):
    session_id = env.kb.create_session(OWNER, title="Existing conversation")
    source = "session:" + session_id
    # Exercise the same source and node scope used by the session history index.
    env.kb.upsert_kb_source(OWNER, session_id, source_key=source, source_type="session")
    env.kb.upsert_kb_node(
        OWNER,
        "history-node",
        source,
        source_version=1,
        level=1,
        kind="session",
        retention_class="source_excerpt",
        body="Preserved history",
        session_id=session_id,
    )
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "INSERT INTO agent_messages(message_id,session_id,role,body,source_refs_json,created_at) VALUES(?,?,'assistant',?,?,?)",
            (
                str(uuid4()),
                session_id,
                "Preserved answer",
                json.dumps(["daily:public"]),
                env.clock(),
            ),
        )
        db.execute(
            "UPDATE agent_sessions SET notepad_json=? WHERE session_id=?",
            ('{"pages":[]}', session_id),
        )
        before = [tuple(row) for row in db.execute("SELECT * FROM agent_messages")]
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        response = move(client, session_id, env.studies[OWNER])
        assert response.status_code == 200, response.text
        assert response.json()["sessionId"] == session_id
        assert response.json()["studyId"] == env.studies[OWNER]
        assert response.json()["messageCount"] == 1
        assert move(client, session_id, env.studies[OWNER]).status_code == 200
        indexed = client.get("/api/agent/sessions", params={"studyId": env.studies[OWNER]})
        assert indexed.status_code == 200
        assert any(row["sessionId"] == session_id for row in indexed.json()["sessions"])
    with env.kb.connection(OWNER) as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM agent_messages")] == before
        assert (
            db.execute("SELECT study_id FROM kb_sources WHERE source_key=?", (source,)).fetchone()[
                0
            ]
            == env.studies[OWNER]
        )
        assert (
            db.execute("SELECT study_id FROM kb_nodes WHERE node_id='history-node'").fetchone()[0]
            == env.studies[OWNER]
        )
        assert (
            db.execute(
                "SELECT notepad_json FROM agent_sessions WHERE session_id=?", (session_id,)
            ).fetchone()[0]
            == "{}"
        )


@pytest.mark.parametrize("target", [OTHER, "missing", "invalid", "null"])
def test_rejects_inaccessible_or_invalid_projects_without_changing_session(env, target):
    session_id = env.kb.create_session(OWNER)
    study_id = (
        env.studies[OTHER]
        if target == OTHER
        else str(uuid4())
        if target == "missing"
        else None
        if target == "null"
        else "bad"
    )
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        result = move(client, session_id, study_id)
        assert result.status_code == (404 if target in {OTHER, "missing"} else 400)
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT study_id FROM agent_sessions WHERE session_id=?", (session_id,)
            ).fetchone()[0]
            is None
        )


@pytest.mark.parametrize("actor", [OTHER, VIEWER])
def test_other_owner_and_viewer_cannot_move_a_session(env, actor):
    session_id = env.kb.create_session(OWNER)
    app, _ = app_for(env, owner=actor)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env, actor)) as client:
        assert move(client, session_id, env.studies[actor]).status_code == 404
    if actor == VIEWER:
        own = env.kb.create_session(VIEWER)
        with OfflineClient(app, base_url=ORIGIN, headers=headers(env, VIEWER)) as client:
            assert move(client, own, env.studies[VIEWER]).status_code == 403


def test_active_turn_blocks_move_and_missing_csrf_is_rejected(env):
    session_id = env.kb.create_session(OWNER)
    reserve(env, session=session_id)
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        assert move(client, session_id, env.studies[OWNER]).status_code == 409
    no_csrf = headers(env)
    no_csrf.pop("X-CSRF-Token")
    with OfflineClient(app, base_url=ORIGIN, headers=no_csrf) as client:
        assert move(client, session_id, env.studies[OWNER]).status_code == 403


@pytest.mark.parametrize("lifecycle,status", [("archived_at", 409), ("deleted_at", 404)])
def test_unavailable_sessions_are_not_moved(env, lifecycle, status):
    session_id = env.kb.create_session(OWNER)
    with env.kb.transaction(OWNER) as db:
        db.execute(
            f"UPDATE agent_sessions SET {lifecycle}=? WHERE session_id=?", (env.clock(), session_id)
        )
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        assert move(client, session_id, env.studies[OWNER]).status_code == status


def test_failed_index_update_rolls_back_project_assignment(env, monkeypatch):
    session_id = env.kb.create_session(OWNER)
    app, _ = app_for(env)

    def failed_bump(_db):
        raise RuntimeError("index update failed")

    monkeypatch.setattr(env.kb, "_bump", failed_bump)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        result = move(client, session_id, env.studies[OWNER])
        assert result.status_code == 500
        assert result.json()["detail"]["code"] == "internal_error"
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT study_id FROM agent_sessions WHERE session_id=?", (session_id,)
            ).fetchone()[0]
            is None
        )
