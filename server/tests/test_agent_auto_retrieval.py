"""Automatic retrieval via real application stores, without external network."""

# ruff: noqa: F811
import json

import pytest
import test_phase2b_fault_matrix_e2e as matrix
from test_agent_feedback_lookup import feedback_world  # noqa: F401
from test_agent_public_search import configure, publication  # noqa: F401
from test_phase2b_fault_matrix_e2e import templates, worlds  # noqa: F401
from test_public_content_source import sealed  # noqa: F401

from research_workbench.agent_runtime.auto_retrieval import compact_result, plan_retrieval


@pytest.mark.parametrize(
    ("query", "tools", "filters"),
    [
        ("查询我的笔记和反馈中关于 KV Cache 的内容", {"note_lookup", "feedback_lookup"}, {}),
        ("我的反馈哪些已采纳", {"feedback_lookup"}, {"status": "accepted"}),
        ("我的反馈哪些被采纳了", {"feedback_lookup"}, {"status": "accepted"}),
        ("查看未采纳的负面反馈", {"feedback_lookup"}, {"status": "declined", "rating": "problem"}),
        ("不要笔记，只查公开资料中的 KV", {"public_daily_search"}, {}),
        ("Find my notes and feedback about KV Cache", {"note_lookup", "feedback_lookup"}, {}),
    ],
)
def test_read_only_route(query, tools, filters):
    plan = plan_retrieval(query)
    assert {s["tool"] for s in plan["sources"]} == tools
    for step in plan["sources"]:
        if "KV" in query:
            assert step["arguments"]["query"].startswith("KV")
        elif step["tool"] == "feedback_lookup":
            assert step["arguments"]["query"] == ""
        if step["tool"] == "feedback_lookup":
            assert all(step["arguments"][key] == value for key, value in filters.items())


def auto_data(response):
    return next(
        e["payload"]["result"]
        for e in matrix.frames(response.content)
        if e["payload"].get("result", {}).get("mode") == "auto_retrieval"
    )


def test_feedback_natural_question_uses_owner_and_real_filters(feedback_world):
    world, create = feedback_world
    fid = create("KV Cache 本人说明")
    foreign = create("KV Cache 他人秘密", owner=matrix.OTHER)
    world.runtime.feedback_store.assess(matrix.ADMIN, fid, 1, "accepted", "已采纳", "审核秘密", 0)
    _, response = world.run_turn("我的 KV Cache 反馈哪些已采纳", tool="auto_retrieval")
    data = auto_data(response)
    assert len(data["sources"]) == 1
    assert data["sources"][0]["data"]["items"][0]["id"] == fid
    assert (
        foreign not in response.text
        and "他人秘密" not in response.text
        and "审核秘密" not in response.text
    )
    assert "未调用回答模型" in response.text


@pytest.mark.parametrize("automatic", [True, False])
def test_retrieval_badge_records_an_explicit_skill_only(feedback_world, automatic):
    world, _ = feedback_world
    query = "我的反馈"
    turn, _ = world.run_turn(
        query, tool="auto_retrieval", arguments={"query": query, "automatic": automatic}
    )
    expected = None if automatic else "auto_retrieval"
    assert turn["requestedSkill"] == expected
    detail = world.request("GET", f"/api/agent/sessions/{turn['sessionId']}").json()
    assert detail["turns"][0]["requestedSkill"] == expected
    assert next(m for m in detail["messages"] if m["role"] == "user")["requestedSkill"] == expected


def test_combined_lookup_preserves_sources_and_feedback_revocation(
    worlds, publication, monkeypatch
):
    world = configure(worlds, publication, monkeypatch)
    source = world.seed_evidence("重复 本人报告")
    world.kb.upsert_highlight_note(
        matrix.OWNER,
        source_app="auto-test",
        external_note_id="one",
        source_id=source,
        version=1,
        note_markdown="重复 本人笔记",
    )
    _, response = world.run_turn("查找笔记和公开资料中的“重复”", tool="auto_retrieval")
    data = auto_data(response)
    assert {s["tool"] for s in data["sources"]} == {"note_lookup", "public_daily_search"}
    assert all(s["status"] == "completed" for s in data["sources"])
    assert "本人笔记" in response.text
    citations = [
        e["payload"] for e in matrix.frames(response.content) if "citationId" in e["payload"]
    ]
    assert citations


