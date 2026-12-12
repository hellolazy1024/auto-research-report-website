"""Public selection DTO and real Agent HTTP evidence, without remote model calls."""

import importlib

import pytest
import test_phase2b_fault_matrix_e2e as matrix
import test_public_content_source as public

from research_workbench.agent_runtime.reference_contract import validate_chips
from research_workbench.agent_runtime.sse import AgentRuntimeError
from research_workbench.public_content_source import PublicSourceResolver

sealed, templates, worlds = public.sealed, matrix.templates, matrix.worlds


def configured(worlds, sealed, monkeypatch):
    _, target, _, static = sealed
    module = importlib.import_module("research_workbench.app")
    monkeypatch.setattr(
        module,
        "PublicSourceResolver",
        lambda _static, *, live_manager: PublicSourceResolver(static, live_manager=live_manager),
    )
    world = worlds()
    chip = dict(id="chosen-public", kind="public_selection", label="选中原文", **target)
    return world, chip


def test_public_selection_reconstructs_quote_in_real_agent(worlds, sealed, monkeypatch):
    world, chip = configured(worlds, sealed, monkeypatch)
    seen = []

    def answer(**kwargs):
        seen.append(kwargs["evidence"].data)
        return "verified answer"

    world.runtime.answer_generator = answer
    _, response = world.run_turn("解释所选内容", references=[chip])
    assert response.status_code == 200, response.text
    assert seen[0]["selectedContent"]["items"] == [{"target": sealed[1], "excerpt": "😀"}]
    assert "verified answer" in response.text


@pytest.mark.parametrize(
    "patch",
    [
        {"quote": "伪造"},
        {"owner": matrix.OTHER},
        {"reportId": matrix.OWNER},
        {"anchor": "pub-sel:v1?ptr=%2Fintro%2F0&s=0&e=2&pre=secret"},
    ],
)
def test_public_selection_is_not_a_free_form_prompt(patch, sealed):
    chip = dict(id="selected", kind="public_selection", label="原文", **sealed[1])
    with pytest.raises(AgentRuntimeError):
        validate_chips([{**chip, **patch}])


def test_public_selection_rejects_missing_versions_and_out_of_range(worlds, sealed, monkeypatch):
    world, chip = configured(worlds, sealed, monkeypatch)
    for changed in (
        {**chip, "dailyReportId": "daily:2026-11-30@" + "f" * 64},
        {**chip, "anchor": public.anchor("/intro/0", 0, 99999)},
    ):
        result = world.turn(references=[changed])
        assert result.status_code == 404, result.text


def test_public_source_rechecked_before_emitting_answer(worlds, sealed, monkeypatch):
    world, chip = configured(worlds, sealed, monkeypatch)

    def answer(**kwargs):
        sealed[2].write_text("changed", encoding="utf-8")
        return "MUST_NOT_STREAM_STALE_PUBLIC_QUOTE"

    world.runtime.answer_generator = answer
    turn = world.reserve("解释", references=[chip])
    response = world.request("GET", turn["eventsUrl"])
    assert "MUST_NOT_STREAM_STALE_PUBLIC_QUOTE" not in response.text
    assert '"status":"failed"' in response.text


def test_public_reference_without_resolver_fails_closed(worlds, sealed):
    world = worlds()
    world.runtime.public_source_resolver = None
    chip = dict(id="selected", kind="public_selection", label="原文", **sealed[1])
    assert world.turn(references=[chip]).status_code == 404


def test_completed_public_selection_retains_verifiable_provenance(worlds, sealed, monkeypatch):
    world, chip = configured(worlds, sealed, monkeypatch)
    world.runtime.answer_generator = lambda **_: "SELECTED_PUBLIC_ANSWER"
    turn, _ = world.run_turn("解释", references=[chip])
    path = f"/api/agent/sessions/{turn['sessionId']}"
    assert "SELECTED_PUBLIC_ANSWER" in world.request("GET", path).text
    sealed[2].write_text("changed", encoding="utf-8")
    response = world.request("GET", path)
    assert "SELECTED_PUBLIC_ANSWER" not in response.text
    assert any(message["sourceRedacted"] for message in response.json()["messages"])
