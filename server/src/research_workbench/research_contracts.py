"""Private research wire contracts: the single source for JSON Schema and TS.

These are storage/service contracts, not an authorization API. In particular,
ownerId on a manifest is supplied by the service, never trusted from a client.
"""

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator
from pydantic.json_schema import models_json_schema

Id = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^\S+$")]
Revision = Annotated[int, Field(ge=1, le=2_147_483_647)]
SchemaVersion = Annotated[int, Field(ge=1, le=1, json_schema_extra={"const": 1})]
Text = Annotated[str, Field(max_length=20_000)]
ShortText = Annotated[str, Field(min_length=1, max_length=2000, pattern=r"\S")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$", min_length=64, max_length=64)]
Sha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$", min_length=40, max_length=40)]
Timestamp = Annotated[
    str,
    Field(
        max_length=40,
        pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$",
    ),
]
IdList = Annotated[list[Id], Field(max_length=1000)]
TextList = Annotated[list[ShortText], Field(max_length=1000)]
RunState = Literal["queued", "running", "partial", "completed", "failed", "cancelled", "revoked"]
SkillKey = Literal[
    "deep_research", "paper_reading", "review_diagnosis", "problem_definition", "method_design"
]
ArtifactKind = Literal[
    "reading_note", "ppt_outline", "review", "route_card", "experiment_plan", "research_report"
]
ArtifactState = Literal["partial", "ready", "revoked"]
RetentionClass = Literal["metadata", "source_excerpt", "user_summary", "user_note"]

# Canonical wire identities deliberately exclude prefixes, URLs and versions.
ARXIV_ID_PATTERN = r"^(?:[0-9]{4}\.[0-9]{4,5}|[a-z][a-z.-]+/[0-9]{7})$"
PR_KEY_PATTERN = r"^[a-z0-9][a-z0-9-]*/[a-z0-9_.-]+#[1-9][0-9]*$"


class StrictContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_default=True)


def parse_arxiv_id(value: str) -> tuple[str, int | None]:
    """Separate identity/version; a bare identity has no inferred version."""
    if not isinstance(value, str) or len(value) > 500:
        raise ValueError("arXiv ID must be a bounded string")
    candidate = value.strip()
    if candidate.lower().startswith("arxiv:"):
        candidate = candidate[6:].strip()
    elif "://" in candidate:
        url = urlsplit(candidate)
        if url.scheme not in {"http", "https"} or url.netloc.lower() not in {
            "arxiv.org",
            "www.arxiv.org",
            "export.arxiv.org",
        }:
            raise ValueError("expected an arxiv.org URL")
        if not url.path.startswith(("/abs/", "/pdf/")):
            raise ValueError("expected an arXiv abstract or PDF URL")
        candidate = url.path[5:]
        if candidate.endswith(".pdf"):
            candidate = candidate[:-4]
    match = re.fullmatch(r"(.+?)(?:v([1-9][0-9]*))?", candidate)
    if not match or not re.fullmatch(ARXIV_ID_PATTERN, match[1]):
        raise ValueError("invalid arXiv identity")
    version = int(match[2]) if match[2] else None
    if version is not None and version > 2_147_483_647:
        raise ValueError("arXiv version is too large")
    return match[1], version


def normalize_pr_key(value: str) -> str:
    """Normalize owner/repo#number (or a GitHub pull URL), never a title."""
    if not isinstance(value, str) or len(value) > 500:
        raise ValueError("PR identity must be a bounded string")
    candidate = value.strip().lower()
    if "://" in candidate:
        url = urlsplit(candidate)
        if url.scheme not in {"http", "https"} or url.netloc not in {
            "github.com",
            "www.github.com",
        }:
            raise ValueError("expected a github.com pull URL")
        match = re.fullmatch(r"/([^/]+)/([^/]+)/pull/([1-9][0-9]*)/?", url.path)
        if not match:
            raise ValueError("invalid GitHub pull URL")
        candidate = f"{match[1]}/{match[2]}#{match[3]}"
    if len(candidate) > 200 or not re.fullmatch(PR_KEY_PATTERN, candidate):
        raise ValueError("invalid PR identity")
    return candidate


