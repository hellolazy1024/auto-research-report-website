"""Offline material confirmation and transaction-scoped consumption gates.

No source prose is copied. Call the two confirmation primitives with the active
capability from writer_transaction, alongside the future tool/run mutation.
They neither charge usage nor assert that a material was consumed.
"""

import hashlib
import hmac
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import get_ident
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from ..agent_storage.user_kb_store import SourceArchivedError, SourceDeletedError
from ..project_evidence.resolver import fail
from ..project_evidence.store import ProjectEvidenceStore, canonical
from ..research.errors import ResearchError
from ..research_contracts import (
    CreateMaterialManifest,
    MaterialManifestView,
    MaterialReceipt,
    MaterialSelection,
    ProjectEvidenceItem,
    ResearchRunMaterialManifest,
    compute_manifest_digest,
)

UNSUPPORTED = "engine_materials_unsupported"


@dataclass(frozen=True, slots=True)
class _WriterLease:
    db: sqlite3.Connection
    control: sqlite3.Connection
    owner: str
    authz_version: int
    auth_session_hash: str
    thread_id: int


@dataclass(frozen=True, eq=False, slots=True)
class ManifestWriterContext:
    """Identity-based capability, usable only while its issuer holds both writers.

    Connections are exposed for business writes in the same transaction. Copying
    or constructing a handle does not register it with the issuing service.
    """

    _service: "MaterialManifestStore"
    _lease: _WriterLease

    @property
    def db(self):
        return self._lease.db

    @property
    def control(self):
        return self._lease.control

    @property
    def active(self):
        return self._service._writer_active(self)


def conflict(reason):
    return HTTPException(
        409,
        detail={
            "code": "manifest_rebuild_required",
            "message": "材料或权限已更新，请重建确认卡。",
            "reason": reason,
            "rebuildRequired": True,
        },
    )


def revoke_manifests(db, sources):
    """Content-free replacement, called by the existing privacy/retention hooks."""
    if (
        not sources
        or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='agent_research_dependencies'"
        ).fetchone()
    ):
        return
    identities = [
        row[0]
        for row in db.execute(
            "SELECT DISTINCT m.manifest_id FROM agent_material_manifests m "
            "JOIN agent_research_dependencies d ON d.target_id=m.manifest_id "
            "AND d.target_kind='manifest' WHERE d.source_key IN (SELECT value FROM json_each(?))",
            (canonical(sorted(sources)),),
        ).fetchall()
    ]
    revoke_manifest_records(db, identities, reason="source_unavailable")


def revoke_manifest_records(db, manifest_ids, *, reason, excluded_evidence_ids=(), now=None):
    """Shared no-content revocation representation, inside the caller's writer."""
    for identity in manifest_ids:
        _revoke(db, identity, reason, excluded_evidence_ids=excluded_evidence_ids, now=now)


def _revoke(db, identity, reason, *, excluded_evidence_ids=(), now=None):
    # Erase the query too: a user may have typed private prose in it. Keep only
    # content-free receipts and confirmation key metadata for replay protection.
    row = db.execute(
        "SELECT body_json FROM agent_material_manifests WHERE manifest_id=?", (identity,)
    ).fetchone()
    body = json.loads(row[0])
    receipts = [
        dict(
            evidenceId=evidence_id,
            status="not_sent",
            reason=reason,
            consumedDigest=None,
            consumerStage=None,
        )
        for evidence_id in dict.fromkeys(
            item["evidenceId"] for item in [*body.get("materials", []), *body.get("receipts", [])]
        )
        if evidence_id not in excluded_evidence_ids
    ]
    clean = {"materials": [], "receipts": receipts, "invalidationReason": reason}
    if "_confirmation" in body:
        clean["_confirmation"] = body["_confirmation"]
    db.execute(
        "UPDATE agent_material_manifests SET state='revoked',body_json=? WHERE manifest_id=?",
        (canonical(clean), identity),
    )
    from .run_revocation import revoke_runs

    revoke_runs(
        db,
        [
            row[0]
            for row in db.execute(
                "SELECT run_id FROM agent_skill_runs WHERE manifest_id=?", (identity,)
            )
        ],
        reason=reason,
        now=now,
    )


