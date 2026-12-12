"""Versioned scientific records; every projection rechecks live source permissions."""

import base64
import hashlib
import json
import re
from uuid import uuid4

from fastapi import HTTPException

from ..agent_storage.memory_records import meta_readable
from ..agent_storage.user_kb_store import SourceArchivedError, SourceDeletedError
from ..local_files.policy import allowed
from ..project_evidence.resolver import fail
from ..project_evidence.store import ProjectEvidenceStore, canonical
from ..research.errors import ResearchError
from ..research_contracts import (
    CONDITION_FIELDS,
    FalsifiableJudgmentCard,
    JudgmentEvidenceRelation,
    MechanismMatrixEntry,
    ProjectEvidenceItem,
    WriteJudgment,
    validate_ready_judgment,
)
from .revocation import erase_judgment


class ProjectJudgmentsStore(ProjectEvidenceStore):
    def _evidence(self, owner, project, db, control, identity):
        row = db.execute(
            "SELECT * FROM agent_project_evidence WHERE study_id=? AND evidence_id=?",
            (project, identity),
        ).fetchone()
        if row is None:
            raise fail(404, "not_found")
        item = ProjectEvidenceItem.model_validate_json(row["projection_json"])
        self.resolver.resolve(
            owner, project, db, control, item.sourceKey, item.pinnedRevision, item.locator
        )
        return item, row["locator_key"]

    def _visible(self, owner, project, db, control, card):
        try:
            # A new revision can retain prose from an older citation even after
            # its evidence ID is removed. Recheck the complete scientific lineage
            # before cleanup has had a chance to erase the dependent records.
            ancestors = db.execute(
                "SELECT body_json FROM agent_research_judgments WHERE study_id=? "
                "AND judgment_id=? AND revision<=? ORDER BY revision",
                (project, card.id, card.revision),
            ).fetchall()
            visible = None
            for row in ancestors:
                ancestor = FalsifiableJudgmentCard.model_validate_json(row[0])
                self._check_visible(owner, project, db, control, ancestor)
                if ancestor.revision == card.revision:
                    visible = ancestor
            if visible is None:
                raise fail(404, "not_found")
            self.kb._deny_revoked(db, "judgment", card.id)
            return visible
        except (SourceDeletedError, SourceArchivedError, ResearchError, ValueError):
            raise fail(404, "not_found") from None

    def _check_visible(self, owner, project, db, control, card):
        # Check all original dependencies, including sources whose pin was unlinked.
        # Missing pins never sever privacy provenance.
        for item in card.unlinkedEvidence:
            self.resolver.resolve(
                owner, project, db, control, item.sourceKey, item.pinnedRevision, item.locator
            )
        for row in db.execute(
            "SELECT source_key FROM agent_research_dependencies WHERE target_kind='judgment' "
            "AND target_id=? AND target_revision=?",
            (card.id, card.revision),
        ):
            source, _ = self.kb._source(db, row[0], self.clock(), excerpt=True)
            if source["source_type"] == "local_file" and not allowed(
                db, source["source_id"], study_id=project, control=control, owner=owner
            ):
                raise fail(404, "not_found")
            if source["source_type"] == "report":
                report = self.research._report(control, source["source_id"])
                if (
                    report["owner_user_id"] != owner
                    or report["archive_state"] != "online"
                    or report["content_state"] != "ready"
                    or report["user_readable_until"] <= self.clock()
                ):
                    raise fail(404, "not_found")
                self.research._study(control, owner, report["study_id"])
        ids = set(card.supportingEvidenceIds + card.counterEvidenceIds)
        if card.experiment:
            ids.update(card.experiment.executionEvidenceIds)
        ids.update(
            row[0]
            for row in db.execute(
                "SELECT evidence_id FROM agent_mechanism_entries WHERE judgment_id=? "
                "AND judgment_revision=?",
                (card.id, card.revision),
            )
        )
        for identity in ids:
            if identity not in {item.id for item in card.unlinkedEvidence}:
                self._evidence(owner, project, db, control, identity)
        return card

    @staticmethod
    def _head(db, project, identity):
        row = db.execute(
            "SELECT * FROM agent_research_judgments WHERE study_id=? AND judgment_id=? "
            "ORDER BY revision DESC LIMIT 1",
            (project, identity),
        ).fetchone()
        if row is None:
            raise fail(404, "not_found")
        return FalsifiableJudgmentCard.model_validate_json(row["body_json"])

    def _prepare(self, owner, project, db, control, body, identity, revision, previous):
        if body.lifecycle == "superseded":
            raise fail(422, "invalid_lifecycle")
        relations = {item.evidenceId: item for item in body.mechanismEntries}
        if len(relations) != len(body.mechanismEntries):
            raise fail(422, "duplicate_evidence")
        if previous and "mechanismEntries" not in body.model_fields_set:
            for row in db.execute(
                "SELECT body_json FROM agent_mechanism_entries WHERE judgment_id=? AND judgment_revision=? AND relation='unknown'",
                (previous.id, previous.revision),
            ):
                entry = MechanismMatrixEntry.model_validate_json(row[0])
                if entry.evidenceId not in body.supportingEvidenceIds + body.counterEvidenceIds:
                    relations[entry.evidenceId] = JudgmentEvidenceRelation(
                        evidenceId=entry.evidenceId,
                        relation="unknown",
                        unknownReason=entry.unknownReason,
                    )
        supports, counters = set(body.supportingEvidenceIds), set(body.counterEvidenceIds)
        if supports & counters or any(
            (key in supports and value.relation != "supports")
            or (key in counters and value.relation != "refutes")
            or (value.relation == "supports" and key not in supports)
            or (value.relation == "refutes" and key not in counters)
            for key, value in relations.items()
        ):
            raise fail(422, "evidence_relation_conflict")
        ids = supports | counters | set(relations)
        if body.experiment:
            ids.update(body.experiment.executionEvidenceIds)
        invalidated = {item.id for item in previous.unlinkedEvidence} if previous else set()
        if len(ids | invalidated) > 1000:
            raise fail(422, "too_many_evidence_dependencies")
        evidence = {
            key: self._evidence(owner, project, db, control, key) for key in ids - invalidated
        }
        content = body.model_dump(
            exclude={"mechanismEntries", "confirmed", "memoryId", "expectedRevision"}
        )
        card = FalsifiableJudgmentCard(
            **content,
            id=identity,
            projectId=project,
            revision=revision,
            supersedesRevision=previous.revision if previous else None,
            memoryId=body.memoryId,
            noteId=None,
        )
        if (
            body.readiness == "ready"
            or body.confirmed
            or body.epistemicStatus == "supported_in_scope"
        ):
            errors = validate_ready_judgment(card, [value[0] for value in evidence.values()])
            if errors:
                raise HTTPException(
                    422, {"code": "judgment_validation", "errors": [e.model_dump() for e in errors]}
                )
        if body.memoryId is not None:
            # Linking is optional and explicit, never automatic creation or global promotion.
            if (
                previous is None
                or not body.confirmed
                or body.readiness != "ready"
                or body.lifecycle != "active"
            ):
                raise fail(422, "memory_confirmation_required")
            memory = db.execute(
                "SELECT m.* FROM agent_memories m JOIN agent_memory_meta x USING(memory_id) "
                "WHERE m.memory_id=? AND m.state='committed' AND m.deleted_at IS NULL "
                "AND x.scope='study' AND x.study_id=?",
                (body.memoryId, project),
            ).fetchone()
            if memory is None:
                raise fail(404, "not_found")
            try:
                readable = meta_readable(db, body.memoryId, study_id=project)
            except (ValueError, KeyError, TypeError, AttributeError):
                readable = False
            if not readable:
                raise fail(404, "not_found")
            source_keys = {value[0].sourceKey for value in evidence.values()}
            memory_refs = set(json.loads(memory["source_refs_json"]))
            if not memory_refs or not memory_refs <= source_keys:
                raise fail(422, "memory_source_policy")
            for key in memory_refs:
                self.kb._source(db, key, self.clock(), excerpt=True)
        entries = []
        for key in sorted(supports | counters | set(relations)):
            if key in invalidated:
                continue
            item, locator_key = evidence[key]
            mismatch = [
                name
                for name in CONDITION_FIELDS
                if getattr(card.conditions, name) is None
                or getattr(item.conditions, name) is None
                or getattr(card.conditions, name) != getattr(item.conditions, name)
            ]
            if card.conditions.unknownFields or item.conditions.unknownFields:
                mismatch.append("unknownFields")
            relation = (
                relations[key].relation
                if key in relations
                else "supports"
                if key in supports
                else "refutes"
            )
            entries.append(
                MechanismMatrixEntry(
                    judgmentId=identity,
                    judgmentRevision=revision,
                    evidenceId=key,
                    mechanismKey=card.mechanismKey,
                    relation=relation,
                    locatorKey=locator_key,
                    unknownReason=relations[key].unknownReason if key in relations else None,
                    comparable=not mismatch,
                    conditionMismatch=mismatch,
                    conditions=card.conditions,
                    evidenceConditions=item.conditions,
                    judgmentLifecycle=card.lifecycle,
                    epistemicStatus=card.epistemicStatus,
                    needsReview=card.needsReview,
                )
            )
        return card, evidence, entries

    def save(self, request, member, project, body: WriteJudgment, identity=None, expected=None):
        owner, epoch, session_hash = self._context(request, member, project, write=True)
        with self.kb.transaction(owner) as db, self.control.connection() as control:
            self._authorize(control, owner, epoch, session_hash, project, write=True)
            previous = self._head(db, project, identity) if identity else None
            if previous is not None:
                if expected != previous.revision or (
                    body.expectedRevision is not None and body.expectedRevision != expected
                ):
                    raise fail(409, "version_conflict")
                self._visible(owner, project, db, control, previous)
            elif body.expectedRevision is not None:
                raise fail(422, "invalid_revision")
            identity = identity or str(uuid4())
            card, evidence, entries = self._prepare(
                owner,
                project,
                db,
                control,
                body,
                identity,
                previous.revision + 1 if previous else 1,
                previous,
            )
            if previous and previous.lifecycle == "active":
                previous.lifecycle = "superseded"
                db.execute(
                    "UPDATE agent_research_judgments SET lifecycle='superseded',body_json=? "
                    "WHERE judgment_id=? AND revision=?",
                    (previous.model_dump_json(), identity, previous.revision),
                )
            db.execute(
                "INSERT INTO agent_research_judgments VALUES(?,?,?,?,?,?)",
                (
                    identity,
                    card.revision,
                    project,
                    card.memoryId,
                    card.model_dump_json(),
                    card.lifecycle,
                ),
            )
            for entry in entries:
                db.execute(
                    "INSERT INTO agent_mechanism_entries VALUES(?,?,?,?,?)",
                    (
                        identity,
                        card.revision,
                        entry.evidenceId,
                        entry.relation,
                        entry.model_dump_json(),
                    ),
                )
            sources = {item.sourceKey for item, _ in evidence.values()}
            # Carry invalidated/unlinked provenance forward until an explicit revision
            # replaces its contents. It must remain subject to future privacy erasure.
            if previous and previous.needsReview:
                sources.update(
                    row[0]
                    for row in db.execute(
                        "SELECT source_key FROM agent_research_dependencies WHERE target_kind='judgment' "
                        "AND target_id=? AND target_revision=?",
                        (identity, previous.revision),
                    )
                )
                card.needsReview = True
                card.dependencyIssues = previous.dependencyIssues
                card.unlinkedEvidence = previous.unlinkedEvidence
                card.unlinkedRelations = previous.unlinkedRelations
                db.execute(
                    "UPDATE agent_research_judgments SET body_json=? WHERE judgment_id=? AND revision=?",
                    (card.model_dump_json(), identity, card.revision),
                )
            for key in sources:
                db.execute(
                    "INSERT INTO agent_research_dependencies VALUES(?,'judgment',?,?)",
                    (key, identity, card.revision),
                )
            self._visible(owner, project, db, control, card)
            self._authorize(control, owner, epoch, session_hash, project, write=True)
            self.kb._bump(db)
            return card

    def list(
        self,
        request,
        member,
        project,
        *,
        cursor=None,
        limit=50,
        mechanismKey=None,
        lifecycle=None,
        epistemicStatus=None,
        includeHistory=False,
    ):
        owner, epoch, session_hash = self._context(request, member, project)
        filters = hashlib.sha256(
            canonical(
                [owner, project, mechanismKey, lifecycle, epistemicStatus, includeHistory]
            ).encode()
        ).hexdigest()
        after = ("", 0)
        if cursor:
            try:
                value = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
                if (
                    not isinstance(value, list)
                    or len(value) != 3
                    or value[0] != filters
                    or not isinstance(value[1], str)
                    or not re.fullmatch(r"[a-f0-9-]{36}", value[1])
                    or type(value[2]) is not int
                    or value[2] < 1
                ):
                    raise ValueError
                after = (value[1], value[2])
            except (ValueError, TypeError, UnicodeError):
                raise fail(422, "invalid_cursor") from None
        items = []
        with self.kb.connection(owner) as db, self.control.connection() as control:
            self._authorize(control, owner, epoch, session_hash, project)
            while len(items) <= limit:
                rows = db.execute(
                    "SELECT j.* FROM agent_research_judgments j WHERE study_id=? "
                    "AND (judgment_id,revision)>(?,?) "
                    + (
                        ""
                        if includeHistory
                        else "AND revision=(SELECT max(h.revision) FROM agent_research_judgments h WHERE h.judgment_id=j.judgment_id) "
                    )
                    + "ORDER BY judgment_id,revision LIMIT 100",
                    (project, *after),
                ).fetchall()
                if not rows:
                    break
                for row in rows:
                    after = (row["judgment_id"], row["revision"])
                    card = FalsifiableJudgmentCard.model_validate_json(row["body_json"])
                    if (
                        mechanismKey is not None
                        and card.mechanismKey != mechanismKey
                        or lifecycle is not None
                        and card.lifecycle != lifecycle
                        or epistemicStatus is not None
                        and card.epistemicStatus != epistemicStatus
                    ):
                        continue
                    try:
                        items.append(self._visible(owner, project, db, control, card))
                    except (SourceDeletedError, SourceArchivedError, ResearchError, ValueError):
                        continue
                    except HTTPException as exc:
                        if exc.status_code in {404, 409, 422}:
                            continue
                        raise
                    if len(items) > limit:
                        break
                if len(rows) < 100:
                    break
            # Revalidate at the return boundary, never rely on cached projection JSON.
            visible = []
            for card in items[:limit]:
                try:
                    visible.append(self._visible(owner, project, db, control, card))
                except (
                    HTTPException,
                    SourceDeletedError,
                    SourceArchivedError,
                    ResearchError,
                    ValueError,
                ):
                    continue
            self._authorize(control, owner, epoch, session_hash, project)
        next_cursor = (
            base64.urlsafe_b64encode(
                canonical([filters, items[limit - 1].id, items[limit - 1].revision]).encode()
            ).decode()
            if len(items) > limit
            else None
        )
        return {"items": visible, "nextCursor": next_cursor}

    def matrix(
        self, request, member, project, *, mechanismKey=None, includeHistory=False, **conditions
    ):
        # The matrix is the same live, current judgment projection; never an aggregate
        # that could silently merge incompatible experimental conditions.
        page = self.list(
            request,
            member,
            project,
            mechanismKey=mechanismKey,
            includeHistory=includeHistory,
            limit=100,
        )
        cards = list(page["items"])
        while page["nextCursor"]:
            page = self.list(
                request,
                member,
                project,
                mechanismKey=mechanismKey,
                includeHistory=includeHistory,
                limit=100,
                cursor=page["nextCursor"],
            )
            cards.extend(page["items"])
        owner, epoch, session_hash = self._context(request, member, project)
        items = []
        with self.kb.connection(owner) as db, self.control.connection() as control:
            for card in cards:
                if any(getattr(card.conditions, key) != value for key, value in conditions.items()):
                    continue
                try:
                    self._visible(owner, project, db, control, card)
                except (
                    HTTPException,
                    SourceDeletedError,
                    SourceArchivedError,
                    ResearchError,
                    ValueError,
                ):
                    continue
                for row in db.execute(
                    "SELECT body_json FROM agent_mechanism_entries WHERE judgment_id=? AND judgment_revision=? ORDER BY evidence_id",
                    (card.id, card.revision),
                ):
                    stored = MechanismMatrixEntry.model_validate_json(row[0])
                    evidence, _ = self._evidence(owner, project, db, control, stored.evidenceId)
                    mismatch = [
                        name
                        for name in CONDITION_FIELDS
                        if getattr(card.conditions, name) is None
                        or getattr(evidence.conditions, name) is None
                        or getattr(card.conditions, name) != getattr(evidence.conditions, name)
                    ]
                    if card.conditions.unknownFields or evidence.conditions.unknownFields:
                        mismatch.append("unknownFields")
                    items.append(
                        stored.model_copy(
                            update={
                                "conditions": card.conditions,
                                "evidenceConditions": evidence.conditions,
                                "comparable": not mismatch,
                                "conditionMismatch": mismatch,
                                "judgmentLifecycle": card.lifecycle,
                                "epistemicStatus": card.epistemicStatus,
                                "needsReview": card.needsReview,
                            }
                        )
                    )
            self._authorize(control, owner, epoch, session_hash, project)
        return {"items": items}

    def remove(self, request, member, project, identity, expected=None):
        owner, epoch, session_hash = self._context(request, member, project, write=True)
        with self.kb.transaction(owner) as db, self.control.connection() as control:
            self._authorize(control, owner, epoch, session_hash, project, write=True)
            card = self._head(db, project, identity)
            if expected is not None and expected != card.revision:
                raise fail(409, "version_conflict")
            # Deletion remains possible after a source becomes unreadable.
            self.kb._record_revocation(owner, "judgment", identity)
            erase_judgment(self.kb, db, owner, identity, self.clock())
            self._authorize(control, owner, epoch, session_hash, project, write=True)
            self.kb._bump(db, generation=True)