class PaperIdentity(StrictContract):
    arxivId: Annotated[str, Field(max_length=200, pattern=ARXIV_ID_PATTERN)] | None
    version: Revision | None
    prKey: Annotated[str, Field(max_length=200, pattern=PR_KEY_PATTERN)] | None
    baseSha: Sha | None
    headSha: Sha | None
    checkedAt: Timestamp | None

    @classmethod
    def from_arxiv(cls, value: str) -> "PaperIdentity":
        arxiv_id, version = parse_arxiv_id(value)
        return cls(
            arxivId=arxiv_id,
            version=version,
            prKey=None,
            baseSha=None,
            headSha=None,
            checkedAt=None,
        )


CONDITION_FIELDS = (
    "hardware",
    "model",
    "precision",
    "parallelism",
    "workload",
    "memoryBudget",
    "baselineTuning",
    "metric",
)


class Conditions(StrictContract):
    hardware: ShortText | None = None
    model: ShortText | None = None
    precision: ShortText | None = None
    parallelism: ShortText | None = None
    workload: ShortText | None = None
    memoryBudget: ShortText | None = None
    baselineTuning: ShortText | None = None
    metric: ShortText | None = None
    unknownFields: TextList = Field(default_factory=list)

    def is_complete(self) -> bool:
        return not self.unknownFields and all(getattr(self, name) for name in CONDITION_FIELDS)


class EvidenceLocator(StrictContract):
    page: Annotated[int, Field(ge=1, le=10_000_000)] | None
    section: ShortText | None
    locationId: Id | None
    parseVersion: Id | None

    def is_resolvable(self) -> bool:
        """A pinned source plus a page/section or a versioned local location."""
        return bool(self.page or self.section or (self.locationId and self.parseVersion))


class ProjectEvidenceItem(StrictContract):
    id: Id
    projectId: Id
    sourceKey: Id
    pinnedRevision: Id
    kind: Literal["local_file", "daily", "topic", "arxiv", "report_excerpt"]
    paperIdentity: PaperIdentity
    locator: EvidenceLocator
    readDepth: Literal["metadata", "abstract", "sections", "full_text", "visual_checked"]
    evidenceLevel: ShortText | None
    conditions: Conditions
    limitations: TextList
    revision: Revision


class MaterialSelection(StrictContract):
    evidenceId: Id
    sourceKey: Id
    pinnedRevision: Id
    locator: EvidenceLocator
    contentDigest: Digest
    selected: bool
    expectedUse: Literal["public_lookup", "private_context"]
    exclusionReason: ShortText | None


class MaterialReceipt(StrictContract):
    evidenceId: Id
    status: Literal["not_sent", "received", "consumed", "excluded", "failed"]
    reason: ShortText | None
    consumedDigest: Digest | None
    consumerStage: Id | None


class ResearchRunMaterialManifest(StrictContract):
    schemaVersion: SchemaVersion
    id: Id
    ownerId: Id
    projectId: Id
    sessionId: Id
    revision: Revision
    authzVersion: Revision
    query: Annotated[str, Field(min_length=1, max_length=20_000, pattern=r"\S")]
    days: Annotated[int, Field(ge=1, le=3650)]
    mode: Literal[
        "public_only", "local_context", "private_materials", "deep_research", "local_skill"
    ]
    digest: Digest
    materials: Annotated[list[MaterialSelection], Field(max_length=1000)]
    receipts: Annotated[list[MaterialReceipt], Field(max_length=1000)]


class ManifestSelectionInput(StrictContract):
    evidenceId: Id
    pinnedRevision: Id
    expectedUse: Literal["public_lookup", "private_context"]


class CreateMaterialManifest(StrictContract):
    projectId: Id
    query: Annotated[str, Field(min_length=1, max_length=20_000, pattern=r"\S")]
    days: Annotated[int, Field(ge=1, le=3650)]
    selections: Annotated[list[ManifestSelectionInput], Field(max_length=1000)]
    mode: Literal["deep_research", "local_skill"]


