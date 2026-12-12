import { researchValidator } from "./workbench-research-validator";
import { AgentHttpClient, agentObject, agentPathId, agentQuery } from "./workbench-agent-api";
import { AgentApiError } from "./workbench-agent-contracts";
import type { Conditions, FalsifiableJudgmentCard, JudgmentValidationError, MechanismMatrixEntry, WriteJudgment } from "./workbench-research-contracts";

export type JudgmentPage = { items: FalsifiableJudgmentCard[]; nextCursor: string | null };
export type JudgmentFilters = { cursor?: string; limit?: number; mechanismKey?: string; lifecycle?: FalsifiableJudgmentCard["lifecycle"]; epistemicStatus?: FalsifiableJudgmentCard["epistemicStatus"]; includeHistory?: boolean };
export type MatrixFilters = { mechanismKey?: string; includeHistory?: boolean } & Partial<Omit<Conditions, "unknownFields">>;
export type JudgmentFieldError = Pick<JudgmentValidationError, "field" | "message"> & { code: string };
export function judgmentFieldErrors(error: unknown): JudgmentFieldError[] {
  if (!(error instanceof AgentApiError) || error.status !== 422 || !Array.isArray(error.details?.errors)) return [];
  return error.details.errors.filter((value): value is JudgmentFieldError => agentObject(value)
    && typeof value.field === "string" && typeof value.code === "string" && typeof value.message === "string");
}
const validateCard = researchValidator<FalsifiableJudgmentCard>("FalsifiableJudgmentCard");
const validateEntry = researchValidator<MechanismMatrixEntry>("MechanismMatrixEntry");
function card(value: unknown, project: string): FalsifiableJudgmentCard {
  if (!validateCard(value) || value.projectId !== project) throw new Error("Invalid judgment");
  return value;
}
function match(revision: number): Record<string, string> {
  if (!Number.isInteger(revision) || revision < 1 || revision > 2_147_483_647) throw new AgentApiError("Invalid revision.", "invalid_request", 422, { dispatched: false });
  return { "If-Match": `"${revision}"` };
}
const root = (project: string) => `/api/agent/projects/${agentPathId(project)}`;
export class WorkbenchProjectJudgmentsApi extends AgentHttpClient {
  list(project: string, filters: JudgmentFilters = {}, signal?: AbortSignal): Promise<JudgmentPage> {
    return this.request(`${root(project)}/judgments${agentQuery(filters)}`, { signal, parse: value => {
      if (!agentObject(value) || !Array.isArray(value.items) || (value.nextCursor !== null && typeof value.nextCursor !== "string")) throw new Error("Invalid judgments page");
      return { items: value.items.map(item => card(item, project)), nextCursor: value.nextCursor as string | null };
    } });
  }
  create(project: string, input: WriteJudgment, signal?: AbortSignal): Promise<FalsifiableJudgmentCard> {
    return this.request(`${root(project)}/judgments`, { method: "POST", body: input, signal, parse: value => card(value, project) });
  }
  revise(project: string, id: string, revision: number, input: WriteJudgment, signal?: AbortSignal): Promise<FalsifiableJudgmentCard> {
    return this.request(`${root(project)}/judgments/${agentPathId(id)}`, { method: "PATCH", headers: match(revision), body: { ...input, expectedRevision: revision }, signal, parse: value => {
      const result = card(value, project);
      if (result.id !== id || result.revision !== revision + 1) throw new Error("Invalid judgment revision");
      return result;
    } });
  }
  remove(project: string, id: string, revision: number, signal?: AbortSignal): Promise<void> {
    return this.request(`${root(project)}/judgments/${agentPathId(id)}`, { method: "DELETE", headers: match(revision), responseType: "none", signal });
  }
  matrix(project: string, filters: MatrixFilters = {}, signal?: AbortSignal): Promise<{ items: MechanismMatrixEntry[] }> {
    return this.request(`${root(project)}/mechanism-matrix${agentQuery(filters)}`, { signal, parse: value => {
      if (!agentObject(value) || !Array.isArray(value.items) || !value.items.every(item => validateEntry(item))) throw new Error("Invalid mechanism matrix");
      return { items: value.items as MechanismMatrixEntry[] };
    } });
  }
}
