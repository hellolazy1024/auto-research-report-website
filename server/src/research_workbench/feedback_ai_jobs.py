"""Reviewer-owned queue inspection and recovery of already persisted advice."""

from time import time

from .feedback_ai_cycle import job_key
from .feedback_ai_results import identity
from .feedback_store import FeedbackError

STATES = {"queued", "running", "evaluated", "blocked", "invalidated"}
SAFE_CODES = {
    "feedback_changed",
    "feedback_conflict",
    "reviewer_required",
    "evaluation_already_requested",
    "missing_api_key",
    "site_budget_exhausted",
    "invalid_response",
    "usage_unreconciled",
    "provider_unavailable",
    "timeout",
    "rate_limited",
    "invalid_configuration",
    "endpoint_blocked",
    "zdr_policy_violation",
    "non_go_billing_source",
    "response_too_large",
    "source_unavailable",
    "source_changed",
    "not_report_body",
    "not_found",
    "invalid_request",
    "invalid_material",
    "idempotency_conflict",
    "authentication_failed",
}


def payload(row):
    return dict(
        id=row["id"],
        schedule=row["schedule"],
        cutoff=row["cutoff"],
        feedbackId=row["feedback_id"],
        revision=row["revision"],
        decisionVersion=row["decision"],
        state=row["state"],
        code=row["code"]
        if row["code"] in SAFE_CODES
        else "internal_error"
        if row["code"]
        else None,
    )


def row_for(db, actor, job_id):
    row = db.execute(
        "SELECT * FROM feedback_ai_jobs WHERE id=? AND actor=?", (job_id, actor)
    ).fetchone()
    if row is None:
        raise FeedbackError(404, "not_found")
    return row


def browse(store, actor, *, state=None, limit=20, offset=0):
    if (
        state is not None
        and state not in STATES
        or type(limit) is not int
        or not 1 <= limit <= 100
        or type(offset) is not int
        or not 0 <= offset <= 1_000_000
    ):
        raise FeedbackError(422, "invalid_request")
    with store.transaction() as db:
        where, args = "actor=?", [actor]
        if state is not None:
            where += " AND state=?"
            args.append(state)
        total = db.execute("SELECT COUNT(*) FROM feedback_ai_jobs WHERE " + where, args).fetchone()[
            0
        ]
        rows = db.execute(
            "SELECT * FROM feedback_ai_jobs WHERE "
            + where
            + " ORDER BY cutoff DESC,id LIMIT ? OFFSET ?",
            (*args, limit, offset),
        )
        return dict(total=total, items=[payload(row) for row in rows], limit=limit, offset=offset)


def detail(store, actor, job_id):
    with store.transaction() as db:
        return payload(row_for(db, actor, job_id))


def evaluation(service, actor, job_id, authorize):
    authorize()
    job = detail(service.store, actor, job_id)
    return service.read_saved(actor=actor, request_key=job_key(job), authorize=authorize)


def reconcile(service, actor, job_id, expected_state, authorize, *, clock=time):
    """Recover only an existing valid receipt; never call a model or clear charges."""
    evaluation(service, actor, job_id, authorize)
    authorize()
    with service.store.transaction(write=True) as db:
        job = row_for(db, actor, job_id)
        if job["state"] == "evaluated":
            return payload(job)
        if (
            job["state"] != expected_state
            or job["state"] not in {"blocked", "running"}
            or job["state"] == "running"
            and (job["lease_until"] is None or job["lease_until"] > clock())
        ):
            raise FeedbackError(409, "job_not_recoverable")
        # Source revocation and result removal use this same writer lock. Do not
        # resurrect a receipt invalidated between external source check and commit.
        if not db.execute(
            "SELECT 1 FROM feedback_ai_results WHERE identity=? AND actor=?",
            (identity(actor, job_key(job)), actor),
        ).fetchone():
            raise FeedbackError(409, "evaluation_not_available")
        db.execute(
            "UPDATE feedback_ai_jobs SET state='evaluated',code=NULL,lease_token=NULL,lease_until=NULL WHERE id=?",
            (job_id,),
        )
        return payload(row_for(db, actor, job_id))
