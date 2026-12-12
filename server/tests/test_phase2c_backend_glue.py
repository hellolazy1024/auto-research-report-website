"""Pass 2 glue through the real dual-mode application and offline publication pipeline."""

import asyncio
import gzip
import hashlib
import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Event
from uuid import uuid4

import httpx
import pytest
import test_phase2b_fault_matrix_e2e as matrix
from test_agent_runtime_and_sse import FakeSystemOne, frames
from test_phase2b_fault_matrix_e2e import ADMIN, OTHER, OWNER, Browser
from test_research_skill_and_outbox import EXCERPT, raw_rows, report_data

from research_workbench.agent_runtime import AgentRuntimeError, session_service
from research_workbench.agent_runtime.engine import AgentRuntimeService
from research_workbench.agent_storage.cold_retention import (
    archive_inactive_sessions,
    load_cold_session,
    purge_deleted_report,
)
from research_workbench.agent_storage.user_kb_store import SourceDeletedError, UserKBStore
from research_workbench.retrieval.tree_builder import build_report_tree

env, templates, worlds = matrix.env, matrix.templates, matrix.worlds

SESSION_FIELDS = {
    "sessionId",
    "title",
    "studyId",
    "memoryMode",
    "consentVersion",
    "createdAt",
    "lastActiveAt",
    "archivedAt",
    "messageCount",
}
MESSAGE_FIELDS = {
    "messageId",
    "turnId",
    "sessionId",
    "role",
    "body",
    "sourceRefs",
    "createdAt",
    "sourceRedacted",
    "requestedSkill",
    "citations",
    "references",
    "citationNotice",
}
SECRET = "qzglueoldprivatebodyb590d25"
NEW = "xzgluenewprivatebodyf1402a6"


def error(response, status, code):
    assert response.status_code == status, response.text
    body = response.json()
    assert body.get("detail", body.get("error", {}))["code"] == code, body


def patch_session(env, title, **kwargs):
    return env.request(
        "PATCH", f"/api/agent/sessions/{env.session}", json={"title": title}, **kwargs
    )


def memory_patch(env, memory, **kwargs):
    return env.request("PATCH", f"/api/agent/memories/{memory}", json=kwargs)


def published(env, *, owner=OWNER, report=None):
    data = report or report_data()
    bundle = env.publish(env.enqueue(owner=owner, query="Reference " + str(uuid4())), report=data)
    identity = bundle.job["id"]
    assert env.outbox.run_once()["failed"] == 0
    catalog = env.rows("SELECT * FROM wb_research_reports WHERE report_id=?", (identity,))[0]
    tree = build_report_tree(
        data,
        report_id=identity,
        report_version=catalog["report_version"],
        study_id=catalog["study_id"],
        space_id=f"space:report:{identity}",
        space_title=catalog["study_name_snapshot"],
    )
    chip = dict(
        id="report:" + identity,
        kind="report",
        label="Attached report",
        reportId=identity,
        reportVersion=catalog["report_version"],
    )
    return identity, tree, chip


def tool_result(response):
    assert response.status_code == 200, response.text
    data = frames(response.content)
    assert data[-1]["payload"]["status"] == "completed", data
    return next(item["payload"]["result"] for item in data if "result" in item["payload"])


def check_frames(response):
    for wire in response.content.split(b"\n\n"):
        if wire.startswith(b"id:"):
            assert len(wire) + 2 <= 65_536
    for item in frames(response.content):
        assert len(json.dumps(item["payload"], ensure_ascii=False).encode()) <= 60_000


def test_session_dtos_rename_and_index(env):
    created = env.request(
        "POST", "/api/agent/sessions", json={"title": "First", "studyId": env.study["id"]}
    ).json()
    assert set(created) == SESSION_FIELDS and created["messageCount"] == 0
    env.session = created["sessionId"]
    turn, _ = env.run_turn("hello")
    before = env.runtime.session_detail(OWNER, env.session)
    env.clock.value += 5
    renamed = patch_session(env, "  Renamed session  ")
    assert renamed.status_code == 200
    assert set(renamed.json()) == SESSION_FIELDS
    assert renamed.json()["title"] == "Renamed session"
    assert renamed.json()["lastActiveAt"] > before["lastActiveAt"]
    detail = env.request("GET", f"/api/agent/sessions/{env.session}").json()
    assert set(detail) == SESSION_FIELDS | {"messages", "turns", "turnsNextCursor"}
    assert detail["messageCount"] == len(detail["messages"]) == 2
    for message in detail["messages"]:
        assert set(message) == MESSAGE_FIELDS
        assert message["turnId"] == turn["turnId"] and message["sessionId"] == env.session
        assert message["createdAt"].endswith("Z") and isinstance(message["sourceRefs"], list)
        assert message["sourceRedacted"] is False
        assert message["requestedSkill"] is None
        assert isinstance(message["citations"], list)
        assert isinstance(message["references"], list)
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT title FROM kb_nodes WHERE source_id=? AND level=1",
                ("session:" + env.session,),
            ).fetchone()[0]
            == "Renamed session"
        )
    assert env.kb.verify_fts_integrity(OWNER)


@pytest.mark.parametrize(
    "title", ["", "   ", "x" * 201, "x\n", "x\x00", "x\x7f", "x\x85", "\ud800", 1, None]
)
def test_rename_rejects_invalid_title(env, title):
    # ensure_ascii permits deliberately invalid Unicode to reach strict JSON validation.
    response = env.request(
        "PATCH",
        f"/api/agent/sessions/{env.session}",
        content=json.dumps({"title": title}),
        headers={"Content-Type": "application/json"},
    )
    error(response, 400, "invalid_request")


@pytest.mark.parametrize("owner", [OTHER, ADMIN])
def test_cross_owner_sessions_are_404(env, owner):
    error(patch_session(env, "Forbidden", owner=owner), 404, "not_found")
    error(
        env.request("DELETE", f"/api/agent/sessions/{env.session}", owner=owner), 404, "not_found"
    )
    error(env.request("GET", f"/api/agent/sessions/{env.session}", owner=owner), 404, "not_found")


def test_session_viewer_stale_and_archived(env):
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_sessions SET archived_at=? WHERE session_id=?", (env.clock(), env.session)
        )
    error(patch_session(env, "Archived"), 409, "state_conflict")
    assert (
        env.request(
            "PATCH", f"/api/admin/members/{OWNER}", owner=ADMIN, json={"role": "viewer"}
        ).status_code
        == 200
    )
    error(patch_session(env, "Stale"), 401, "authz_stale")
    error(env.request("DELETE", f"/api/agent/sessions/{env.session}"), 401, "authz_stale")
    env.login(OWNER)
    error(patch_session(env, "Viewer"), 403, "forbidden")
    error(env.request("DELETE", f"/api/agent/sessions/{env.session}"), 403, "forbidden")


def test_session_filters_and_pages(env):
    standalone = env.new_session(studyId=None)
    other = env.new_session(owner=OTHER)
    env.new_session()
    page = env.request(
        "GET", "/api/agent/sessions", params={"studyId": env.study["id"], "limit": 1}
    ).json()
    assert (
        page["total"] == 2
        and page["limit"] == 1
        and page["offset"] == 0
        and page["hasMore"] is True
    )
    assert set(page["sessions"][0]) == SESSION_FIELDS
    second = env.request(
        "GET", "/api/agent/sessions", params={"studyId": env.study["id"], "limit": 1, "offset": 1}
    ).json()
    assert second["hasMore"] is False and second["sessions"] != page["sessions"]
    only = env.request("GET", "/api/agent/sessions?standaloneOnly=true").json()
    assert [row["sessionId"] for row in only["sessions"]] == [standalone]
    assert only["limit"] == 100 and only["total"] == 1
    all_rows = env.request("GET", "/api/agent/sessions?standaloneOnly=false").json()
    assert all_rows["total"] == 3 and other not in str(all_rows)
    error(
        env.request("GET", "/api/agent/sessions", params={"studyId": env.studies[OTHER]["id"]}),
        404,
        "not_found",
    )
    empty = env.request("GET", "/api/agent/sessions?offset=100").json()
    assert empty["sessions"] == [] and empty["hasMore"] is False and empty["total"] == 3


@pytest.mark.parametrize(
    "query",
    [
        "studyId=x&standaloneOnly=true",
        "limit=0",
        "limit=101",
        "limit=1.0",
        "limit=true",
        "limit=1&limit=2",
        "offset=-1",
        "offset=1000001",
        "offset=1e2",
        "standaloneOnly=1",
        "standaloneOnly=TRUE",
        "unknown=x",
        "studyId=",
    ],
)
def test_session_query_validation(env, query):
    error(env.request("GET", "/api/agent/sessions?" + query), 400, "invalid_request")