class MaterialManifestStore(ProjectEvidenceStore):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__writers: dict[ManifestWriterContext, _WriterLease] = {}

    def _writer_active(self, writer):
        return (
            type(writer) is ManifestWriterContext
            and writer._service is self
            and self.__writers.get(writer) is writer._lease
        )

    @staticmethod
    def _database_matches(db, expected):
        databases = db.execute("PRAGMA database_list").fetchall()
        main = [row[2] for row in databases if row[1] == "main"]
        return (
            len(main) == 1
            and bool(main[0])
            and all(row[1] in {"main", "temp"} for row in databases)
            and Path(main[0]).resolve(strict=True) == Path(expected).resolve(strict=True)
        )

    def _writer(self, writer, owner):
        if not self._writer_active(writer):
            raise ValueError("an active service-issued manifest writer context is required")
        lease = self.__writers[writer]
        if lease.owner != owner or lease.thread_id != get_ident():
            raise ValueError("manifest writer context owner or thread mismatch")
        try:
            if (
                not lease.db.in_transaction
                or not lease.control.in_transaction
                or lease.db.execute("PRAGMA query_only").fetchone()[0]
                or lease.control.execute("PRAGMA query_only").fetchone()[0]
                or not self._database_matches(
                    lease.db, self.kb.data_dir / "private-agents" / owner / "agent_kb.sqlite3"
                )
                or not self._database_matches(lease.control, self.control.database_path)
                or lease.db.execute(
                    "SELECT owner_user_id FROM agent_kb_meta WHERE singleton=1"
                ).fetchone()[0]
                != owner
            ):
                raise ValueError("manifest writer transaction or database mismatch")
        except (sqlite3.Error, OSError) as error:
            raise ValueError("manifest writer transaction is unavailable") from error
        return lease

    @contextmanager
    def writer_transaction(self, *, owner, authz_version, auth_session_hash):
        """Own the control writer and the outermost BEGIN IMMEDIATE owner writer.

        An existing KB transaction is rejected, since a nested savepoint cannot
        prove that the enclosing transaction acquired a write lock. The order
        matches the runtime ledger: control first, then the owner KB.
        """
        with self.control.transaction() as control, self.kb.connection(owner) as connection:
            if connection.in_transaction:
                raise ValueError("an outermost owner writer transaction is required")
            with self.kb.transaction(owner) as db:
                lease = _WriterLease(
                    db, control, owner, authz_version, auth_session_hash, get_ident()
                )
                writer = ManifestWriterContext(self, lease)
                self.__writers[writer] = lease

                def keep_transaction(action, *_):
                    # A caller may write business rows, but cannot commit/restart
                    # the issued transaction and keep using the same capability.
                    return (
                        sqlite3.SQLITE_DENY
                        if action == sqlite3.SQLITE_TRANSACTION
                        else sqlite3.SQLITE_OK
                    )

                try:
                    self._writer(writer, owner)
                    if not isinstance(auth_session_hash, str) or not auth_session_hash:
                        raise fail(401, "unauthenticated")
                    if type(authz_version) is not int or authz_version < 1:
                        raise fail(401, "authz_stale")
                    self.ledger.authorize(
                        owner,
                        authz_version,
                        write=True,
                        auth_session_hash=auth_session_hash,
                        db=control,
                    )
                    db.set_authorizer(keep_transaction)
                    control.set_authorizer(keep_transaction)
                    yield writer
                    self._writer(writer, owner)
                finally:
                    self.__writers.pop(writer, None)
                    db.set_authorizer(None)
                    control.set_authorizer(None)

    def _session_project(self, db, session, project):
        try:
            row = self.kb._session(db, session)
        except (ValueError, SourceDeletedError):
            raise fail(404, "not_found") from None
        if row["study_id"] != project:
            raise fail(404, "not_found")

    def _material(self, owner, project, db, control, selection):
        row = db.execute(
            "SELECT * FROM agent_project_evidence WHERE evidence_id=? AND study_id=?",
            (selection.evidenceId, project),
        ).fetchone()
        if row is None:
            raise fail(404, "not_found")
        item = ProjectEvidenceItem.model_validate_json(row["projection_json"])
        if (
            item.pinnedRevision != selection.pinnedRevision
            or row["pinned_revision"] != item.pinnedRevision
            or item.sourceKey != row["source_key"]
            or item.id != row["evidence_id"]
            or item.revision != row["revision"]
            or item.projectId != project
        ):
            raise conflict("source_revision_changed")
        projection = self.resolver.resolve(
            owner, project, db, control, item.sourceKey, item.pinnedRevision, item.locator
        )
        if projection.kind != item.kind or projection.locator != item.locator:
            raise conflict("source_revision_changed")
        if (
            item.kind in {"local_file", "report_excerpt"}
            and selection.expectedUse != "private_context"
        ):
            raise fail(422, "private_material_requires_private_context")
        source = db.execute(
            "SELECT * FROM kb_sources WHERE source_key=?", (item.sourceKey,)
        ).fetchone()
        fingerprint = {
            "pin": item.model_dump(mode="json"),
            "sourceVersion": source["source_version"],
        }
        if item.kind == "local_file":
            file = db.execute(
                "SELECT sha256,parse_version FROM local_files WHERE file_id=?",
                (source["source_id"],),
            ).fetchone()
            if file["parse_version"] != item.pinnedRevision:
                raise conflict("source_revision_changed")
            fingerprint["fileDigest"] = file["sha256"]
        digest = hashlib.sha256(canonical(fingerprint).encode()).hexdigest()
        return MaterialSelection(
            evidenceId=item.id,
            sourceKey=item.sourceKey,
            pinnedRevision=item.pinnedRevision,
            locator=item.locator,
            contentDigest=digest,
            selected=True,
            expectedUse=selection.expectedUse,
            exclusionReason=None,
        )

    @staticmethod
    def _view(row, manifest=None):
        body = json.loads(row["body_json"])
        receipts = (
            manifest.receipts
            if manifest
            else [MaterialReceipt.model_validate(value) for value in body.get("receipts", [])]
        )
        return MaterialManifestView(
            id=row["manifest_id"],
            projectId=row["study_id"],
            sessionId=row["session_id"],
            revision=row["revision"],
            state=row["state"],
            manifest=manifest,
            receipts=receipts,
            unsupported=[item for item in receipts if item.reason == UNSUPPORTED],
            canConfirm=row["state"] == "draft" and manifest is not None,
            invalidationReason=body.get("invalidationReason") if manifest is None else None,
        )

    @staticmethod
    def _row(db, identity):
        row = db.execute(
            "SELECT * FROM agent_material_manifests WHERE manifest_id=?", (identity,)
        ).fetchone()
        if row is None:
            raise fail(404, "not_found")
        return row

    def _valid(self, row, db, control, owner, epoch):
        if row["state"] == "revoked":
            raise conflict("manifest_revoked")
        try:
            body = json.loads(row["body_json"])
            body.pop("_confirmation", None)
            manifest = ResearchRunMaterialManifest.model_validate(body)
            if (
                manifest.ownerId != owner
                or manifest.projectId != row["study_id"]
                or manifest.sessionId != row["session_id"]
                or manifest.id != row["manifest_id"]
                or manifest.authzVersion != epoch
                or row["authz_version"] != epoch
                or manifest.revision != row["revision"]
                or not hmac.compare_digest(manifest.digest, row["digest"])
                or not hmac.compare_digest(compute_manifest_digest(manifest), row["digest"])
            ):
                raise conflict("manifest_changed")
            expected_sources = set()
            for material in manifest.materials:
                current = self._material(owner, manifest.projectId, db, control, material)
                # Exclusion is an engine capability, not an authorization input.
                current.exclusionReason = material.exclusionReason
                if current != material:
                    raise conflict("source_revision_changed")
                expected_sources.add(material.sourceKey)
            dependencies = {
                r[0]
                for r in db.execute(
                    "SELECT source_key FROM agent_research_dependencies WHERE target_kind='manifest' "
                    "AND target_id=? AND target_revision=?",
                    (manifest.id, manifest.revision),
                )
            }
            if dependencies != expected_sources:
                raise conflict("dependencies_changed")
            fresh = self._row(db, manifest.id)
            if any(
                fresh[key] != row[key]
                for key in ("state", "digest", "revision", "authz_version", "body_json")
            ):
                raise conflict("manifest_changed")
            return manifest
        except (
            ValidationError,
            ValueError,
            ResearchError,
            SourceDeletedError,
            SourceArchivedError,
        ):
            raise conflict("source_unavailable") from None
        except HTTPException as error:
            if error.status_code in {404, 409, 422}:
                raise conflict(error.detail.get("reason", "source_unavailable")) from None
            raise

    def create(self, request, member, session, body: CreateMaterialManifest):
        owner, epoch, session_hash = self._context(request, member, body.projectId, write=True)
        if len({item.evidenceId for item in body.selections}) != len(body.selections):
            raise fail(422, "duplicate_evidence")
        with self.kb.transaction(owner) as db, self.control.connection() as control:
            self._authorize(control, owner, epoch, session_hash, body.projectId, write=True)
            self._session_project(db, session, body.projectId)
            materials, receipts = [], []
            for selection in body.selections:
                material = self._material(owner, body.projectId, db, control, selection)
                reason = (
                    UNSUPPORTED
                    if body.mode == "deep_research" and material.expectedUse == "private_context"
                    else "local_consumption_pending"
                    if material.expectedUse == "private_context"
                    else "public_lookup_pending"
                )
                material.exclusionReason = UNSUPPORTED if reason == UNSUPPORTED else None
                materials.append(material)
                receipts.append(
                    MaterialReceipt(
                        evidenceId=material.evidenceId,
                        status="not_sent",
                        reason=reason,
                        consumedDigest=None,
                        consumerStage="local_skill" if body.mode == "local_skill" else None,
                    )
                )
            manifest = ResearchRunMaterialManifest(
                schemaVersion=1,
                id=str(uuid4()),
                ownerId=owner,
                projectId=body.projectId,
                sessionId=session,
                revision=1,
                authzVersion=epoch,
                query=body.query,
                days=body.days,
                mode=body.mode,
                digest="0" * 64,
                materials=sorted(materials, key=lambda m: m.evidenceId),
                receipts=sorted(receipts, key=lambda r: r.evidenceId),
            )
            manifest.digest = compute_manifest_digest(manifest)
            db.execute(
                "INSERT INTO agent_material_manifests VALUES(?,?,?,?,?,?,?,'draft',?)",
                (
                    manifest.id,
                    body.projectId,
                    session,
                    1,
                    manifest.digest,
                    epoch,
                    manifest.model_dump_json(),
                    self.clock(),
                ),
            )
            db.executemany(
                "INSERT OR IGNORE INTO agent_research_dependencies VALUES(?,'manifest',?,1)",
                [(item.sourceKey, manifest.id) for item in materials],
            )
            row = self._row(db, manifest.id)
            manifest = self._valid(row, db, control, owner, epoch)
            self._authorize(control, owner, epoch, session_hash, body.projectId, write=True)
            self.kb._bump(db)
            return self._view(row, manifest)

    def get(self, request, member, identity):
        owner, epoch, session_hash = self.authenticate(request, member)
        with self.kb.transaction(owner) as db, self.control.connection() as control:
            row = self._row(db, identity)
            self._authorize(control, owner, epoch, session_hash, row["study_id"])
            self._session_project(db, row["session_id"], row["study_id"])
            try:
                manifest = self._valid(row, db, control, owner, epoch)
            except HTTPException as error:
                if error.status_code != 409:
                    raise
                _revoke(db, identity, error.detail["reason"])
                manifest = None
            # Re-read after resolver callbacks/revocation replay before serializing.
            row = self._row(db, identity)
            if row["state"] == "revoked":
                manifest = None
            self._authorize(control, owner, epoch, session_hash, row["study_id"])
            return self._view(row, manifest)

    def _gate(
        self,
        manifest_id,
        expected_digest,
        expected_revision,
        *,
        writer,
        owner,
    ):
        lease = self._writer(writer, owner)
        db, control = lease.db, lease.control
        authz_version, auth_session_hash = lease.authz_version, lease.auth_session_hash
        row = self._row(db, manifest_id)
        self._authorize(
            control, owner, authz_version, auth_session_hash, row["study_id"], write=True
        )
        self._session_project(db, row["session_id"], row["study_id"])
        manifest = self._valid(row, db, control, owner, authz_version)
        self._authorize(
            control, owner, authz_version, auth_session_hash, row["study_id"], write=True
        )
        self._writer(writer, owner)
        if (
            expected_digest != manifest.digest
            or type(expected_revision) is not int
            or expected_revision != manifest.revision
        ):
            raise conflict("confirmation_changed")
        return row, manifest

    def confirm_manifest(
        self, manifest_id, expected_digest, expected_revision, request_key, *, writer, owner
    ):
        """CAS + durable owner-wide request-key binding; no billing side effects."""
        if (
            not isinstance(request_key, str)
            or not 1 <= len(request_key) <= 128
            or any(not 33 <= ord(char) <= 126 for char in request_key)
        ):
            raise fail(422, "invalid_request_key")
        row, manifest = self._gate(
            manifest_id, expected_digest, expected_revision, writer=writer, owner=owner
        )
        lease = self._writer(writer, owner)
        db = lease.db
        previous = db.execute(
            "SELECT manifest_id,body_json FROM agent_material_manifests "
            "WHERE json_extract(body_json,'$._confirmation.requestKey')=?",
            (request_key,),
        ).fetchone()
        binding = dict(
            requestKey=request_key,
            digest=expected_digest,
            revision=expected_revision,
            authzVersion=lease.authz_version,
        )
        if previous is not None:
            if (
                previous["manifest_id"] != manifest_id
                or json.loads(previous["body_json"])["_confirmation"] != binding
            ):
                raise conflict("request_key_conflict")
            return self._view(row, manifest)
        if row["state"] != "draft":
            raise conflict("already_confirmed")
        body = manifest.model_dump(mode="json") | {"_confirmation": binding}
        db.execute(
            "UPDATE agent_material_manifests SET state='confirmed',body_json=? WHERE manifest_id=?",
            (canonical(body), manifest_id),
        )
        self.kb._bump(db)
        return self._view(self._row(db, manifest_id), manifest)

    def verify_manifest_before_consume(
        self, manifest_id, expected_digest, expected_revision, *, writer, owner
    ):
        """Second gate immediately before consumption; returns fixed authorized scope.

        Only selected materials without exclusionReason are eligible. The caller
        must keep reads/run creation in this transaction and record real receipts
        after successful use. A successful gate is not a consumption receipt.
        """
        row, manifest = self._gate(
            manifest_id, expected_digest, expected_revision, writer=writer, owner=owner
        )
        if row["state"] != "confirmed":
            raise conflict("confirmation_required")
        return self._view(row, manifest)
