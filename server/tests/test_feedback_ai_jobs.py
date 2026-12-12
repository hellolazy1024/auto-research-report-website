"""Real quality-store/API tests; provider transport alone is synthetic."""

# ruff: noqa: F811
from datetime import datetime, timezone
from functools import partial

import pytest
import test_notes_memory_and_rbac_api as harness
import test_phase2b_fault_matrix_e2e as matrix
from test_feedback_ai import feedback_env, save_advice  # noqa: F401
from test_phase2b_fault_matrix_e2e import templates, worlds  # noqa: F401
from test_public_content_source import sealed  # noqa: F401
from test_site_budget import control  # noqa: F401
from test_static_cache_and_live_reports import web_build

from research_workbench import feedback_ai_jobs as jobs
from research_workbench.feedback_ai import FeedbackAI
from research_workbench.feedback_ai_cycle import claim, job_key, queue_due
from research_workbench.feedback_cycle import FeedbackSchedule
from research_workbench.feedback_store import FeedbackError
from research_workbench.site_budget import SiteBudget


def collect(store, actor="reviewer"):
    now = datetime(2099, 1, 1, tzinfo=timezone.utc)
    schedule = FeedbackSchedule("job-tests", now, 7)
    queue_due(store, schedule, now=now, actor=actor, authorize=lambda: None)
    return schedule, jobs.browse(store, actor)["items"][0]


@pytest.fixture
def saved_job(feedback_env):
    store, resolver, _, budget = feedback_env
    schedule, job = collect(store)
    saved = save_advice(feedback_env, key=job_key(job))
    service = FeedbackAI(store, resolver, None, budget)
    return service, schedule, job, saved


def test_browse_is_owned_bounded_and_redacts_internal_fields(feedback_env, sealed):
    store, resolver, _, _ = feedback_env
    for n in range(2):
        store.create("owner", f"extra-{n}", sealed[1], "😀", "helpful", None, "", resolver)
    collect(store)
    collect(store, "another-reviewer")
    first = jobs.browse(store, "reviewer", limit=2)
    second = jobs.browse(store, "reviewer", limit=2, offset=2)
    assert first["total"] == second["total"] == 3
    assert len(first["items"]) == 2 and len(second["items"]) == 1
    assert not {j["id"] for j in first["items"]} & {j["id"] for j in second["items"]}
    assert jobs.browse(store, "reviewer", state="blocked")["total"] == 0
    assert jobs.browse(store, "stranger")["total"] == 0
    assert set(first["items"][0]) == {
        "id",
        "schedule",
        "cutoff",
        "feedbackId",
        "revision",
        "decisionVersion",
        "state",
        "code",
    }
    with pytest.raises(FeedbackError, match="not_found"):
        jobs.detail(store, "another-reviewer", first["items"][0]["id"])
    with store.transaction(write=True) as db:
        db.execute(
            "UPDATE feedback_ai_jobs SET state='blocked',code=? WHERE id=?",
            ("private upstream error with credential", first["items"][0]["id"]),
        )
    assert jobs.browse(store, "reviewer", state="blocked")["items"][0]["code"] == "internal_error"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 0},
        {"limit": 101},
        {"limit": True},
        {"offset": -1},
        {"offset": 1000001},
        {"state": "published"},
    ],
)
def test_invalid_browse_bounds(feedback_env, kwargs):
    with pytest.raises(FeedbackError, match="invalid_request"):
        jobs.browse(feedback_env[0], "reviewer", **kwargs)


def test_saved_result_read_and_expired_lease_recovery_do_not_call_model(saved_job):
    service, schedule, job, saved = saved_job
    assert jobs.evaluation(service, "reviewer", job["id"], lambda: None) == saved
    claim(service.store, "reviewer", schedule.identity, 100, 60)
    with pytest.raises(FeedbackError, match="job_not_recoverable"):
        jobs.reconcile(service, "reviewer", job["id"], "running", lambda: None, clock=lambda: 159)
    assert jobs.detail(service.store, "reviewer", job["id"])["state"] == "running"
    assert (
        jobs.reconcile(service, "reviewer", job["id"], "running", lambda: None, clock=lambda: 160)[
            "state"
        ]
        == "evaluated"
    )
    assert (
        jobs.reconcile(service, "reviewer", job["id"], "running", lambda: None)["state"]
        == "evaluated"
    )
    assert service.store.detail(job["feedbackId"], reviewer=True)["assessment"] == "pending"
    with service.store.transaction() as db:
        row = db.execute("SELECT * FROM feedback_ai_jobs WHERE id=?", (job["id"],)).fetchone()
        assert row["lease_token"] is None and row["lease_until"] is None
    assert service.budget.summary()["used"]["tokens"] == 90