def test_disabled_and_unavailable_sources_are_not_empty_matches(feedback_world):
    world, create = feedback_world
    create("本人反馈")
    world.control.upsert_project_settings(matrix.OWNER, world.study["id"], use_notes=False)
    _, response = world.run_turn("查询笔记和反馈", tool="auto_retrieval")
    data = auto_data(response)
    assert {s["tool"]: s["status"] for s in data["sources"]} == {
        "note_lookup": "disabled",
        "feedback_lookup": "completed",
    }
    world.runtime.feedback_store = None
    _, response = world.run_turn("查询反馈", tool="auto_retrieval")
    assert auto_data(response)["sources"][0]["status"] == "unavailable"
    assert "暂不可用" in response.text


def test_mutation_request_clarifies_without_query_or_model(feedback_world):
    world, _ = feedback_world
    world.runtime.answer_generator = lambda **_: pytest.fail("clarification must not call model")
    _, response = world.run_turn("删除我的笔记", tool="auto_retrieval")
    data = auto_data(response)
    assert not data["sources"] and data["clarification"]


def test_compact_evidence_bounds_preserve_identity():
    data = {
        "items": [
            {"id": str(i), "note": "😀" * 4000, "target": {"anchor": "fixed"}} for i in range(20)
        ],
        "returnedItems": 20,
        "lookup": {"query": "😀" * 4000},
    }
    compact = compact_result(data)
    assert len(json.dumps(compact, ensure_ascii=False).encode()) <= 5500
    assert compact["truncated"] and compact["items"]
    assert compact["returnedItems"] == len(compact["items"])
    assert all(row["target"]["anchor"] == "fixed" for row in compact["items"])


def test_file_diagnostics_leave_room_for_citable_evidence():
    hits = [
        {
            "resourceId": f"node-{i}",
            "fileId": "paper",
            "parseVersion": "v1",
            "locationId": f"anchor-{i}",
            "location": {"page": i + 1, "bbox": [20, 40, 70, 80]},
            "text": "Evidence from the paper.",
        }
        for i in range(3)
    ]
    coverage = {
        "fileId": "paper",
        "parseVersion": "v1",
        "totalPages": 100,
        "usablePages": list(range(1, 101)),
        "missing": [{"page": 3, "message": "部分区域未复核" * 500}],
        "missingTruncated": True,
        "issues": [],
    }
    data = {"hits": hits, "fileCoverage": [coverage], "coverageNotice": "Partial coverage"}
    answer = compact_result(data)
    assert answer["hits"] == hits
    assert answer["returnedForAnswer"] == 3
    assert len(json.dumps(answer, ensure_ascii=False).encode()) <= 5500
    assert answer["coverageNotice"] == data["coverageNotice"]
    assert answer["fileCoverageTruncated"]
    assert answer["fileCoverage"][0]["hasReportedGaps"]
    assert answer["fileCoverage"][0]["pagesWithReportedGaps"] == [3]
    assert data["fileCoverage"][0]["missing"] == coverage["missing"]
    assert "fileCoverageTruncated" not in data

    small = {"hits": [], "fileCoverage": [{**coverage, "missing": [], "missingTruncated": False}]}
    assert compact_result(small)["fileCoverage"] == small["fileCoverage"]


def test_generic_question_and_status_question_do_not_silently_drop_data(feedback_world):
    world, create = feedback_world
    create("pending item")
    _, response = world.run_turn("我的反馈是否已采纳", tool="auto_retrieval")
    assert auto_data(response)["sources"][0]["data"]["items"][0]["assessment"] == "pending"
    _, response = world.run_turn("KV Cache", tool="auto_retrieval")
    assert len(auto_data(response)["sources"]) == 3


