# ruff: noqa: F811 -- shared real application fixtures
import json
from uuid import uuid4

import pytest
import test_phase2b_fault_matrix_e2e as matrix
from test_agent_public_search import configure
from test_phase2b_fault_matrix_e2e import templates, worlds  # noqa: F401
from test_public_content_source import sealed  # noqa: F401

from research_workbench.feedback_lookup import lookup_feedback


@pytest.fixture
def feedback_world(worlds, sealed, monkeypatch):
    _, target, _, publication = sealed
    world = configure(worlds, publication, monkeypatch)

    def create(note="我的反馈说明", owner=matrix.OWNER):
        response = world.request(
            "POST",
            "/api/feedback/v1/items",
            owner=owner,
            headers={"Idempotency-Key": str(uuid4())},
            json=dict(
                target=target, highlightText="😀", rating="problem", reason="other", note=note
            ),
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    return world, create


def result(response):
    return next(
        e["payload"]["result"] for e in matrix.frames(response.content) if "result" in e["payload"]
    )


def test_real_query_only_owner_and_public_projection(feedback_world):
    world, create = feedback_world
    own = create("本人独有词")
    foreign = create("他人隐私禁止泄露", owner=matrix.OTHER)
    _, response = world.run_turn("@查询我的反馈 本人独有词")
    data = result(response)
    assert [x["id"] for x in data["items"]] == [own]
    assert data["filteredTotal"] == data["countsByState"]["active"] == 1
    assert data["items"][0]["highlightText"] == "😀"
    assert "未调用回答模型" in response.text
    assert foreign not in response.text and "他人隐私禁止泄露" not in response.text
    assert not ({"owner", "internalNote", "decisionVersion"} & data["items"][0].keys())
    source = world.private_rows("SELECT * FROM kb_sources WHERE source_type='feedback'")[0]
    assert "本人独有词" not in source["title"]
    assert set(json.loads(source["source_id"])) == {"arguments", "digest"}
    hidden = world.reserve(
        "查询指定反馈", tool="feedback_lookup", arguments={"feedbackId": foreign}
    )
    stream = world.request("GET", hidden["eventsUrl"])
    assert "他人隐私禁止泄露" not in stream.text
    assert matrix.frames(stream.content)[-1]["payload"]["status"] == "failed"


@pytest.mark.parametrize("change", ["edit", "withdraw", "delete", "decision"])
def test_changes_hide_completed_history_and_refuse_sse_replay(feedback_world, change):
    world, create = feedback_world
    fid = create("旧说明不得继续展示")
    turn, response = world.run_turn("@查询我的反馈")
    assert "旧说明不得继续展示" in response.text
    store = world.runtime.feedback_store
    if change == "edit":
        response = world.request(
            "PATCH",
            f"/api/feedback/v1/items/{fid}",
            json=dict(expectedRevision=1, rating="helpful", reason=None, note="新版"),
        )
        assert response.status_code == 200, response.text
    elif change == "decision":
        # Same method used by the authorized review route; query remains owner-only.
        store.assess(
            matrix.ADMIN,
            fid,
            1,
            "accepted",
            "已采纳的用户结果",
            "审核秘密不能泄露",
            0,
            "website",
            world.runtime.public_source_resolver,
        )
    else:
        store.change(matrix.OWNER, fid, 1, change)
    detail = world.request("GET", f"/api/agent/sessions/{turn['sessionId']}").json()
    answers = [m for m in detail["messages"] if m["role"] == "assistant"]
    assert answers and all(m["sourceRedacted"] and not m["body"] for m in answers)
    world.runtime.states.clear()
    replay = world.request("GET", turn["eventsUrl"])
    assert replay.status_code == 409
    assert "旧说明不得继续展示" not in replay.text


def test_withdrawn_can_be_queried_anew_but_is_not_active(feedback_world):
    world, create = feedback_world
    fid = create()
    world.runtime.feedback_store.change(matrix.OWNER, fid, 1, "withdraw")
    _, response = world.run_turn(
        "撤回了哪些", tool="feedback_lookup", arguments={"state": "withdrawn"}
    )
    data = result(response)
    assert data["filteredTotal"] == 1 and data["countsByState"] == {"active": 0, "withdrawn": 1}
    assert data["items"][0]["state"] == "withdrawn"


def test_mutation_during_answer_generation_cannot_output_stale_text(feedback_world):
    world, create = feedback_world
    fid = create()

    def answer(**kwargs):
        assert kwargs["evidence"].data["items"][0]["id"] == fid
        world.runtime.feedback_store.change(matrix.OWNER, fid, 1, "withdraw")
        return "MUST_NOT_STREAM_STALE_FEEDBACK"

    world.runtime.answer_generator = answer
    turn = world.reserve("@查询我的反馈")
    response = world.request("GET", turn["eventsUrl"])
    assert "MUST_NOT_STREAM_STALE_FEEDBACK" not in response.text
    assert (
        world.private_rows("SELECT state FROM agent_turns WHERE turn_id=?", (turn["turnId"],))[0][
            "state"
        ]
        == "failed"
    )


def test_empty_results_and_errors_are_distinct(feedback_world):
    world, _ = feedback_world
    _, response = world.run_turn("@查询我的反馈")
    assert result(response)["filteredTotal"] == 0
    world.runtime.feedback_store = None
    turn = world.reserve("@查询我的反馈")
    response = world.request("GET", turn["eventsUrl"])
    assert not any("result" in e["payload"] for e in matrix.frames(response.content))
    assert matrix.frames(response.content)[-1]["payload"]["status"] == "failed"


def test_long_results_pagination_filters_and_counts(feedback_world):
    world, create = feedback_world
    ids = {create("关键词" + "长" * 3900) for _ in range(8)}
    store = world.runtime.feedback_store
    first = lookup_feedback(store, matrix.OWNER, {"query": "关键词", "limit": 2})
    second = lookup_feedback(
        store, matrix.OWNER, {**first["lookup"], "offset": first["nextOffset"]}
    )
    assert first["hasMore"] and first["filteredTotal"] == 8
    assert {x["id"] for x in first["items"]}.isdisjoint(x["id"] for x in second["items"])
    assert {x["id"] for x in first["items"]} <= ids
    assert all(x["textTruncated"] for x in first["items"])
    assert len(json.dumps(first, ensure_ascii=False).encode()) < 32000
    zero = lookup_feedback(store, matrix.OWNER, {"query": "无此关键词"})
    assert zero["items"] == [] and zero["filteredTotal"] == 8 and not zero["hasMore"]
    positive = lookup_feedback(store, matrix.OWNER, {"rating": "helpful"})
    assert positive["filteredTotal"] == 0


@pytest.mark.parametrize(
    "arguments",
    [
        {"owner": matrix.OTHER},
        {"reviewer": True},
        {"limit": True},
        {"limit": 1000},
        {"offset": -1},
        {"state": "deleted"},
    ],
)
def test_untrusted_scope_and_invalid_arguments_are_rejected(feedback_world, arguments):
    world, _ = feedback_world
    response = world.turn("查询", tool="feedback_lookup", arguments=arguments)
    if response.status_code == 201:
        stream = world.request("GET", response.json()["eventsUrl"])
        assert matrix.frames(stream.content)[-1]["payload"]["status"] == "failed"
    else:
        assert response.status_code in {400, 403, 422}


@pytest.mark.parametrize("character", ["😀", "\x01"])
def test_unicode_keyword_budget_preserves_all_pages_and_real_tool(feedback_world, character):
    world, create = feedback_world
    query = character * 4000
    expected = {create(query) for _ in range(8)}
    for fid in expected:
        world.runtime.feedback_store.assess(
            matrix.ADMIN, fid, 1, "needs_evidence", character * 1000, "", 0
        )
    arguments = {"query": query, "limit": 20}
    seen = []
    for _ in range(10):
        page = lookup_feedback(world.runtime.feedback_store, matrix.OWNER, arguments)
        assert len(json.dumps(page, ensure_ascii=False).encode()) <= 31000
        seen.extend(item["id"] for item in page["items"])
        if character == "\x01":
            assert len(page["items"]) == 1
            assert len(page["items"][0]["note"]) < 1000
            assert page["items"][0]["textTruncated"]
        assert all(item["target"]["anchor"] for item in page["items"])
        if not page["hasMore"]:
            break
        assert page["nextOffset"] > arguments.get("offset", 0)
        arguments = {**page["lookup"], "offset": page["nextOffset"]}
    assert len(seen) == len(set(seen)) == len(expected)
    assert set(seen) == expected
    _, response = world.run_turn(
        "查询反馈", tool="feedback_lookup", arguments={"query": query, "limit": 20}
    )
    assert result(response)["items"]


def test_changed_assessment_tail_invalidates_history_without_exposing_review_fields(feedback_world):
    world, create = feedback_world
    fid = create()
    store = world.runtime.feedback_store
    prefix = "共同的审核说明" * 150
    store.assess(matrix.ADMIN, fid, 1, "needs_evidence", prefix + "旧结论", "审核秘密", 0)
    turn, response = world.run_turn("@查询我的反馈")
    old_projection = result(response)
    decision = store.detail(fid, reviewer=True)["decisionVersion"]
    store.assess(matrix.ADMIN, fid, 1, "needs_evidence", prefix + "新结论", "审核秘密", decision)
    # The card is intentionally clipped, but its underlying owner-visible evidence changed.
    assert lookup_feedback(store, matrix.OWNER, {}) == old_projection
    detail = world.request("GET", f"/api/agent/sessions/{turn['sessionId']}").json()
    answers = [m for m in detail["messages"] if m["role"] == "assistant"]
    assert answers and all(m["sourceRedacted"] and not m["body"] for m in answers)
    world.runtime.states.clear()
    assert world.request("GET", turn["eventsUrl"]).status_code == 409
    assert "审核秘密" not in response.text and "decisionVersion" not in response.text
