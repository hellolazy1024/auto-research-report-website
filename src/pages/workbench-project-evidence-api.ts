import { researchValidator } from "./workbench-research-validator";
import { AgentHttpClient, agentObject, agentPathId, agentQuery } from "./workbench-agent-api";
import { AgentApiError } from "./workbench-agent-contracts";
import type { ProjectEvidenceItem } from "./workbench-research-contracts";

export type AddProjectEvidence = Pick<ProjectEvidenceItem, "sourceKey" | "pinnedRevision" | "locator">
  & Partial<Pick<ProjectEvidenceItem, "kind" | "paperIdentity" | "readDepth" | "evidenceLevel" | "conditions" | "limitations">>;
export type ProjectEvidencePage = { items: ProjectEvidenceItem[]; nextCursor: string | null };
export type ProjectEvidenceFilters = { cursor?: string; limit?: number; kind?: ProjectEvidenceItem["kind"]; arxivId?: string; prKey?: string };

// Validate responses against PR-1's generated schema, with no second wire model.
const validate = researchValidator<ProjectEvidenceItem>("ProjectEvidenceItem");
function evidence(value: unknown, projectId: string): ProjectEvidenceItem {
  if (!validate(value) || value.projectId !== projectId) throw new Error("Invalid project evidence");
  return value;
}
const root = (projectId: string) => `/api/agent/projects/${agentPathId(projectId)}/evidence`;

export class WorkbenchProjectEvidenceApi extends AgentHttpClient {
  list(projectId: string, filters: ProjectEvidenceFilters = {}, signal?: AbortSignal): Promise<ProjectEvidencePage> {
    return this.request(`${root(projectId)}${agentQuery(filters)}`, { signal, parse: value => {
      if (!agentObject(value) || !Array.isArray(value.items)
        || (value.nextCursor !== null && typeof value.nextCursor !== "string")) throw new Error("Invalid evidence page");
      return { items: value.items.map(item => evidence(item, projectId)), nextCursor: value.nextCursor as string | null };
    } });
  }
  add(projectId: string, input: AddProjectEvidence, signal?: AbortSignal): Promise<ProjectEvidenceItem> {
    return this.request(root(projectId), { method: "POST", body: input, signal, parse: value => evidence(value, projectId) });
  }
  remove(projectId: string, evidenceId: string, revision: number, signal?: AbortSignal): Promise<void> {
    if (!Number.isInteger(revision) || revision < 1 || revision > 2_147_483_647) {
      throw new AgentApiError("Invalid evidence revision.", "invalid_request", 422, { dispatched: false });
    }
    return this.request(`${root(projectId)}/${agentPathId(evidenceId)}`, {
      method: "DELETE", headers: { "If-Match": `"${revision}"` }, responseType: "none", signal,
    });
  }
}
