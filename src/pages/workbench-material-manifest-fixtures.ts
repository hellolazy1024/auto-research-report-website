import type { MaterialManifestView } from "./workbench-research-contracts";

export const materialManifestFixture: MaterialManifestView = {
  id: "m1", projectId: "p1", sessionId: "s1", revision: 1, state: "draft", canConfirm: true,
  invalidationReason: null,
  manifest: {
    schemaVersion: 1, id: "m1", ownerId: "owner", projectId: "p1", sessionId: "s1", revision: 1,
    authzVersion: 1, query: "研究公开资料", days: 7, mode: "deep_research", digest: "a".repeat(64),
    materials: [
      { evidenceId: "public", sourceKey: "arxiv:2610.35868", pinnedRevision: "v2", contentDigest: "b".repeat(64), selected: true, expectedUse: "public_lookup", exclusionReason: null,
        locator: { page: null, section: null, locationId: null, parseVersion: null } },
      { evidenceId: "private", sourceKey: "local_file:private-pdf", pinnedRevision: "parse-v1", contentDigest: "c".repeat(64), selected: true, expectedUse: "private_context", exclusionReason: "engine_materials_unsupported",
        locator: { page: 3, section: null, locationId: "location-1", parseVersion: "parse-v1" } },
    ],
    receipts: [
      { evidenceId: "public", status: "not_sent", reason: "public_lookup_pending", consumedDigest: null, consumerStage: null },
      { evidenceId: "private", status: "not_sent", reason: "engine_materials_unsupported", consumedDigest: null, consumerStage: null },
    ],
  },
  receipts: [
    { evidenceId: "public", status: "not_sent", reason: "public_lookup_pending", consumedDigest: null, consumerStage: null },
    { evidenceId: "private", status: "not_sent", reason: "engine_materials_unsupported", consumedDigest: null, consumerStage: null },
  ],
  unsupported: [
    { evidenceId: "private", status: "not_sent", reason: "engine_materials_unsupported", consumedDigest: null, consumerStage: null },
  ],
};
