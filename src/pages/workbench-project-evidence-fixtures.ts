import type { ProjectEvidenceItem } from "./workbench-research-contracts";

export const projectEvidenceFixture: ProjectEvidenceItem = {
  id: "e1", projectId: "p1", sourceKey: "arxiv:2610.35868", pinnedRevision: "v2", kind: "arxiv",
  paperIdentity: { arxivId: "2610.35868", version: 2, prKey: null, baseSha: null, headSha: null, checkedAt: null },
  locator: { page: 3, section: "Results", locationId: null, parseVersion: null },
  readDepth: "sections", evidenceLevel: "A", conditions: { hardware: "Ascend", unknownFields: ["metric"] },
  limitations: ["尚未验证长尾延迟"], revision: 1,
};
