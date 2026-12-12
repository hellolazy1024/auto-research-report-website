"""Real stores and metered client; only supplier HTTP is synthetic."""

# ruff: noqa: F811
import json

import httpx
import pytest
import test_phase2b_fault_matrix_e2e as matrix
from test_agent_auto_retrieval import auto_data
from test_agent_feedback_lookup import feedback_world  # noqa: F401
from test_phase2b_fault_matrix_e2e import templates, worlds  # noqa: F401
from test_public_content_source import sealed  # noqa: F401

from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    OpenAICompatibleAnswerLLMClient,
    build_answer_generator,
)
from research_workbench.agent_runtime.auto_retrieval import model_queries, search_variants


def stream_response(text):
    chunks = [
        {"choices": [{"delta": {"content": text}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {
            "choices": [],
            "usage": {
                "prompt_tokens": 30,
                "completion_tokens": 20,
                "opencode": {"list_cost": "0.0001", "billing_source": "go-plus"},
            },
        },
    ]
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        content="".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n",
    )


@pytest.mark.parametrize(
    "plan",
    [
        '{"queries":["KV cache","KV cache compression"]}',
        '{"queries":["KV cache"],"owner":"other"}',
        "not JSON",
        "unavailable",
    ],
)
def test_expansion_uses_real_notes_and_metered_model(feedback_world, plan):
    world, _ = feedback_world
    source = world.seed_evidence("evidence")
    world.kb.upsert_highlight_note(
        matrix.OWNER,
        source_app="model-test",
        external_note_id="one",
        source_id=source,
        version=1,
        note_markdown="KV cache compression saves memory.",
    )
    # Expanded terms must not expose another project's matching note.
    foreign = "foreign-model-scope"
    world.kb.upsert_kb_source(
        matrix.OWNER,
        foreign,
        study_id="foreign-project",
        readable_until=world.clock() + 30 * 86400,
    )
    world.kb.upsert_highlight_note(
        matrix.OWNER,
        source_app="model-test",
        external_note_id="foreign",
        source_id=foreign,
        version=1,
        note_markdown="KV cache compression FOREIGN_PROJECT_SECRET",
    )
    calls = []

    def provider(request):
        assert "FOREIGN_PROJECT_SECRET" not in request.content.decode()
        payload = json.loads(request.content)
        calls.append(payload)
        if len(calls) == 1:
            assert len(payload["messages"]) == 2
            assert "rewrite keywords" in payload["messages"][0]["content"]
            assert "KV cache compression saves memory" not in request.content.decode()
            if plan == "unavailable":
                return httpx.Response(503, json={"error": {"message": "unavailable"}})
            return stream_response(plan)
        assert "rewrite keywords" not in payload["messages"][0]["content"]
        evidence = json.loads(payload["messages"][-1]["content"])["evidence"]
        if plan.startswith('{"queries":["KV cache","'):
            assert evidence["routingMode"] == "model_keywords_v1"
            assert len(evidence["sources"]) == 1
            notes = evidence["sources"][0]["data"]["notes"]
            assert len(notes) == 1
            assert notes[0]["note_markdown"] == "KV cache compression saves memory."
        return stream_response("BASED_ON_REAL_RETRIEVED_NOTES")

    client = OpenAICompatibleAnswerLLMClient(
        AnswerLLMConfig(api_key="synthetic-model-key"), transport=httpx.MockTransport(provider)
    )
    world.runtime.answer_generator = build_answer_generator(client)
    try:
        turn, response = world.run_turn("查询我的笔记中关于显存优化的内容", tool="auto_retrieval")
        assert matrix.frames(response.content)[-1]["payload"]["status"] == "completed"
        assert "FOREIGN_PROJECT_SECRET" not in response.text
        data = auto_data(response)
        assert {s["tool"] for s in data["sources"]} == {"note_lookup"}
        if plan == "unavailable":
            assert len(calls) == 1 and data["modelPlanningFailed"]
            assert "BASED_ON_REAL_RETRIEVED_NOTES" not in response.text
        else:
            assert len(calls) == 2
            usage = [e for e in matrix.frames(response.content) if "usageId" in e["payload"]]
            assert len(usage) == 2
            assert data["routingMode"] == (
                "model_keywords_v1" if len(plan) > 0 and "compression" in plan else "rules_v1"
            )
        if "compression" in plan:
            inputs = world.private_rows(
                "SELECT input_json FROM agent_tool_calls WHERE turn_id=? AND tool_name='note_lookup'",
                (turn["turnId"],),
            )
            queries = [json.loads(row["input_json"])["query"] for row in inputs]
            assert "KV cache" in queries and "KV cache compression" in queries
            assert len(queries) == 3
    finally:
        world.client.portal.call(client.aclose)


@pytest.mark.parametrize(
    "raw",
    [
        "{}",
        '{"queries":[]}',
        '{"queries":[""]}',
        '{"queries":[1]}',
        '{"queries":["x"],"sql":"SELECT *"}',
        '{"queries":["x","y","z"]}',
        json.dumps({"queries": ["x" * 161]}),
        '```json\n{"queries":["x"]}\n```',
    ],
)
def test_plan_validation_rejects_untrusted_structure(raw):
    with pytest.raises(ValueError):
        model_queries(raw)


def test_search_variants_preserve_filter_and_literal():
    step = {
        "tool": "feedback_lookup",
        "arguments": {"query": "literal", "status": "pending", "limit": 3},
    }
    variants = search_variants(step, ["expanded", "literal"])
    assert [v["arguments"]["query"] for v in variants] == ["literal", "expanded"]
    assert all(v["arguments"]["status"] == "pending" for v in variants)


def test_mixed_language_plan_uses_contiguous_broad_alias():
    assert model_queries('{"queries":["键值缓存量化","KV cache 量化"]}') == [
        "键值缓存量化",
        "KV cache",
    ]
