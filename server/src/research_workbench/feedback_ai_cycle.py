"""Bounded periodic preassessment. Never changes a human decision or publishes.

Callers supply a stable reviewer and live authorization; no background account is
implicitly trusted. Queue references, receipts and revocations use the quality DB.
"""

from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid4, uuid5

from .agent_runtime.answer_llm import AnswerLLMError
from .feedback_cycle import utc
from .feedback_store import FeedbackError, encoded
from .public_content_source import SourceResolutionError
from .site_budget import SiteBudgetError


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS feedback_ai_jobs (
        id TEXT PRIMARY KEY, actor TEXT NOT NULL, schedule TEXT NOT NULL,
        cutoff TEXT NOT NULL, feedback_id TEXT NOT NULL, revision INTEGER NOT NULL,
        decision INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'queued'
        CHECK(state IN ('queued','running','evaluated','blocked','invalidated')),
        lease_token TEXT, lease_until REAL, code TEXT,
        UNIQUE(actor,schedule,feedback_id,revision,decision),
        FOREIGN KEY(feedback_id,revision) REFERENCES versions(id,revision) ON DELETE CASCADE)""")
    db.execute("CREATE INDEX IF NOT EXISTS feedback_ai_job_source ON feedback_ai_jobs(feedback_id)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS feedback_ai_job_work ON feedback_ai_jobs(actor,schedule,state,cutoff,id)"
    )
    for table, event in (
        ("feedback", "UPDATE"),
        ("decisions", "INSERT"),
        ("feedback_routes", "DELETE"),
    ):
        ref = "NEW" if event == "INSERT" else "OLD"
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS ai_jobs_{table}_{event} BEFORE {event} ON {table}
            BEGIN UPDATE feedback_ai_jobs SET state='invalidated', code='feedback_changed',
            lease_token=NULL, lease_until=NULL WHERE feedback_id={ref}.id; END""")


def queue_due(store, schedule, *, now, actor, authorize, limit=50):
    """Collect pending/needs-evidence feedback, including all rating types.

    Per-revision uniqueness drains backlog across ticks, without copying text or
    requiring a human to accept feedback before the model can assess it.
    """
    if not isinstance(actor, str) or not actor or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Invalid preassessment actor or limit")
    authorize()
    cutoff = schedule.cutoff(now)
    if cutoff is None:
        return {"status": "not_due", "queued": 0, "cutoff": None}
    before = cutoff.isoformat(timespec="microseconds")
    with store.transaction(write=True) as db:
        rows = db.execute(
            """SELECT f.id,f.revision,COALESCE(d.rowid,0) AS decision
            FROM feedback f LEFT JOIN decisions d ON d.rowid=(
                SELECT MAX(rowid) FROM decisions WHERE id=f.id AND revision=f.revision)
            WHERE f.state='active' AND f.updated<? AND (d.time IS NULL OR d.time<?)
            AND (d.status IS NULL OR d.status='needs_evidence')
            AND NOT EXISTS(SELECT 1 FROM feedback_ai_jobs j WHERE j.actor=? AND j.schedule=?
                AND j.feedback_id=f.id AND j.revision=f.revision AND j.decision=COALESCE(d.rowid,0))
            ORDER BY f.updated,f.id LIMIT ?""",
            (before, before, actor, schedule.identity, limit),
        ).fetchall()
        for row in rows:
            job = str(
                uuid5(
                    NAMESPACE_URL,
                    "feedback-preassessment:v1:"
                    + encoded(
                        [actor, schedule.identity, row["id"], row["revision"], row["decision"]]
                    ),
                )
            )
            db.execute(
                """INSERT INTO feedback_ai_jobs
                (id,actor,schedule,cutoff,feedback_id,revision,decision) VALUES(?,?,?,?,?,?,?)""",
                (job, actor, schedule.identity, before, *tuple(row)),
            )
    return {
        "status": "more_possible" if len(rows) == limit else "drained",
        "queued": len(rows),
        "cutoff": before,
    }


def claim(store, actor, schedule, now, lease_seconds):
    with store.transaction(write=True) as db:
        row = db.execute(
            """SELECT * FROM feedback_ai_jobs WHERE actor=? AND schedule=?
            AND (state='queued' OR (state='running' AND lease_until<=?))
            ORDER BY cutoff,id LIMIT 1""",
            (actor, schedule, now),
        ).fetchone()
        if row is None:
            return None
        token = str(uuid4())
        db.execute(
            "UPDATE feedback_ai_jobs SET state='running',lease_token=?,lease_until=? WHERE id=?",
            (token, now + lease_seconds, row["id"]),
        )
        return dict(row) | {"lease_token": token}


def finish(store, job, state, code=None):
    # A stale worker cannot overwrite a newer lease or source invalidation.
    with store.transaction(write=True) as db:
        return (
            db.execute(
                """UPDATE feedback_ai_jobs SET state=?,code=?,lease_token=NULL,lease_until=NULL
            WHERE id=? AND state='running' AND lease_token=?""",
                (state, code, job["id"], job["lease_token"]),
            ).rowcount
            == 1
        )


def job_key(job):
    return "feedback-cycle:" + job["id"]


async def run_due(
    service,
    schedule,
    *,
    actor,
    authorize,
    now=None,
    max_jobs=3,
    collect_limit=50,
    lease_seconds=600,
    clock=lambda: datetime.now(timezone.utc),
):
    """One bounded scheduler tick; restart resumes existing jobs and saved advice.

    A paid call has a separate durable wallet reservation. An expired worker lease
    never authorizes a second model request with uncertain delivery. Crashes before
    reservation may retry; crashes after a saved result recover without calling it.
    """
    if type(max_jobs) is not int or not 1 <= max_jobs <= 20:
        raise ValueError("max_jobs must be between 1 and 20")
    if type(lease_seconds) is not int or not 30 <= lease_seconds <= 3600:
        raise ValueError("lease_seconds must be between 30 and 3600")
    now = utc(now if now is not None else clock())
    collection = queue_due(
        service.store, schedule, now=now, actor=actor, authorize=authorize, limit=collect_limit
    )
    if collection["status"] == "not_due":
        return {"collection": collection, "jobs": []}
    outcomes = []
    for _ in range(max_jobs):
        authorize()
        job = claim(
            service.store, actor, schedule.identity, utc(clock()).timestamp(), lease_seconds
        )
        if job is None:
            break
        try:
            await service.evaluate_item(
                job["feedback_id"],
                job["revision"],
                job["decision"],
                actor=actor,
                request_key=job_key(job),
                authorize=authorize,
            )
            state, code = "evaluated", None
        except FeedbackError as exc:
            # Do not continue draining another person's queue after permission loss.
            if exc.status in (401, 403):
                finish(service.store, job, "blocked", "reviewer_required")
                raise
            state, code = "blocked", exc.code
        except SourceResolutionError as exc:
            state, code = "blocked", exc.code
        except (AnswerLLMError, SiteBudgetError) as exc:
            code = exc.code
            state = "queued" if code in ("missing_api_key", "site_budget_exhausted") else "blocked"
        # Unexpected errors/cancellation deliberately leave the durable lease for
        # bounded recovery; never stringify provider errors or private input.
        if not finish(service.store, job, state, code):
            state, code = "changed", "job_lease_or_source_changed"
        outcomes.append({"id": job["id"], "state": state, "code": code})
        if code in ("missing_api_key", "site_budget_exhausted"):
            break
    return {"collection": collection, "jobs": outcomes}
