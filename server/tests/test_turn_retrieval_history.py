import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import test_agent_runtime_and_sse as runtime_tests
from test_agent_runtime_and_sse import (
    ORIGIN,
    OTHER,
    OWNER,
    OfflineClient,
    app_for,
    headers,
    reserve,
    terminal,
)

env = runtime_tests.env


def saved_turn(env, hits=None, *, record=True, refs=()):
    row = reserve(env)
    if record:
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "INSERT INTO agent_tool_calls(call_id,turn_id,tool_name,output_json,source_refs_json,created_at) VALUES(?,?,'kb_decision_search',?,?,?)",
                (
                    str(uuid4()),
                    row["turn_id"],
                    json.dumps({"hits": hits or []}),
                    json.dumps(refs),
                    env.clock(),
                ),
            )
    terminal(env, row)
    return row


def evidence(text="ORIGINAL EVIDENCE"):
    return dict(
        resourceId="node-1",
        sourceId="daily-1",
        title="Original title",
        text=text,
        sourcePath="2026-12-05 > Original title",
        sourceType="public_daily",
        level=3,
        score=0.8,
        modelId=None,
        sourceArchived=False,
        url="https://example.org/source",
    )


def read(client, row):
    return client.get(f"/api/agent/turns/{row['turn_id']}/sources")


def test_completed_turn_keeps_its_original_evidence_across_new_turns_and_reloads(env):
    env.kb.upsert_kb_source(OWNER, "daily-1", source_type="public_daily")
    first = saved_turn(env, [evidence()], refs=["daily-1"])
    second = saved_turn(env, [evidence("SECOND TURN")], refs=["daily-1"])
    app, runtime = app_for(env)
    runtime.skills.kb_decision_search = AsyncMock(
        side_effect=AssertionError("must not search again")
    )
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        a = read(client, first)
        assert a.status_code == 200, a.text
        assert a.json()["turnId"] == first["turn_id"]
        assert a.json()["hits"][0]["text"] == "ORIGINAL EVIDENCE"
        assert read(client, second).json()["hits"][0]["text"] == "SECOND TURN"
        env.clock.now += 601  # The SSE replay window may expire; the saved tool result must not.
        assert read(client, first).json()["hits"] == a.json()["hits"]
        assert "no-store" in a.headers["cache-control"]
    runtime.skills.kb_decision_search.assert_not_called()


@pytest.mark.parametrize("revocation", ["blocked", "settings"])
def test_unreadable_evidence_never_returns_titles_urls_or_snippets(env, revocation):
    env.kb.upsert_kb_source(OWNER, "daily-1", source_type="public_daily")
    row = saved_turn(env, [evidence("SECRET SNIPPET")], refs=["daily-1"])
    if revocation == "blocked":
        with env.kb.transaction(OWNER) as db:
            db.execute("UPDATE kb_sources SET state='blocked' WHERE source_key='daily-1'")
    else:
        env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_public_daily=False)
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        result = read(client, row)
        assert result.status_code == 200
        assert result.json()["status"] == "unavailable"
        assert result.json()["hits"] == []
        assert "SECRET" not in result.text and "Original title" not in result.text


def test_other_owner_cannot_read_turn_sources(env):
    row = saved_turn(env)
    app, _ = app_for(env, owner=OTHER)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env, OTHER)) as client:
        assert read(client, row).status_code == 404


def test_distinguishes_zero_hits_from_missing_historical_record(env):
    zero = saved_turn(env)
    missing = saved_turn(env, record=False)
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        assert read(client, zero).json()["status"] == "ready"
        assert read(client, zero).json()["hits"] == []
        assert read(client, missing).json()["status"] == "not_recorded"


def test_evidence_response_is_bounded_and_deleted_sessions_are_denied(env):
    row = saved_turn(env, [evidence("large " * 20000)])
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        result = read(client, row)
        assert result.status_code == 200 and len(result.content) <= 32000
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "UPDATE agent_sessions SET deleted_at=? WHERE session_id=?",
                (env.clock(), row["session_id"]),
            )
        assert read(client, row).status_code == 404


async def completed_retrieval(env, *, summary):
    from test_agent_runtime_and_sse import add_report, consume, context_for, fingerprint, frames

    source = add_report(env)
    if summary:
        env.kb.upsert_kb_node(
            OWNER,
            "retained-evidence",
            source,
            source_version=1,
            retention_class="user_summary",
            body="compliantretainedsummary",
        )
        with env.kb.transaction(OWNER) as db:
            db.execute(
                "UPDATE kb_sources SET state='summary_only',readable_until=? WHERE source_key=?",
                (env.clock(), source),
            )
    app, runtime = app_for(env)
    context, row = context_for(env, runtime)
    runtime.journal.update_metadata(
        OWNER,
        row["turn_id"],
        request={
            "message": "compliantretainedsummary" if summary else "evidence",
            "tool": "kb_decision_search",
            "arguments": {"query": "compliantretainedsummary" if summary else "evidence"},
        },
    )
    handle = await runtime.streams.connect(
        context.state, auth_session_hash=fingerprint(env.tokens[OWNER])
    )
    wire = await consume(handle)
    await context.state.task
    assert frames(wire)[-1]["payload"]["status"] == "completed", wire
    with env.kb.connection(OWNER) as db:
        receipt = db.execute(
            "SELECT * FROM agent_tool_calls WHERE turn_id=? AND tool_name='kb_decision_search'",
            (row["turn_id"],),
        ).fetchone()
        assert json.loads(receipt["output_json"])["hits"]
        classification = runtime.journal.metadata(db, row["turn_id"])["toolProvenance"][
            receipt["call_id"]
        ]
        assert (source in classification["retained"]) is summary
        assert (source in classification["excerpts"]) is not summary
    await runtime.aclose()
    return row, source