def test_delete_scrubs_private_storage_preserves_track1(env):
    env.runtime.answer_generator = lambda **_: SECRET
    turn, _ = env.run_turn(SECRET)
    memory = env.kb.propose_memory(OWNER, env.session, SECRET)
    env.kb.confirm_memory(OWNER, memory)
    _, _, card = env.draft()
    assert env.confirm(card).status_code in (200, 201, 202)
    tables = (
        "wb_research_jobs",
        "wb_research_studies",
        "wb_research_deliveries",
        "wb_research_usage",
    )
    before = {table: env.rows(f"SELECT * FROM {table}") for table in tables}
    unstarted = env.reserve(SECRET)
    with env.kb.transaction(OWNER) as db:
        for source in (env.session, "session:" + env.session):
            db.execute(
                "INSERT INTO kb_ingest_outbox VALUES(?,?,1,1,'upsert','running',?,NULL)",
                (str(uuid4()), source, env.clock()),
            )
    response = env.request("DELETE", f"/api/agent/sessions/{env.session}")
    assert response.status_code == 200, response.text
    assert response.json() == {"sessionId": env.session, "deleted": True}
    for table in tables:
        assert env.rows(f"SELECT * FROM {table}") == before[table]
    assert env.ledger.turn(unstarted["turnId"])["state"] == "released"
    with env.kb.connection(OWNER) as db:
        assert SECRET not in "\n".join(db.iterdump())
        assert db.execute("SELECT count(*) FROM agent_messages").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM agent_turn_events").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM agent_tool_calls").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT body,state FROM agent_memories WHERE memory_id=?", (memory,)
            ).fetchone()["state"]
            == "retracted"
        )
        assert (
            db.execute(
                "SELECT count(*) FROM kb_nodes WHERE session_id=?", (env.session,)
            ).fetchone()[0]
            == 0
        )
        assert all(
            SECRET.encode() not in bytes(row[0])
            for row in db.execute("SELECT block FROM kb_nodes_fts_data")
        )
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert (
            db.execute(
                "SELECT count(*) FROM kb_tombstones WHERE source_type='session' AND permanently_blocked=1"
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute("SELECT count(*) FROM kb_ingest_outbox WHERE state!='cancelled'").fetchone()[
                0
            ]
            == 0
        )
    assert env.kb.verify_fts_integrity(OWNER)
    with pytest.raises(SourceDeletedError):
        env.kb.upsert_kb_source(
            OWNER, env.session, source_key="session:" + env.session, source_type="session"
        )
    error(env.request("GET", f"/api/agent/sessions/{env.session}"), 404, "not_found")
    error(env.request("GET", turn["eventsUrl"]), 404, "not_found")
    error(env.request("DELETE", f"/api/agent/sessions/{env.session}"), 404, "not_found")


@pytest.mark.parametrize("source_key_prefix", ["independent-url:", "", "source:session:"])
def test_delete_preserves_unrelated_url_with_colliding_session_identity(env, source_key_prefix):
    env.run_turn("session content to erase")
    source = source_key_prefix + env.session
    env.kb.upsert_kb_source(OWNER, env.session, source_key=source, source_type="url", title=NEW)
    session_b = env.new_session()
    linked = env.kb.append_message(OWNER, session_b, NEW, source_ids=[source])
    json_only = env.kb.append_message(OWNER, session_b, NEW, source_ids=[source])
    with env.kb.transaction(OWNER) as db:
        outbox_sources = {source, env.session}
        for queued_source in outbox_sources:
            db.execute(
                "INSERT INTO kb_ingest_outbox VALUES(?,?,1,1,'upsert','running',?,NULL)",
                (str(uuid4()), queued_source, env.clock()),
            )
        db.execute(
            "DELETE FROM agent_source_refs WHERE target_type='message' AND target_id=?",
            (json_only,),
        )
        db.execute(
            "UPDATE agent_sessions SET notepad_json=? WHERE session_id=?",
            (json.dumps({"source_type": "url", "source_id": env.session, "body": NEW}), session_b),
        )
        before = dict(
            db.execute("SELECT * FROM kb_sources WHERE source_key=?", (source,)).fetchone()
        )
        notepad = db.execute(
            "SELECT notepad_json FROM agent_sessions WHERE session_id=?", (session_b,)
        ).fetchone()[0]
    response = env.request("DELETE", f"/api/agent/sessions/{env.session}")
    assert response.status_code == 200, response.text
    with env.kb.connection(OWNER) as db:
        row = db.execute("SELECT * FROM kb_sources WHERE source_key=?", (source,)).fetchone()
        assert row is not None and dict(row) == before
        assert dict(env.kb._live_source(db, source)) == before
        for message in (linked, json_only):
            assert tuple(
                db.execute(
                    "SELECT body,source_refs_json FROM agent_messages WHERE message_id=?",
                    (message,),
                ).fetchone()
            ) == (NEW, json.dumps([source]))
        assert (
            db.execute(
                "SELECT notepad_json FROM agent_sessions WHERE session_id=?", (session_b,)
            ).fetchone()[0]
            == notepad
        )
        assert db.execute(
            "SELECT 1 FROM agent_source_refs WHERE source_id=? AND target_type='message' AND target_id=?",
            (source, linked),
        ).fetchone()
        assert not db.execute(
            "SELECT 1 FROM kb_tombstones WHERE source_type='url' AND source_id IN (?,?)",
            (source, env.session),
        ).fetchone()
        assert not db.execute(
            "SELECT 1 FROM kb_tombstones WHERE source_type='source' AND source_id=?", (source,)
        ).fetchone()
        assert not db.execute(
            "SELECT 1 FROM kb_sources WHERE source_type='session' AND source_id=?", (env.session,)
        ).fetchone()
        for queued_source in outbox_sources:
            assert (
                db.execute(
                    "SELECT state FROM kb_ingest_outbox WHERE source_id=?", (queued_source,)
                ).fetchone()[0]
                == "running"
            )
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_delete_cancels_running_stream_and_tasks(env):
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def answer(**_):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    env.runtime.answer_generator = answer
    turn = env.reserve(SECRET)

    async def scenario():
        async with Browser(env, turn) as browser:
            await asyncio.wait_for(entered.wait(), 5)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=env.app), base_url=env.config.workbench_origin
            ) as client:
                response = await client.delete(
                    f"/api/agent/sessions/{env.session}", headers=env.headers()
                )
            assert response.status_code == 200, response.text
            await asyncio.wait_for(cancelled.wait(), 5)
            await browser.finish()
        state = env.runtime.states[turn["turnId"]]
        assert state.terminal and state.cancelled
        assert all(
            task is None or task.done() for task in (state.task, state.monitor, state.watcher)
        )
        assert not env.rows(
            "SELECT * FROM wb_agent_stream_leases WHERE turn_id=?", (turn["turnId"],)
        )

    env.client.portal.call(scenario)


def test_delete_cold_archive_and_no_symlink_follow(env, tmp_path):
    env.runtime.answer_generator = lambda **_: SECRET
    env.run_turn(SECRET)
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 1
    row = env.runtime.session(OWNER, env.session)
    cold = env.kb.data_dir / "private-agents" / OWNER / row["cold_storage_key"]
    assert cold.is_file()
    assert env.request("DELETE", f"/api/agent/sessions/{env.session}").status_code == 200
    assert not cold.exists()
    sid = env.new_session()
    env.session = sid
    env.run_turn(SECRET)
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 1
    row = env.runtime.session(OWNER, sid)
    cold = env.kb.data_dir / "private-agents" / OWNER / row["cold_storage_key"]
    target = tmp_path / "unrelated"
    target.write_text("untouched")
    cold.unlink()
    cold.symlink_to(target)
    assert env.request("DELETE", f"/api/agent/sessions/{sid}").status_code == 200
    assert target.read_text() == "untouched" and not cold.is_symlink()


def test_structured_reference_exact_node_and_metadata(env):
    identity, tree, chip = published(env)
    node = tree.at_level(3)[0]
    chip.update(kind="section", jsonPointer=node.source_path)
    turn = env.reserve("@拆解报告", references=[chip])
    with env.kb.connection(OWNER) as db:
        reference = env.runtime.journal.metadata(db, turn["turnId"])["request"]["references"][0]
        assert reference["nodeId"] == node.node_id
    result = tool_result(env.request("GET", turn["eventsUrl"]))
    assert result["reportId"] == identity
    assert result["sections"][0]["nodeId"] == node.node_id
    assert result["sections"][0]["jsonPointer"] == node.source_path


@pytest.mark.parametrize(
    "change",
    [
        {"jsonPointer": "bad"},
        {"jsonPointer": "/bad~2escape"},
        {"jsonPointer": "/" + "x" * 300},
        {"reportVersion": 1},
        {"label": "bad\x85"},
        {"unknown": "value"},
        {"kind": "owner"},
        {"reportId": "not-a-uuid"},
    ],
)
def test_reference_wire_validation(env, change):
    _, _, chip = published(env)
    error(env.turn(references=[chip | change]), 400, "invalid_request")


@pytest.mark.parametrize(
    "fault", ["other", "tombstone", "deleted", "expired", "archived", "version", "pointer", "node"]
)
def test_references_fail_closed(env, fault):
    identity, _, chip = published(env, owner=OTHER if fault == "other" else OWNER)
    if fault == "tombstone":
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "INSERT INTO kb_tombstones VALUES('report',?,1,1,?)", (identity, env.clock())
            )
    if fault in {"deleted", "expired", "archived"}:
        sql = {
            "deleted": "delete_requested_at=?",
            "expired": "user_readable_until=?",
            "archived": "archive_state='archived',archived_at=?",
        }[fault]
        with env.control.transaction() as db:
            db.execute(
                f"UPDATE wb_research_reports SET {sql} WHERE report_id=?", (env.clock(), identity)
            )
    if fault == "version":
        chip["reportVersion"] = "obsolete"
    if fault == "pointer":
        chip["jsonPointer"] = "/nonexistent"
    if fault == "node":
        chip["nodeId"] = "not-an-authorized-node"
    error(
        env.turn(references=[chip]),
        409 if fault == "version" else 404,
        "version_conflict" if fault == "version" else "not_found",
    )


@pytest.mark.parametrize("tool", ["decompose_report", "compare_reports"])
@pytest.mark.parametrize("explicit", [False, True])
def test_report_skills_explicit_and_mentions(env, tool, explicit):
    first, _, chip1 = published(env)
    second, _, chip2 = published(env)
    chips = [chip1] if tool == "decompose_report" else [chip1, chip2]
    message = "@拆解报告" if tool == "decompose_report" else "@跨报告对比 retrieval"
    kwargs = dict(tool=tool, arguments={}) if explicit else {}
    turn, response = env.run_turn(message, references=chips, **kwargs)
    result = tool_result(response)
    if tool == "compare_reports":
        assert {row["reportId"] for row in result["reports"]} == {first, second}
        assert result["comparisons"] and "sharedThemes" in result
    else:
        assert result["sections"] and result["reportId"] == first
    check_frames(response)
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 32_000
    assert any("resourceId" in frame["payload"] for frame in frames(response.content))
    with env.kb.connection(OWNER) as db:
        refs = {
            row[0]
            for row in db.execute(
                "SELECT source_id FROM agent_source_refs WHERE target_type='tool' AND target_id IN (SELECT call_id FROM agent_tool_calls WHERE turn_id=?)",
                (turn["turnId"],),
            )
        }
        assert first in refs and (tool != "compare_reports" or second in refs)


@pytest.mark.parametrize("tool", ["decompose_report", "compare_reports"])
def test_report_skills_settings_and_lifecycle_recheck(env, tool):
    first, _, chip = published(env)
    second, _, chip2 = published(env)
    turn = env.reserve(tool=tool, references=[chip, chip2], arguments={})
    assert (
        env.request(
            "PATCH", f"/api/agent/projects/{env.study['id']}/settings", json={"use_reports": False}
        ).status_code
        == 200
    )
    response = env.request("GET", turn["eventsUrl"])
    assert EXCERPT.encode() not in response.content
    assert frames(response.content)[-1]["payload"]["status"] != "completed"
    assert (
        env.request(
            "PATCH", f"/api/agent/projects/{env.study['id']}/settings", json={"use_reports": True}
        ).status_code
        == 200
    )
    turn = env.reserve(
        tool=tool,
        arguments={"reportId": first}
        if tool == "decompose_report"
        else {"reportIds": [first, second]},
    )
    with env.control.transaction() as db:
        db.execute(
            "UPDATE wb_research_reports SET user_readable_until=? WHERE report_id=?",
            (env.clock(), first if tool == "decompose_report" else second),
        )
    response = env.request("GET", turn["eventsUrl"])
    assert EXCERPT.encode() not in response.content
    assert frames(response.content)[-1]["payload"]["status"] == "failed"


def test_large_decomposition_is_bounded(env):
    identity, _, _ = published(
        env,
        report=report_data(
            sections=[dict(title=f"Section {i}", body=('界"\\ ' * 1000)) for i in range(50)]
        ),
    )
    _, response = env.run_turn(tool="decompose_report", arguments={"reportId": identity})
    result = tool_result(response)
    assert result["hasMore"]
    check_frames(response)
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 32_000


@pytest.mark.parametrize("decision", [False, True])
def test_retrieval_trace_metadata(env, decision):
    env.seed_evidence(SECRET)
    if decision:
        env.runtime.systemone_client = FakeSystemOne()
    _, response = env.run_turn(SECRET)
    result = tool_result(response)
    assert result["mode"] == ("decision_rag" if decision else "fts5_fallback")
    assert result["hits"]
    for hit in result["hits"]:
        assert {"score", "scoreKind", "modelId", "sourcePath", "title", "level"} <= hit.keys()
        assert hit["scoreKind"] == "retrieval_relevance" and hit["sourcePath"]
        assert hit["score"] is None or isinstance(hit["score"], (float, int))
        assert hit["modelId"] == (env.runtime.systemone_client.model if decision else "fts5_local")


def test_standalone_research_requires_explicit_owner_project(env):
    sid = env.new_session(studyId=None)
    before = env.rows("SELECT * FROM wb_research_usage")
    turn, response = env.run_turn("@研究查询 中文检索", session=sid)
    result = tool_result(response)
    assert result["status"] == result["code"] == "project_required"
    assert (
        result["requiresProjectSelection"] is True
        and result["query"] == "中文检索"
        and result["days"] == 30
    )
    assert result["message"].encode() in response.content
    called = next(
        row for row in frames(response.content) if row["payload"].get("tool") == "research_query"
    )
    assert called["payload"]["status"] == "started"
    with env.kb.connection(OWNER) as db:
        assert not db.execute(
            "SELECT 1 FROM agent_tool_calls WHERE turn_id=? AND tool_name='research_query'",
            (turn["turnId"],),
        ).fetchone()
    assert env.rows("SELECT * FROM wb_research_usage") == before
    _, response = env.run_turn(
        session=sid,
        tool="research_query",
        arguments={"query": "中文检索", "days": 30, "projectId": env.study["id"]},
    )
    assert tool_result(response)["status"] == "pending_confirmation"
    error(
        env.turn(
            session=sid,
            tool="research_query",
            arguments={"query": "中文检索", "days": 30, "projectId": env.studies[OTHER]["id"]},
        ),
        404,
        "not_found",
    )


