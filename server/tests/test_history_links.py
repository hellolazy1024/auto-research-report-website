import json

import pytest
import test_agent_runtime_and_sse as harness
from starlette.datastructures import QueryParams

from research_workbench.agent_runtime import engine
from research_workbench.agent_runtime.sse import REPLAY_SECONDS
from research_workbench.agent_storage import archive_inactive_sessions

env = harness.env
OWNER = harness.OWNER


def prepare(env):
    row = harness.reserve(env)
    runtime = harness.service(env)
    message = row["turn_id"] + ":assistant"
    env.kb.append_message(
        OWNER, row["session_id"], "Answer", turn_id=row["turn_id"], message_id=message
    )
    runtime.journal.append(
        OWNER,
        row["turn_id"],
        "citation.attached",
        {"messageId": message, "citationId": "citation-one", "url": "https://example.com/paper"},
    )
    return runtime, row


def test_history_restores_citations_after_reopen_and_expired_replay(env):
    runtime, row = prepare(env)
    assert (
        runtime.session_detail(OWNER, row["session_id"])["messages"][0]["citations"][0]["url"]
        == "https://example.com/paper"
    )
    env.clock.now += REPLAY_SECONDS + 10
    runtime.journal.append(
        OWNER, row["turn_id"], "message.delta", {"messageId": "later", "text": "later"}
    )
    reopened = harness.service(env)
    assert (
        reopened.session_detail(OWNER, row["session_id"])["messages"][0]["citations"][0][
            "citationId"
        ]
        == "citation-one"
    )


def test_history_rejects_scrubbed_event_and_cross_owner(env):
    runtime, row = prepare(env)
    with pytest.raises(Exception):
        runtime.session_detail(harness.OTHER, row["session_id"])
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_turn_events SET payload_json='{}' WHERE turn_id=?", (row["turn_id"],)
        )
    assert runtime.session_detail(OWNER, row["session_id"])["messages"][0]["citations"] == []


def test_history_rechecks_event_sources_even_if_message_has_no_refs(env):
    harness.add_report(env)
    runtime, row = prepare(env)
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "UPDATE agent_turn_events SET source_refs_json=? WHERE turn_id=?",
            (json.dumps([harness.REPORT]), row["turn_id"]),
        )
        db.execute("UPDATE kb_sources SET state='deleted' WHERE source_key=?", (harness.REPORT,))
    assert runtime.session_detail(OWNER, row["session_id"])["messages"][0]["citations"] == []


def archive_messages(env, count):
    old = env.clock() - 181 * 86400
    session = env.kb.create_session(OWNER, now=old)
    citations = {}
    for index in range(count):
        turn = env.kb.create_turn(OWNER, session, state="completed", now=old)
        message = env.kb.append_message(OWNER, session, f"Message {index}", turn_id=turn, now=old)
        citation = {
            "messageId": message,
            "citationId": f"citation-{index}",
            "url": f"https://example.com/paper-{index}",
        }
        env.kb.append_turn_event(OWNER, turn, "citation.attached", citation, now=old)
        citations[message] = [citation]
    assert archive_inactive_sessions(env.kb, OWNER, now=env.clock()) == 1
    return session, citations


def test_list_counts_archived_messages_without_loading_history_links(env, monkeypatch):
    session, citations = archive_messages(env, 80)

    def unexpected(*args, **kwargs):
        pytest.fail("A summary list escalated into full archive restoration")

    monkeypatch.setattr(engine, "load_cold_session", unexpected)
    monkeypatch.setattr(engine, "restore_links", unexpected)
    result = harness.service(env).sessions.list(OWNER, QueryParams())
    (item,) = result["sessions"]
    assert item["sessionId"] == session
    assert item["messageCount"] == len(citations)
    assert "messages" not in item


def test_archived_detail_restores_the_right_citations_and_revalidates_them(env, monkeypatch):
    session, citations = archive_messages(env, 2)
    runtime = harness.service(env)
    builds = []
    index_history = engine.index_cold_history_links

    def count_index(records):
        builds.append(True)
        return index_history(records)

    monkeypatch.setattr(engine, "index_cold_history_links", count_index)
    details = runtime.session_detail(OWNER, session)
    assert {item["messageId"]: item["citations"] for item in details["messages"]} == citations
    assert builds == [True]

    runtime.revalidate_session_detail(OWNER, details)
    assert builds == [True, True]
    assert {item["messageId"]: item["citations"] for item in details["messages"]} == citations