@pytest.mark.parametrize("revocation", ["settings", "deleted"])
def test_production_summary_receipt_recovers_then_honors_revocation(env, revocation):
    import asyncio

    row, source = asyncio.run(completed_retrieval(env, summary=True))
    env.clock.now += 601
    # A new service has no live execution/SSE state to recover from.
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        recovered = read(client, row).json()
        assert recovered["status"] == "ready"
        assert "compliantretainedsummary" in json.dumps(recovered)
        if revocation == "settings":
            env.control.upsert_project_settings(OWNER, env.studies[OWNER], use_reports=False)
        else:
            from research_workbench.agent_storage.cold_retention import purge_deleted_report

            purge_deleted_report(env.kb, OWNER, source, now=env.clock())
        hidden = read(client, row)
        assert hidden.json()["status"] == "unavailable"
        assert hidden.json()["hits"] == []
        assert "compliantretainedsummary" not in hidden.text


def test_production_excerpt_receipt_cannot_be_read_after_expiration(env):
    import asyncio

    row, source = asyncio.run(completed_retrieval(env, summary=False))
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE kb_sources SET readable_until=? WHERE source_key=?", (env.clock(), source)
        )
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        hidden = read(client, row).json()
        assert hidden["status"] == "unavailable" and hidden["hits"] == []


def test_legacy_receipt_cannot_claim_summary_retention(env):
    import asyncio

    row, _ = asyncio.run(completed_retrieval(env, summary=True))
    app, runtime = app_for(env)
    runtime.journal.update_metadata(OWNER, row["turn_id"], toolProvenance={})
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        assert read(client, row).json()["status"] == "unavailable"


def test_one_expired_tool_receipt_does_not_hide_another_legal_receipt(env):
    env.kb.upsert_kb_source(OWNER, "daily-1", source_type="public_daily")
    env.kb.upsert_kb_source(OWNER, "expired", source_type="report", readable_until=env.clock())
    row = saved_turn(env, [evidence("STILL READABLE")], refs=["daily-1"])
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "INSERT INTO agent_tool_calls(call_id,turn_id,tool_name,output_json,source_refs_json,created_at) VALUES(?,?,'kb_decision_search',?,?,?)",
            (
                str(uuid4()),
                row["turn_id"],
                json.dumps({"hits": [{**evidence("HIDDEN EXCERPT"), "sourceId": "expired"}]}),
                json.dumps(["expired"]),
                env.clock(),
            ),
        )
    app, _ = app_for(env)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        response = read(client, row)
        assert response.json()["status"] == "ready"
        assert response.json()["unavailableCount"] == 1
        assert "STILL READABLE" in response.text and "HIDDEN EXCERPT" not in response.text


def test_final_check_rejects_detached_original_lineage(env, monkeypatch):
    env.kb.upsert_kb_source(OWNER, "parent", source_type="public_daily")
    env.kb.upsert_kb_source(OWNER, "daily-1", source_type="public_daily", source_refs=("parent",))
    row = saved_turn(env, [evidence("ORIGINAL PARENT EXCERPT")], refs=["daily-1", "parent"])
    app, runtime = app_for(env)
    with env.kb.connection(OWNER) as db:
        call_id = db.execute(
            "SELECT call_id FROM agent_tool_calls WHERE turn_id=? AND tool_name='kb_decision_search'",
            (row["turn_id"],),
        ).fetchone()[0]
    runtime.journal.update_metadata(
        OWNER,
        row["turn_id"],
        toolProvenance={
            call_id: {"version": 1, "sources": ["daily-1"], "retained": [], "excerpts": ["daily-1"]}
        },
    )
    original, changed = runtime.journal.verify_sources, []

    def detach(*args, **kwargs):
        result = original(*args, **kwargs)
        if set(args[1]) == {"daily-1"} and not changed:
            changed.append(True)
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "DELETE FROM agent_source_refs WHERE target_type='source' AND target_id='daily-1' AND source_id='parent'"
                )
                db.execute("UPDATE kb_sources SET state='blocked' WHERE source_key='parent'")
        return result

    monkeypatch.setattr(runtime.journal, "verify_sources", detach)
    with OfflineClient(app, base_url=ORIGIN, headers=headers(env)) as client:
        response = read(client, row)
        assert changed
        assert response.json()["status"] == "unavailable"
        assert "ORIGINAL PARENT EXCERPT" not in response.text
