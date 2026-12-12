"""Owner-local note retrieval against real SQLite stores, without a model service."""
# ruff: noqa: F811 -- reuse the existing real-store pytest fixture.

import asyncio

import pytest
from test_agent_runtime_and_sse import (
    OWNER,
    REPORT,
    add_report,
    context_for,
    env,  # noqa: F401 -- shared real-store fixture
    service,
)

from research_workbench.agent_runtime.answer_llm import deterministic_answer
from research_workbench.agent_runtime.engine import SkillNotAllowedError, SkillOutput
from research_workbench.agent_runtime.sse import AgentRuntimeError


def seed_notes(world, count, *, large=False):
    add_report(world)
    ids = []
    for index in range(count):
        note = world.kb.upsert_highlight_note(
            OWNER,
            source_app="retrieval-test",
            external_note_id=str(index),
            source_id=REPORT,
            version=1,
            note_markdown=("😀中文" * 6000 if large else "note") + f" {index}",
        )["note_id"]
        ids.append(note)
    with world.kb.transaction(OWNER) as db:
        for index, identity in enumerate(ids):
            db.execute("UPDATE highlight_notes SET updated_at=? WHERE note_id=?", (index, identity))
    return ids


def test_empty_search_page_continues_to_older_match_without_false_zero(env):
    async def run():
        ids = seed_notes(env, 103)
        runtime = service(env)
        try:
            context, _ = context_for(env, runtime)
            first = await runtime.skills.note_lookup(context, query="note 0")
            assert first.data["notes"] == []
            assert first.data["scannedNotes"] == 100
            assert first.data["hasMore"] and first.data["nextOffset"] == 100
            assert first.data["lookup"] == {"query": "note 0", "limit": 20}
            assert "totalSections" not in first.data
            assert "尚未检索" in deterministic_answer(first, "note_lookup")["text"]
            last = await runtime.skills.note_lookup(context, query="note 0", offset=100)
            assert [n["noteId"] for n in last.data["notes"]] == [ids[0]]
            assert not last.data["hasMore"]
        finally:
            await runtime.aclose()

    asyncio.run(run())


def test_small_pages_and_byte_clipping_do_not_skip_notes(env):
    async def run():
        ids = seed_notes(env, 3, large=True)
        runtime = service(env)
        try:
            context, _ = context_for(env, runtime)
            seen, offset = [], 0
            while offset is not None:
                result = await runtime.skills.note_lookup(context, limit=2, offset=offset)
                seen.extend(n["noteId"] for n in result.data["notes"])
                assert result.data["returnedNotes"] == 1
                assert result.data["notes"][0]["textTruncated"]
                assert "仅展示部分内容" in deterministic_answer(result, "note_lookup")["text"]
                offset = result.data["nextOffset"]
            assert seen == list(reversed(ids))
        finally:
            await runtime.aclose()

    asyncio.run(run())


def test_note_result_is_answered_without_model_and_deleted_notes_disappear(env):
    async def run():
        identity = seed_notes(env, 1)[0]
        runtime = service(env)
        try:
            context, _ = context_for(env, runtime)
            output = await runtime.skills.note_lookup(context, noteId=identity)
            answer = deterministic_answer(output, "note_lookup")
            assert "note 0" in answer["text"]
            assert "未调用回答模型" in answer["text"]
            assert "No matching evidence" not in answer["text"]
            env.kb.delete_highlight_note(OWNER, identity, version=2)
            assert not (await runtime.skills.note_lookup(context, noteId=identity)).data["notes"]
        finally:
            await runtime.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("args", [{"offset": -1}, {"offset": True}, {"limit": 0}, {"limit": 51}])
def test_note_page_bounds_are_enforced(env, args):
    async def run():
        runtime = service(env)
        try:
            context, _ = context_for(env, runtime)
            with pytest.raises(AgentRuntimeError):
                await runtime.skills.note_lookup(context, **args)
            with pytest.raises(SkillNotAllowedError):
                runtime.skills.registry.resolve("note_lookup", {"owner": OWNER})
        finally:
            await runtime.aclose()

    asyncio.run(run())


def test_archived_fallback_does_not_invent_original_excerpt():
    output = SkillOutput(
        {"notes": [{"note_markdown": "自己的总结", "highlight_text": "", "sourceArchived": True}]}
    )
    text = deterministic_answer(output, "note_lookup")["text"]
    assert "自己的总结" in text and "原文已归档" in text
    assert "引用原文：" not in text
