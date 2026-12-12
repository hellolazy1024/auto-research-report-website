import { AgentHttpClient, agentPathId, agentQuery } from "./workbench-agent-api";
import {
  AgentApiError, type NotesClientLike, type NotesListParams, type AgentWriteOptions,
  type PrivateNoteUpsertEvent, type PrivateNoteListPage, type PrivateNoteItem, type PrivateNoteWriteReceipt,
  type NotesPatMetadata, type NotesPatCreated, type NotesPatIssueInput,
} from "./workbench-agent-contracts";

function itemPath(externalNoteId: string, sourceApp: string): string {
  // External IDs are opaque Notes identifiers, not Agent resource IDs. In particular,
  // a literal percent sign must be encoded once and round-trip without interpretation.
  if (typeof externalNoteId !== "string" || [...externalNoteId].length < 1 || [...externalNoteId].length > 200
    || [".", ".."].includes(externalNoteId) || /[/\\\u0000-\u001f\u007f-\u009f]/.test(externalNoteId)
    || typeof sourceApp !== "string" || !/^[a-z0-9][a-z0-9._-]{0,63}$/.test(sourceApp)) {
    throw new AgentApiError("Invalid note identity.", "validation_failed", 422, { dispatched: false });
  }
  try { return `/api/notes/v1/items/${encodeURIComponent(externalNoteId)}?sourceApp=${encodeURIComponent(sourceApp)}`; }
  catch { throw new AgentApiError("Invalid note identity.", "validation_failed", 422, { dispatched: false }); }
}
export class WorkbenchNotesApi extends AgentHttpClient implements NotesClientLike {
  resolvePublicSource(target: { dailyReportId: string; anchor: string }, signal?: AbortSignal): Promise<{
    target: { dailyReportId: string; anchor: string }; highlightText: string;
    projectionVersion: string; artifactSha256: string; blockPointer: string; endBlockPointer?: string; start: number; end: number;
  }> {
    return this.request(`/api/notes/v1/public-source${agentQuery({ dailyReportId: target.dailyReportId, anchor: target.anchor })}`, { signal });
  }
  listItems(params: NotesListParams = {}, signal?: AbortSignal): Promise<PrivateNoteListPage> {
    const { sourceApp, projectId, reportId, fileId, sessionId, includeTombstones, limit, cursor } = params;
    // The notes service pages authorized notes by original session. A file view
    // filters this one page and preserves its cursor; never hydrate the full list.
    return this.request<PrivateNoteListPage>(`/api/notes/v1/items${agentQuery({ sourceApp, projectId, reportId, sessionId, includeTombstones, limit, cursor })}`, { signal }).then(page => fileId ? {
      ...page, items: page.items.filter(item => item.operation === "upsert" && "fileId" in item.target && item.target.fileId === fileId),
    } : page);
  }
  async getQuota(signal?: AbortSignal) { return (await this.listItems({limit: 1}, signal)).quota; }
  getItem(externalNoteId: string, sourceApp: string, signal?: AbortSignal): Promise<PrivateNoteItem> {
    return this.request(itemPath(externalNoteId, sourceApp), { signal });
  }
  upsertItem(event: PrivateNoteUpsertEvent, options: AgentWriteOptions): Promise<PrivateNoteWriteReceipt> {
    if (event.visibility !== "private" || event.operation !== "upsert") {
      throw new AgentApiError("Notes must be private upserts.", "validation_failed", 422, { dispatched: false });
    }
    return this.request(itemPath(event.externalNoteId, event.sourceApp), { method: "PUT", body: event, ...options });
  }
  deleteItem(params: { externalNoteId: string; sourceApp: string; version: number }, options: AgentWriteOptions): Promise<PrivateNoteWriteReceipt> {
    if (!Number.isSafeInteger(params.version) || params.version < 1) {
      throw new AgentApiError("Invalid note version.", "validation_failed", 422, { dispatched: false });
    }
    return this.request(itemPath(params.externalNoteId, params.sourceApp), {
      method: "DELETE", headers: { "X-Note-Version": String(params.version) }, ...options,
    });
  }
  listTokens(signal?: AbortSignal): Promise<{ tokens: NotesPatMetadata[] }> {
    return this.request("/api/notes/v1/tokens", { signal });
  }
  issueToken(input: NotesPatIssueInput, signal?: AbortSignal): Promise<NotesPatCreated> {
    return this.request("/api/notes/v1/tokens", { method: "POST", body: input, signal });
  }
  revokeToken(tokenId: string, signal?: AbortSignal): Promise<void> {
    return this.request(`/api/notes/v1/tokens/${agentPathId(tokenId)}`, { method: "DELETE", signal });
  }
}
