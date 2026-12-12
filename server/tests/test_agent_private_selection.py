"""Exact private selections reuse verified artifacts, scopes and ingestion atoms."""

from urllib.parse import quote

import pytest
import test_phase2b_fault_matrix_e2e as matrix

from research_workbench.agent_runtime.reference_contract import validate_chips
from research_workbench.agent_runtime.sse import AgentRuntimeError
from research_workbench.retrieval.tree_builder import report_selection_text

templates, worlds = matrix.templates, matrix.worlds


def selected(worlds):
    world = worlds()
    document = matrix.report_data(sections=[{"title": "选文", "body": "前😀后，可信内容"}])
    identity = world.publish(report=document).job["id"]
    assert world.outbox.run_once()["acked"] == 1
    version = world.rows(
        "SELECT report_version FROM wb_research_reports WHERE report_id=?", (identity,)
    )[0]["report_version"]
    path = "/sections/0/body"
    chip = dict(
        id="selected-private",
        kind="section",
        label="私人选文",
        reportId=identity,
        reportVersion=version,
        jsonPointer=path,
        sectionId=path,
        anchor=f"wb-sel:v1?ptr={quote(path, safe='')}&s=1&e=2",
    )
    return world, chip


def test_private_selection_reconstructs_unicode_from_real_artifact(worlds):
    world, chip = selected(worlds)
    seen = []

    def answer(**kwargs):
        seen.append(kwargs["evidence"].data)
        return "私人选文已核验"

    world.runtime.answer_generator = answer
    _, response = world.run_turn("解释选文", references=[chip])
    assert seen[0]["selectedContent"]["items"][0]["excerpt"] == "😀"
    assert "私人选文已核验" in response.text


@pytest.mark.parametrize(
    "patch",
    [
        {"quote": "伪造"},
        {"owner": matrix.OTHER},
        {"reportVersion": ""},
        {"anchor": "wb-sel:v1?ptr=%2Fsections%2F0%2Fbody&s=1&e=2&pre=secret"},
        {"jsonPointer": "/sections/1/body"},
    ],
)
def test_selection_contract_rejects_untrusted_context(worlds, patch):
    _, chip = selected(worlds)
    with pytest.raises(AgentRuntimeError):
        validate_chips([{**chip, **patch}])


def test_private_selection_is_owner_only_and_version_pinned(worlds):
    world, chip = selected(worlds)
    other_session = world.new_session(owner=matrix.OTHER)
    assert (
        world.turn(owner=matrix.OTHER, session=other_session, references=[chip]).status_code == 404
    )
    assert world.turn(references=[{**chip, "reportVersion": "wrong"}]).status_code == 409
    assert (
        world.turn(
            references=[{**chip, "anchor": chip["anchor"].replace("e=2", "e=999")}]
        ).status_code
        == 404
    )


def test_private_selection_requires_its_persisted_leaf_membership(worlds):
    world, chip = selected(worlds)
    found = world.runtime.references.report(
        matrix.OWNER, report_id=chip["reportId"], json_pointer=chip["jsonPointer"]
    )
    leaf = next(row["node_id"] for row in found["selected"] if row["level"] == 3)
    with world.kb.connection(matrix.OWNER) as db:
        db.execute("DELETE FROM kb_nodes WHERE node_id=?", (leaf,))
    assert world.turn(references=[chip]).status_code == 404


def test_private_selection_respects_disabled_report_source(worlds):
    world, chip = selected(worlds)
    world.control.upsert_project_settings(matrix.OWNER, world.study["id"], use_reports=False)
    before = world.private_rows("SELECT turn_id FROM agent_turns ORDER BY turn_id")
    assert world.turn("解释选文", references=[chip]).status_code == 404
    assert world.private_rows("SELECT turn_id FROM agent_turns ORDER BY turn_id") == before


def test_private_selection_rechecks_report_source_before_stream(worlds):
    world, chip = selected(worlds)
    turn = world.reserve("解释选文", references=[chip])
    world.control.upsert_project_settings(matrix.OWNER, world.study["id"], use_reports=False)
    world.request("GET", turn["eventsUrl"])
    assert (
        world.private_rows("SELECT state FROM agent_turns WHERE turn_id=?", (turn["turnId"],))[0][
            "state"
        ]
        == "failed"
    )


def test_expired_private_selection_cannot_stream_generated_answer(worlds):
    world, chip = selected(worlds)

    def answer(**kwargs):
        with world.control.connection() as db:
            db.execute(
                "UPDATE wb_research_reports SET user_readable_until=? WHERE report_id=?",
                (world.clock() - 1, chip["reportId"]),
            )
        return "MUST_NOT_STREAM_EXPIRED_SELECTION"

    world.runtime.answer_generator = answer
    turn = world.reserve("解释选文", references=[chip])
    response = world.request("GET", turn["eventsUrl"])
    assert "MUST_NOT_STREAM_EXPIRED_SELECTION" not in response.text
    # SSE can redact events whose private provenance has expired.
    assert (
        world.private_rows("SELECT state FROM agent_turns WHERE turn_id=?", (turn["turnId"],))[0][
            "state"
        ]
        == "failed"
    )


@pytest.mark.parametrize(
    ("document", "path", "expected"),
    [
        ({"intro": [{"text": "  前"}, {"text": "😀后  ", "bold": True}]}, "/intro", "前😀后"),
        (
            {"sections": [{"title": "节", "body": "正文", "summary": "摘要"}]},
            "/sections/0",
            "body: 正文\nsummary: 摘要",
        ),
        ({"papers": [{"title": "论文", "abstract": "摘要"}]}, "/papers/0", "论文\n摘要"),
    ],
)
def test_projection_reuses_ingestion_atom_rules(document, path, expected):
    assert report_selection_text(document, path) == expected
