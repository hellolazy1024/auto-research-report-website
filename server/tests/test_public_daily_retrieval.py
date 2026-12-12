import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import test_agent_runtime_and_sse as runtime_tests
from test_agent_runtime_and_sse import OWNER, context_for, service

from research_workbench.agent_runtime.answer_llm import deterministic_answer
from research_workbench.agent_runtime.engine import SkillOutput
from research_workbench.agent_runtime.public_daily import PublishedDailySearch

env = runtime_tests.env


@pytest.fixture(scope="module")
def published():
    root = Path(__file__).parents[2] / "public"
    catalog = json.loads((root / "word-reports/catalog.json").read_bytes())
    names = ["word-reports/catalog.json"]
    for day in catalog["days"].values():
        names.extend(
            "word-reports/" + row["path"]
            for row in day["versions"]
            if row["sha256"] == day["current"]
        )
    files = {
        name: dict(
            size=(root / name).stat().st_size,
            sha256=hashlib.sha256((root / name).read_bytes()).hexdigest(),
        )
        for name in names
    }
    return PublishedDailySearch(SimpleNamespace(directory=root, files=files, live_reports=None))


def test_real_published_december_fifth_pr_is_searchable(published):
    result = published.search("请检索公开日报中 2026-12-05 的 vLLM PR #67510，只回答标题和来源链接")
    assert result["coverage"]["status"] == "ready"
    assert len(result["results"]) == 1
    hit = result["results"][0]
    assert hit["title"] == "为主机侧稀疏键值缓存启用按令牌切分的预填"
    assert hit["day"] == "2026-12-05"
    assert hit["url"] == "https://github.com/vllm-project/vllm/pull/67510"
    assert hit["reportUrl"] == "/#/reports/2026-12-05?section=V6"


def test_keyword_and_empty_results_explain_coverage(published):
    assert published.search("Prefill")["results"]
    result = published.search("2030-01-01 PR #999999999")
    assert result["results"] == []
    assert result["coverage"]["firstDay"]
    assert result["coverage"]["lastDay"]
    assert result["coverage"]["url"] == "/#/reports"


def test_missing_or_changed_published_files_do_not_become_facts(published):
    unavailable = PublishedDailySearch(
        SimpleNamespace(directory=published.website.directory, files={}, live_reports=None)
    )
    result = unavailable.search("Prefill")
    assert result["results"] == []
    assert result["coverage"]["status"] == "unavailable"


@pytest.mark.parametrize("only_public", [False, True])
@pytest.mark.parametrize("query", ["Prefill", "公开日报 2026-12-05 PR #67510"])
def test_chat_queries_retrieve_published_entries_instead_of_old_misses(
    env, published, only_public, query
):
    async def scenario():
        runtime = service(env, public_daily_provider=published)
        context, _ = context_for(env, runtime)
        env.control.upsert_project_settings(
            OWNER,
            env.studies[OWNER],
            use_public_daily=True,
            use_reports=not only_public,
            use_notes=not only_public,
            use_global_memory=not only_public,
        )
        private = AsyncMock(
            return_value=SkillOutput(
                dict(hits=[dict(sourceType="session", text="OLD QUESTION AND NO MATCH ANSWER")]), ()
            )
        )
        runtime.skills._private_decision_search = private
        output = await runtime.skills.call(context.state, "kb_decision_search", dict(query=query))
        assert output.data["hits"]
        assert all(hit["sourceType"] == "public_daily" for hit in output.data["hits"])
        assert output.source_refs and output.citations
        assert "OLD QUESTION" not in deterministic_answer(output)["text"]
        assert all(hit["day"] and hit["title"] and hit["url"] for hit in output.data["hits"])
        if only_public or "日报" in query:
            private.assert_not_called()
        await runtime.aclose()

    asyncio.run(scenario())


def test_no_match_does_not_echo_history_or_claim_index_success(env, published):
    async def scenario():
        runtime = service(env, public_daily_provider=published)
        context, _ = context_for(env, runtime)
        runtime.skills._private_decision_search = AsyncMock(
            return_value=SkillOutput(
                dict(hits=[dict(sourceType="session", text="OLD PRIVATE HISTORY")]), ()
            )
        )
        output = await runtime.skills.kb_decision_search(context, "UNMATCHABLE_ZYX987654")
        assert output.data["hits"] == []
        answer = deterministic_answer(output)["text"]
        assert "未找到" in answer and "覆盖日期" in answer and "/#/reports" in answer
        assert "OLD PRIVATE HISTORY" not in answer
        await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "query",
    ["请从公开日报检索预填相关资料", "请帮我在公开日报里找一下预填相关内容", "vLLM", "2026-12-05"],
)
def test_natural_chinese_project_and_date_queries(published, query):
    result = published.search(query)
    assert result["coverage"]["status"] == "ready"
    assert result["results"]
    if query == "2026-12-05":
        assert all(hit["day"] == query for hit in result["results"])
    elif query == "vLLM":
        assert all("vllm" in hit["url"].lower() for hit in result["results"])
    else:
        assert all("预填" in hit["text"] + hit["title"] for hit in result["results"])


