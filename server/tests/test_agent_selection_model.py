"""Selected source + retrieval through the actual model adapter; HTTP is synthetic."""

# ruff: noqa: F811 -- shared offline application fixtures
import json

import httpx
import pytest
import test_phase2b_fault_matrix_e2e as matrix
import test_public_content_source as public
from test_agent_private_selection import selected
from test_agent_public_search import configure, publication  # noqa: F401
from test_phase2b_fault_matrix_e2e import templates, worlds  # noqa: F401

from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    OpenAICompatibleAnswerLLMClient,
    build_answer_generator,
)


@pytest.mark.parametrize("kind", ["daily", "topic", "private"])
def test_selected_content_and_retrieval_reach_answer_model(worlds, publication, monkeypatch, kind):
    if kind == "private":
        world, chip = selected(worlds)
        source = world.private_rows(
            "SELECT source_key FROM kb_sources WHERE source_type='report' AND source_id=?",
            (chip["reportId"],),
        )[0]["source_key"]
        nid = world.kb.upsert_highlight_note(
            matrix.OWNER,
            source_app="model-test",
            external_note_id="selected-note",
            source_id=source,
            version=1,
            note_markdown="OWNER_NOTE_MODEL_EVIDENCE",
        )["note_id"]
        tool, arguments = "note_lookup", {"noteId": nid}
    else:
        world = configure(worlds, publication, monkeypatch)
        selection = next(row for row in public.GOLDEN["selections"] if row["kind"] == kind)
        chip = dict(
            id="selected-source",
            kind="public_selection",
            label="选中原文",
            dailyReportId=public.identity(kind),
            anchor=public.anchor(selection["pointer"], selection["start"], selection["end"]),
        )
        tool, arguments = "public_daily_search", {"query": "重复"}
    requests = []

    def provider(request):
        payload = json.loads(request.content)
        requests.append(payload)
        data = json.loads(payload["messages"][-1]["content"])
        assert data["query"] == "结合这段原文和检索结果解释"
        evidence = data["evidence"]
        chosen = evidence["selectedContent"]["items"]
        assert len(chosen) == 1
        assert chosen[0]["excerpt"] == ("😀" if kind == "private" else selection["exact"])
        if kind == "private":
            assert evidence["notes"][0]["noteId"] == nid
            assert evidence["notes"][0]["note_markdown"] == "OWNER_NOTE_MODEL_EVIDENCE"
            assert not evidence["notes"][0]["sourceArchived"]
        else:
            assert chosen[0]["target"]["dailyReportId"] == chip["dailyReportId"]
            assert evidence["results"]
            assert all(row["target"]["anchor"] for row in evidence["results"])
        assert chosen[0].get("citationSourceId") or chosen[0].get("citationSourceIds")
        output = json.dumps(
            dict(
                paragraphs=[
                    dict(
                        text="SYNTHETIC_SELECTED_SOURCE_ANSWER",
                        sources=[row["sourceId"] for row in data["sourceCatalog"]],
                    )
                ]
            )
        )
        chunks = [
            {"choices": [{"delta": {"content": output}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 2,
                    "opencode": {"list_cost": "0.000012", "billing_source": "go"},
                },
            },
        ]
        body = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks)
        return httpx.Response(
            200, content=body + "data: [DONE]\n\n", headers={"content-type": "text/event-stream"}
        )

    client = OpenAICompatibleAnswerLLMClient(
        AnswerLLMConfig(api_key="synthetic-selection-model-key"),
        transport=httpx.MockTransport(provider),
    )
    world.runtime.answer_generator = build_answer_generator(client)
    try:
        _, response = world.run_turn(
            "结合这段原文和检索结果解释", tool=tool, arguments=arguments, references=[chip]
        )
        assert len(requests) == 1
        assert "SYNTHETIC_SELECTED_SOURCE_ANSWER" in response.text
        assert "未调用回答模型" not in response.text
        events = matrix.frames(response.content)
        usage = [e["payload"] for e in events if "usageId" in e["payload"]]
        assert len(usage) == 1 and usage[0]["state"] == "settled"
        if kind != "private":
            citations = [e["payload"] for e in events if "citationId" in e["payload"]]
            assert citations and all(c["publicTarget"]["anchor"] for c in citations)
    finally:
        world.client.portal.call(client.aclose)


@pytest.mark.parametrize("tool", ["decompose_report", "compare_reports"])
def test_report_operations_use_model_selected_paragraph_sources_and_history(worlds, tool):
    world = worlds()
    identities = []
    for index in range(2):
        document = matrix.report_data(
            sections=[dict(title="Method", body=f"Report evidence {index}.")]
        )
        identity = world.publish(report=document).job["id"]
        assert world.outbox.run_once()["acked"] == 1
        identities.append(identity)
    arguments = (
        dict(reportIds=identities) if tool == "compare_reports" else dict(reportId=identities[0])
    )
    requests = []

    def supplier(request):
        data = json.loads(json.loads(request.content)["messages"][-1]["content"])
        requests.append(data)
        rows = data["evidence"]["comparisons" if tool == "compare_reports" else "sections"]
        assert all(row["citationSourceId"] for row in rows if row["excerpt"])
        chosen = rows[-1]["citationSourceId"]
        output = json.dumps(dict(paragraphs=[dict(text="Report explanation.", sources=[chosen])]))
        from test_fulltext_paragraph_answers import response

        return response(output)

    client = OpenAICompatibleAnswerLLMClient(
        AnswerLLMConfig(api_key="synthetic-report-paragraph-key"),
        transport=httpx.MockTransport(supplier),
    )
    world.runtime.answer_generator = build_answer_generator(client)
    try:
        turn, events = world.run_turn("Explain these reports", tool=tool, arguments=arguments)
        history = world.request("GET", "/api/agent/sessions/" + world.session).json()
        answer = next(
            m
            for m in history["messages"]
            if m["turnId"] == turn["turnId"] and m["role"] == "assistant"
        )
        assert len(requests) == 1
        assert len(answer["paragraphs"][0]["citations"]) == 1
        assert (
            answer["paragraphs"][0]["citations"][0]["resourceId"]
            == requests[0]["evidence"]["comparisons" if tool == "compare_reports" else "sections"][
                -1
            ]["nodeId"]
        )
    finally:
        world.client.portal.call(client.aclose)