def test_reconcile_blocked_requires_expected_state_and_saved_receipt(saved_job):
    service, _, job, _ = saved_job
    with service.store.transaction(write=True) as db:
        db.execute(
            "UPDATE feedback_ai_jobs SET state='blocked',code='evaluation_already_requested'"
        )
    with pytest.raises(FeedbackError, match="job_not_recoverable"):
        jobs.reconcile(service, "reviewer", job["id"], "running", lambda: None)
    result = jobs.reconcile(service, "reviewer", job["id"], "blocked", lambda: None)
    assert result["state"] == "evaluated" and result["code"] is None


def test_unknown_delivery_is_not_reset_or_retried(feedback_env):
    store, resolver, _, budget = feedback_env
    _, job = collect(store)
    with store.transaction(write=True) as db:
        db.execute(
            "UPDATE feedback_ai_jobs SET state='blocked',code='evaluation_already_requested'"
        )
    before = budget.summary()
    service = FeedbackAI(store, resolver, None, budget)
    with pytest.raises(FeedbackError, match="evaluation_not_found"):
        jobs.reconcile(service, "reviewer", job["id"], "blocked", lambda: None)
    assert jobs.detail(store, "reviewer", job["id"])["state"] == "blocked"
    assert budget.summary() == before


@pytest.mark.parametrize("operation", ["edit", "withdraw", "delete", "review"])
def test_revoked_material_cannot_be_read_or_recovered(saved_job, operation):
    service, _, job, _ = saved_job
    store = service.store
    if operation == "review":
        store.assess("reviewer", job["feedbackId"], 1, "accepted", "ok", "", 0)
    else:
        store.change(
            "owner",
            job["feedbackId"],
            1,
            operation,
            rating="helpful",
            reason=None,
            note="changed",
            resolver=service.resolver,
        )
    with pytest.raises(FeedbackError):
        jobs.evaluation(service, "reviewer", job["id"], lambda: None)
    with pytest.raises(FeedbackError):
        jobs.reconcile(service, "reviewer", job["id"], "blocked", lambda: None)


def test_permission_and_late_revocation_are_rechecked(saved_job):
    service, _, job, _ = saved_job
    with service.store.transaction(write=True) as db:
        db.execute("UPDATE feedback_ai_jobs SET state='blocked'")

    def forbidden():
        raise FeedbackError(403, "reviewer_required")

    with pytest.raises(FeedbackError, match="reviewer_required"):
        jobs.evaluation(service, "reviewer", job["id"], forbidden)
    with pytest.raises(FeedbackError, match="not_found"):
        jobs.evaluation(service, "another-reviewer", job["id"], lambda: None)
    original = service.read_saved

    def raced(**kwargs):
        saved = original(**kwargs)
        service.store.change("owner", job["feedbackId"], 1, "withdraw")
        return saved

    service.read_saved = raced
    with pytest.raises(FeedbackError, match="job_not_recoverable"):
        jobs.reconcile(service, "reviewer", job["id"], "blocked", lambda: None)
    assert jobs.detail(service.store, "reviewer", job["id"])["state"] == "invalidated"


def test_missing_source_is_not_returned(saved_job, sealed):
    from research_workbench.feedback_batches import BatchSourceError
    from research_workbench.public_content_source import SourceResolutionError

    service, _, job, _ = saved_job
    sealed[2].unlink()
    with pytest.raises((BatchSourceError, SourceResolutionError)):
        jobs.evaluation(service, "reviewer", job["id"], lambda: None)