def test_memory_edit_confirm_and_fts_replacement(env):
    memory = env.kb.propose_memory(OWNER, env.session, SECRET)
    first = memory_patch(env, memory, body=" Proposed edit ", version=1, memoryType="conclusion")
    assert first.status_code == 200, first.text
    assert first.json()["state"] == "proposed" and first.json()["version"] == 2
    assert first.json()["body"] == "Proposed edit"
    committed = memory_patch(env, memory, body=SECRET, version=2, confirm=True)
    assert committed.status_code == 200, committed.text
    assert committed.json()["state"] == "committed" and committed.json()["version"] == 3
    assert env.kb.search_kb_nodes(OWNER, SECRET)
    edited = memory_patch(env, memory, body=NEW, version=3)
    assert edited.status_code == 200 and edited.json()["version"] == 4
    assert not env.kb.search_kb_nodes(OWNER, SECRET)
    assert env.kb.search_kb_nodes(OWNER, NEW)
    with env.kb.connection(OWNER) as db:
        assert all(
            SECRET.encode() not in bytes(row[0])
            for row in db.execute("SELECT block FROM kb_nodes_fts_data")
        )
        assert (
            db.execute("SELECT body FROM kb_nodes WHERE memory_id=?", (memory,)).fetchone()[0]
            == NEW
        )
    assert env.kb.verify_fts_integrity(OWNER)
    error(memory_patch(env, memory, body="stale", version=3), 409, "version_conflict")


@pytest.mark.parametrize("state", ["retracted", "deleted", "archived", "expired", "tombstoned"])
def test_memory_edit_state_fences(env, state):
    sources = [env.seed_evidence()] if state == "expired" else []
    memory = env.kb.propose_memory(OWNER, env.session, SECRET, source_ids=sources)
    with env.kb.transaction(OWNER) as db:
        if state == "retracted":
            env.kb._undo_memory(db, memory, env.clock())
        elif state == "deleted":
            db.execute(
                "UPDATE agent_memories SET deleted_at=? WHERE memory_id=?", (env.clock(), memory)
            )
        elif state == "archived":
            db.execute(
                "UPDATE agent_sessions SET archived_at=? WHERE session_id=?",
                (env.clock(), env.session),
            )
        elif state == "tombstoned":
            db.execute("INSERT INTO kb_tombstones VALUES('memory',?,1,1,?)", (memory, env.clock()))
        else:
            db.execute(
                "UPDATE kb_sources SET readable_until=? WHERE source_key=?",
                (env.clock(), sources[0]),
            )
    error(
        memory_patch(env, memory, body=NEW, version=1, confirm=True, memoryType="hypothesis"),
        409,
        "state_conflict",
    )


def test_memory_owner_admin_viewer_epoch_and_parent_fences(env):
    memory = env.kb.propose_memory(OWNER, env.session, SECRET)
    for owner in (OTHER, ADMIN):
        error(
            env.request(
                "PATCH",
                f"/api/agent/memories/{memory}",
                owner=owner,
                json={"body": NEW, "version": 1},
            ),
            404,
            "not_found",
        )
        assert SECRET not in env.request("GET", "/api/agent/memories", owner=owner).text
    assert (
        env.request(
            "PATCH", f"/api/admin/members/{OWNER}", owner=ADMIN, json={"role": "viewer"}
        ).status_code
        == 200
    )
    error(memory_patch(env, memory, body=NEW, version=1), 401, "authz_stale")
    env.login(OWNER)
    error(memory_patch(env, memory, body=NEW, version=1), 403, "forbidden")


@pytest.mark.parametrize(
    "body",
    [
        {"body": "", "version": 1},
        {"body": "界" * 14000, "version": 1},
        {"body": NEW, "version": True},
        {"body": NEW, "version": 0},
        {"body": NEW, "version": 1, "confirm": 1},
        {"body": NEW, "version": 1, "memoryType": "invalid"},
        {"body": NEW, "version": 1, "owner": OTHER},
    ],
)
def test_memory_patch_validation(env, body):
    memory = env.kb.propose_memory(OWNER, env.session, SECRET)
    response = env.request("PATCH", f"/api/agent/memories/{memory}", json=body)
    if len(json.dumps(body, ensure_ascii=False).encode()) > 64 * 1024:
        # The memory-specific transport cap still rejects envelopes above 64 KiB.
        error(response, 413, "request_too_large")
    else:
        error(response, 422, "validation_failed")


def test_memory_patch_duplicate_keys_and_csrf(env):
    memory = env.kb.propose_memory(OWNER, env.session, SECRET)
    path = f"/api/agent/memories/{memory}"
    error(
        env.request(
            "PATCH",
            path,
            content='{"body":"x","body":"y","version":1}',
            headers={"Content-Type": "application/json"},
        ),
        400,
        "invalid_request",
    )
    assert (
        env.client.patch(
            path, headers=env.headers(csrf=False), json={"body": NEW, "version": 1}
        ).status_code
        == 403
    )
    assert (
        env.client.patch(
            path,
            headers=env.headers(origin="https://evil.invalid"),
            json={"body": NEW, "version": 1},
        ).status_code
        == 403
    )


def test_v3_no_agent_routes(worlds):
    legacy = worlds(version=3)
    assert legacy.client.get("/readyz").status_code == 200
    assert not [
        route for route in legacy.app.routes if getattr(route, "path", "").startswith("/api/agent/")
    ]
    assert legacy.request("GET", "/api/agent/sessions").status_code == 404


@pytest.mark.parametrize(
    "references",
    [
        None,
        {},
        [None],
        [{}],
        [dict(id="x", kind="daily_report", label="x", dailyReportId="2026-12-01")] * 17,
        [dict(id="x", kind="daily_report", label="x", dailyReportId="../private")],
    ],
)
def test_reference_container_and_daily_identity_validation(env, references):
    error(env.turn(references=references), 400, "invalid_request")


def test_section_anchor_node_consistency_and_report_version(env):
    identity, tree, chip = published(
        env,
        report=report_data(sections=[dict(id="intro-anchor", title="Introduction", body=EXCERPT)]),
    )
    section = tree.at_level(2)[0]
    chip.update(
        kind="section",
        jsonPointer=section.source_path,
        sectionId="intro-anchor",
        nodeId=section.node_id,
    )
    turn, response = env.run_turn("@拆解报告", references=[chip])
    assert tool_result(response)["sections"][0]["nodeId"] == section.node_id
    with env.kb.connection(OWNER) as db:
        assert (
            env.runtime.journal.metadata(db, turn["turnId"])["request"]["references"][0]["nodeId"]
            == section.node_id
        )
    error(env.turn(references=[chip | {"nodeId": tree.at_level(3)[0].node_id}]), 404, "not_found")
    with env.kb.transaction(OWNER) as db:
        db.execute("UPDATE kb_sources SET source_version='outdated' WHERE source_id=?", (identity,))
    error(env.turn(references=[chip]), 409, "version_conflict")


@pytest.mark.parametrize(
    "fault", ["owner", "tombstone", "catalog_missing", "kb_expired", "catalog_expired"]
)
def test_compare_every_report_is_authorized_before_emitting(env, fault):
    first, _, _ = published(env)
    second, _, _ = published(env, owner=OTHER if fault == "owner" else OWNER)
    if fault in {"tombstone", "kb_expired"}:
        with env.kb.transaction(OWNER) as db:
            if fault == "tombstone":
                db.execute(
                    "INSERT INTO kb_tombstones VALUES('report',?,1,1,?)", (second, env.clock())
                )
            else:
                db.execute(
                    "UPDATE kb_sources SET readable_until=? WHERE source_id=?",
                    (env.clock(), second),
                )
    if fault == "catalog_missing":
        # A private index cannot substitute for a missing authoritative owner catalog.
        second = env.seed_evidence(EXCERPT)
    if fault == "catalog_expired":
        with env.control.transaction() as db:
            db.execute(
                "UPDATE wb_research_reports SET user_readable_until=? WHERE report_id=?",
                (env.clock(), second),
            )
    turn = env.reserve(tool="compare_reports", arguments={"reportIds": [first, second]})
    response = env.request("GET", turn["eventsUrl"])
    assert EXCERPT.encode() not in response.content
    assert frames(response.content)[-1]["payload"]["status"] == "failed"
    assert not any("result" in item["payload"] for item in frames(response.content))


@pytest.mark.parametrize(
    "arguments",
    [
        {"reportIds": []},
        {"reportIds": ["x"]},
        {"reportIds": ["x", "x"]},
        {"reportIds": ["x"] * 6},
        {"reportIds": [1, 2]},
        {"reportIds": "xy"},
        {"reportIds": ["x", "y"], "resourceIds": ["x", "y"]},
    ],
)
def test_comparison_target_validation(env, arguments):
    turn = env.reserve(tool="compare_reports", arguments=arguments)
    response = env.request("GET", turn["eventsUrl"])
    assert frames(response.content)[-1]["payload"]["status"] == "failed"
    assert any(
        item["payload"].get("code") == "invalid_request" for item in frames(response.content)
    )


def test_compare_large_metadata_and_body_still_bounded(env):
    reports = []
    for index in range(2):
        identity, _, _ = published(
            env,
            report=report_data(
                title="界" * 8000,
                sections=[
                    dict(title=(str(index) + "界" * 300), body="正文" * 10000) for _ in range(8)
                ],
            ),
        )
        reports.append(identity)
    _, response = env.run_turn(
        tool="compare_reports", arguments={"reportIds": reports, "focus": "界" * 2000}
    )
    result = tool_result(response)
    assert result["hasMore"]
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 32_000
    check_frames(response)


def test_memory_patch_transaction_rolls_back_if_confirmation_fails(env, monkeypatch):
    memory = env.kb.propose_memory(OWNER, env.session, SECRET)
    original = env.kb._commit_memory

    def fail_after_index(db, row, now, consent):
        original(db, row, now, consent)
        raise SourceDeletedError()

    monkeypatch.setattr(env.kb, "_commit_memory", fail_after_index)
    error(memory_patch(env, memory, body=NEW, version=1, confirm=True), 409, "state_conflict")
    with env.kb.connection(OWNER) as db:
        row = db.execute(
            "SELECT body,state,version FROM agent_memories WHERE memory_id=?", (memory,)
        ).fetchone()
        assert tuple(row) == (SECRET, "proposed", 1)
        assert not db.execute("SELECT 1 FROM kb_nodes WHERE memory_id=?", (memory,)).fetchone()
        assert not db.execute(
            "SELECT 1 FROM note_sync_cursors WHERE source_app=?", ("@memory-v1:meta:" + memory,)
        ).fetchone()
    assert not env.kb.search_kb_nodes(OWNER, NEW)


def test_memory_parent_deleted(env):
    memory = env.kb.propose_memory(OWNER, env.session, SECRET)
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_sessions SET deleted_at=? WHERE session_id=?", (env.clock(), env.session)
        )
    error(memory_patch(env, memory, body=NEW, version=1), 404, "not_found")


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_session_mutations_require_origin_csrf_and_strict_body(env, method):
    path = f"/api/agent/sessions/{env.session}"
    kwargs = {"json": {"title": "new"}} if method == "PATCH" else {}
    assert (
        env.client.request(method, path, headers=env.headers(csrf=False), **kwargs).status_code
        == 403
    )
    assert (
        env.client.request(
            method, path, headers=env.headers(origin="https://evil.invalid"), **kwargs
        ).status_code
        == 403
    )
    error(env.request(method, path, json={"title": "new", "owner": OTHER}), 400, "invalid_request")


def test_no_new_private_content_in_control_plane_or_logs(env, caplog):
    patch_session(env, SECRET)
    env.run_turn(SECRET)
    memory = env.kb.propose_memory(OWNER, env.session, SECRET)
    assert memory_patch(env, memory, body=NEW, version=1, confirm=True).status_code == 200
    with env.control.connection() as db:
        dump = "\n".join(db.iterdump())
    for text in (SECRET, NEW):
        assert text not in dump
        assert text not in caplog.text


