import { projectEvidenceFixture } from "./workbench-project-evidence-fixtures";
import { judgmentFixture, matrixFixture } from "./workbench-project-judgments-fixtures";
import { materialManifestFixture } from "./workbench-material-manifest-fixtures";
import type { ResearchArtifactsData } from "./WorkbenchResearchArtifactsPanel";
import type { MaterialManifestView, ProjectEvidenceItem, SkillArtifact, SkillRunView, SkillSseEnvelope } from "./workbench-research-contracts";

/** Deterministic, synthetic owner-A/project-A corpus. No model/provider is invoked. */
export const skillRunEvidenceFixtures: ProjectEvidenceItem[] = [
  { ...structuredClone(projectEvidenceFixture), id: "paper", sourceKey: "arxiv:2610.35868v2" },
  { ...structuredClone(projectEvidenceFixture), id: "daily-pr", kind: "daily", sourceKey: "daily:synthetic-pr", pinnedRevision: "head-fixed",
    paperIdentity: { arxivId: null, version: null, prKey: "example/research#42", baseSha: "a".repeat(40), headSha: "b".repeat(40), checkedAt: "2026-12-10T00:00:00Z" } },
  { ...structuredClone(projectEvidenceFixture), id: "private-pdf", kind: "local_file", sourceKey: "local_file:private-pdf", pinnedRevision: "parse-v1",
    paperIdentity: { arxivId: null, version: null, prKey: null, baseSha: null, headSha: null, checkedAt: null },
    locator: { page: 3, section: null, locationId: "private-location-3", parseVersion: "parse-v1" } },
];
export const skillRunManifestFixture: MaterialManifestView = {
  ...structuredClone(materialManifestFixture),
  manifest: { ...structuredClone(materialManifestFixture.manifest!), ownerId: "owner-A",
    materials: skillRunEvidenceFixtures.map(item => ({ evidenceId: item.id, sourceKey: item.sourceKey, pinnedRevision: item.pinnedRevision,
      locator: item.locator, contentDigest: "c".repeat(64), selected: true, expectedUse: item.kind === "local_file" ? "private_context" : "public_lookup",
      exclusionReason: item.kind === "local_file" ? "engine_materials_unsupported" : null })),
    receipts: skillRunEvidenceFixtures.map(item => ({ evidenceId: item.id, status: "not_sent", reason: item.kind === "local_file" ? "engine_materials_unsupported" : "public_lookup_pending", consumedDigest: null, consumerStage: null })),
  },
  receipts: [], unsupported: [],
};
skillRunManifestFixture.receipts = structuredClone(skillRunManifestFixture.manifest!.receipts);
skillRunManifestFixture.unsupported = skillRunManifestFixture.receipts.filter(receipt => receipt.evidenceId === "private-pdf");

export const skillRunPartialFixture: SkillRunView = {
  id: "run-A", projectId: "p1", sessionId: "s1", manifestId: "m1", skillKey: "paper_reading", workflowVersion: "v1",
  revision: 5, state: "partial", phase: "ppt_outline_synthesis", heartbeatAt: "2026-12-10T01:00:00Z",
  completedStages: ["ingest_evidence", "causal_chain_reading"], nextStage: "ppt_outline_synthesis", errorCode: "stage_timeout",
  artifacts: [{ id: "reading-A", revision: 1, kind: "reading_note", state: "partial" }],
  receipts: [
    { evidenceId: "paper", status: "consumed", reason: null, consumedDigest: "d".repeat(64), consumerStage: "causal_chain_reading" },
    { evidenceId: "daily-pr", status: "consumed", reason: null, consumedDigest: "e".repeat(64), consumerStage: "ingest_evidence" },
    { evidenceId: "private-pdf", status: "not_sent", reason: "engine_materials_unsupported", consumedDigest: null, consumerStage: null },
  ], sourceRedacted: false,
};
export const skillRunArtifactFixture: SkillArtifact = {
  id: "reading-A", runId: "run-A", revision: 1, schemaVersion: 1, kind: "reading_note",
  markdown: "# 合成精读笔记\n固定版本论文与日报 PR 支持机制分析。私有 PDF 未传输、未消费。",
  evidenceIds: ["paper", "daily-pr"], judgmentIds: [], state: "partial", readLimitations: ["视觉未核查"],
  retentionClass: "source_excerpt", readableUntil: null,
};
export const skillRunCompletedFixture: SkillRunView = {
  ...structuredClone(skillRunPartialFixture), revision: 8, state: "completed", errorCode: null, nextStage: null,
  completedStages: ["ingest_evidence", "causal_chain_reading", "ppt_outline_synthesis"],
  artifacts: [skillRunPartialFixture.artifacts[0], { id: "outline-A", revision: 1, kind: "ppt_outline", state: "ready" }],
};
export const skillRunOutlineFixture: SkillArtifact = {
  ...structuredClone(skillRunArtifactFixture), id: "outline-A", kind: "ppt_outline", state: "ready", markdown: "剩余阶段已完成：组会 PPT 大纲（合成）。",
};
export const skillRunBillingPendingFixture: SkillRunView = {
  ...structuredClone(skillRunPartialFixture), errorCode: "billing_reconciliation_required",
};
const card = { ...structuredClone(judgmentFixture), projectId: "p1", supportingEvidenceIds: ["paper"], counterEvidenceIds: [] };
export const researchArtifactsFixture: ResearchArtifactsData = {
  projectId: "p1", authzEpoch: 1, revocationEpoch: 0, evidence: skillRunEvidenceFixtures, judgments: [card],
  matrix: [
    { ...structuredClone(matrixFixture), judgmentId: card.id, judgmentRevision: card.revision, evidenceId: "paper", relation: "supports" },
    { ...structuredClone(matrixFixture), judgmentId: card.id, judgmentRevision: card.revision, evidenceId: "daily-pr", relation: "unknown", unknownReason: "尚未核查相同负载", comparable: false },
  ], runIds: ["run-A"],
};
export const skillRunEventFixture = <T extends SkillSseEnvelope["type"]>(
  type: T, data: Extract<SkillSseEnvelope, { type: T }>["data"], seq = 6, revision = 6,
): SkillSseEnvelope => ({ schemaVersion: 1, runId: "run-A", seq, type, revision, data } as SkillSseEnvelope);
export function encodeSkillRunEvent(event: SkillSseEnvelope): string {
  return `id: ${event.seq}\nevent: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`;
}