class MaterialManifestView(StrictContract):
    id: Id
    projectId: Id
    sessionId: Id
    revision: Revision
    state: Literal["draft", "confirmed", "revoked"]
    manifest: ResearchRunMaterialManifest | None
    receipts: Annotated[list[MaterialReceipt], Field(max_length=1000)]
    unsupported: Annotated[list[MaterialReceipt], Field(max_length=1000)]
    canConfirm: bool
    invalidationReason: ShortText | None


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def compute_manifest_digest(manifest: ResearchRunMaterialManifest | Mapping[str, Any]) -> str:
    """SHA-256 of UTF-8 canonical JSON, including only selected pinned materials.

    Object keys and selected materials are sorted; arrays inside each locator keep
    their meaning. No floats occur in this payload. receipts and digest are not
    authorization inputs. Changing a selection to/from selected changes the hash.
    A mapping may omit digest/receipts when computing the initial confirmation.
    """
    if not isinstance(manifest, ResearchRunMaterialManifest):
        manifest = ResearchRunMaterialManifest.model_validate(
            dict(manifest) | {"digest": "0" * 64, "receipts": []}
        )
    # A server-generated row ID is not execution scope. Equivalent drafts have
    # the same digest even when their storage IDs differ.
    payload = manifest.model_dump(mode="json", exclude={"id", "digest", "receipts", "materials"})
    payload["materials"] = sorted(
        [item.model_dump(mode="json") for item in manifest.materials if item.selected],
        key=_canonical_json,
    )
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


class RouteFields(StrictContract):
    nearestWorkGap: Text = ""
    sourceEvidence: Text = ""
    brokenAssumption: Text = ""
    coreBarrier: Text = ""
    criticalConditions: Text = ""
    withdrawalCriterion: Text = ""


class ExperimentPlan(StrictContract):
    baseline: Text
    intervention: Text
    metric: Text
    decisionRule: Text
    executionEvidenceIds: IdList


class JudgmentContent(StrictContract):
    mechanismKey: Id
    claim: Text
    conditions: Conditions
    epistemicStatus: Literal["hypothesis", "supported_in_scope", "refuted", "inconclusive"]
    lifecycle: Literal["active", "superseded", "retracted"]
    route: RouteFields
    experiment: ExperimentPlan | None
    supportingEvidenceIds: IdList
    counterEvidenceIds: IdList
    readiness: Literal["draft", "ready"] = "draft"


class JudgmentEvidenceRelation(StrictContract):
    evidenceId: Id
    relation: Literal["supports", "refutes", "unknown"]
    unknownReason: ShortText | None = None

    @model_validator(mode="after")
    def unknown_requires_reason(self):
        if self.relation == "unknown" and self.unknownReason is None:
            raise ValueError("unknown requires an explicit reason")
        return self


class WriteJudgment(JudgmentContent):
    mechanismEntries: Annotated[list[JudgmentEvidenceRelation], Field(max_length=1000)] = Field(
        default_factory=list
    )
    confirmed: bool = False
    memoryId: Id | None = None
    expectedRevision: Revision | None = None


class FalsifiableJudgmentCard(JudgmentContent):
    id: Id
    projectId: Id
    revision: Revision
    supersedesRevision: Revision | None
    memoryId: Id | None
    noteId: Id | None
    needsReview: bool = False
    dependencyIssues: TextList = Field(default_factory=list)
    # Locator-only provenance survives project unlink; never contains source text.
    unlinkedEvidence: Annotated[list[ProjectEvidenceItem], Field(max_length=1000)] = Field(
        default_factory=list
    )
    unlinkedRelations: Annotated[list[JudgmentEvidenceRelation], Field(max_length=1000)] = Field(
        default_factory=list
    )


class JudgmentValidationError(StrictContract):
    field: ShortText
    code: Literal["required", "support_locator_required"]
    message: ShortText