def test_note_reference_and_mention_routing(env):
    identity, _, _ = published(env)
    note = env.kb.upsert_highlight_note(
        OWNER,
        source_app="glue-test",
        external_note_id=str(uuid4()),
        source_id=identity,
        version=1,
        note_markdown=NEW,
    )["note_id"]
    chip = dict(id="note:" + note, kind="note", label="Private note", noteId=note)
    _, response = env.run_turn("@检索笔记 " + NEW, references=[chip])
    assert tool_result(response)["notes"][0]["noteId"] == note
    with env.kb.connection(OWNER) as db:
        arguments = json.loads(
            db.execute(
                "SELECT input_json FROM agent_tool_calls WHERE tool_name='note_lookup'"
            ).fetchone()[0]
        )
    assert arguments == {"query": NEW, "noteId": note}
    error(
        env.turn(references=[chip], owner=OTHER, session=env.new_session(owner=OTHER)),
        404,
        "not_found",
    )
    env.kb.delete_highlight_note(OWNER, note, version=2)
    error(env.turn(references=[chip]), 404, "not_found")


def test_memory_service_utf8_byte_limit_inside_real_app(env):
    # The memory HTTP boundary has its separate 64 KiB PATCH transport cap.
    # Exercise the service's independent 40,000-byte contract, including UTF-8.
    from research_workbench.agent_notes.memories_api import MemoriesService
    from research_workbench.agent_notes.service import NotesService
    from research_workbench.agent_notes.validation import NotesError

    service = MemoriesService(
        NotesService(
            member_dependency=lambda _: None,
            control_store=env.control,
            kb_store=env.kb,
            research_store=env.research,
            auth_config=env.config,
            clock=env.clock,
        )
    )
    memory = env.kb.propose_memory(OWNER, env.session, SECRET)
    member = env.control.get_member_authz(OWNER)
    body = "界" * 13333 + "a"
    edited = service.patch_memory(member, memory, dict(body=body, version=1, confirm=True))
    assert edited["body"] == body and edited["version"] == 2 and edited["state"] == "committed"
    for oversized in (body + "a", body + " "):
        with pytest.raises(NotesError) as caught:
            service.patch_memory(member, memory, dict(body=oversized, version=2))
        assert caught.value.code == "validation_failed"
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT body FROM kb_nodes WHERE memory_id=?", (memory,)).fetchone()[0]
            == body
        )


def test_stream_acquisition_cannot_resurrect_a_deleted_session(env, monkeypatch):
    turn = env.reserve(SECRET)
    acquire = env.control.acquire_stream_lease

    def delete_before_acquisition(*args, **kwargs):
        # Simulate another worker committing erasure after state() read the session.
        with env.control.transaction() as control, env.kb.transaction(OWNER) as db:
            env.runtime.sessions._erase(db, env.session, env.clock())
            db.execute(
                "UPDATE agent_sessions SET deleted_at=?,title='',summary='',notepad_json='{}' WHERE session_id=?",
                (env.clock(), env.session),
            )
            control.execute("DELETE FROM wb_agent_stream_leases WHERE turn_id=?", (turn["turnId"],))
        return acquire(*args, **kwargs)

    monkeypatch.setattr(env.control, "acquire_stream_lease", delete_before_acquisition)
    error(env.request("GET", turn["eventsUrl"]), 404, "not_found")
    assert not env.rows("SELECT * FROM wb_agent_stream_leases WHERE turn_id=?", (turn["turnId"],))
    with env.kb.connection(OWNER) as db:
        assert not db.execute(
            "SELECT * FROM agent_tool_calls WHERE turn_id=?", (turn["turnId"],)
        ).fetchall()
        assert not db.execute(
            "SELECT * FROM agent_turn_events WHERE turn_id=?", (turn["turnId"],)
        ).fetchall()


def test_delete_denies_turn_admission_before_provider_cancellation_finishes(env):
    entered, cancelling, release, second_entered = (asyncio.Event() for _ in range(4))
    calls = 0

    async def answer(**_):
        nonlocal calls
        calls += 1
        first = calls == 1
        (entered if first else second_entered).set()
        try:
            await asyncio.Event().wait()
        finally:
            if first:
                cancelling.set()
                await release.wait()

    env.runtime.answer_generator = answer
    first = env.reserve(SECRET)

    async def scenario():
        async with Browser(env, first):
            await asyncio.wait_for(entered.wait(), 5)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=env.app), base_url=env.config.workbench_origin
            ) as client:
                deletion = asyncio.create_task(
                    client.delete(f"/api/agent/sessions/{env.session}", headers=env.headers())
                )
                try:
                    await asyncio.wait_for(cancelling.wait(), 5)
                    response = await client.post(
                        f"/api/agent/sessions/{env.session}/turns",
                        headers=env.headers() | {"Idempotency-Key": str(uuid4())},
                        json={"message": NEW},
                    )
                    error(response, 404, "not_found")
                    release.set()
                    assert (await asyncio.wait_for(deletion, 5)).status_code == 200
                    state = env.runtime.states[first["turnId"]]
                    assert state.cancelled and state.task.done()
                    assert state.monitor is None or state.monitor.done()
                    assert env.ledger.turn(first["turnId"])["state"] == "settled"
                finally:
                    release.set()
                    if not deletion.done():
                        deletion.cancel()
                    await asyncio.gather(deletion, return_exceptions=True)

    env.client.portal.call(scenario)


def assert_private_bytes_erased(env, text):
    with env.kb.connection(OWNER) as db:
        assert text not in "\n".join(db.iterdump())
        assert all(
            text.encode() not in bytes(row[0])
            for row in db.execute("SELECT block FROM kb_nodes_fts_data")
        )
        path = Path(db.execute("PRAGMA database_list").fetchone()[2])
    assert text.encode() not in path.read_bytes()
    wal = Path(str(path) + "-wal")
    if wal.exists():
        assert text.encode() not in wal.read_bytes()
    assert env.kb.verify_fts_integrity(OWNER)


def copy_report_memory(env):
    report, _, _ = published(env)
    memory = env.kb.propose_memory(OWNER, env.session, SECRET, source_ids=[report])
    env.kb.confirm_memory(OWNER, memory)
    session_b = env.new_session()
    assert (
        env.request(
            "PATCH",
            f"/api/agent/projects/{env.study['id']}/settings",
            json={"use_global_memory": True},
        ).status_code
        == 200
    )
    env.runtime.systemone_client = FakeSystemOne()
    env.runtime.answer_generator = lambda **_: SECRET
    turn, response = env.run_turn(
        "Retrieve the saved conclusion",
        session=session_b,
        tool="kb_decision_search",
        arguments={"query": SECRET},
    )
    assert SECRET in response.text
    with env.kb.connection(OWNER) as db:
        row = db.execute(
            "SELECT * FROM agent_messages WHERE message_id=?", (turn["turnId"] + ":assistant",)
        ).fetchone()
        assert row["body"] == SECRET
        assert "memory:" + memory in json.loads(row["source_refs_json"])
    return memory, session_b, turn


def test_delete_report_backed_memory_copied_into_another_session(env):
    memory, session_b, turn = copy_report_memory(env)
    response = env.request("DELETE", f"/api/agent/sessions/{env.session}")
    assert response.status_code == 200, response.text
    with env.kb.connection(OWNER) as db:
        row = db.execute(
            "SELECT body,source_refs_json FROM agent_messages WHERE message_id=?",
            (turn["turnId"] + ":assistant",),
        ).fetchone()
        assert tuple(row) == ("", "[]")
        assert not db.execute(
            "SELECT 1 FROM agent_turn_events WHERE turn_id=?", (turn["turnId"],)
        ).fetchone()
        for identity in (memory, "memory:" + memory):
            assert db.execute(
                "SELECT 1 FROM kb_tombstones WHERE source_id=? AND permanently_blocked=1",
                (identity,),
            ).fetchone()
        assert tuple(
            db.execute(
                "SELECT summary,notepad_json FROM agent_sessions WHERE session_id=?", (session_b,)
            ).fetchone()
        ) == ("", "{}")
    assert_private_bytes_erased(env, SECRET)


@pytest.mark.parametrize("identity_prefix", ["", "memory:"])
def test_delete_transitive_json_only_memory_and_all_dependents(env, identity_prefix):
    assert (
        env.request(
            "PATCH",
            f"/api/agent/projects/{env.study['id']}/settings",
            json={"use_global_memory": True},
        ).status_code
        == 200
    )
    report, _, _ = published(env)
    memory = env.kb.propose_memory(OWNER, env.session, SECRET, source_ids=[report])
    env.kb.confirm_memory(OWNER, memory)
    session_b = env.new_session()
    downstream = env.kb.propose_memory(OWNER, session_b, SECRET)
    env.kb.confirm_memory(OWNER, downstream)
    source = "memory:" + downstream
    message = env.kb.append_message(OWNER, session_b, SECRET, source_ids=[source])
    turn = env.reserve("safe", session=session_b)
    env.terminal(turn, source_ids=[source], text=SECRET)
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_memories SET source_refs_json=? WHERE memory_id=?",
            (
                json.dumps([{"source_type": "memory", "source_id": identity_prefix + memory}]),
                downstream,
            ),
        )
        db.execute(
            "INSERT INTO agent_tool_calls VALUES(?,?,'note_lookup',?,?,?,?)",
            (
                str(uuid4()),
                turn["turnId"],
                json.dumps({"query": SECRET}),
                json.dumps({"text": SECRET}),
                json.dumps([source]),
                env.clock(),
            ),
        )
        db.execute(
            "UPDATE agent_sessions SET summary=?,notepad_json=? WHERE session_id=?",
            (SECRET, json.dumps({"source_id": source, "body": SECRET}), session_b),
        )
        # The derived source and node must disappear as well as the memory itself.
        db.execute(
            "DELETE FROM agent_source_refs WHERE target_type='memory' AND target_id=?",
            (downstream,),
        )
    response = env.request("DELETE", f"/api/agent/sessions/{env.session}")
    assert response.status_code == 200, response.text
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT body FROM agent_messages WHERE message_id=?", (message,)).fetchone()[
                0
            ]
            == ""
        )
        assert tuple(
            db.execute(
                "SELECT body,state FROM agent_memories WHERE memory_id=?", (downstream,)
            ).fetchone()
        ) == ("", "retracted")
        assert not db.execute("SELECT 1 FROM kb_nodes WHERE memory_id=?", (downstream,)).fetchone()
    assert_private_bytes_erased(env, SECRET)


@pytest.mark.parametrize("json_only", [False, True])
def test_delete_rewrites_derived_cold_archive_without_secret_bytes(env, json_only):
    memory, session_b, _ = copy_report_memory(env)
    safe_session = env.new_session()
    env.kb.append_message(OWNER, safe_session, NEW)
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 3
    row = env.runtime.session(OWNER, session_b)
    cold = env.kb.data_dir / "private-agents" / OWNER / row["cold_storage_key"]
    assert SECRET.encode() in gzip.decompress(cold.read_bytes())
    safe = env.runtime.session(OWNER, safe_session)
    safe_path = env.kb.data_dir / "private-agents" / OWNER / safe["cold_storage_key"]
    safe_bytes = safe_path.read_bytes()
    if json_only:
        # No reverse edges remain: the archive's JSON identities are authoritative.
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "DELETE FROM agent_source_refs WHERE target_id=? OR source_id=?",
                (session_b, "memory:" + memory),
            )
    response = env.request("DELETE", f"/api/agent/sessions/{env.session}")
    assert response.status_code == 200, response.text
    assert cold.exists()
    assert SECRET.encode() not in gzip.decompress(cold.read_bytes())
    current = env.runtime.session(OWNER, session_b)
    assert current["cold_sha256"] == hashlib.sha256(cold.read_bytes()).hexdigest()
    assert current["cold_sha256"] != row["cold_sha256"]
    assert SECRET not in json.dumps(load_cold_session(env.kb, OWNER, session_b))
    assert safe_path.read_bytes() == safe_bytes
    for archive in cold.parents[2].rglob("*.gz"):
        assert SECRET.encode() not in gzip.decompress(archive.read_bytes())
    assert_private_bytes_erased(env, SECRET)


