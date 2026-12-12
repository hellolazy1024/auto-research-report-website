"""Reviewer-editable strategy drafts from existing AI receipts; never deploy code."""

import hashlib
import json
import re

from . import feedback_ai_results
from .feedback_ai_cycle import job_key
from .feedback_ai_jobs import detail
from .feedback_store import FeedbackError, encoded, timestamp

SUMMARY_TASKS = frozenset({"daily-summary:bound", "daily-summary:bound:reselect"})


def install(db):
    db.execute("""CREATE TABLE feedback_improvements (
        identity TEXT PRIMARY KEY REFERENCES feedback_ai_results(identity) ON DELETE CASCADE,
        actor TEXT NOT NULL, job TEXT NOT NULL, version INTEGER NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('draft','approved')),
        body TEXT NOT NULL, updated TEXT NOT NULL, UNIQUE(actor,job))""")


def _advice(ai, actor, job, authorize):
    current = detail(ai.store, actor, job)
    result = ai.read_saved(actor=actor, request_key=job_key({"id": job}), authorize=authorize)
    if len(result["items"]) != 1 or result["items"][0]["feedbackId"] != current["feedbackId"]:
        raise FeedbackError(409, "feedback_conflict")
    return result


def read(ai, actor, job, authorize):
    advice = _advice(ai, actor, job, authorize)
    with ai.store.transaction() as db:
        row = db.execute(
            "SELECT * FROM feedback_improvements WHERE actor=? AND job=?", (actor, job)
        ).fetchone()
        if row is None:
            item = advice["items"][0]
            return dict(
                job=job,
                version=0,
                status="not_created",
                guidance=item["proposedChange"],
                hypothesis=item["rationale"],
                taskId="",
                baselineVersion="",
                evaluationStatus="not_run",
                published=False,
                materialSha256=advice["materialSha256"],
            )
        result = dict(
            json.loads(row["body"]),
            job=job,
            version=row["version"],
            status=row["status"],
            updated=row["updated"],
        )
    if _advice(ai, actor, job, authorize) != advice:
        raise FeedbackError(409, "feedback_conflict")
    return result


def change(ai, actor, job, expected, body, authorize, *, approve=False):
    advice = _advice(ai, actor, job, authorize)
    key = feedback_ai_results.identity(actor, job_key({"id": job}))
    if not approve:
        if not isinstance(body, dict) or set(body) != {
            "guidance",
            "hypothesis",
            "taskId",
            "baselineVersion",
        }:
            raise FeedbackError(422, "invalid_request")
        if any(
            not isinstance(body[k], str) or not body[k].strip() or len(body[k]) > 4000
            for k in ("guidance", "hypothesis")
        ):
            raise FeedbackError(422, "invalid_request")
        if not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}", body["taskId"]
        ) or not re.fullmatch(r"[a-f0-9]{40}", body["baselineVersion"]):
            raise FeedbackError(422, "invalid_request")
    authorize()
    with ai.store.transaction(write=True) as db:
        receipt = db.execute(
            "SELECT result FROM feedback_ai_results WHERE identity=? AND actor=?", (key, actor)
        ).fetchone()
        if receipt is None or json.loads(receipt[0]) != advice:
            raise FeedbackError(409, "feedback_conflict")
        old = db.execute("SELECT * FROM feedback_improvements WHERE identity=?", (key,)).fetchone()
        if expected != (old["version"] if old else 0) or (approve and old is None):
            raise FeedbackError(409, "feedback_conflict")
        value = (
            json.loads(old["body"])
            if approve
            else dict(
                body,
                materialSha256=advice["materialSha256"],
                evaluationStatus="not_run",
                published=False,
                sourceFeedbackId=advice["items"][0]["feedbackId"],
                model=advice["model"],
            )
        )
        if approve and value["taskId"] in SUMMARY_TASKS:
            raise FeedbackError(422, "summary_scope_required")
        db.execute(
            "INSERT INTO feedback_improvements VALUES(?,?,?,?,?,?,?) ON CONFLICT(identity) DO UPDATE SET version=excluded.version,status=excluded.status,body=excluded.body,updated=excluded.updated",
            (
                key,
                actor,
                job,
                expected + 1,
                "approved" if approve else "draft",
                encoded(value),
                timestamp(),
            ),
        )
    return read(ai, actor, job, authorize)


def export(ai, actor, job, authorize):
    value = read(ai, actor, job, authorize)
    if value["status"] != "approved":
        raise FeedbackError(409, "approval_required")
    if value["taskId"] in SUMMARY_TASKS:
        raise FeedbackError(422, "summary_scope_required")
    text = encoded({"taskId": value["taskId"], "guidance": value["guidance"]}) + "\n"
    digest = hashlib.sha256(text.encode()).hexdigest()
    ref = dict(artifact_id="guidance-" + digest, path="guidance/" + digest + ".json", sha256=digest)
    packet = dict(
        format="website-approved-guidance-v1",
        status="approved_not_published",
        evaluationStatus="not_run",
        baselineBinding="declared_only",
        requiresRevalidation=True,
        job=job,
        version=value["version"],
        materialSha256=value["materialSha256"],
        candidate=dict(
            candidate_id=job,
            candidate_version=digest,
            baseline_version=value["baselineVersion"],
            component="prompt",
            change_artifact=ref,
            motivating_case_ids=[value["sourceFeedbackId"]],
            hypothesis=value["hypothesis"],
        ),
        artifact=dict(ref, content=text),
    )
    # This package is an approved draft. The generator must bind its actual git
    # baseline and fetch this endpoint again before using it. No fake metrics.
    if read(ai, actor, job, authorize) != value:
        raise FeedbackError(409, "feedback_conflict")
    return packet
