"""Owner-private stage storage. Call these synchronous methods off the event loop.

Each operation owns its connections in its calling thread. Manifest writers hold
the control lock before the private lock; no connection crosses an await.
"""

import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException

from ..project_evidence.resolver import fail
from ..project_evidence.store import canonical
from ..research_contracts import (
    SkillArtifact,
    SkillArtifactIndex,
    SkillRunView,
    SkillSseEnvelope,
)
from .material_manifest import MaterialManifestStore, revoke_manifest_records
from .nature_skill_prompts import EXCERPT_BYTES, MATERIAL_BYTES, clip_utf8
from .run_events import REPLAY_SECONDS, append_event, decode_event
from .run_revocation import revoke_runs
from .workflow_specs import workflow


def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else None


@dataclass(frozen=True, slots=True)
class RunIdentity:
    owner: str
    epoch: int
    session_hash: str


@dataclass(frozen=True, slots=True)
class RunLease:
    run_id: str
    token: str
    epoch: int


class ArtifactStore(MaterialManifestStore):
    def identity(self, request, member, *, write=False, stream=False):
        return RunIdentity(*self.authenticate(request, member, write=write, stream=stream))

    @staticmethod
    def run_row(db, identity):
        row = db.execute("SELECT * FROM agent_skill_runs WHERE run_id=?", (identity,)).fetchone()
        if row is None:
            raise fail(404, "not_found")
        return row

    @contextmanager
    def access(self, identity, run_id, *, write=False):
        # Reads may have to persist an immediate privacy purge. Hold both writers
        # in the same order as confirmation, then serialize only after the gate.
        error = None
        with self.control.transaction() as control, self.kb.transaction(identity.owner) as db:
            row = self.run_row(db, run_id)
            try:
                self._authorize(
                    control,
                    identity.owner,
                    identity.epoch,
                    identity.session_hash,
                    row["study_id"],
                    write=write,
                )
                self._session_project(db, row["session_id"], row["study_id"])
            except HTTPException as caught:
                if caught.status_code == 404:
                    revoke_manifest_records(
                        db, [row["manifest_id"]], reason="scope_deleted", now=self.clock()
                    )
                error = caught
            manifest = None
            if error is None and row["state"] != "revoked":
                try:
                    manifest_row = self._row(db, row["manifest_id"])
                    manifest = self._valid(
                        manifest_row, db, control, identity.owner, identity.epoch
                    )
                    if manifest_row["state"] != "confirmed":
                        raise fail(409, "confirmation_required")
                    self._verify_dependencies(db, row, manifest)
                except HTTPException as caught:
                    if caught.status_code != 409:
                        raise
                    revoke_manifest_records(
                        db, [row["manifest_id"]], reason="source_unavailable", now=self.clock()
                    )
                row = self.run_row(db, run_id)
            if error is None:
                try:
                    yield db, control, row, manifest
                except HTTPException as caught:
                    if row["state"] != "revoked":
                        raise
                    # A rejected resume/cancel must not roll back the source
                    # erasure which its permission check just discovered.
                    error = caught
        if error is not None:
            raise error

    def _verify_dependencies(self, db, row, manifest):
        expected = {m.sourceKey for m in manifest.materials if m.selected}
        for kind, identity in [
            ("run", row["run_id"]),
            *[
                ("artifact", r[0])
                for r in db.execute(
                    "SELECT artifact_id FROM agent_skill_artifacts WHERE run_id=? AND state!='revoked'",
                    (row["run_id"],),
                )
            ],
        ]:
            actual = {
                r[0]
                for r in db.execute(
                    "SELECT source_key FROM agent_research_dependencies WHERE target_kind=? AND target_id=?",
                    (kind, identity),
                )
            }
            if actual != expected:
                raise fail(409, "dependencies_changed")
        if db.execute(
            "SELECT 1 FROM agent_skill_artifacts WHERE run_id=? AND state!='revoked' AND retention_class='source_excerpt' "
            "AND readable_until IS NOT NULL AND readable_until<=?",
            (row["run_id"], self.clock()),
        ).fetchone():
            raise fail(409, "source_unavailable")

    def _run_view(self, db, row, manifest):
        checkpoint = json.loads(row["checkpoint_json"])
        return SkillRunView(
            id=row["run_id"],
            projectId=row["study_id"],
            sessionId=row["session_id"],
            manifestId=row["manifest_id"],
            skillKey=row["skill_key"],
            workflowVersion=row["workflow_version"],
            revision=row["revision"],
            state=row["state"],
            phase=row["phase"],
            heartbeatAt=iso(row["heartbeat_at"]),
            completedStages=checkpoint.get("completedStages", []),
            nextStage=checkpoint.get("nextStage"),
            errorCode="source_revoked"
            if row["state"] == "revoked"
            else checkpoint.get("errorCode"),
            artifacts=[
                SkillArtifactIndex(
                    id=r["artifact_id"], revision=r["revision"], kind=r["kind"], state=r["state"]
                )
                for r in db.execute(
                    "SELECT * FROM agent_skill_artifacts WHERE run_id=? ORDER BY kind,revision",
                    (row["run_id"],),
                )
            ],
            receipts=manifest.receipts if manifest else [],
            sourceRedacted=row["state"] == "revoked",
        )

    def get_run(self, identity, run_id):
        with self.access(identity, run_id) as (db, _, row, manifest):
            self._expire_artifacts(db, row)
            return self._run_view(db, self.run_row(db, run_id), manifest)

    def _expire_artifacts(self, db, row):
        if db.execute(
            "SELECT 1 FROM agent_skill_artifacts WHERE run_id=? AND state!='revoked' AND retention_class='source_excerpt' "
            "AND readable_until IS NOT NULL AND readable_until<=?",
            (row["run_id"], self.clock()),
        ).fetchone():
            revoke_runs(db, [row["run_id"]], reason="source_excerpt_expired", now=self.clock())

    def get_artifact(self, identity, run_id, artifact_id):
        with self.access(identity, run_id) as (db, _, row, _):
            self._expire_artifacts(db, row)
            artifact = db.execute(
                "SELECT * FROM agent_skill_artifacts WHERE run_id=? AND artifact_id=?",
                (run_id, artifact_id),
            ).fetchone()
            if artifact is None:
                raise fail(404, "not_found")
            return SkillArtifact.model_validate_json(artifact["body_json"])

    @staticmethod
    def model_call_key(owner, run_id, version, stage_key, attempt):
        return hashlib.sha256(
            json.dumps([owner, run_id, version, stage_key, attempt], separators=(",", ":")).encode()
        ).hexdigest()

    def _quota(self, control, owner, db, *, exclude=None, metered_turn=None):
        meta = control.execute(
            "SELECT * FROM wb_agent_meta WHERE owner_user_id=?", (owner,)
        ).fetchone()
        usage = self.control.get_daily_usage_summary(
            owner, utc_day=datetime.fromtimestamp(self.clock(), timezone.utc).date().isoformat()
        )
        active_runs = {
            row[0]
            for row in db.execute(
                "SELECT run_id FROM agent_skill_runs WHERE state IN ('queued','running')"
            )
        }
        # Exact identities, not a prefix/session heuristic: each live SkillRun
        # and its stage reservation occupy one execution slot together. An
        # ordinary answer or a still-in-flight cancelled run remains separate.
        skill_turns = {
            "nature-skill:"
            + self.model_call_key(
                owner, row["run_id"], row["workflow_version"], row["stage"], row["attempt"]
            )
            for row in db.execute(
                "SELECT a.run_id,a.workflow_version,a.stage,a.attempt FROM agent_skill_stage_attempts a "
                "JOIN agent_skill_runs r ON r.run_id=a.run_id WHERE r.state IN ('queued','running')"
            )
        }
        ledger_turns = {
            row[0]
            for row in control.execute(
                "SELECT turn_id FROM wb_agent_usage_ledger WHERE owner_user_id=? AND state IN ('reserved','running') "
                "AND turn_id!=? AND NOT EXISTS(SELECT 1 FROM wb_runtime_meta WHERE key='agent_execution_finished:'||wb_agent_usage_ledger.turn_id)",
                (owner, metered_turn or ""),
            )
        }
        active = len(active_runs - {exclude}) + len(ledger_turns - skill_turns)
        if (
            meta is None
            or active >= meta["execution_limit"]
            or any(
                (usage[key] > meta[column] if metered_turn else usage[key] >= meta[column])
                for key, column in (
                    ("turns", "daily_turn_limit"),
                    ("tokens", "daily_token_limit"),
                    ("cost_nusd", "daily_cost_nusd_limit"),
                )
            )
        ):
            raise fail(409, "quota_exceeded")

    def create_run(self, identity, session, body):
        try:
            stages = workflow(body.skillKey, body.workflowVersion)
        except ValueError:
            raise fail(422, "unsupported_workflow") from None
        normalized = canonical(body.model_dump(exclude={"requestKey"}) | {"sessionId": session})
        digest = hashlib.sha256(normalized.encode()).hexdigest()
        with self.writer_transaction(
            owner=identity.owner,
            authz_version=identity.epoch,
            auth_session_hash=identity.session_hash,
        ) as writer:
            db, control = writer.db, writer.control
            manifest_row = self._row(db, body.manifestId)
            self._session_project(db, session, manifest_row["study_id"])
            if manifest_row["session_id"] != session:
                raise fail(404, "not_found")
            view = self.verify_manifest_before_consume(
                body.manifestId,
                manifest_row["digest"],
                manifest_row["revision"],
                writer=writer,
                owner=identity.owner,
            )
            if view.manifest.mode != "local_skill":
                raise fail(409, "local_skill_manifest_required")
            prior = db.execute(
                "SELECT * FROM agent_skill_runs WHERE request_key=?", (body.requestKey,)
            ).fetchone()
            if prior:
                if json.loads(prior["checkpoint_json"]).get("requestDigest") != digest:
                    raise fail(409, "request_key_conflict")
                return self._run_view(db, prior, view.manifest), False
            if self._request_key_used(db, body.requestKey):
                raise fail(409, "request_key_conflict")
            self._quota(control, identity.owner, db)
            run_id, now = str(uuid4()), self.clock()
            checkpoint = dict(
                requestDigest=digest,
                completedStages=[],
                nextStage=stages[0].stageKey,
                errorCode=None,
                resumeKeys={},
            )
            db.execute(
                "INSERT INTO agent_skill_runs(run_id,study_id,session_id,manifest_id,skill_key,workflow_version,state,revision,request_key,checkpoint_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,'queued',1,?,?,?,?)",
                (
                    run_id,
                    view.projectId,
                    session,
                    body.manifestId,
                    body.skillKey,
                    body.workflowVersion,
                    body.requestKey,
                    canonical(checkpoint),
                    now,
                    now,
                ),
            )
            self._dependencies(db, view.manifest, "run", run_id, 1)
            return self._run_view(db, self.run_row(db, run_id), view.manifest), True

    @staticmethod
    def _dependencies(db, manifest, kind, identity, revision):
        db.executemany(
            "INSERT OR IGNORE INTO agent_research_dependencies VALUES(?,?,?,?)",
            [(m.sourceKey, kind, identity, revision) for m in manifest.materials if m.selected],
        )

    @staticmethod
    def _request_key_used(db, key):
        return any(
            row["request_key"] == key
            or key in json.loads(row["checkpoint_json"]).get("resumeKeys", {})
            for row in db.execute("SELECT request_key,checkpoint_json FROM agent_skill_runs")
        )

    @staticmethod
    def _unknown(db, run_id):
        return bool(
            db.execute(
                "SELECT 1 FROM agent_skill_stage_attempts WHERE run_id=? AND billing_state='unknown_pending'",
                (run_id,),
            ).fetchone()
        )

    def resume_run(self, identity, run_id, body):
        with self.access(identity, run_id, write=True) as (db, control, row, manifest):
            if row["state"] == "revoked":
                raise fail(409, "source_revoked")
            checkpoint = json.loads(row["checkpoint_json"])
            binding = checkpoint.get("resumeKeys", {}).get(body.requestKey)
            if binding is not None:
                if binding != body.expectedRevision:
                    raise fail(409, "request_key_conflict")
                return self._run_view(db, row, manifest), False
            if self._request_key_used(db, body.requestKey):
                raise fail(409, "request_key_conflict")
            if row["revision"] != body.expectedRevision:
                raise fail(409, "revision_conflict")
            if self._unknown(db, run_id):
                raise fail(409, "billing_reconciliation_required")
            if row["state"] not in {"queued", "partial", "failed", "running"} or not checkpoint.get(
                "nextStage"
            ):
                raise fail(409, "run_not_resumable")
            if row["lease_until"] and row["lease_until"] > self.clock():
                raise fail(409, "run_lease_conflict")
            self._quota(control, identity.owner, db, exclude=run_id)
            checkpoint.setdefault("resumeKeys", {})[body.requestKey] = body.expectedRevision
            checkpoint["errorCode"] = None
            db.execute(
                "UPDATE agent_skill_runs SET state='queued',revision=revision+1,checkpoint_json=?,updated_at=? WHERE run_id=?",
                (canonical(checkpoint), self.clock(), run_id),
            )
            return self._run_view(db, self.run_row(db, run_id), manifest), True

    def cancel_run(self, identity, run_id, body):
        with self.access(identity, run_id, write=True) as (db, _, row, manifest):
            checkpoint = json.loads(row["checkpoint_json"])
            if row["state"] == "cancelled":
                if body.expectedRevision not in {
                    row["revision"],
                    checkpoint.get("cancelExpectedRevision"),
                }:
                    raise fail(409, "revision_conflict")
                return self._run_view(db, row, manifest)
            if row["revision"] != body.expectedRevision:
                raise fail(409, "revision_conflict")
            if row["state"] in {"completed", "revoked"}:
                raise fail(409, "run_not_cancellable")
            checkpoint["errorCode"] = "cancelled"
            checkpoint["cancelExpectedRevision"] = body.expectedRevision
            db.execute(
                "UPDATE agent_skill_runs SET state='cancelled',revision=revision+1,checkpoint_json=?,lease_epoch=lease_epoch+1,lease_token=NULL,lease_until=NULL,updated_at=? WHERE run_id=?",
                (canonical(checkpoint), self.clock(), run_id),
            )
            db.execute(
                "UPDATE agent_skill_stage_attempts SET state='cancelled',billing_state=CASE WHEN billing_state='reserved' THEN 'none' ELSE billing_state END,finished_at=? WHERE run_id=? AND state='running'",
                (self.clock(), run_id),
            )
            append_event(
                db,
                run_id,
                "run.terminal",
                dict(
                    state="cancelled", nextStage=checkpoint.get("nextStage"), errorCode="cancelled"
                ),
                self.clock(),
            )
            return self._run_view(db, self.run_row(db, run_id), manifest)

    def acquire_lease(self, identity, run_id, *, seconds=90):
        with self.access(identity, run_id, write=True) as (db, control, row, _):
            if row["state"] not in {"queued", "running"}:
                raise fail(409, "run_not_queued")
            if row["lease_until"] and row["lease_until"] > self.clock():
                raise fail(409, "run_lease_conflict")
            if self._unknown(db, run_id):
                raise fail(409, "billing_reconciliation_required")
            self._quota(control, identity.owner, db, exclude=run_id)
            token = str(uuid4())
            epoch = row["lease_epoch"] + 1
            db.execute(
                "UPDATE agent_skill_stage_attempts SET state='failed',billing_state=CASE WHEN billing_state='reserved' THEN 'none' ELSE billing_state END,finished_at=? WHERE run_id=? AND state='running'",
                (self.clock(), run_id),
            )
            db.execute(
                "UPDATE agent_skill_runs SET state='running',lease_token=?,lease_epoch=?,lease_until=?,updated_at=? WHERE run_id=?",
                (token, epoch, self.clock() + seconds, self.clock(), run_id),
            )
            return RunLease(run_id, token, epoch)

    def _fence(self, db, lease):
        # All subsequent writes are in this same BEGIN IMMEDIATE transaction.
        # This conditional mutation is the mandatory fencing gate for every path.
        if (
            db.execute(
                "UPDATE agent_skill_runs SET updated_at=? WHERE run_id=? AND lease_epoch=? AND lease_token=? AND lease_until>? AND state='running'",
                (self.clock(), lease.run_id, lease.epoch, lease.token, self.clock()),
            ).rowcount
            != 1
        ):
            raise fail(409, "stale_run_lease")

    @contextmanager
    def fenced(self, identity, lease):
        with self.access(identity, lease.run_id, write=True) as values:
            db, _, row, _ = values
            if row["state"] == "revoked":
                # Commit privacy erasure before rejecting the stale worker.
                yield None
            else:
                self._fence(db, lease)
                yield values

    def record_heartbeat(self, identity, lease, *, seconds=90):
        with self.fenced(identity, lease) as values:
            if values is None:
                return False
            db = values[0]
            db.execute(
                "UPDATE agent_skill_runs SET heartbeat_at=?,lease_until=? WHERE run_id=? AND lease_epoch=? AND lease_token=?",
                (self.clock(), self.clock() + seconds, lease.run_id, lease.epoch, lease.token),
            )
            append_event(
                db, lease.run_id, "run.heartbeat", dict(heartbeatAt=iso(self.clock())), self.clock()
            )
            return True

    def start_stage(self, identity, lease, spec, *, billable=False):
        with self.fenced(identity, lease) as values:
            if values is None:
                return None
            db, _, row, manifest = values
            checkpoint = json.loads(row["checkpoint_json"])
            if checkpoint.get("nextStage") != spec.stageKey:
                raise fail(409, "stage_order_conflict")
            if self._unknown(db, lease.run_id):
                raise fail(409, "billing_reconciliation_required")
            attempt = db.execute(
                "SELECT COALESCE(MAX(attempt),0)+1 FROM agent_skill_stage_attempts WHERE run_id=? AND workflow_version=? AND stage=?",
                (lease.run_id, row["workflow_version"], spec.stageKey),
            ).fetchone()[0]
            if attempt > spec.maxBoundedLoops + 1:
                raise fail(409, "stage_attempt_limit")
            db.execute(
                "INSERT INTO agent_skill_stage_attempts SELECT ?,?,?,?,?,'running',?,0,?,NULL FROM agent_skill_runs WHERE run_id=? AND lease_epoch=? AND lease_token=?",
                (
                    lease.run_id,
                    row["workflow_version"],
                    spec.stageKey,
                    attempt,
                    lease.epoch,
                    "reserved" if billable else "none",
                    self.clock(),
                    lease.run_id,
                    lease.epoch,
                    lease.token,
                ),
            )
            db.execute(
                "UPDATE agent_skill_runs SET phase=?,revision=revision+1 WHERE run_id=? AND lease_epoch=? AND lease_token=?",
                (spec.stageKey, lease.run_id, lease.epoch, lease.token),
            )
            append_event(db, lease.run_id, "run.phase", dict(phase=spec.stageKey), self.clock())
            return attempt, manifest.query

    def mark_sent_unknown(self, identity, lease, spec, attempt):
        with self.fenced(identity, lease) as values:
            if values is None:
                raise fail(409, "source_revoked")
            db, _, row, _ = values
            self._attempt(db, row, lease, spec, attempt)
            db.execute(
                "UPDATE agent_skill_stage_attempts SET billing_state='unknown_pending' WHERE run_id=? AND workflow_version=? AND stage=? AND attempt=? AND lease_epoch=?",
                (lease.run_id, row["workflow_version"], spec.stageKey, attempt, lease.epoch),
            )

    def read_materials(self, identity, lease, spec, *, record_consumption=True):
        """Read only the selected local location; never claim metadata was read text."""
        with self.fenced(identity, lease) as values:
            if values is None:
                return None
            db, _, row, manifest = values
            materials, receipts = [], {r.evidenceId: r for r in manifest.receipts}
            total = 0
            for material in manifest.materials:
                if not material.selected or material.exclusionReason is not None:
                    continue
                receipt = receipts[material.evidenceId]
                if (
                    not material.sourceKey.startswith("local_file:")
                    or not material.locator.locationId
                ):
                    if receipt.status != "consumed":
                        receipt.status, receipt.reason = "excluded", "no_local_text_location"
                    continue
                location = db.execute(
                    "SELECT substr(text,1,?) FROM local_file_locations_read WHERE location_id=? AND file_id=? AND parse_version=?",
                    (
                        200_001 if record_consumption else EXCERPT_BYTES + 1,
                        material.locator.locationId,
                        material.sourceKey[11:],
                        material.pinnedRevision,
                    ),
                ).fetchone()
                text = location[0] if location else ""
                if not isinstance(text, str) or not text.strip():
                    receipt.status, receipt.reason = "excluded", "local_text_empty"
                    continue
                original = text
                if not record_consumption:
                    text = clip_utf8(text, min(EXCERPT_BYTES, MATERIAL_BYTES - total))
                    if not text.strip():
                        continue
                total += len(text) if record_consumption else len(text.encode())
                if total > 200_000:
                    raise fail(422, "material_context_too_large")
                materials.append(
                    dict(
                        evidenceId=material.evidenceId,
                        locationId=material.locator.locationId,
                        page=material.locator.page,
                        parseVersion=material.pinnedRevision,
                        truncated=text != original,
                        text=text,
                    )
                )
                if record_consumption:
                    receipt.status, receipt.reason = "consumed", None
                    receipt.consumerStage = spec.stageKey
                    receipt.consumedDigest = hashlib.sha256(text.encode()).hexdigest()
            manifest.receipts = list(receipts.values())
            old = json.loads(self._row(db, manifest.id)["body_json"])
            old["receipts"] = [r.model_dump() for r in manifest.receipts]
            db.execute(
                "UPDATE agent_material_manifests SET body_json=? WHERE manifest_id=?",
                (canonical(old), manifest.id),
            )
            return materials

    def model_context(self, identity, lease, spec, attempt):
        """Preflight only; admission repeats all fences immediately before HTTP."""
        with self.fenced(identity, lease) as values:
            if values is None:
                raise fail(409, "source_revoked")
            db, control, row, _ = values
            self._attempt(db, row, lease, spec, attempt)
            self._quota(control, identity.owner, db, exclude=lease.run_id)
            return row["session_id"]

    def admit_model_request(self, identity, lease, spec, attempt, call, materials):
        """Grant one HTTP dispatch, then commit truthful injected-excerpt receipts.

        A prepared/sent-unknown control intent already reserves member and site
        budgets. Nothing here sends HTTP or holds a connection across an await.
        """
        with self.fenced(identity, lease) as values:
            if values is None:
                raise fail(409, "source_revoked")
            db, control, row, manifest = values
            self._attempt(db, row, lease, spec, attempt)
            paid = control.execute(
                "SELECT c.state,l.owner_user_id,l.session_id,l.authz_version FROM wb_agent_calls c "
                "JOIN wb_agent_usage_ledger l ON l.turn_id=c.turn_id WHERE c.call_id=? AND c.turn_id=?",
                (call["call_id"], call["turn_id"]),
            ).fetchone()
            if (
                paid is None
                or paid["state"] != "sent_unknown"
                or paid["owner_user_id"] != identity.owner
                or paid["authz_version"] != identity.epoch
                or paid["session_id"] != row["session_id"]
            ):
                raise fail(409, "stage_attempt_conflict")
            self._quota(
                control, identity.owner, db, exclude=lease.run_id, metered_turn=call["turn_id"]
            )
            # Recheck the *reserved* amount against current limits, including a
            # concurrent operator quota reduction. Reuse the production primitive.
            self.ledger.control_call(
                self.control.extend_turn_reservation, call["turn_id"], db=control
            )
            injected = {m["evidenceId"]: m for m in materials}
            eligible = {
                m.evidenceId: m
                for m in manifest.materials
                if m.selected and m.exclusionReason is None
            }
            if set(injected) - set(eligible):
                raise fail(409, "source_unavailable")
            previous_receipts = [r.model_dump() for r in manifest.receipts]
            for receipt in manifest.receipts:
                material, excerpt = (
                    eligible.get(receipt.evidenceId),
                    injected.get(receipt.evidenceId),
                )
                if excerpt is None:
                    if receipt.status != "consumed":
                        receipt.status, receipt.reason = "excluded", "not_in_stage_context"
                        receipt.consumedDigest, receipt.consumerStage = None, None
                    continue
                if (
                    not material.sourceKey.startswith("local_file:")
                    or material.locator.locationId != excerpt["locationId"]
                ):
                    raise fail(409, "source_unavailable")
                current = db.execute(
                    "SELECT substr(text,1,?) FROM local_file_locations_read WHERE location_id=? AND file_id=? AND parse_version=?",
                    (
                        EXCERPT_BYTES + 1,
                        material.locator.locationId,
                        material.sourceKey[11:],
                        material.pinnedRevision,
                    ),
                ).fetchone()
                text = excerpt["text"]
                if (
                    not isinstance(text, str)
                    or not text.strip()
                    or len(text.encode()) > EXCERPT_BYTES
                    or not current
                    or not current[0].startswith(text)
                ):
                    raise fail(409, "source_unavailable")
                receipt.status, receipt.reason = "consumed", None
                receipt.consumerStage = spec.stageKey
                receipt.consumedDigest = hashlib.sha256(text.encode()).hexdigest()
            body = json.loads(self._row(db, manifest.id)["body_json"])
            body["receipts"] = [receipt.model_dump() for receipt in manifest.receipts]
            db.execute(
                "UPDATE agent_material_manifests SET body_json=? WHERE manifest_id=?",
                (canonical(body), manifest.id),
            )
            db.execute(
                "UPDATE agent_skill_stage_attempts SET billing_state='unknown_pending' WHERE run_id=? AND workflow_version=? AND stage=? AND attempt=? AND lease_epoch=?",
                (lease.run_id, row["workflow_version"], spec.stageKey, attempt, lease.epoch),
            )
            return previous_receipts

    def record_model_billing(
        self, identity, lease, spec, attempt, *, cost=None, not_sent=False, previous_receipts=()
    ):
        """A late receipt settles billing even after cancel/revoke; never saves text.

        This trusted path intentionally cannot change a run/artifact or resurrect
        a revoked lease. Missing authoritative usage remains unknown_pending.
        """
        with self.kb.transaction(identity.owner) as db:
            db.execute(
                "UPDATE agent_skill_stage_attempts SET billing_state=?,cost_units=COALESCE(?,cost_units) "
                "WHERE run_id=? AND stage=? AND attempt=? AND lease_epoch=?",
                (
                    "none" if not_sent else "settled" if cost is not None else "unknown_pending",
                    0 if not_sent else cost,
                    lease.run_id,
                    spec.stageKey,
                    attempt,
                    lease.epoch,
                ),
            )
            if not_sent:
                row = db.execute(
                    "SELECT m.manifest_id,m.body_json FROM agent_material_manifests m "
                    "JOIN agent_skill_runs r ON r.manifest_id=m.manifest_id WHERE r.run_id=?",
                    (lease.run_id,),
                ).fetchone()
                if row:
                    body = json.loads(row["body_json"])
                    previous = {r["evidenceId"]: r for r in previous_receipts}
                    for receipt in body.get("receipts", []):
                        if receipt.get("consumerStage") == spec.stageKey:
                            prior = previous.get(receipt["evidenceId"])
                            if prior and prior["status"] == "consumed":
                                receipt.update(prior)
                            else:
                                receipt.update(
                                    status="not_sent",
                                    reason="model_request_not_sent",
                                    consumedDigest=None,
                                    consumerStage=None,
                                )
                    db.execute(
                        "UPDATE agent_material_manifests SET body_json=? WHERE manifest_id=?",
                        (canonical(body), row["manifest_id"]),
                    )

    def finish_stage(self, identity, lease, spec, attempt, result, next_stage):
        with self.fenced(identity, lease) as values:
            if values is None:
                return False
            db, _, row, manifest = values
            billing_state = self._attempt(db, row, lease, spec, attempt)
            if (
                not isinstance(result.markdown, str)
                or not result.markdown.strip()
                or result.kind != spec.requiredOutputKind
                or len(result.markdown) > spec.maxOutputChars
            ):
                raise ValueError("stage_output_invalid")
            if (
                type(result.cost_units) is not int
                or not 0 <= result.cost_units <= 9_223_372_036_854_775_807
            ):
                raise ValueError("stage_cost_invalid")
            revision = db.execute(
                "SELECT COALESCE(MAX(revision),0)+1 FROM agent_skill_artifacts WHERE run_id=? AND kind=?",
                (lease.run_id, result.kind),
            ).fetchone()[0]
            cutoffs = [
                r[0]
                for m in manifest.materials
                for r in db.execute(
                    "SELECT readable_until FROM kb_sources WHERE source_key=? AND readable_until IS NOT NULL",
                    (m.sourceKey,),
                )
            ]
            artifact = SkillArtifact(
                id=str(uuid4()),
                runId=lease.run_id,
                revision=revision,
                schemaVersion=1,
                kind=result.kind,
                markdown=result.markdown,
                evidenceIds=[m.evidenceId for m in manifest.materials],
                judgmentIds=[],
                state="ready" if next_stage is None else "partial",
                readLimitations=["视觉未核查"] if row["skill_key"] == "paper_reading" else [],
                retentionClass="source_excerpt",
                readableUntil=iso(min(cutoffs)) if cutoffs else None,
            )
            db.execute(
                "INSERT INTO agent_skill_artifacts SELECT ?,?,?,?,?,'source_excerpt',?,? FROM agent_skill_runs WHERE run_id=? AND lease_epoch=? AND lease_token=?",
                (
                    artifact.id,
                    lease.run_id,
                    revision,
                    result.kind,
                    artifact.model_dump_json(),
                    min(cutoffs) if cutoffs else None,
                    artifact.state,
                    lease.run_id,
                    lease.epoch,
                    lease.token,
                ),
            )
            self._dependencies(db, manifest, "artifact", artifact.id, revision)
            checkpoint = json.loads(row["checkpoint_json"])
            checkpoint["completedStages"].append(spec.stageKey)
            checkpoint.update(nextStage=next_stage, errorCode=None)
            db.execute(
                "UPDATE agent_skill_stage_attempts SET state='completed',billing_state=?,cost_units=?,finished_at=? WHERE run_id=? AND workflow_version=? AND stage=? AND attempt=? AND lease_epoch=?",
                (
                    "settled" if result.cost_units or billing_state != "none" else "none",
                    result.cost_units,
                    self.clock(),
                    lease.run_id,
                    row["workflow_version"],
                    spec.stageKey,
                    attempt,
                    lease.epoch,
                ),
            )
            db.execute(
                "UPDATE agent_skill_runs SET checkpoint_json=?,revision=revision+1 WHERE run_id=? AND lease_epoch=? AND lease_token=?",
                (canonical(checkpoint), lease.run_id, lease.epoch, lease.token),
            )
            append_event(
                db,
                lease.run_id,
                "artifact.updated",
                dict(artifactId=artifact.id, artifactRevision=revision, state=artifact.state),
                self.clock(),
            )
            if next_stage is None:
                self._terminal(db, lease, "completed", checkpoint)
            return True

    @staticmethod
    def _attempt(db, row, lease, spec, attempt):
        row = db.execute(
            "SELECT billing_state FROM agent_skill_stage_attempts WHERE run_id=? AND workflow_version=? AND stage=? AND attempt=? AND lease_epoch=? AND state='running'",
            (lease.run_id, row["workflow_version"], spec.stageKey, attempt, lease.epoch),
        ).fetchone()
        if row is None:
            raise fail(409, "stage_attempt_conflict")
        return row[0]

    def stop_stage(
        self,
        identity,
        lease,
        spec,
        attempt,
        *,
        state,
        error_code,
        billing_unknown=False,
        known_cost_units=None,
    ):
        with self.fenced(identity, lease) as values:
            if values is None:
                return False
            db, _, row, _ = values
            if attempt is not None:
                self._attempt(db, row, lease, spec, attempt)
                db.execute(
                    "UPDATE agent_skill_stage_attempts SET state=?,billing_state=CASE "
                    "WHEN ? IS NOT NULL THEN CASE WHEN billing_state='none' AND ?=0 THEN 'none' ELSE 'settled' END "
                    "WHEN ? THEN 'unknown_pending' WHEN billing_state='reserved' THEN 'none' ELSE billing_state END,"
                    "cost_units=COALESCE(?,cost_units),finished_at=? WHERE run_id=? AND workflow_version=? AND stage=? AND attempt=? AND lease_epoch=?",
                    (
                        "timed_out" if state == "partial" else "failed",
                        known_cost_units,
                        known_cost_units,
                        billing_unknown,
                        known_cost_units,
                        self.clock(),
                        lease.run_id,
                        row["workflow_version"],
                        spec.stageKey,
                        attempt,
                        lease.epoch,
                    ),
                )
            checkpoint = json.loads(row["checkpoint_json"])
            checkpoint["errorCode"] = error_code
            self._terminal(db, lease, state, checkpoint)
            return True

    def _terminal(self, db, lease, state, checkpoint):
        changed = db.execute(
            "UPDATE agent_skill_runs SET state=?,checkpoint_json=?,revision=revision+1,lease_token=NULL,lease_until=NULL WHERE run_id=? AND lease_epoch=? AND lease_token=?",
            (state, canonical(checkpoint), lease.run_id, lease.epoch, lease.token),
        ).rowcount
        if changed != 1:
            raise fail(409, "stale_run_lease")
        append_event(
            db,
            lease.run_id,
            "run.terminal",
            dict(
                state=state,
                nextStage=checkpoint.get("nextStage"),
                errorCode=checkpoint.get("errorCode"),
            ),
            self.clock(),
        )

    def next_event(self, identity, run_id, after=None):
        """Return one authorized event, detached from its committed transaction."""
        events, terminal = self.events(identity, run_id, after, next_only=True)
        return events[0] if events else None, terminal

    def events(self, identity, run_id, after=None, *, next_only=False):
        with self.access(identity, run_id) as (db, _, row, _):
            self._expire_artifacts(db, row)
            row = self.run_row(db, run_id)
            cutoff = self.clock() - REPLAY_SECONDS
            cursor = after or 0
            if next_only and row["state"] == "revoked":
                # Privacy erasure intentionally removes old sequence entries.
                # Deliver only the latest surviving receipt, never old run data.
                receipt = db.execute(
                    "SELECT * FROM agent_skill_run_events WHERE run_id=? AND seq>? "
                    "AND created_at>? AND event_type='source.revoked' ORDER BY seq DESC LIMIT 1",
                    (run_id, cursor, cutoff),
                ).fetchone()
                return [decode_event(receipt)] if receipt else [], True
            head = db.execute(
                "SELECT seq FROM agent_skill_run_events WHERE run_id=? AND created_at>? "
                "ORDER BY seq LIMIT 1",
                (run_id, cutoff),
            ).fetchone()
            first = head[0] if head else row["event_seq"] + 1
            if (
                after is not None and (cursor > row["event_seq"] or cursor > 0 and head is None)
            ) or cursor < first - 1:
                snapshot = SkillSseEnvelope(
                    schemaVersion=1,
                    runId=run_id,
                    seq=max(1, row["event_seq"]),
                    type="snapshot_required",
                    revision=row["revision"],
                    data=dict(snapshotPath=f"/api/agent/skill-runs/{run_id}"),
                )
                return [snapshot], True
            events = db.execute(
                "SELECT * FROM agent_skill_run_events WHERE run_id=? AND created_at>? "
                "AND seq>? ORDER BY seq LIMIT ?",
                (run_id, cutoff, cursor, 1 if next_only else -1),
            ).fetchall()
            return [decode_event(r) for r in events], row["state"] not in {
                "queued",
                "running",
            }