@pytest.mark.parametrize("action", ["delete", "archive"])
def test_reservation_race_releases_unstarted_slot(env, monkeypatch, action):
    env.limits(execution_limit=1)
    session_b = env.new_session()
    checked, resume = Event(), Event()
    original = env.control.reserve_agent_turn

    def paused_reservation(*args, **kwargs):
        checked.set()
        assert resume.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(env.control, "reserve_agent_turn", paused_reservation)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(
            env.ledger.reserve_turn,
            OWNER,
            env.session,
            {"message": SECRET},
            idempotency_key=str(uuid4()),
            authz_version=env.control.get_member_authz(OWNER)["authz_version"],
        )
        try:
            assert checked.wait(5)
            if action == "delete":
                response = env.request("DELETE", f"/api/agent/sessions/{env.session}")
                assert response.status_code == 200, response.text
            else:
                with env.kb.transaction(OWNER) as db:
                    db.execute(
                        "UPDATE agent_sessions SET archived_at=? WHERE session_id=?",
                        (env.clock(), env.session),
                    )
        finally:
            resume.set()
        with pytest.raises(AgentRuntimeError) as caught:
            pending.result(timeout=5)
    assert caught.value.code == "not_found"
    rows = env.rows("SELECT * FROM wb_agent_usage_ledger WHERE session_id=?", (env.session,))
    assert len(rows) == 1
    assert (rows[0]["state"], rows[0]["started"], rows[0]["charged_turn"]) == ("released", 0, 0)
    assert env.turn("next", session=session_b).status_code == 201


def test_section_reader_resolved_container_returns_authorized_paragraph(env):
    report, tree, chip = published(
        env, report=report_data(sections=[dict(title="Methods", body=EXCERPT)])
    )
    section = tree.at_level(2)[0]
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute("SELECT body FROM kb_nodes WHERE node_id=?", (section.node_id,)).fetchone()[
                0
            ]
            == ""
        )
    denied = env.seed_evidence("unrelated report")
    env.kb.upsert_kb_node(
        OWNER,
        "denied-descendant",
        report,
        source_version=1,
        parent_node_id=section.node_id,
        level=3,
        body=SECRET,
        source_refs=[denied],
    )
    with env.kb.transaction(OWNER) as db:
        db.execute("INSERT INTO kb_tombstones VALUES('report',?,1,1,?)", (denied, env.clock()))
    chip.update(kind="section", reportId=report, jsonPointer="/sections/0")
    _, response = env.run_turn(tool="report_section_reader", arguments={}, references=[chip])
    result = tool_result(response)
    assert EXCERPT in "\n".join(item["text"] for item in result["sections"])
    assert section.node_id not in [item["resourceId"] for item in result["sections"]]
    assert SECRET not in response.text
    with env.kb.connection(OWNER) as db:
        refs = json.loads(
            db.execute(
                "SELECT source_refs_json FROM agent_tool_calls WHERE tool_name='report_section_reader'"
            ).fetchone()[0]
        )
        assert report in refs and denied not in refs


def test_study_filter_allows_explicit_standalone_false(env):
    env.new_session(studyId=None)
    response = env.request(
        "GET", "/api/agent/sessions", params={"studyId": env.study["id"], "standaloneOnly": "false"}
    )
    assert response.status_code == 200, response.text
    assert [row["sessionId"] for row in response.json()["sessions"]] == [env.session]
    error(
        env.request(
            "GET",
            "/api/agent/sessions",
            params={"studyId": env.study["id"], "standaloneOnly": "true"},
        ),
        400,
        "invalid_request",
    )


@pytest.mark.parametrize("method", ["GET", "PATCH", "DELETE"])
@pytest.mark.parametrize("query", ["unknown=x", "limit=0", "studyId=other"])
def test_single_session_rejects_all_query_parameters(env, method, query):
    query = query.replace("studyId=other", "studyId=" + env.studies[OTHER]["id"])
    body = {"json": {"title": "renamed"}} if method == "PATCH" else {}
    error(
        env.request(method, f"/api/agent/sessions/{env.session}?{query}", **body),
        400,
        "invalid_request",
    )


@pytest.mark.parametrize("recover_with_loader", [False, True])
@pytest.mark.parametrize("crash_stage", ["prepared", "replaced"])
def test_cold_rewrite_crash_preserves_independent_message(
    env, monkeypatch, recover_with_loader, crash_stage
):
    _, session_b, _ = copy_report_memory(env)
    independent = "Independent B-only message: 完整保留 🧪"
    message = env.kb.append_message(OWNER, session_b, independent)
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 2
    old = env.runtime.session(OWNER, session_b)
    path = env.kb.data_dir / "private-agents" / OWNER / old["cold_storage_key"]
    replace = session_service.os.replace
    finish = env.runtime.sessions._finish_rewrite
    crashed = False

    def crash_after_replace(src, dst, **kwargs):
        nonlocal crashed
        replace(src, dst, **kwargs)
        if crash_stage == "replaced" and dst == session_b + ".jsonl.gz" and not crashed:
            crashed = True
            raise RuntimeError("injected crash after archive replacement")

    def crash_after_prepare(owner, intent):
        nonlocal crashed
        if crash_stage == "prepared" and intent["session_id"] == session_b and not crashed:
            crashed = True
            raise RuntimeError("injected crash after private prepare commit")
        return finish(owner, intent)

    monkeypatch.setattr(session_service.os, "replace", crash_after_replace)
    monkeypatch.setattr(env.runtime.sessions, "_finish_rewrite", crash_after_prepare)
    deletion = f"/api/agent/sessions/{env.session}"
    error(env.request("DELETE", deletion), 500, "internal_error")
    assert crashed
    # Inspect crash state below the public read-before-replay recovery gate.
    assert (
        raw_rows(
            env.kb.data_dir / "private-agents" / OWNER / "agent_kb.sqlite3",
            "SELECT cold_sha256 FROM agent_sessions WHERE session_id=?",
            (session_b,),
        )[0]["cold_sha256"]
        == old["cold_sha256"]
    )
    assert (hashlib.sha256(path.read_bytes()).hexdigest() != old["cold_sha256"]) == (
        crash_stage == "replaced"
    )
    with env.kb.connection(OWNER) as db:
        assert db.execute(
            "SELECT 1 FROM note_sync_cursors WHERE source_app=?",
            ("@session-v1:rewrite:" + session_b,),
        ).fetchone()
    if recover_with_loader:
        # Maintenance runs native recovery before collecting unreferenced staging.
        assert (
            archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 0
        )
        records = load_cold_session(env.kb, OWNER, session_b)
        assert any(r["row"].get("body") == independent for r in records)
    response = env.request("DELETE", deletion)
    assert response.status_code == 200, response.text
    records = load_cold_session(env.kb, OWNER, session_b)
    assert (
        next(r["row"]["body"] for r in records if r["row"].get("message_id") == message)
        == independent
    )
    assert SECRET not in json.dumps(records)
    detail = env.request("GET", f"/api/agent/sessions/{session_b}")
    assert detail.status_code == 200 and independent in [
        m["body"] for m in detail.json()["messages"]
    ]
    assert SECRET.encode() not in gzip.decompress(path.read_bytes())
    assert (
        env.runtime.session(OWNER, session_b)["cold_sha256"]
        == hashlib.sha256(path.read_bytes()).hexdigest()
    )
    assert path.stat().st_mode & 0o777 == 0o600
    assert not list(path.parent.glob("*.tmp"))
    with env.kb.connection(OWNER) as db:
        assert not db.execute(
            "SELECT 1 FROM note_sync_cursors WHERE source_app LIKE '@session-v1:%'"
        ).fetchone()
    assert_private_bytes_erased(env, SECRET)
    error(env.request("DELETE", deletion), 404, "not_found")


@pytest.mark.parametrize("delete_target", ["rewritten_session", "retry_source"])
def test_delete_retires_native_rewrite_journal_after_hash_commit(env, monkeypatch, delete_target):
    _, session_b, _ = copy_report_memory(env)
    independent = "Independent B message survives committed rewrite recovery: 完整保留 🧪"
    message_b = env.kb.append_message(OWNER, session_b, independent)
    session_c = env.new_session()
    message_c = env.kb.append_message(OWNER, session_c, NEW)
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 3
    root = env.kb.data_dir / "private-agents" / OWNER
    before_b = env.runtime.session(OWNER, session_b)
    path_b = root / before_b["cold_storage_key"]
    before_c = env.runtime.session(OWNER, session_c)
    path_c = root / before_c["cold_storage_key"]
    original_c = path_c.read_bytes()
    journal = root / "cold" / ".rewrite-intents" / (session_b + ".json")
    finish = session_service._finish_rewrite
    saved = None

    def crash_before_native_cleanup(kb, owner, intent):
        nonlocal saved
        if intent["session_id"] == session_b and saved is None:
            saved = dict(intent)
            # The service has committed the new hash and removed its SQL intent;
            # only the native journal cleanup remains at this exact crash point.
            assert env.runtime.session(OWNER, session_b)["cold_sha256"] == intent["new_sha256"]
            with env.kb.connection(OWNER) as db:
                assert not db.execute(
                    "SELECT 1 FROM note_sync_cursors WHERE source_app=?",
                    ("@session-v1:rewrite:" + session_b,),
                ).fetchone()
            assert json.loads(journal.read_text()) == intent
            raise RuntimeError("crash after hash commit before native journal cleanup")
        return finish(kb, owner, intent)

    monkeypatch.setattr(session_service, "_finish_rewrite", crash_before_native_cleanup)
    deletion = f"/api/agent/sessions/{env.session}"
    error(env.request("DELETE", deletion), 500, "internal_error")
    assert saved is not None and journal.is_file()
    assert saved["old_sha256"] == before_b["cold_sha256"]
    assert saved["new_sha256"] != saved["old_sha256"]
    assert hashlib.sha256(path_b.read_bytes()).hexdigest() == saved["new_sha256"]
    # A completed rewrite may also leave a duplicate staging file to retire.
    staged = path_b.with_name(saved["staged_name"])
    staged.write_bytes(path_b.read_bytes())
    staged.chmod(0o600)
    if delete_target == "rewritten_session":
        deletion = f"/api/agent/sessions/{session_b}"
    response = env.request("DELETE", deletion)
    assert response.status_code == 200, response.text
    # Check before invoking any loader: DELETE itself must retire the journal.
    assert not journal.exists()
    assert not staged.exists()
    assert not list(journal.parent.glob("*.json"))
    if delete_target == "rewritten_session":
        with env.kb.connection(OWNER) as db:
            current_b = db.execute(
                "SELECT cold_storage_key,cold_sha256 FROM agent_sessions WHERE session_id=?",
                (session_b,),
            ).fetchone()
            assert tuple(current_b) == (None, None)
        assert not path_b.exists()
    else:
        records = load_cold_session(env.kb, OWNER, session_b)
        assert (
            next(r["row"]["body"] for r in records if r["row"].get("message_id") == message_b)
            == independent
        )
        assert SECRET not in json.dumps(records)
        assert SECRET.encode() not in gzip.decompress(path_b.read_bytes())
    records = load_cold_session(env.kb, OWNER, session_c)
    assert next(r["row"]["body"] for r in records if r["row"].get("message_id") == message_c) == NEW
    assert path_c.read_bytes() == original_c
    assert env.runtime.session(OWNER, session_c)["cold_sha256"] == before_c["cold_sha256"]
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 0