def test_unmatched_natural_question_does_not_match_question_scaffolding(published):
    result = published.search("请从公开日报检索量子企鹅星际香蕉相关资料")
    assert result["coverage"]["status"] == "ready"
    assert result["results"] == []


@pytest.mark.parametrize("summary", [True, False])
def test_mixed_published_and_private_preserves_retention_without_laundering(
    env, published, summary
):
    from test_agent_runtime_and_sse import add_report

    from research_workbench.agent_runtime.sse import AgentRuntimeError

    async def scenario():
        source = add_report(env)
        env.kb.upsert_kb_node(
            OWNER,
            "prefill-node",
            source,
            source_version=1,
            retention_class="user_summary" if summary else "source_excerpt",
            body="Prefill retained prefill",
        )
        runtime = service(env, public_daily_provider=published)
        context, _ = context_for(env, runtime)
        env.control.upsert_project_settings(
            OWNER, env.studies[OWNER], use_public_daily=True, use_reports=True
        )
        if summary:
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "UPDATE kb_sources SET state='summary_only',readable_until=? WHERE source_key=?",
                    (env.clock(), source),
                )
        if not summary:
            # Expire an excerpt after retrieval, at the real persistence boundary.
            original = runtime.skills._private_decision_search

            async def expire(*args):
                output = await original(*args)
                with env.kb.transaction(OWNER) as db:
                    db.execute(
                        "UPDATE kb_sources SET readable_until=? WHERE source_key=?",
                        (env.clock(), source),
                    )
                return output

            runtime.skills._private_decision_search = expire
            with pytest.raises(AgentRuntimeError, match="stream_resume_unavailable"):
                await runtime.skills.call(context.state, "kb_decision_search", {"query": "Prefill"})
        else:
            output = await runtime.skills.call(
                context.state, "kb_decision_search", {"query": "Prefill"}
            )
            assert any(hit["sourceType"] == "public_daily" for hit in output.data["hits"])
            assert any(hit["sourceId"] == source for hit in output.data["hits"])
            assert source in output.retained_source_ids
            assert all(not ref.startswith("public-daily:") for ref in output.retained_source_ids)
        await runtime.aclose()

    asyncio.run(scenario())


def test_final_hit_selection_clips_lineage_citations_and_mixed_classification():
    from research_workbench.agent_runtime.engine import SkillRuntime

    hits = [
        {"resourceId": "summary", "sourceId": "report", "sourceArchived": True},
        {"resourceId": "raw", "sourceId": "report"},
    ]
    source = SkillOutput(
        {"hits": hits},
        ("report", "dropped"),
        ({"resourceId": "summary"}, {"resourceId": "raw"}, {"resourceId": "dropped"}),
        True,
        ("report", "dropped"),
        {
            "summary": (("report",), ("report",)),
            "raw": (("report",), ()),
            "dropped": (("dropped",), ("dropped",)),
        },
    )
    selected = SkillRuntime._selected_search_output(source, {"hits": hits})
    assert selected.source_refs == ("report",)
    assert selected.retained_source_ids == ()
    assert selected.citations == ({"resourceId": "summary"}, {"resourceId": "raw"})


@pytest.mark.parametrize("mixed", [False, True])
def test_published_search_completes_real_turn_and_persists_citations(env, published, mixed):
    from test_agent_runtime_and_sse import add_report, consume, fingerprint, frames

    async def scenario():
        query = "Prefill" if mixed else "公开日报 2026-12-05 PR #67510"
        if mixed:
            source = add_report(env)
            env.kb.upsert_kb_node(
                OWNER,
                "published-mixed-summary",
                source,
                source_version=1,
                retention_class="user_summary",
                body="Prefill archived summary",
            )
            with env.kb.transaction(OWNER) as db:
                db.execute(
                    "UPDATE kb_sources SET state='summary_only',readable_until=? WHERE source_key=?",
                    (env.clock(), source),
                )
        runtime = service(env, public_daily_provider=published)
        context, row = context_for(env, runtime)
        env.control.upsert_project_settings(
            OWNER,
            env.studies[OWNER],
            use_public_daily=True,
            use_reports=mixed,
            use_notes=False,
            use_global_memory=False,
        )
        runtime.journal.update_metadata(
            OWNER,
            row["turn_id"],
            request={"message": query, "tool": "kb_decision_search", "arguments": {"query": query}},
        )
        handle = await runtime.streams.connect(
            context.state, auth_session_hash=fingerprint(env.tokens[OWNER])
        )
        wire = await consume(handle)
        await context.state.task
        assert frames(wire)[-1]["payload"]["status"] == "completed", wire
        assert b"event: citation.attached\n" in wire
        with env.kb.connection(OWNER) as db:
            assert db.execute(
                "SELECT 1 FROM agent_messages WHERE turn_id=? AND role='assistant' AND body!=''",
                (row["turn_id"],),
            ).fetchone()
        await runtime.aclose()

    asyncio.run(scenario())