def test_auto_query_inherits_revocation_and_does_not_accept_owner(feedback_world):
    world, create = feedback_world
    fid = create("owner feedback")
    turn, _ = world.run_turn("查看我的反馈", tool="auto_retrieval")
    world.runtime.feedback_store.change(matrix.OWNER, fid, 1, "withdraw")
    detail = world.request("GET", f"/api/agent/sessions/{turn['sessionId']}").json()
    assert any(m["sourceRedacted"] for m in detail["messages"] if m["role"] == "assistant")
    invalid = world.turn(
        "查看反馈", tool="auto_retrieval", arguments={"query": "feedback", "owner": matrix.OTHER}
    )
    if invalid.status_code == 201:
        response = world.request("GET", invalid.json()["eventsUrl"])
        assert "owner feedback" not in response.text
        assert matrix.frames(response.content)[-1]["payload"]["status"] == "failed"
    else:
        assert invalid.status_code in {400, 403, 422}


def test_selection_only_and_quoted_topic_are_data_not_routing():
    plan = plan_retrieval("解释这段", "KV Cache")
    assert plan["sources"] and all(s["arguments"]["query"] == "KV Cache" for s in plan["sources"])
    plan = plan_retrieval("公开资料中关于“反馈控制”的内容")
    assert [s["tool"] for s in plan["sources"]] == ["public_daily_search"]
    assert plan["sources"][0]["arguments"]["query"] == "反馈控制"
    assert plan_retrieval("它们怎么样")["clarification"]


def test_selection_context_is_contiguous_for_substring_lookups():
    text = "这里讨论 KV Cache 和 Prefill 的机制"
    plan = plan_retrieval("这条反馈目前是否已采纳", text)
    step = plan["sources"][0]
    assert step["tool"] == "feedback_lookup"
    assert step["arguments"]["query"] == text
    assert "status" not in step["arguments"]
    assert not plan_retrieval("查询公开资料中如何删除缓存的论文")["clarification"]
    long = "查询 KV Cache " + "背景" * 3000 + "不要笔记"
    assert "note_lookup" not in {s["tool"] for s in plan_retrieval(long)["sources"]}


def test_disabled_selected_source_cannot_seed_another_lookup(worlds, sealed, monkeypatch):
    from test_agent_public_selection import configured

    world, chip = configured(worlds, sealed, monkeypatch)
    world.control.upsert_project_settings(matrix.OWNER, world.study["id"], use_public_daily=False)
    turn = world.reserve("这条反馈是否已采纳", tool="auto_retrieval", references=[chip])
    world.request("GET", turn["eventsUrl"])
    assert (
        world.private_rows("SELECT state FROM agent_turns WHERE turn_id=?", (turn["turnId"],))[0][
            "state"
        ]
        == "cancelled"
    )
    calls = world.private_rows(
        "SELECT tool_name FROM agent_tool_calls WHERE turn_id=?", (turn["turnId"],)
    )
    # _runtime is the existing turn bookkeeping row, not a retrieval call.
    assert {row["tool_name"] for row in calls} <= {"_runtime", "auto_retrieval"}


def test_large_single_result_still_reaches_answer_and_omission_is_not_zero():
    from types import SimpleNamespace

    from research_workbench.agent_runtime.answer_llm import deterministic_answer

    item = {
        "id": "stable-id",
        "target": {"anchor": "fixed"},
        "note": "😀" * 1000,
        "result": "😀" * 1000,
        "highlightText": "😀" * 1000,
    }
    data = compact_result({"items": [item], "returnedItems": 1})
    assert len(data["items"]) == 1
    assert data["items"][0]["id"] == "stable-id" and data["items"][0]["target"] == {
        "anchor": "fixed"
    }
    assert len(json.dumps(data, ensure_ascii=False).encode()) <= 5500
    value = SimpleNamespace(
        data={
            "summary": "自动查询",
            "sources": [
                {
                    "label": "笔记",
                    "tool": "note_lookup",
                    "status": "completed",
                    "data": {"notes": [], "returnedForAnswer": 0, "truncated": True},
                }
            ],
        },
        citations=(),
    )
    assert "不能据此判断没有匹配" in deterministic_answer(value, "auto_retrieval")["text"]


def test_quoted_status_is_a_topic_not_a_feedback_filter():
    step = plan_retrieval("查询我的反馈中关于“已采纳”的内容")["sources"][0]
    assert step["arguments"]["query"] == "已采纳"
    assert "status" not in step["arguments"]