@pytest.mark.parametrize("delete_rewritten_session", [False, True])
@pytest.mark.parametrize("sql_state", ["absent", "stale"])
def test_delete_preserves_unrelated_pending_native_rewrite(
    env, monkeypatch, delete_rewritten_session, sql_state
):
    session_b = env.new_session()
    message = env.kb.append_message(OWNER, session_b, NEW)
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 2
    before = env.runtime.session(OWNER, session_b)
    root = env.kb.data_dir / "private-agents" / OWNER
    archive = root / before["cold_storage_key"]
    original = archive.read_bytes()
    records = [json.loads(line) for line in gzip.decompress(original).splitlines()]
    records[0]["row"]["title"] = "Pending archive rewrite"
    with session_service._cold_operations_lock(env.kb, OWNER):
        staged_name, sha = session_service._stage_archive(
            env.kb, OWNER, before["cold_storage_key"], records
        )
        intent = dict(
            session_id=session_b,
            cold_storage_key=before["cold_storage_key"],
            old_sha256=before["cold_sha256"],
            new_sha256=sha,
            staged_name=staged_name,
        )
        session_service._write_intent(env.kb, OWNER, intent)
        stale = dict(intent, old_sha256="f" * 64, new_sha256="e" * 64)
        if sql_state == "stale":
            with env.kb.transaction(OWNER) as db:
                session_service._save_intent(
                    db, "@session-v1:rewrite:" + session_b, stale, env.clock()
                )
    journal = root / "cold" / ".rewrite-intents" / (session_b + ".json")
    staged = archive.with_name(staged_name)
    staged_bytes = staged.read_bytes()
    assert intent["old_sha256"] != intent["new_sha256"]

    def forbid_sql_replay(*_):
        pytest.fail("an obsolete SQL intent must never replace the current native journal")

    monkeypatch.setattr(session_service, "_write_intent", forbid_sql_replay)
    target = session_b if delete_rewritten_session else env.session
    response = env.request("DELETE", f"/api/agent/sessions/{target}")
    assert response.status_code == 200, response.text
    with env.kb.connection(OWNER) as db:
        pending = db.execute(
            "SELECT cursor FROM note_sync_cursors WHERE source_app=?",
            ("@session-v1:rewrite:" + session_b,),
        ).fetchone()
    if delete_rewritten_session:
        assert pending is None
        assert not journal.exists() and not staged.exists() and not archive.exists()
    else:
        assert (json.loads(pending[0]) if pending else None) == (
            stale if sql_state == "stale" else None
        )
        # The public checkout completes the native journal; stale SQL intents
        # cannot overwrite it or erase the unrelated session's independent data.
        assert not journal.exists() and not staged.exists()
        assert archive.read_bytes() == staged_bytes
        assert env.runtime.session(OWNER, session_b)["cold_sha256"] == intent["new_sha256"]
        records = load_cold_session(env.kb, OWNER, session_b)
        assert (
            next(r["row"]["body"] for r in records if r["row"].get("message_id") == message) == NEW
        )


@pytest.mark.parametrize("journal_state", ["deleted", "unarchived"])
def test_delete_retires_orphaned_native_rewrite_without_following_staging_symlink(
    env, tmp_path, journal_state
):
    session_b = env.new_session()
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 2
    before = env.runtime.session(OWNER, session_b)
    root = env.kb.data_dir / "private-agents" / OWNER
    archive = root / before["cold_storage_key"]
    staged = archive.with_name(archive.name + "." + uuid4().hex + ".tmp")
    unrelated = tmp_path / "unrelated-staging-target"
    unrelated.write_text(NEW)
    staged.symlink_to(unrelated)
    intent = dict(
        session_id=session_b,
        cold_storage_key=before["cold_storage_key"],
        old_sha256=before["cold_sha256"],
        new_sha256="0" * 64,
        staged_name=staged.name,
    )
    with session_service._cold_operations_lock(env.kb, OWNER):
        session_service._write_intent(env.kb, OWNER, intent)
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "UPDATE agent_sessions SET deleted_at=?,archived_at=NULL,cold_storage_key=NULL,cold_sha256=NULL WHERE session_id=?",
                (env.clock() if journal_state == "deleted" else None, session_b),
            )
        archive.unlink()
    journal = root / "cold" / ".rewrite-intents" / (session_b + ".json")
    response = env.request("DELETE", f"/api/agent/sessions/{env.session}")
    assert response.status_code == 200, response.text
    assert not journal.exists() and not staged.is_symlink()
    assert unrelated.read_text() == NEW


@pytest.mark.parametrize("recovery", ["reconcile", "retry", "reserve"])
def test_delete_private_commit_recovers_control_quota(env, monkeypatch, recovery):
    env.limits(execution_limit=1)
    session_b = env.new_session()
    turn = env.reserve(SECRET)
    with env.control.transaction() as db:
        db.execute(
            "INSERT INTO wb_agent_stream_leases VALUES(?,?,?,?,?,?,?)",
            (turn["turnId"], OWNER, "test-auth", str(uuid4()), 1, 1, env.clock() + 60),
        )
    transaction = env.control.transaction
    crashed = False

    @contextmanager
    def crash_before_control_commit():
        nonlocal crashed
        with transaction() as control:
            yield control
            with env.kb.connection(OWNER) as db:
                deleted = db.execute(
                    "SELECT deleted_at FROM agent_sessions WHERE session_id=?", (env.session,)
                ).fetchone()[0]
            if deleted is not None and not crashed:
                crashed = True
                raise RuntimeError("injected crash after private erasure commit")

    monkeypatch.setattr(env.control, "transaction", crash_before_control_commit)
    deletion = f"/api/agent/sessions/{env.session}"
    error(env.request("DELETE", deletion), 500, "internal_error")
    row = env.ledger.turn(turn["turnId"])
    assert (row["state"], row["started"], row["charged_turn"]) == ("reserved", 0, 1)
    assert env.rows("SELECT * FROM wb_agent_stream_leases WHERE turn_id=?", (turn["turnId"],))
    # The pending receipt permits only owner deletion recovery, never content access.
    error(env.request("GET", deletion), 404, "not_found")
    error(env.request("DELETE", deletion, owner=OTHER), 404, "not_found")
    error(env.request("GET", turn["eventsUrl"]), 404, "not_found")
    error(env.turn(session=env.session), 404, "not_found")
    if recovery != "retry":
        # B2 protects even a stale-looking reservation while its stream lease
        # is valid. Background/quota recovery must wait for lease expiry.
        assert env.ledger.reconcile_unstarted_turns(OWNER) == []
        env.clock.value += 61
    if recovery == "reconcile":
        assert env.ledger.reconcile_unstarted_turns(OWNER) == [turn["turnId"]]
    if recovery == "retry":
        assert env.request("DELETE", deletion).json() == {"sessionId": env.session, "deleted": True}
    assert env.turn("B can reserve", session=session_b).status_code == 201
    row = env.ledger.turn(turn["turnId"])
    assert (row["state"], row["started"], row["charged_turn"]) == ("released", 0, 0)
    assert not env.rows("SELECT * FROM wb_agent_stream_leases WHERE turn_id=?", (turn["turnId"],))
    if recovery != "retry":
        assert env.request("DELETE", deletion).json() == {"sessionId": env.session, "deleted": True}
    error(env.request("DELETE", deletion), 404, "not_found")
    assert_private_bytes_erased(env, SECRET)


def nested_report(prefix="", *, large=False):
    text = ('引号\\"\n🧪' * 9000) if large else "target evidence"
    return report_data(
        sections=[
            dict(
                title="Parent",
                subsections=[
                    dict(
                        title="Chosen",
                        paragraphs=[
                            dict(id="first", text=prefix + "first " + text),
                            dict(id="second", text=prefix + "second evidence"),
                        ],
                    ),
                    dict(
                        title="Sibling",
                        paragraphs=[dict(id="sibling", text="SIBLING_SUBSECTION_MUST_NOT_BLEED")],
                    ),
                ],
            ),
            dict(title="Other", paragraphs=[dict(id="other", text="OTHER_SECTION_MUST_NOT_BLEED")]),
        ]
    )


@pytest.mark.parametrize(
    "tool", ["report_section_reader", "decompose_report", "kb_decision_search", "compare_reports"]
)
def test_nested_subsection_reads_all_and_only_authorized_leaves(env, tool):
    identity, tree, chip = published(env, report=nested_report())
    pointer = "/sections/0/subsections/0"
    assert not any(node.source_path == pointer for node in tree.nodes)
    wanted = [node for node in tree.nodes if node.source_path.startswith(pointer + "/")]
    assert len(wanted) == 2
    chip.update(kind="section", jsonPointer=pointer)
    refs = [chip]
    if tool == "compare_reports":
        _, _, second = published(env, report=nested_report("second report "))
        refs.append(second | dict(kind="section", jsonPointer=pointer))
    turn, response = env.run_turn(
        "read attached subsection",
        tool=tool,
        arguments={"query": "nonmatching query"} if tool == "kb_decision_search" else {},
        references=refs,
    )
    result = tool_result(response)
    text = json.dumps(result, ensure_ascii=False)
    assert "first target evidence" in text and "second evidence" in text
    assert "SIBLING_SUBSECTION_MUST_NOT_BLEED" not in response.text
    assert "OTHER_SECTION_MUST_NOT_BLEED" not in response.text
    with env.kb.connection(OWNER) as db:
        resolved = env.runtime.journal.metadata(db, turn["turnId"])["request"]["references"][0]
    assert resolved["jsonPointer"] == pointer
    assert resolved["nodeIds"] == [node.node_id for node in wanted]
    assert resolved["nodeId"] == wanted[0].node_id
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 32_000
    check_frames(response)
    assert identity == resolved["reportId"]


@pytest.mark.parametrize(
    "fault",
    [
        "other",
        "expired",
        "archived",
        "deleted",
        "tombstone",
        "node_tombstone",
        "linked_tombstone",
        "missing",
        "segment_boundary",
    ],
)
def test_nested_subsection_reference_fails_closed(env, fault):
    identity, tree, chip = published(
        env, owner=OTHER if fault == "other" else OWNER, report=nested_report()
    )
    chip.update(kind="section", jsonPointer="/sections/0/subsections/0")
    if fault in {"expired", "archived", "deleted"}:
        column = {
            "expired": "user_readable_until=?",
            "archived": "archive_state='archived',archived_at=?",
            "deleted": "delete_requested_at=?",
        }[fault]
        with env.control.transaction() as db:
            db.execute(
                f"UPDATE wb_research_reports SET {column} WHERE report_id=?",
                (env.clock(), identity),
            )
    if fault in {"tombstone", "node_tombstone", "linked_tombstone"}:
        nodes = [n for n in tree.nodes if n.source_path.startswith(chip["jsonPointer"] + "/")]
        with env.kb.transaction(OWNER) as db:
            targets = [n.node_id for n in nodes] if fault == "node_tombstone" else [identity]
            if fault == "linked_tombstone":
                target = env.seed_evidence("denied linked source")
                targets = [target]
                db.executemany(
                    "INSERT INTO agent_source_refs VALUES(?,'node',?)",
                    [(target, node.node_id) for node in nodes],
                )
            db.executemany(
                "INSERT INTO kb_tombstones VALUES(?,?,1,1,?)",
                [
                    ("node" if fault == "node_tombstone" else "report", target, env.clock())
                    for target in targets
                ],
            )
    if fault in {"missing", "segment_boundary"}:
        chip["jsonPointer"] = "/sections/0/subsections/" + ("999" if fault == "missing" else "01")
    error(env.turn(references=[chip]), 404, "not_found")


@pytest.mark.parametrize(
    "tool", ["report_section_reader", "decompose_report", "kb_decision_search", "compare_reports"]
)
def test_nested_subsection_output_obeys_all_byte_caps(env, tool):
    _, _, chip = published(env, report=nested_report(large=True))
    chip.update(kind="section", jsonPointer="/sections/0/subsections/0")
    refs = [chip]
    if tool == "compare_reports":
        _, _, other = published(env, report=nested_report())
        refs.append(other | dict(kind="section", jsonPointer=chip["jsonPointer"]))
    _, response = env.run_turn(
        tool=tool,
        arguments={"query": "attached"} if tool == "kb_decision_search" else {},
        references=refs,
    )
    result = tool_result(response)
    assert result["truncated"]
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 32_000
    assert "SIBLING_SUBSECTION_MUST_NOT_BLEED" not in response.text
    check_frames(response)


