"""Project authorization, idempotent pins and atomic project-local unlinking."""

import base64
import hashlib
import json
import re
from typing import Annotated
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field, model_validator

from ..research.errors import ResearchError
from ..research_contracts import (
    Conditions,
    EvidenceLocator,
    Id,
    PaperIdentity,
    ProjectEvidenceItem,
    StrictContract,
    normalize_pr_key,
    parse_arxiv_id,
)
from .resolver import fail


class AddEvidence(StrictContract):
    sourceKey: Id
    pinnedRevision: Id
    locator: EvidenceLocator
    kind: ProjectEvidenceItem.model_fields["kind"].annotation | None = None
    paperIdentity: PaperIdentity | None = None
    readDepth: ProjectEvidenceItem.model_fields["readDepth"].annotation = "metadata"
    evidenceLevel: Annotated[str, Field(min_length=1, max_length=2000)] | None = None
    conditions: Conditions = Field(default_factory=Conditions)
    limitations: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=2000)]], Field(max_length=32)
    ] = Field(default_factory=list)

    @model_validator(mode="after")
    def normalize_identity_key(self):
        if len(self.model_dump_json().encode("utf-8")) > 16_384:
            raise ValueError("evidence metadata exceeds 16 KiB")
        # All accepted arXiv spellings share a source row; revisions stay independent.
        try:
            arxiv_id, version = parse_arxiv_id(self.sourceKey)
        except ValueError:
            if self.sourceKey.lower().startswith("arxiv:"):
                raise ValueError("invalid arXiv identity") from None
            return self
        if version is not None and self.pinnedRevision != f"v{version}":
            raise fail(409, "version_conflict")
        self.sourceKey = f"arxiv:{arxiv_id}"
        return self


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class ProjectEvidenceStore:
    def __init__(self, runtime_router, research_store, resolver, *, clock):
        self.authenticate = runtime_router.authenticate
        self.ledger = runtime_router.service.ledger
        self.control = runtime_router.service.control_store
        self.kb = runtime_router.service.kb_store
        self.research = research_store
        self.resolver = resolver
        self.clock = clock

    def _context(self, request, member, project, *, write=False):
        # The owner always comes from the real session, never the body/query.
        owner, epoch, session_hash = self.authenticate(request, member, write=write)
        with self.control.connection() as control:
            self._authorize(control, owner, epoch, session_hash, project, write=write)
        return owner, epoch, session_hash

    def _authorize(self, control, owner, epoch, session_hash, project, *, write=False):
        self.ledger.authorize(owner, epoch, write=write, auth_session_hash=session_hash, db=control)
        try:
            self.research._study(control, owner, project)
        except ResearchError:
            raise fail(404, "not_found") from None
        if control.execute(
            "SELECT 1 FROM wb_research_tombstones WHERE kind='study' AND object_id=?",
            (project,),
        ).fetchone():
            raise fail(404, "not_found")

    def add(self, request, member, project, body: AddEvidence):
        owner, epoch, session_hash = self._context(request, member, project, write=True)
        with self.kb.transaction(owner) as db, self.control.connection() as control:
            self._authorize(control, owner, epoch, session_hash, project, write=True)
            projection = self.resolver.resolve(
                owner, project, db, control, body.sourceKey, body.pinnedRevision, body.locator
            )
            if body.kind is not None and body.kind != projection.kind:
                raise fail(422, "source_kind_mismatch")
            if body.paperIdentity is not None and body.paperIdentity != projection.identity:
                raise fail(422, "source_identity_mismatch")
            if projection.kind == "arxiv" and body.readDepth != "metadata":
                # Offline identity resolution is not evidence of reading the paper.
                raise fail(422, "read_depth_unverified")
            locator_key = hashlib.sha256(
                canonical(projection.locator.model_dump()).encode()
            ).hexdigest()
            previous = db.execute(
                "SELECT * FROM agent_project_evidence WHERE study_id=? AND source_key=? "
                "AND pinned_revision=? AND locator_key=?",
                (project, body.sourceKey, body.pinnedRevision, locator_key),
            ).fetchone()
            if previous:
                item = ProjectEvidenceItem.model_validate_json(previous["projection_json"])
            else:
                # A lightweight identity row satisfies the shared FK; no text is copied.
                if not db.execute(
                    "SELECT 1 FROM kb_sources WHERE source_key=?", (body.sourceKey,)
                ).fetchone():
                    self.kb.upsert_kb_source(
                        owner,
                        source_key=body.sourceKey,
                        source_id=projection.source_id,
                        source_type=projection.source_type,
                        source_version=body.pinnedRevision,
                        now=self.clock(),
                    )
                item = ProjectEvidenceItem(
                    id=str(uuid4()),
                    projectId=project,
                    sourceKey=body.sourceKey,
                    pinnedRevision=body.pinnedRevision,
                    kind=projection.kind,
                    paperIdentity=projection.identity,
                    locator=projection.locator,
                    readDepth=body.readDepth,
                    evidenceLevel=body.evidenceLevel,
                    conditions=body.conditions,
                    limitations=list(dict.fromkeys([*projection.limitations, *body.limitations])),
                    revision=1,
                )
                db.execute(
                    "INSERT INTO agent_project_evidence VALUES(?,?,?,?,?,?,?,?)",
                    (
                        item.id,
                        project,
                        item.sourceKey,
                        item.pinnedRevision,
                        locator_key,
                        item.model_dump_json(),
                        item.revision,
                        self.clock(),
                    ),
                )
                self.kb._bump(db)
            # Recheck immediately before returning, including an idempotent response.
            self.resolver.resolve(
                owner, project, db, control, item.sourceKey, item.pinnedRevision, item.locator
            )
            self._authorize(control, owner, epoch, session_hash, project, write=True)
            return item

    def list(
        self,
        request,
        member,
        project,
        *,
        cursor=None,
        limit=50,
        kind=None,
        arxivId=None,
        prKey=None,
    ):
        owner, epoch, session_hash = self._context(request, member, project)
        try:
            if arxivId is not None:
                arxivId, version = parse_arxiv_id(arxivId)
            else:
                version = None
            prKey = normalize_pr_key(prKey) if prKey is not None else None
        except ValueError:
            raise fail(422, "invalid_filter") from None
        filters = hashlib.sha256(
            canonical([owner, project, kind, arxivId, version, prKey]).encode()
        ).hexdigest()
        after = ""
        if cursor is not None:
            try:
                value = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
                if (
                    not isinstance(value, list)
                    or len(value) != 2
                    or value[0] != filters
                    or not isinstance(value[1], str)
                    or not re.fullmatch(r"[a-f0-9-]{36}", value[1])
                ):
                    raise ValueError
                after = value[1]
            except (ValueError, TypeError, UnicodeError):
                raise fail(422, "invalid_cursor") from None
        items = []
        with self.kb.connection(owner) as db, self.control.connection() as control:
            self._authorize(control, owner, epoch, session_hash, project)
            # Keyset scanning continues past hidden sources; no stale row consumes a page slot.
            while len(items) <= limit:
                rows = db.execute(
                    "SELECT * FROM agent_project_evidence WHERE study_id=? AND evidence_id>? "
                    "ORDER BY evidence_id LIMIT 100",
                    (project, after),
                ).fetchall()
                if not rows:
                    break
                for row in rows:
                    after = row["evidence_id"]
                    try:
                        item = ProjectEvidenceItem.model_validate_json(row["projection_json"])
                        self.resolver.resolve(
                            owner,
                            project,
                            db,
                            control,
                            item.sourceKey,
                            item.pinnedRevision,
                            item.locator,
                        )
                    except ResearchError:
                        continue
                    except HTTPException as exc:
                        if exc.status_code in {404, 409}:
                            continue
                        raise
                    identity = item.paperIdentity
                    if (
                        kind is not None
                        and item.kind != kind
                        or arxivId is not None
                        and identity.arxivId != arxivId
                        or version is not None
                        and identity.version != version
                        or prKey is not None
                        and identity.prKey != prKey
                    ):
                        continue
                    items.append(item)
                    if len(items) > limit:
                        break
                if len(rows) < 100 or len(items) > limit:
                    break
            self._authorize(control, owner, epoch, session_hash, project)
        next_cursor = (
            base64.urlsafe_b64encode(canonical([filters, items[limit - 1].id]).encode()).decode()
            if len(items) > limit
            else None
        )
        return {"items": items[:limit], "nextCursor": next_cursor}

    def remove(self, request, member, project, evidence_id, revision):
        owner, epoch, session_hash = self._context(request, member, project, write=True)
        with self.kb.transaction(owner) as db, self.control.connection() as control:
            self._authorize(control, owner, epoch, session_hash, project, write=True)
            row = db.execute(
                "SELECT * FROM agent_project_evidence WHERE evidence_id=? AND study_id=?",
                (evidence_id, project),
            ).fetchone()
            if row is None:
                raise fail(404, "not_found")
            if revision != row["revision"]:
                raise fail(409, "version_conflict")
            self._unlink_dependencies(db, project, row, now=self.clock())
            db.execute("DELETE FROM agent_project_evidence WHERE evidence_id=?", (evidence_id,))
            self.kb._bump(db)
            self._authorize(control, owner, epoch, session_hash, project, write=True)

    @staticmethod
    def _unlink_dependencies(db, project, pin, *, now):
        """Invalidate project-local consumers without a scientific retraction.

        Unlink is not a privacy purge. Revoke project-local consumers and detach only
        this source's dependency edges, leaving the public source and other pins live.
        """
        evidence_id, source = pin["evidence_id"], pin["source_key"]
        affected = {}
        manifest_ids = []
        revoked_runs = set()
        other_pins = {
            row[0]
            for row in db.execute(
                "SELECT evidence_id FROM agent_project_evidence WHERE study_id=? AND source_key=? AND evidence_id!=?",
                (project, source, evidence_id),
            )
        }
        from ..project_judgments.revocation import unlink_evidence

        unlink_evidence(db, project, evidence_id)
        for row in db.execute(
            "SELECT * FROM agent_material_manifests WHERE study_id=?", (project,)
        ).fetchall():
            body = json.loads(row["body_json"])
            if not any(
                value.get("evidenceId") == evidence_id for value in body.get("materials", [])
            ):
                continue
            manifest_ids.append(row["manifest_id"])
            remaining = {
                value["evidenceId"]
                for value in body["materials"]
                if value.get("evidenceId") != evidence_id
            }
            affected[("manifest", row["manifest_id"], row["revision"])] = remaining
            for run in db.execute(
                "SELECT * FROM agent_skill_runs WHERE manifest_id=? AND study_id=?",
                (row["manifest_id"], project),
            ).fetchall():
                db.execute(
                    "UPDATE agent_skill_runs SET state='revoked',revision=revision+1,updated_at=? WHERE run_id=?",
                    (now, run["run_id"]),
                )
                db.execute(
                    "UPDATE agent_research_dependencies SET target_revision=? WHERE target_kind='run' AND target_id=? AND target_revision=?",
                    (run["revision"] + 1, run["run_id"], run["revision"]),
                )
                affected[("run", run["run_id"], run["revision"] + 1)] = remaining
                revoked_runs.add(run["run_id"])
        from ..agent_skills.material_manifest import revoke_manifest_records

        revoke_manifest_records(
            db, manifest_ids, reason="evidence_unlinked", excluded_evidence_ids={evidence_id}
        )
        for artifact in db.execute(
            "SELECT a.* FROM agent_skill_artifacts a JOIN agent_skill_runs r ON r.run_id=a.run_id WHERE r.study_id=?",
            (project,),
        ).fetchall():
            body = json.loads(artifact["body_json"])
            if artifact["run_id"] not in revoked_runs and evidence_id not in body.get(
                "evidenceIds", []
            ):
                continue
            body["state"] = "revoked"
            body["evidenceIds"] = [v for v in body.get("evidenceIds", []) if v != evidence_id]
            db.execute(
                "UPDATE agent_skill_artifacts SET state='revoked',body_json=? WHERE artifact_id=?",
                (canonical(body), artifact["artifact_id"]),
            )
            affected[("artifact", artifact["artifact_id"], artifact["revision"])] = set(
                body["evidenceIds"]
            )
        for (target_kind, target_id, target_revision), remaining in affected.items():
            if remaining & other_pins:
                # Another locator/version of this same source still backs the consumer.
                continue
            db.execute(
                "DELETE FROM agent_research_dependencies WHERE source_key=? AND target_kind=? AND target_id=? AND target_revision=?",
                (source, target_kind, target_id, target_revision),
            )