def validate_ready_judgment(
    card: FalsifiableJudgmentCard,
    evidence: Sequence[ProjectEvidenceItem] = (),
) -> list[JudgmentValidationError]:
    """Explicit ready gate. Draft parsing stays permissive; nothing is invented.

    The service must supply evidence already resolved under the owner's current
    permissions. This pure check cannot authorize a source or read private files.
    """
    errors = []

    def required(field: str) -> None:
        errors.append(
            JudgmentValidationError(field=field, code="required", message="A value is required")
        )

    for field, value in card.route.model_dump().items():
        if not value.strip():
            required(f"route.{field}")
    if not card.claim.strip():
        required("claim")
    for field in ("baseline", "intervention", "metric", "decisionRule"):
        if card.experiment is None or not getattr(card.experiment, field).strip():
            required(f"experiment.{field}")
    if not any(
        item.id in card.supportingEvidenceIds
        and item.projectId == card.projectId
        and item.locator.is_resolvable()
        for item in evidence
    ):
        errors.append(
            JudgmentValidationError(
                field="supportingEvidenceIds",
                code="support_locator_required",
                message="Resolved supporting evidence with a source locator is required",
            )
        )
    return errors


def _matrix_schema(schema: dict[str, Any]) -> None:
    complete = {
        "required": list(CONDITION_FIELDS),
        "properties": {
            **{name: {"type": "string"} for name in CONDITION_FIELDS},
            "unknownFields": {"maxItems": 0},
        },
    }
    schema["allOf"] = [
        {
            "if": {"properties": {"comparable": {"const": True}}, "required": ["comparable"]},
            "then": {
                "properties": {
                    "conditions": complete,
                    "evidenceConditions": complete,
                    "conditionMismatch": {"maxItems": 0},
                }
            },
        }
    ]


class MechanismMatrixEntry(StrictContract):
    model_config = ConfigDict(
        extra="forbid", strict=True, validate_default=True, json_schema_extra=_matrix_schema
    )
    judgmentId: Id
    judgmentRevision: Revision
    evidenceId: Id
    relation: Literal["supports", "refutes", "unknown"]
    locatorKey: Id
    unknownReason: ShortText | None
    comparable: bool
    conditionMismatch: TextList
    conditions: Conditions
    evidenceConditions: Conditions
    mechanismKey: Id | None = None
    judgmentLifecycle: Literal["active", "superseded", "retracted"] = "active"
    epistemicStatus: Literal["hypothesis", "supported_in_scope", "refuted", "inconclusive"] = (
        "hypothesis"
    )
    needsReview: bool = False

    @model_validator(mode="after")
    def check_comparable(self) -> "MechanismMatrixEntry":
        if self.comparable and (
            not self.conditions.is_complete()
            or not self.evidenceConditions.is_complete()
            or self.conditionMismatch
        ):
            raise ValueError("incomplete or mismatched conditions require comparable=false")
        return self


class SkillRun(StrictContract):
    id: Id
    projectId: Id
    sessionId: Id
    manifestId: Id
    skillKey: SkillKey
    workflowVersion: Id
    revision: Revision
    state: RunState
    phase: Id | None
    heartbeatAt: Timestamp | None
    completedStages: IdList
    nextStage: Id | None
    errorCode: Id | None


class SkillArtifact(StrictContract):
    id: Id
    runId: Id
    revision: Revision
    schemaVersion: SchemaVersion
    kind: ArtifactKind
    markdown: Annotated[str, Field(max_length=200_000)]
    evidenceIds: IdList
    judgmentIds: IdList
    state: ArtifactState
    readLimitations: TextList
    retentionClass: RetentionClass
    readableUntil: Timestamp | None


class CreateSkillRun(StrictContract):
    skillKey: SkillKey
    workflowVersion: Id
    manifestId: Id
    requestKey: Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[!-~]+$")]


class ResumeSkillRun(StrictContract):
    expectedRevision: Revision
    requestKey: Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[!-~]+$")]