@pytest.mark.parametrize("action", ["undo", "delete", "reject", "session"])
def test_memory_type_persists_and_erasure_removes_metadata(env, action):
    memory = env.kb.propose_memory(OWNER, env.session, "remember me")
    path = f"/api/agent/memories/{memory}"
    assert "memoryType" not in env.request("GET", "/api/agent/memories").json()["items"][0]
    first = memory_patch(env, memory, body="remember me", version=1, memoryType="hypothesis")
    assert first.status_code == 200 and first.json()["memoryType"] == "hypothesis"
    assert (
        env.request("GET", "/api/agent/memories").json()["items"][0]["memoryType"] == "hypothesis"
    )
    if action != "reject":
        assert env.request("POST", path + "/confirm").json()["memoryType"] == "hypothesis"
    updated = memory_patch(env, memory, body="new memory", version=2, memoryType="conclusion")
    assert updated.status_code == 200 and updated.json()["memoryType"] == "conclusion"
    assert (
        env.request("GET", "/api/agent/memories").json()["items"][0]["memoryType"] == "conclusion"
    )
    error(
        memory_patch(env, memory, body="stale", version=2, memoryType="preference"),
        409,
        "version_conflict",
    )
    assert (
        env.request("GET", "/api/agent/memories").json()["items"][0]["memoryType"] == "conclusion"
    )
    if action == "session":
        response = env.request("DELETE", f"/api/agent/sessions/{env.session}")
    else:
        response = env.request(
            "DELETE" if action == "delete" else "POST",
            path if action == "delete" else path + "/" + action,
        )
    assert response.status_code == 200 and "memoryType" not in response.json()
    assert all(
        "memoryType" not in item
        for item in env.request("GET", "/api/agent/memories?status=retracted").json()["items"]
    )
    with env.kb.connection(OWNER) as db:
        assert not db.execute(
            "SELECT 1 FROM note_sync_cursors WHERE source_app=?", ("@memory-v1:meta:" + memory,)
        ).fetchone()


def test_disconnect_cannot_recreate_metadata_after_other_worker_deletes(env, monkeypatch):
    turn = env.reserve(SECRET)
    kb = UserKBStore(env.kb.data_dir, clock=env.clock)
    worker = AgentRuntimeService(control_store=env.control, kb_store=kb, clock=env.clock)
    state = worker.state(OWNER, turn["turnId"])
    state.connection_id, state.fence = str(uuid4()), 1
    with env.control.transaction() as db:
        db.execute(
            "INSERT INTO wb_agent_stream_leases VALUES(?,?,?,?,?,?,?)",
            (turn["turnId"], OWNER, "test-auth", state.connection_id, 1, 1, env.clock() + 60),
        )
    paused, resume = Event(), Event()
    update = worker.journal.update_metadata

    def pause_after_liveness_read(*args, **kwargs):
        if "disconnectDeadline" in kwargs:
            paused.set()
            assert resume.wait(10)
        return update(*args, **kwargs)

    monkeypatch.setattr(worker.journal, "update_metadata", pause_after_liveness_read)

    async def disconnect():
        await worker.streams.disconnect(state, state.connection_id, state.fence)
        if state.watcher:
            state.watcher.cancel()
            await asyncio.gather(state.watcher, return_exceptions=True)

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(asyncio.run, disconnect())
            try:
                assert paused.wait(5)
                response = env.request("DELETE", f"/api/agent/sessions/{env.session}")
                assert response.status_code == 200, response.text
            finally:
                resume.set()
            pending.result(timeout=5)
        with env.kb.connection(OWNER) as db:
            assert not db.execute(
                "SELECT 1 FROM agent_tool_calls WHERE turn_id=?", (turn["turnId"],)
            ).fetchone()
    finally:
        kb.pool.close_all()


@pytest.mark.parametrize(
    "tool", ["report_section_reader", "decompose_report", "kb_decision_search", "compare_reports"]
)
def test_nested_subsection_filters_denied_leaf_without_losing_authorized_leaf(env, tool):
    data = nested_report()
    data["sections"][0]["subsections"][0]["paragraphs"][1]["text"] = SECRET
    _, tree, chip = published(env, report=data)
    pointer = "/sections/0/subsections/0"
    chip.update(kind="section", jsonPointer=pointer)
    denied = next(n for n in tree.nodes if n.source_path == pointer + "/paragraphs/1/text")
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "INSERT INTO kb_tombstones VALUES('node',?,1,1,?)", (denied.node_id, env.clock())
        )
    refs = [chip]
    if tool == "compare_reports":
        _, _, other = published(env, report=nested_report())
        refs.append(other | dict(kind="section", jsonPointer=pointer))
    _, response = env.run_turn(
        tool=tool,
        arguments={"query": "attached"} if tool == "kb_decision_search" else {},
        references=refs,
    )
    assert "first target evidence" in json.dumps(tool_result(response))
    assert SECRET not in response.text
    assert denied.node_id not in json.dumps(tool_result(response))
    assert "SIBLING_SUBSECTION_MUST_NOT_BLEED" not in response.text


@pytest.mark.parametrize("fault", ["cancelled", "missing", "tombstoned"])
def test_quota_admission_reconciles_orphan_private_turns(env, fault):
    env.limits(execution_limit=1)
    session_b = env.new_session()
    turn = env.reserve()
    with env.kb.transaction(OWNER) as db:
        if fault == "cancelled":
            db.execute(
                "UPDATE agent_turns SET state='cancelled' WHERE turn_id=?", (turn["turnId"],)
            )
        elif fault == "missing":
            db.execute("DELETE FROM agent_turns WHERE turn_id=?", (turn["turnId"],))
        else:
            db.execute(
                "INSERT INTO kb_tombstones VALUES('session',?,1,1,?)", (env.session, env.clock())
            )
    if fault == "missing":
        error(env.turn(session=session_b), 429, "quota_exceeded")
        env.clock.value += env.ledger.unstarted_grace_seconds
    assert env.turn(session=session_b).status_code == 201
    row = env.ledger.turn(turn["turnId"])
    assert (row["state"], row["charged_turn"]) == ("released", 0)


def test_delete_rechecks_concurrent_derived_sse_and_message_writes(env, monkeypatch):
    memory, session_b, _ = copy_report_memory(env)
    turn = env.reserve("in-flight independent request", session=session_b)
    kb = UserKBStore(env.kb.data_dir, clock=env.clock)
    # Pin the second runtime before raw fault injection can exercise SQLite
    # descriptor reuse; the normal writer still goes through its public gate.
    with kb.connection(OWNER):
        pass
    worker = AgentRuntimeService(control_store=env.control, kb_store=kb, clock=env.clock)
    private_path = env.kb.data_dir / "private-agents" / OWNER / "agent_kb.sqlite3"
    paused, resume = Event(), Event()
    rewrite = env.runtime.sessions._rewrite_archives

    def pause_after_prepare(*args):
        paused.set()
        assert resume.wait(10)
        return rewrite(*args)

    monkeypatch.setattr(env.runtime.sessions, "_rewrite_archives", pause_after_prepare)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            deletion = pool.submit(env.request, "DELETE", f"/api/agent/sessions/{env.session}")
            try:
                assert paused.wait(5)
                # A public writer may wait for synchronous replay's cold lock,
                # but must never write through the committed revocation fence.
                attempted = Event()

                def normal_writer():
                    attempted.set()
                    worker.journal.append(
                        OWNER,
                        turn["turnId"],
                        "message.delta",
                        dict(messageId="late", text=SECRET),
                        source_ids=["memory:" + memory],
                    )

                writing = pool.submit(normal_writer)
                assert attempted.wait(5)
                with closing(sqlite3.connect(private_path)) as db:
                    assert (
                        db.execute(
                            "SELECT deleted_at FROM agent_sessions WHERE session_id=?",
                            (env.session,),
                        ).fetchone()[0]
                        is not None
                    )
                    for kind, identity in (("session", env.session), ("memory", memory)):
                        for source in (identity, f"{kind}:{identity}"):
                            assert db.execute(
                                "SELECT 1 FROM kb_tombstones WHERE source_type=? AND source_id=? AND permanently_blocked=1",
                                (kind, source),
                            ).fetchone()
                # Model an already-authorized stale writer, bypassing the new
                # fence. The final transaction must discover these new edges too.
                with closing(sqlite3.connect(private_path)) as db, db:
                    db.row_factory = sqlite3.Row
                    db.execute(
                        "INSERT INTO agent_turn_events VALUES(?,1,'message.delta',?,?,?)",
                        (
                            turn["turnId"],
                            json.dumps(dict(messageId="late", text=SECRET)),
                            json.dumps(["memory:" + memory]),
                            env.clock(),
                        ),
                    )
                    from research_workbench.agent_storage.revocation_log import _bound_kb

                    _bound_kb(env.kb.data_dir, db).append_message(
                        OWNER,
                        session_b,
                        SECRET,
                        turn_id=turn["turnId"],
                        message_id="late",
                        now=env.clock(),
                    )
                    db.execute(
                        "UPDATE agent_messages SET source_refs_json=? WHERE message_id='late'",
                        (json.dumps(["memory:" + memory]),),
                    )
            finally:
                resume.set()
            response = deletion.result(timeout=10)
            with pytest.raises(AgentRuntimeError):
                writing.result(timeout=10)
        assert response.status_code == 200, response.text
        with kb.connection(OWNER) as db:
            assert not db.execute(
                "SELECT 1 FROM agent_turn_events WHERE turn_id=?", (turn["turnId"],)
            ).fetchone()
            assert (
                db.execute("SELECT body FROM agent_messages WHERE message_id='late'").fetchone()[0]
                == ""
            )
        assert_private_bytes_erased(env, SECRET)
    finally:
        kb.pool.close_all()


def test_stale_sql_rewrite_after_native_recovery_and_new_report_generation(env, monkeypatch):
    _, session_b, _ = copy_report_memory(env)
    independent = "Independent B content survives two archive generations"
    message = env.kb.append_message(OWNER, session_b, independent)
    # A separate report supplies a record the subsequent purge will change.
    report, _, _ = published(env)
    env.kb.append_message(OWNER, session_b, "separate purge evidence", source_ids=[report])
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock() + 1, inactive_seconds=0) == 2
    finish = env.runtime.sessions._finish_rewrite
    saved = None

    def crash_after_prepare(owner, intent):
        nonlocal saved
        if intent["session_id"] == session_b and saved is None:
            saved = intent
            raise RuntimeError("crash after SQL rewrite prepare")
        return finish(owner, intent)

    monkeypatch.setattr(env.runtime.sessions, "_finish_rewrite", crash_after_prepare)
    deletion = f"/api/agent/sessions/{env.session}"
    error(env.request("DELETE", deletion), 500, "internal_error")
    assert saved is not None
    load_cold_session(env.kb, OWNER, session_b)
    assert env.runtime.session(OWNER, session_b)["cold_sha256"] == saved["new_sha256"]
    purge_deleted_report(env.kb, OWNER, report, now=env.clock())
    current = env.runtime.session(OWNER, session_b)
    assert current["cold_sha256"] not in {saved["old_sha256"], saved["new_sha256"]}
    with env.kb.connection(OWNER) as db:
        assert db.execute(
            "SELECT 1 FROM note_sync_cursors WHERE source_app=?",
            ("@session-v1:rewrite:" + session_b,),
        ).fetchone()
    write_intent = session_service._write_intent

    def forbid_obsolete_journal(kb, owner, intent):
        assert intent != saved, "obsolete SQL intent must never recreate a filesystem journal"
        return write_intent(kb, owner, intent)

    monkeypatch.setattr(session_service, "_write_intent", forbid_obsolete_journal)
    response = env.request("DELETE", deletion)
    assert response.status_code == 200, response.text
    for _ in range(2):
        records = load_cold_session(env.kb, OWNER, session_b)
        assert (
            next(r["row"]["body"] for r in records if r["row"].get("message_id") == message)
            == independent
        )
        assert SECRET not in json.dumps(records)
    path = env.kb.data_dir / "private-agents" / OWNER / current["cold_storage_key"]
    assert SECRET.encode() not in gzip.decompress(path.read_bytes())
    assert_private_bytes_erased(env, SECRET)


