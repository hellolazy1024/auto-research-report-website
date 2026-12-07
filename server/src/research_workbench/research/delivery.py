"""Durable website outbox and reconciliation. Contains no research engine code."""

import hashlib
import json
import re
from uuid import UUID, uuid4

from ..engine_protocol import (
    MAX_REQUEST_TTL_SECONDS,
    REQUEST_CLOCK_SKEW_MARGIN_SECONDS,
    request_digest,
)
from .engine_client import HEX, TERMINAL, EngineError, EngineRejected, validate_snapshot
from .errors import ResearchError
from .publication import publish_result
from .schema import JOB_COLUMNS


def _json(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _fingerprint(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _safe_stage(stage):
    allowed = {
        "planning",
        "searching",
        "summarizing",
        "analyzing",
        "synthesizing",
        "supplementing",
        "reviewing",
        "revising",
        "verifying",
        "rendering",
        "processing",
    }
    return (
        stage
        if isinstance(stage, str)
        and (stage in allowed or re.fullmatch(r"supplementing_[1-9][0-9]?", stage))
        else "processing"
    )


class DeliveryStoreMixin:
    def configure_execution(self, generation_config, request_ttl_seconds):
        if generation_config is None:
            self._generation_config = self._request_ttl_seconds = None
            return
        if (
            not isinstance(generation_config, str)
            or not 1 <= len(generation_config) <= 128
            or type(request_ttl_seconds) is not int
            or not 60 <= request_ttl_seconds <= MAX_REQUEST_TTL_SECONDS
        ):
            raise ValueError("Invalid execution configuration")
        self._generation_config, self._request_ttl_seconds = generation_config, request_ttl_seconds

    def _new_delivery(self, conn, job_id, owner, study_id, query, days, now):
        if self._generation_config is None:
            raise ResearchError("not_ready", "生成服务尚未配置，仍可阅读历史研究。", 503)
        # Cap new requests below the engine maximum so small backward clock steps
        # do not reject fresh work. Never recompute persisted deadlines on retries.
        ttl = min(
            self._request_ttl_seconds,
            MAX_REQUEST_TTL_SECONDS - REQUEST_CLOCK_SKEW_MARGIN_SECONDS,
        )
        expires = int(now) + ttl
        digest = request_digest(
            query=query, days=days, generation_config=self._generation_config, expires_at=expires
        )
        conn.execute(
            """INSERT INTO wb_research_deliveries
            (job_id,execution_id,owner_user_id,study_id,request_digest,generation_config,expires_at,created_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (job_id, job_id, owner, study_id, digest, self._generation_config, expires, now),
        )

    def _revoke_delivery(self, conn, fact):
        self._restore_confirmations(conn, fact)
        execution = fact.get("execution")
        if execution is not None:
            if (
                fact["kind"] == "study"
                or not isinstance(execution, dict)
                or set(execution) != {"id", "requestDigest", "generationConfig", "expiresAt"}
                or not isinstance(execution["requestDigest"], str)
                or not HEX.fullmatch(execution["requestDigest"])
                or not isinstance(execution["generationConfig"], str)
                or not 1 <= len(execution["generationConfig"]) <= 128
                or type(execution["expiresAt"]) is not int
                or execution["expiresAt"] <= 0
            ):
                raise ValueError("Invalid execution revocation")
            try:
                if str(UUID(execution["id"])) != execution["id"]:
                    raise ValueError
            except (ValueError, TypeError, AttributeError):
                raise ValueError("Invalid execution revocation") from None
            old = conn.execute(
                "SELECT * FROM wb_research_deliveries WHERE job_id=?", (fact["objectId"],)
            ).fetchone()
            if old and any(
                old[k] != execution[v]
                for k, v in (
                    ("execution_id", "id"),
                    ("request_digest", "requestDigest"),
                    ("generation_config", "generationConfig"),
                    ("expires_at", "expiresAt"),
                )
            ):
                raise ValueError("Execution revocation mismatch")
            if old is None:
                conn.execute(
                    """INSERT INTO wb_research_deliveries
                    (job_id,execution_id,owner_user_id,study_id,request_digest,generation_config,expires_at,
                    created_at,attempted,cancel_requested,finalized) VALUES (?,?,?,?,?,?,?,?,1,1,1)""",
                    (
                        fact["objectId"],
                        execution["id"],
                        fact["ownerUserId"],
                        fact["studyId"],
                        execution["requestDigest"],
                        execution["generationConfig"],
                        execution["expiresAt"],
                        fact["at"],
                    ),
                )
        column = "study_id" if fact["kind"] == "study" else "job_id"
        conn.execute(
            f"""UPDATE wb_research_deliveries SET cancel_requested=1,finalized=1,
            cleaned=CASE WHEN finalized=1 THEN cleaned ELSE 0 END,next_at=0
            WHERE {column}=? AND owner_user_id=?""",
            (fact["objectId"], fact["ownerUserId"]),
        )

    def _restore_confirmations(self, conn, fact):
        confirmations = fact.get("confirmations", [])
        if not isinstance(confirmations, list):
            raise ValueError("Invalid confirmation revocation")
        for key in confirmations:
            if (
                not isinstance(key, dict)
                or set(key) != {"operation", "key_hash", "body_hash", "target_id", "study_id"}
                or key["operation"]
                != (
                    "study"
                    if fact["kind"] == "study"
                    else "conversation"
                    if fact["kind"] == "conversation"
                    else "job"
                )
                or key["target_id"] != fact["objectId"]
                or key["study_id"] != fact["studyId"]
                or any(
                    not isinstance(key[k], str) or not HEX.fullmatch(key[k])
                    for k in ("key_hash", "body_hash")
                )
            ):
                raise ValueError("Invalid confirmation revocation")
            prior = conn.execute(
                "SELECT body_hash,target_id,study_id FROM wb_research_keys "
                "WHERE owner_user_id=? AND operation=? AND key_hash=?",
                (fact["ownerUserId"], key["operation"], key["key_hash"]),
            ).fetchone()
            if prior and tuple(prior) != (key["body_hash"], key["target_id"], key["study_id"]):
                raise ValueError("Confirmation revocation mismatch")
            conn.execute(
                "INSERT OR IGNORE INTO wb_research_keys VALUES (?,?,?,?,?,?)",
                (
                    fact["ownerUserId"],
                    key["operation"],
                    key["key_hash"],
                    key["body_hash"],
                    key["target_id"],
                    key["study_id"],
                ),
            )
        usage = fact.get("accounting")
        if usage is None:
            return
        if (
            not isinstance(usage, dict)
            or set(usage)
            != {
                "job_id",
                "owner_user_id",
                "study_id",
                "day",
                "accepted_at",
                "charged",
                "refunded",
                "outcome",
            }
            or usage["job_id"] != fact["objectId"]
            or usage["owner_user_id"] != fact["ownerUserId"]
            or usage["study_id"] != fact["studyId"]
            or usage["outcome"] not in {"complete", "failed"}
            or type(usage["charged"]) is not int
            or usage["charged"] not in {0, 1}
            or type(usage["refunded"]) is not int
            or usage["refunded"] not in {0, 1}
            or usage["charged"] + usage["refunded"] != 1
            or not isinstance(usage["day"], str)
            or not re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", usage["day"])
            or type(usage["accepted_at"]) not in (int, float)
        ):
            raise ValueError("Invalid accounting revocation")
        prior = conn.execute(
            "SELECT * FROM wb_research_usage WHERE job_id=?", (usage["job_id"],)
        ).fetchone()
        if prior and any(
            prior[k] != usage[k] for k in ("owner_user_id", "study_id", "day", "accepted_at")
        ):
            raise ValueError("Accounting revocation mismatch")
        conn.execute(
            """INSERT INTO wb_research_usage(job_id,owner_user_id,study_id,day,accepted_at,charged,refunded,outcome)
            VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET
            charged=excluded.charged,refunded=excluded.refunded,outcome=excluded.outcome""",
            tuple(
                usage[k]
                for k in (
                    "job_id",
                    "owner_user_id",
                    "study_id",
                    "day",
                    "accepted_at",
                    "charged",
                    "refunded",
                    "outcome",
                )
            ),
        )

    def recover_interrupted(self):
        """Compatibility guard, never a failure/re-execution policy for remote work."""
        with self._connection() as conn:
            if conn.execute(
                """SELECT 1 FROM wb_research_jobs j WHERE status IN ('queued','running')
                AND NOT EXISTS (SELECT 1 FROM wb_research_deliveries d WHERE d.job_id=j.id)"""
            ).fetchone():
                raise ValueError("Legacy active research requires an explicit handoff")
        return 0

    def _lease(self, conn, job_id, token):
        row = conn.execute(
            "SELECT * FROM wb_research_deliveries WHERE job_id=? AND lease_token=? AND lease_until>?",
            (job_id, token, self.clock()),
        ).fetchone()
        return row

    def _delivery_job(self, conn, delivery):
        return conn.execute(
            "SELECT "
            + JOB_COLUMNS
            + """ FROM wb_research_jobs j JOIN wb_research_studies s ON s.id=j.study_id
            AND s.owner_user_id=j.owner_user_id WHERE j.id=? AND j.owner_user_id=? AND j.study_id=?""",
            (delivery["job_id"], delivery["owner_user_id"], delivery["study_id"]),
        ).fetchone()

    def _eligible_delivery(self, conn, delivery):
        try:
            self._member(conn, delivery["owner_user_id"])
            return True
        except ResearchError:
            return False

    def _finish_failure(self, conn, job, code, *, started, finished_at):
        if job is None or job["status"] not in {"queued", "running"}:
            return
        if type(started) is not bool:
            raise ValueError("A failure needs confirmed start information")
        codes = {
            "generation_failed",
            "site_budget_exhausted",
            "interrupted",
            "configuration_changed",
            "execution_expired",
            "cancelled",
            "member_inactive",
            "artifact_unavailable",
        }
        code = code if code in codes else "generation_failed"
        conn.execute(
            """UPDATE wb_research_jobs SET status='failed',stage=NULL,updated_at=?,finished_at=?,
            error_code=?,retryable=? WHERE id=?""",
            (self.clock(), finished_at, code, int(code != "member_inactive"), job["id"]),
        )
        conn.execute(
            """UPDATE wb_research_usage SET outcome='failed',
            charged=CASE WHEN ? THEN charged ELSE 0 END,
            refunded=CASE WHEN ? THEN refunded ELSE 1 END WHERE job_id=?""",
            (started, started, job["id"]),
        )
        conn.execute(
            "UPDATE wb_research_studies SET updated_at=? WHERE id=?",
            (self.clock(), job["study_id"]),
        )
        self._audit(
            conn,
            "system",
            "job.fail",
            job["study_id"],
            job["id"],
            target=job["owner_user_id"],
            system=True,
        )

    def _check_cancel(self, conn, delivery):
        job = self._delivery_job(conn, delivery)
        if job is None or (
            job["status"] not in {"queued", "running"} and not delivery["finalized"]
        ):
            conn.execute(
                "UPDATE wb_research_deliveries SET cancel_requested=1,finalized=1 WHERE job_id=?",
                (delivery["job_id"],),
            )
        elif not delivery["finalized"] and not self._eligible_delivery(conn, delivery):
            conn.execute(
                "UPDATE wb_research_deliveries SET cancel_requested=1 WHERE job_id=?",
                (delivery["job_id"],),
            )
            if not delivery["attempted"]:
                self._finish_failure(
                    conn, job, "member_inactive", started=False, finished_at=self.clock()
                )
                conn.execute(
                    "UPDATE wb_research_deliveries SET finalized=1 WHERE job_id=?",
                    (delivery["job_id"],),
                )
        current = conn.execute(
            "SELECT * FROM wb_research_deliveries WHERE job_id=?", (delivery["job_id"],)
        ).fetchone()
        self._queue_failed_publication_purge(conn, current)

    def claim_delivery(self):
        if self.clock() >= self._next_prune_at:
            self.prune()
        with self._connection(write=True) as conn:
            row = conn.execute(
                """SELECT * FROM wb_research_deliveries WHERE cleaned=0 AND next_at<=?
                AND (sync_error IS NULL OR sync_error!='engine_execution_missing')
                AND (lease_until IS NULL OR lease_until<=?) ORDER BY next_at,created_at,job_id LIMIT 1""",
                (self.clock(), self.clock()),
            ).fetchone()
            if row is None:
                return None
            self._check_cancel(conn, row)
            token = str(uuid4())
            conn.execute(
                "UPDATE wb_research_deliveries SET lease_token=?,lease_until=? WHERE job_id=?",
                (token, self.clock() + self.config.delivery_lease_seconds, row["job_id"]),
            )
            return dict(
                conn.execute(
                    "SELECT * FROM wb_research_deliveries WHERE job_id=?", (row["job_id"],)
                ).fetchone()
            )

    def prepare_delivery(self, job_id, token):
        with self._connection(write=True) as conn:
            row = self._lease(conn, job_id, token)
            if row is None:
                return None
            self._check_cancel(conn, row)
            row = self._lease(conn, job_id, token)
            if row["cancel_requested"]:
                return dict(row), None, "cancel"
            if row["finalized"]:
                return dict(row), None, "ack"
            job = self._delivery_job(conn, row)
            if job is None:
                return None
            digest = request_digest(
                query=job["query"],
                days=job["days"],
                generation_config=row["generation_config"],
                expires_at=row["expires_at"],
            )
            if digest != row["request_digest"]:
                raise EngineError("engine_protocol_error")
            payload = dict(
                protocolVersion=1,
                requestDigest=digest,
                query=job["query"],
                days=job["days"],
                generationConfig=row["generation_config"],
                expiresAt=row["expires_at"],
            )
            return dict(row), payload, "reconcile"

    def mark_submission_attempt(self, job_id, token):
        """Durable immediately before PUT; a lost response must never authorize another PUT."""
        with self._connection(write=True) as conn:
            return bool(
                conn.execute(
                    "UPDATE wb_research_deliveries SET attempted=1 WHERE job_id=? AND lease_token=? "
                    "AND lease_until>? AND attempted=0 AND remote_revision=0 AND finalized=0 AND cancel_requested=0",
                    (job_id, token, self.clock()),
                ).rowcount
            )

    def quarantine_delivery(self, job_id, token):
        with self._connection(write=True) as conn:
            row = self._lease(conn, job_id, token)
            if row is None:
                return
            conn.execute(
                "UPDATE wb_research_deliveries SET sync_error='engine_execution_missing' WHERE job_id=?",
                (job_id,),
            )
            self._audit(
                conn,
                "system",
                "job.reconciliation_quarantine",
                row["study_id"],
                job_id,
                target=row["owner_user_id"],
                system=True,
            )

    def record_snapshot(self, job_id, token, snapshot):
        with self._connection(write=True) as conn:
            delivery = self._lease(conn, job_id, token)
            if delivery is None:
                return False
            validate_snapshot(
                snapshot,
                delivery["execution_id"],
                delivery["request_digest"],
                delivery["generation_config"],
            )
            revision, old_revision = snapshot["revision"], delivery["remote_revision"]
            if revision < old_revision:
                return False
            digest = _fingerprint(snapshot)
            if revision == old_revision:
                if digest != delivery["snapshot_hash"]:
                    raise EngineError("engine_protocol_error")
            else:
                old = json.loads(delivery["snapshot_json"]) if delivery["snapshot_json"] else None
                if delivery["remote_started"] and not snapshot["started"]:
                    raise EngineError("engine_protocol_error")
                if old and (
                    old["status"] in TERMINAL
                    and snapshot["status"] not in {old["status"], "cleared"}
                    or old["status"] == "running"
                    and snapshot["status"] == "queued"
                    or old["status"] == "complete"
                    and snapshot["status"] == "complete"
                    and old["artifacts"] != snapshot["artifacts"]
                ):
                    raise EngineError("engine_protocol_error")
                conn.execute(
                    """UPDATE wb_research_deliveries SET remote_revision=?,remote_state=?,remote_started=?,
                    snapshot_hash=?,snapshot_json=?,sync_error=NULL WHERE job_id=?""",
                    (
                        revision,
                        snapshot["status"],
                        int(snapshot["started"]),
                        digest,
                        _json(snapshot),
                        job_id,
                    ),
                )
            if snapshot["updatedAt"] > self.clock() + self.config.max_clock_skew_seconds:
                raise EngineError("engine_protocol_error")
            job = self._delivery_job(conn, delivery)
            if delivery["finalized"] or job is None:
                return False
            cancelled = (
                bool(delivery["cancel_requested"])
                or snapshot["cancelRequested"]
                or not self._eligible_delivery(conn, delivery)
            )
            if cancelled:
                conn.execute(
                    "UPDATE wb_research_deliveries SET cancel_requested=1 WHERE job_id=?", (job_id,)
                )
            status = snapshot["status"]
            if status in {"failed", "cancelled", "cleared"} or status == "complete" and cancelled:
                code = (
                    "member_inactive"
                    if cancelled
                    else (
                        "artifact_unavailable"
                        if status == "cleared"
                        else snapshot["errorCode"] or "cancelled"
                    )
                )
                self._finish_failure(
                    conn, job, code, started=snapshot["started"], finished_at=snapshot["finishedAt"]
                )
                conn.execute(
                    "UPDATE wb_research_deliveries SET finalized=1 WHERE job_id=?", (job_id,)
                )
                self._queue_failed_publication_purge(conn, {**dict(delivery), "finalized": 1})
                return False
            if revision == old_revision and status != "complete":
                return False
            stages = json.loads(job["stages_json"])
            stage = _safe_stage(snapshot["stage"]) if snapshot["stage"] is not None else None
            if status == "complete":
                stage = "processing"  # engine finished; website is archiving verified bytes
            if stage and len(stages) < 32 and (not stages or stages[-1] != stage):
                stages.append(stage)
            website_status = "running" if status in {"running", "complete"} else "queued"
            conn.execute(
                """UPDATE wb_research_jobs SET status=?,stage=?,stages_json=?,started_at=?,
                updated_at=? WHERE id=?""",
                (
                    website_status,
                    stage,
                    _json(stages),
                    snapshot["startedAt"],
                    max(job["updated_at"], snapshot["updatedAt"]),
                    job_id,
                ),
            )
            conn.execute(
                "UPDATE wb_research_usage SET outcome=? WHERE job_id=?", (website_status, job_id)
            )
            return status == "complete" and not cancelled

    def archive_result(self, job_id, token, snapshot, artifacts):
        return publish_result(self, job_id, token, snapshot, artifacts)

    def record_rejection(self, job_id, token, error):
        if not isinstance(error, EngineRejected):
            raise ValueError("Only an authenticated protocol rejection proves no start")
        with self._connection(write=True) as conn:
            row = self._lease(conn, job_id, token)
            if row is None or row["finalized"]:
                return
            if row["remote_started"]:
                raise EngineError("engine_protocol_error")
            job = self._delivery_job(conn, row)
            self._finish_failure(conn, job, error.code, started=False, finished_at=self.clock())
            # Retain identity; create/cancel the engine tombstone on the next pass.
            conn.execute(
                "UPDATE wb_research_deliveries SET finalized=1,cancel_requested=1 WHERE job_id=?",
                (job_id,),
            )
            self._queue_failed_publication_purge(conn, {**dict(row), "finalized": 1})

    def mark_cleaned(self, job_id, token, snapshot):
        with self._connection(write=True) as conn:
            row = self._lease(conn, job_id, token)
            if row is None or not row["finalized"] or snapshot["status"] != "cleared":
                return
            validate_snapshot(
                snapshot, row["execution_id"], row["request_digest"], row["generation_config"]
            )
            if (
                snapshot["revision"] < row["remote_revision"]
                or row["remote_started"]
                and not snapshot["started"]
            ):
                raise EngineError("engine_protocol_error")
            conn.execute(
                "UPDATE wb_research_deliveries SET cleaned=1,sync_error=NULL WHERE job_id=?",
                (job_id,),
            )

    def release_delivery(self, job_id, token, *, error=None):
        safe = {
            None,
            "engine_unavailable",
            "engine_unconfigured",
            "engine_conflict",
            "engine_protocol_error",
            "engine_artifact_invalid",
            "storage_unavailable",
            "recovery_blocked",
            "engine_execution_missing",
        }
        if error not in safe:
            error = "engine_unavailable"
        with self._connection(write=True) as conn:
            conn.execute(
                """UPDATE wb_research_deliveries SET lease_token=NULL,lease_until=NULL,next_at=?,sync_error=?
                WHERE job_id=? AND lease_token=?""",
                (self.clock() + self.config.reconcile_interval_seconds, error, job_id, token),
            )