class CancelSkillRun(StrictContract):
    expectedRevision: Revision


class SkillArtifactIndex(StrictContract):
    id: Id
    revision: Revision
    kind: ArtifactKind
    state: ArtifactState


class SkillRunView(SkillRun):
    artifacts: Annotated[list[SkillArtifactIndex], Field(max_length=1000)]
    receipts: Annotated[list[MaterialReceipt], Field(max_length=1000)]
    sourceRedacted: bool


class SnapshotRequiredData(StrictContract):
    snapshotPath: Annotated[str, Field(min_length=1, max_length=500)]


class RunPhaseData(StrictContract):
    phase: Id


class RunHeartbeatData(StrictContract):
    heartbeatAt: Timestamp


class ArtifactUpdatedData(StrictContract):
    artifactId: Id
    artifactRevision: Revision
    state: Literal["partial", "ready", "revoked"]


class RunTerminalData(StrictContract):
    state: Literal["partial", "completed", "failed", "cancelled", "revoked"]
    nextStage: Id | None
    errorCode: Id | None


class SourceRevokedData(StrictContract):
    sourceKey: Id
    reason: Id


EVENT_DATA_MODELS = {
    "run.phase": RunPhaseData,
    "run.heartbeat": RunHeartbeatData,
    "artifact.updated": ArtifactUpdatedData,
    "run.terminal": RunTerminalData,
    "source.revoked": SourceRevokedData,
    "snapshot_required": SnapshotRequiredData,
}


def _sse_schema(schema: dict[str, Any]) -> None:
    schema["oneOf"] = [
        {
            "properties": {"type": {"const": event}, "data": {"$ref": f"#/$defs/{model.__name__}"}},
            "required": ["type", "data"],
        }
        for event, model in EVENT_DATA_MODELS.items()
    ]


class SkillSseEnvelope(StrictContract):
    model_config = ConfigDict(
        extra="forbid", strict=True, validate_default=True, json_schema_extra=_sse_schema
    )
    schemaVersion: SchemaVersion
    runId: Id
    seq: Annotated[int, Field(ge=1, le=9_007_199_254_740_991)]
    type: Literal[
        "run.phase",
        "run.heartbeat",
        "artifact.updated",
        "run.terminal",
        "source.revoked",
        "snapshot_required",
    ]
    revision: Revision
    data: (
        RunPhaseData
        | RunHeartbeatData
        | ArtifactUpdatedData
        | RunTerminalData
        | SourceRevokedData
        | SnapshotRequiredData
    )

    @field_validator("data", mode="before")
    @classmethod
    def match_event_data(cls, value: Any, info: ValidationInfo) -> Any:
        model = EVENT_DATA_MODELS.get(info.data.get("type"))
        return model.model_validate(value) if model else value


CONTRACT_MODELS = (
    PaperIdentity,
    Conditions,
    EvidenceLocator,
    ProjectEvidenceItem,
    MaterialSelection,
    MaterialReceipt,
    ResearchRunMaterialManifest,
    ManifestSelectionInput,
    CreateMaterialManifest,
    MaterialManifestView,
    RouteFields,
    ExperimentPlan,
    JudgmentEvidenceRelation,
    WriteJudgment,
    FalsifiableJudgmentCard,
    JudgmentValidationError,
    MechanismMatrixEntry,
    SkillRun,
    SkillArtifact,
    CreateSkillRun,
    ResumeSkillRun,
    CancelSkillRun,
    SkillArtifactIndex,
    SkillRunView,
    SnapshotRequiredData,
    RunPhaseData,
    RunHeartbeatData,
    ArtifactUpdatedData,
    RunTerminalData,
    SourceRevokedData,
    SkillSseEnvelope,
)


def export_research_json_schema() -> dict[str, Any]:
    """Stable Draft 2020-12 bundle. Definitions are also independently addressable."""
    _, schema = models_json_schema([(model, "validation") for model in CONTRACT_MODELS])
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Research contracts v1",
        **schema,
    }