def test_quota_does_not_steal_other_process_materialization_window(env, monkeypatch):
    env.limits(execution_limit=1)
    session_b = env.new_session()
    materialize = env.ledger._materialize
    observed = []

    def pause_before_materialization(row, body, report_argument_versions=None):
        with env.kb.connection(OWNER) as db:
            assert not db.execute(
                "SELECT 1 FROM agent_turns WHERE turn_id=?", (row["turn_id"],)
            ).fetchone()
        # A separate interpreter has its own _LEDGER_LOCK and SQLite pool.
        script = """
import json, sys
sys.path[:0] = json.loads(sys.argv[1])
from research_workbench.agent_storage.control_schema import ControlPlaneStore
from research_workbench.agent_storage.user_kb_store import UserKBStore
from research_workbench.agent_runtime.ledger import AgentLedgerManager
from research_workbench.agent_runtime import AgentRuntimeError
clock = lambda: float(sys.argv[6])
control = ControlPlaneStore(sys.argv[2], clock=clock)
kb = UserKBStore(sys.argv[3], clock=clock)
try:
    ledger = AgentLedgerManager(control, kb, clock=clock)
    try:
        ledger.reserve_turn(sys.argv[4], sys.argv[5], {"message": "B"}, idempotency_key="process-b", authz_version=1)
    except AgentRuntimeError as exc:
        print(exc.code)
    else:
        raise AssertionError("B stole A's reservation")
finally:
    kb.pool.close_all()
"""
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                script,
                json.dumps(sys.path),
                str(env.control.database_path),
                str(env.kb.data_dir),
                OWNER,
                session_b,
                str(env.clock()),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        assert result.stdout.strip() == "quota_exceeded", result.stderr
        assert env.ledger.turn(row["turn_id"])["state"] == "reserved"
        observed.append(row["turn_id"])
        return materialize(row, body, report_argument_versions)

    monkeypatch.setattr(env.ledger, "_materialize", pause_before_materialization)
    turn = env.reserve("A materializes successfully")
    assert observed == [turn["turnId"]]
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT state FROM agent_turns WHERE turn_id=?", (turn["turnId"],)
            ).fetchone()[0]
            == "prepared"
        )


def test_live_dependent_session_completes_and_reindexes_after_delete(env):
    _, session_b, old_turn = copy_report_memory(env)
    response = env.request("DELETE", f"/api/agent/sessions/{env.session}")
    assert response.status_code == 200, response.text
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT body FROM agent_messages WHERE message_id=?",
                (old_turn["turnId"] + ":assistant",),
            ).fetchone()[0]
            == ""
        )
        assert not db.execute(
            "SELECT 1 FROM kb_tombstones WHERE source_type='session' AND source_id IN (?,?)",
            (session_b, "session:" + session_b),
        ).fetchone()
        assert not db.execute(
            "SELECT 1 FROM kb_sources WHERE source_key=?", ("session:" + session_b,)
        ).fetchone()
    env.runtime.answer_generator = lambda **_: NEW
    turn, response = env.run_turn("A new independent question", session=session_b)
    assert frames(response.content)[-1]["payload"] == dict(
        status="completed", settlementState="settled"
    )
    with env.kb.connection(OWNER) as db:
        assert (
            db.execute(
                "SELECT body FROM agent_messages WHERE message_id=?",
                (turn["turnId"] + ":assistant",),
            ).fetchone()[0]
            == NEW
        )
        assert db.execute(
            "SELECT 1 FROM kb_sources WHERE source_key=? AND state='ready'",
            ("session:" + session_b,),
        ).fetchone()
        assert db.execute(
            "SELECT 1 FROM kb_nodes WHERE source_id=? AND body LIKE ?",
            ("session:" + session_b, "%" + NEW + "%"),
        ).fetchone()
    assert_private_bytes_erased(env, SECRET)


@pytest.mark.parametrize("retraction", ["retention", "purge"])
def test_list_prunes_metadata_after_automatic_memory_retraction(env, retraction):
    report, _, _ = published(env)
    memory = env.kb.propose_memory(OWNER, env.session, "report-backed memory", source_ids=[report])
    response = memory_patch(
        env, memory, body="report-backed memory", version=1, memoryType="hypothesis"
    )
    assert response.status_code == 200
    if retraction == "purge":
        purge_deleted_report(env.kb, OWNER, report, now=env.clock())
    else:
        # Simulate a legacy retraction predating transactional metadata cleanup.
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "UPDATE agent_memories SET state='retracted',deleted_at=? WHERE memory_id=?",
                (env.clock() + 31 * 86400, memory),
            )
    key = "@memory-v1:meta:" + memory
    with env.kb.connection(OWNER) as db:
        present = db.execute(
            "SELECT 1 FROM note_sync_cursors WHERE source_app=?", (key,)
        ).fetchone()
        assert bool(present) is (retraction == "retention")
    response = env.request("GET", "/api/agent/memories?status=retracted")
    assert response.status_code == 200, response.text
    item = next(item for item in response.json()["items"] if item["memoryId"] == memory)
    assert "memoryType" not in item
    with env.kb.connection(OWNER) as db:
        assert not db.execute(
            "SELECT 1 FROM note_sync_cursors WHERE source_app=?", (key,)
        ).fetchone()


def test_delete_does_not_replay_unrelated_sql_rewrite_intent(env, monkeypatch):
    session_b = env.new_session()
    key = "@session-v1:rewrite:" + session_b
    intent = dict(session_id=session_b, old_sha256="old", new_sha256="new")
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "INSERT INTO note_sync_cursors VALUES(?,?,?)", (key, json.dumps(intent), env.clock())
        )

    def unrelated_recovery(*_):
        pytest.fail("deletion must not attempt unrelated SQL rewrite recovery")

    monkeypatch.setattr(env.runtime.sessions, "_finish_rewrite", unrelated_recovery)
    response = env.request("DELETE", f"/api/agent/sessions/{env.session}")
    assert response.status_code == 200, response.text
    with env.kb.connection(OWNER) as db:
        assert (
            json.loads(
                db.execute(
                    "SELECT cursor FROM note_sync_cursors WHERE source_app=?", (key,)
                ).fetchone()[0]
            )
            == intent
        )


def test_delete_cancels_active_dependent_session_without_bricking_it(env):
    _, session_b, _ = copy_report_memory(env)
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def answer(**_):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    env.runtime.answer_generator = answer
    turn = env.reserve(
        "Retrieve the saved conclusion",
        session=session_b,
        tool="kb_decision_search",
        arguments={"query": SECRET},
    )

    async def scenario():
        async with Browser(env, turn) as browser:
            await asyncio.wait_for(entered.wait(), 5)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=env.app), base_url=env.config.workbench_origin
            ) as client:
                response = await client.delete(
                    f"/api/agent/sessions/{env.session}", headers=env.headers()
                )
            assert response.status_code == 200, response.text
            await asyncio.wait_for(cancelled.wait(), 5)
            await browser.finish()
        state = env.runtime.states[turn["turnId"]]
        assert state.cancelled and state.task.done()
        assert env.ledger.turn(turn["turnId"])["state"] == "settled"

    env.client.portal.call(scenario)
    env.runtime.answer_generator = lambda **_: NEW
    _, response = env.run_turn("new independent question", session=session_b)
    assert frames(response.content)[-1]["payload"] == dict(
        status="completed", settlementState="settled"
    )
    assert_private_bytes_erased(env, SECRET)


def test_memory_patch_utf8_boundary_through_real_request_boundary(env):
    memory = env.kb.propose_memory(OWNER, env.session, "pending memory")
    body = "研究📝" * 2500  # 25,000 UTF-8 bytes, below the API's 40,000-byte body limit.
    assert len(body.encode("utf-8")) == 25_000
    response = memory_patch(
        env, memory, body=body, version=1, memoryType="hypothesis", confirm=True
    )
    assert response.status_code == 200, response.text
    assert response.json()["body"] == body
    listed = env.request("GET", "/api/agent/memories").json()["items"]
    assert next(item for item in listed if item["memoryId"] == memory)["body"] == body
    response = env.request(
        "PATCH",
        f"/api/agent/memories/{memory}",
        content=json.dumps({"body": "x" * (64 * 1024), "version": 2}),
        headers={"Content-Type": "application/json"},
    )
    error(response, 413, "request_too_large")
    with env.kb.connection(OWNER) as db:
        assert db.execute(
            "SELECT body,version FROM agent_memories WHERE memory_id=?", (memory,)
        ).fetchone()[:] == (body, 2)


@pytest.mark.parametrize("operation", ["retention", "purge", "undo"])
def test_memory_type_erased_in_retraction_transaction_without_list(env, operation):
    from research_workbench.agent_storage.cold_retention import apply_report_cold_archive

    report, _, _ = published(env)
    memory = env.kb.propose_memory(OWNER, env.session, "report memory", source_ids=[report])
    assert (
        memory_patch(
            env, memory, body="report memory", version=1, memoryType="hypothesis", confirm=True
        ).status_code
        == 200
    )
    key = f"@memory-v1:meta:{memory}"
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT 1 FROM note_sync_cursors WHERE source_app=?", (key,)).fetchone()
    if operation == "retention":
        apply_report_cold_archive(env.kb, OWNER, report, now=env.clock() + 31 * 86400)
    elif operation == "purge":
        purge_deleted_report(env.kb, OWNER, report, now=env.clock())
    else:
        # Rollback proves cursor erasure participates in the caller's transaction.
        with pytest.raises(RuntimeError, match="rollback"):
            with env.kb.transaction(OWNER) as db:
                env.kb._undo_memory(db, memory, env.clock())
                assert not db.execute(
                    "SELECT 1 FROM note_sync_cursors WHERE source_app=?", (key,)
                ).fetchone()
                raise RuntimeError("rollback")
        with env.kb.connection(OWNER) as db:
            assert db.execute(
                "SELECT 1 FROM note_sync_cursors WHERE source_app=?", (key,)
            ).fetchone()
            assert (
                db.execute(
                    "SELECT state FROM agent_memories WHERE memory_id=?", (memory,)
                ).fetchone()[0]
                == "committed"
            )
        env.kb.undo_memory(OWNER, memory)
    with env.kb.connection(OWNER) as db:
        assert not db.execute(
            "SELECT 1 FROM note_sync_cursors WHERE source_app=?", (key,)
        ).fetchone()
        assert db.execute(
            "SELECT body,state,source_refs_json FROM agent_memories WHERE memory_id=?", (memory,)
        ).fetchone()[:] == ("", "retracted", "[]")
    assert env.kb.verify_fts_integrity(OWNER)


def test_reader_nested_section_chip_accepts_matching_scope_and_rejects_mismatch(env):
    data = report_data(
        sections=[
            {
                "title": "Parent",
                "subsections": [
                    {"title": "Nested", "body": "嵌套研究 📝 evidence"},
                    {"title": "Sibling", "body": "unrelated sibling"},
                ],
            }
        ]
    )
    report, _, chip = published(env, report=data)
    pointer = "/sections/0/subsections/0"
    reference = dict(chip, kind="section", jsonPointer=pointer, sectionId=pointer)
    _, response = env.run_turn(
        "Read this nested section",
        references=[reference],
        tool="decompose_report",
        arguments={"reportId": report, "jsonPointer": pointer},
    )
    assert "嵌套研究" in response.text
    error(
        env.turn(
            "Mismatched section",
            references=[dict(reference, sectionId="/sections/0/subsections/1")],
        ),
        404,
        "not_found",
    )