def test_http_job_list_results_and_reconcile_use_auth_csrf_and_ownership(
    worlds, sealed, tmp_path, monkeypatch
):
    _, target, file, static = sealed
    web = tmp_path / "published"
    web_build(web, {file.relative_to(static.directory).as_posix(): file.read_bytes()})
    monkeypatch.setattr(
        matrix,
        "WorkbenchConfig",
        partial(
            matrix.WorkbenchConfig,
            web_dir=web,
            feedback_reviewer_ids=frozenset({harness.OWNER, harness.OTHER}),
        ),
    )
    api = worlds()
    created = api.request(
        "POST",
        "/api/feedback/v1/items",
        headers={"Idempotency-Key": "seed"},
        json={"target": target, "highlightText": "😀", "rating": "helpful"},
    )
    assert created.status_code == 201
    store, resolver = api.runtime.feedback_store, api.runtime.public_source_resolver
    _, job = collect(store, harness.OWNER)
    saved = save_advice(
        (store, resolver, created.json()["id"], SiteBudget(api.control)),
        actor=harness.OWNER,
        key=job_key(job),
    )
    draft_url = "/api/feedback/v1/review/ai-jobs/" + job["id"] + "/improvement"
    draft_body = dict(
        expectedVersion=0,
        guidance="Use citations",
        hypothesis="Reduce unsupported claims",
        taskId="daily-summary:bound",
        baselineVersion="a" * 40,
    )
    assert api.request("GET", draft_url).json()["status"] == "not_created"
    assert (
        api.client.put(draft_url, headers=api.headers(csrf=False), json=draft_body).status_code
        == 403
    )
    assert api.request("PUT", draft_url, owner=harness.OTHER, json=draft_body).status_code == 404
    assert api.request("PUT", draft_url, json=draft_body).json()["status"] == "draft"
    assert api.request("GET", draft_url + "/export").status_code == 409
    single = api.request("POST", draft_url + "/approve", json={"expectedVersion": 1})
    assert single.status_code == 422
    assert single.json()["detail"]["code"] == "summary_scope_required"
    paired = dict(draft_body, expectedVersion=1, taskId="daily-summary:bound-pair")
    assert api.request("PUT", draft_url, json=paired).json()["status"] == "draft"
    assert (
        api.request("POST", draft_url + "/approve", json={"expectedVersion": 2}).json()["status"]
        == "approved"
    )
    assert api.request("GET", draft_url + "/export").json()["status"] == "approved_not_published"
    root = "/api/feedback/v1/review/ai-jobs"
    url = root + "/" + job["id"]
    assert api.request("GET", root).json()["total"] == 1
    assert api.request("GET", url).json() == job
    recovered = api.request("GET", url + "/evaluation")
    assert recovered.status_code == 200 and recovered.json() == saved
    assert api.request("GET", root, owner=harness.OTHER).json()["total"] == 0
    for suffix in ("", "/evaluation"):
        assert api.request("GET", url + suffix, owner=harness.OTHER).status_code == 404
    with store.transaction(write=True) as db:
        db.execute(
            "UPDATE feedback_ai_jobs SET state='blocked',code='evaluation_already_requested'"
        )
    body = {"expectedState": "blocked"}
    assert (
        api.request("POST", url + "/reconcile", owner=harness.OTHER, json=body).status_code == 404
    )
    api.request("GET", root)
    assert (
        api.client.post(url + "/reconcile", headers=api.headers(csrf=False), json=body).status_code
        == 403
    )
    repaired = api.request("POST", url + "/reconcile", json=body)
    assert repaired.status_code == 200 and repaired.json()["state"] == "evaluated"
    assert (
        api.request("POST", url + "/reconcile", json={"expectedState": "queued"}).status_code == 422
    )
    for query in ("?limit=0", "?limit=101", "?offset=-1", "?state=published"):
        assert api.request("GET", root + query).status_code == 422
    api.client.cookies.clear()
    assert api.client.get(root).status_code == 401
    assert (
        api.client.post(
            url + "/reconcile", headers={"Origin": matrix.ORIGIN}, json=body
        ).status_code
        == 401
    )


def test_nonreviewer_cannot_list_jobs(worlds):
    api = worlds()
    assert api.request("GET", "/api/feedback/v1/review/ai-jobs").status_code == 403


def test_concurrent_recovery_is_idempotent(saved_job):
    from concurrent.futures import ThreadPoolExecutor

    service, _, job, _ = saved_job
    with service.store.transaction(write=True) as db:
        db.execute("UPDATE feedback_ai_jobs SET state='blocked'")
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(
            workers.map(
                lambda _: jobs.reconcile(service, "reviewer", job["id"], "blocked", lambda: None),
                range(2),
            )
        )
    assert all(result["state"] == "evaluated" for result in results)
    assert service.budget.summary()["used"]["tokens"] == 90


def test_uncertain_model_charge_remains_reserved_after_reconcile(feedback_env):
    import asyncio

    import httpx

    from research_workbench.agent_runtime.answer_llm import (
        AnswerLLMConfig,
        AnswerLLMError,
        OpenAICompatibleAnswerLLMClient,
    )

    store, resolver, fid, budget = feedback_env
    _, job = collect(store)
    calls = []

    def failed_delivery(request):
        calls.append(request)
        raise httpx.ReadError("uncertain delivery", request=request)

    async def run():
        async with OpenAICompatibleAnswerLLMClient(
            AnswerLLMConfig(api_key="test"), transport=httpx.MockTransport(failed_delivery)
        ) as client:
            service = FeedbackAI(store, resolver, client, budget)
            with pytest.raises(AnswerLLMError):
                await service.evaluate_item(
                    fid, 1, 0, actor="reviewer", request_key=job_key(job), authorize=lambda: None
                )
            with store.transaction(write=True) as db:
                db.execute(
                    "UPDATE feedback_ai_jobs SET state='blocked',code='evaluation_already_requested'"
                )
            before = budget.summary()
            assert before["reserved"]["tokens"] > 0
            with pytest.raises(FeedbackError, match="evaluation_not_found"):
                jobs.reconcile(service, "reviewer", job["id"], "blocked", lambda: None)
            assert budget.summary() == before and len(calls) == 1
            assert jobs.detail(store, "reviewer", job["id"])["state"] == "blocked"

    asyncio.run(run())
