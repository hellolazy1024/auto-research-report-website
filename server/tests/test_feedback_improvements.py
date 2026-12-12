# ruff: noqa: F401,F811
import hashlib

import pytest
from test_feedback_ai import feedback_env
from test_feedback_ai_jobs import saved_job
from test_public_content_source import sealed
from test_site_budget import control

from research_workbench import feedback_improvements as improvements
from research_workbench.feedback_store import FeedbackError


def body(task_id="reader:section-a"):
    return dict(
        guidance="每个结论明确标注证据。",
        hypothesis="减少无依据概括",
        taskId=task_id,
        baselineVersion="a" * 40,
    )


def test_draft_edit_approval_export_and_conflicts(saved_job):
    ai, _, job, _ = saved_job

    def call():
        pass

    assert improvements.read(ai, "reviewer", job["id"], call)["version"] == 0
    first = improvements.change(ai, "reviewer", job["id"], 0, body(), call)
    assert first["status"] == "draft" and not first["published"]
    with pytest.raises(FeedbackError, match="approval_required"):
        improvements.export(ai, "reviewer", job["id"], call)
    improvements.change(ai, "reviewer", job["id"], 1, None, call, approve=True)
    packet = improvements.export(ai, "reviewer", job["id"], call)
    assert packet["evaluationStatus"] == "not_run"
    assert packet["status"] == "approved_not_published"
    assert (
        packet["artifact"]["sha256"]
        == hashlib.sha256(packet["artifact"]["content"].encode()).hexdigest()
    )
    with pytest.raises(FeedbackError, match="feedback_conflict"):
        improvements.change(ai, "reviewer", job["id"], 1, body(), call)
    assert improvements.change(ai, "reviewer", job["id"], 2, body(), call)["status"] == "draft"


@pytest.mark.parametrize("task", ["daily-summary:bound", "daily-summary:bound:reselect"])
def test_individual_summary_drafts_and_legacy_approvals_require_explicit_pair(saved_job, task):
    ai, _, job, _ = saved_job
    actor, job_id = "reviewer", job["id"]

    def authorize():
        pass

    draft = improvements.change(ai, actor, job_id, 0, body(task), authorize)
    with pytest.raises(FeedbackError, match="summary_scope_required"):
        improvements.change(ai, actor, job_id, draft["version"], None, authorize, approve=True)
    # Preserve older records and prevent exporting an approval with ambiguous scope.
    with ai.store.transaction(write=True) as db:
        db.execute("UPDATE feedback_improvements SET status='approved' WHERE job=?", (job_id,))
    with pytest.raises(FeedbackError, match="summary_scope_required"):
        improvements.export(ai, actor, job_id, authorize)

    paired = improvements.change(
        ai, actor, job_id, draft["version"], body("daily-summary:bound-pair"), authorize
    )
    assert paired["status"] == "draft"
    improvements.change(ai, actor, job_id, paired["version"], None, authorize, approve=True)
    assert (
        "daily-summary:bound-pair"
        in improvements.export(ai, actor, job_id, authorize)["artifact"]["content"]
    )


def test_source_change_cascades_draft_and_rejects_foreign_reviewer(saved_job):
    ai, _, job, _ = saved_job
    improvements.change(ai, "reviewer", job["id"], 0, body(), lambda: None)
    with pytest.raises(FeedbackError, match="not_found"):
        improvements.read(ai, "other", job["id"], lambda: None)
    ai.store.change("owner", job["feedbackId"], 1, "withdraw")
    with pytest.raises(FeedbackError):
        improvements.read(ai, "reviewer", job["id"], lambda: None)
    with ai.store.transaction() as db:
        assert db.execute("SELECT count(*) FROM feedback_improvements").fetchone()[0] == 0
