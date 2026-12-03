import { WorkbenchApi } from "./workbench-api";
import {
  AgentApiError, createAgentAuthProvider, isAgentAbortError,
  type AgentClientAuthProvider, type AgentSession, type AgentSessionDetail, type AgentSessionListPage,
  type AgentMessage, type AgentTurn, type AgentUsageSummary, type CreateAgentTurnInput, type MemoryMode,
  type ProjectKnowledgeSettings, type ResearchCard, type ResearchDays, type AgentWriteOptions,
} from "./workbench-agent-contracts";

export interface AgentClientOptions {
  fetchImpl?: typeof fetch; onAuthLost?: (error: AgentApiError) => void;
  errorBodyTimeoutMs?: number;
  sleep?: (milliseconds: number, signal?: AbortSignal) => Promise<void>;
}
export function agentPathId(value: string): string {
  if (typeof value !== "string" || !/^[A-Za-z0-9_:-][A-Za-z0-9_.:-]{0,199}$/.test(value)) {
    throw new AgentApiError("Invalid resource identifier.", "invalid_request", 400, { dispatched: false });
  }
  return encodeURIComponent(value);
}
export function agentIdempotencyKey(value: string): string {
  if (typeof value !== "string" || !/^[\x21-\x7e]{1,128}$/.test(value)) {
    throw new AgentApiError("Invalid idempotency key.", "invalid_request", 400, { dispatched: false });
  }
  return value;
}
export function agentQuery(params: Record<string, string | number | boolean | null | undefined>): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) if (value !== undefined && value !== null) query.set(key, String(value));
  return query.size ? `?${query}` : "";
}
export function agentObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    && (Object.getPrototypeOf(value) === Object.prototype || Object.getPrototypeOf(value) === null);
}
export function agentAbortError(): DOMException { return new DOMException("Aborted", "AbortError"); }
export function agentAbortable<T>(promise: Promise<T>, signal: AbortSignal): Promise<T> {
  return new Promise((resolve, reject) => {
    const cleanup = () => signal.removeEventListener("abort", abort);
    const abort = () => { cleanup(); reject(agentAbortError()); };
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) abort();
    promise.then(value => { cleanup(); resolve(value); }, error => { cleanup(); reject(error); });
  });
}
export function resolveAgentAuth(auth: WorkbenchApi | AgentClientAuthProvider): AgentClientAuthProvider {
  return auth instanceof WorkbenchApi ? createAgentAuthProvider(auth) : auth;
}
/** Decode either backend error envelope without losing status or diagnostic IDs. */
export function parseAgentApiError(response: Response, body: unknown, options: { dispatched?: boolean; write?: boolean } = {}): AgentApiError {
  const envelope = agentObject(body) ? body : {};
  const detail = agentObject(envelope.error) ? envelope.error : agentObject(envelope.detail) ? envelope.detail : {};
  const code = typeof detail.code === "string" ? detail.code : response.status === 401 ? "unauthenticated" : response.status === 403 ? "forbidden" : "request_failed";
  const retryHeader = response.headers.get("Retry-After");
  let retryAfterSeconds = typeof detail.retryAfterSeconds === "number" ? detail.retryAfterSeconds : undefined;
  if (retryHeader !== null) {
    const seconds = /^\d+(?:\.\d+)?$/.test(retryHeader.trim()) ? Number(retryHeader) : (Date.parse(retryHeader) - Date.now()) / 1000;
    if (Number.isFinite(seconds)) retryAfterSeconds = Math.max(0, Math.ceil(seconds));
  }
  if (retryAfterSeconds !== undefined && (!Number.isFinite(retryAfterSeconds) || retryAfterSeconds < 0)) retryAfterSeconds = undefined;
  return new AgentApiError(typeof detail.message === "string" ? detail.message : "The request could not be completed.", code, response.status, {
    ...options, retryAfterSeconds,
    retryable: typeof detail.retryable === "boolean" ? detail.retryable : undefined,
    requestId: typeof detail.requestId === "string" ? detail.requestId : response.headers.get("X-Request-ID") ?? undefined,
    traceId: typeof detail.traceId === "string" ? detail.traceId : response.headers.get("X-Trace-ID") ?? undefined,
    details: detail,
  });
}

/** Error bodies are optional diagnostics; an auth failure must always finish. */
export async function readAgentAuthErrorBody(response: Response, signal: AbortSignal, options: AgentClientOptions): Promise<{ body?: unknown; timedOut: boolean }> {
  const timer = new AbortController();
  const abortTimer = () => timer.abort();
  signal.addEventListener("abort", abortTimer, { once: true });
  const milliseconds = Number.isFinite(options.errorBodyTimeoutMs)
    ? Math.max(0, options.errorBodyTimeoutMs!) : 1000;
  const sleep = options.sleep ?? ((ms: number, timeoutSignal?: AbortSignal) => new Promise<void>((resolve, reject) => {
    const cleanup = () => timeoutSignal?.removeEventListener("abort", abort);
    const timeout = setTimeout(() => { cleanup(); resolve(); }, ms);
    const abort = () => { clearTimeout(timeout); cleanup(); reject(agentAbortError()); };
    timeoutSignal?.addEventListener("abort", abort, { once: true });
    if (timeoutSignal?.aborted) abort();
  }));
  try {
    return await agentAbortable(Promise.race([
      response.json().then(body => ({ body, timedOut: false }), () => ({ timedOut: false })),
      sleep(milliseconds, timer.signal).then(() => ({ timedOut: true })),
    ]), signal);
  } finally {
    timer.abort();
    signal.removeEventListener("abort", abortTimer);
    // Fetch abort closes a locked JSON reader; cancel also covers unlocked bodies.
    if (response.body && !response.body.locked) void response.body.cancel().catch(() => undefined);
  }
}

interface RequestOptions<T> {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE"; body?: unknown; signal?: AbortSignal;
  idempotencyKey?: string; headers?: Record<string, string>; parse?: (value: unknown) => T;
}
/** Shared in-memory transport for the three private SDKs. It never retries writes. */
export class AgentHttpClient {
  protected readonly auth: AgentClientAuthProvider;
  protected readonly fetchImpl: typeof fetch;
  private readonly controllers = new Set<AbortController>();
  private generation = 0;
  constructor(auth: WorkbenchApi | AgentClientAuthProvider, private readonly options: AgentClientOptions = {}) {
    this.auth = resolveAgentAuth(auth);
    this.fetchImpl = options.fetchImpl ?? globalThis.fetch.bind(globalThis);
  }
  cancelPending(): void {
    this.generation++;
    for (const controller of this.controllers) controller.abort();
    this.controllers.clear();
  }
  clear(): void { this.cancelPending(); }
  protected async request<T>(path: string, options: RequestOptions<T> = {}): Promise<T> {
    if (!/^\/api\/(agent|notes)\//.test(path) || /[\u0000-\u001f\u007f\\#]/.test(path)) {
      throw new AgentApiError("Invalid request path.", "invalid_request", 400, { dispatched: false });
    }
    const method = options.method ?? "GET", write = method !== "GET";
    const generation = this.generation, epoch = this.auth.currentAuthEpoch?.(), csrf = this.auth.getCsrfToken();
    const controller = new AbortController();
    const abort = () => controller.abort();
    this.controllers.add(controller);
    if (options.signal?.aborted) abort(); else options.signal?.addEventListener("abort", abort, { once: true });
    const check = () => {
      if (controller.signal.aborted || generation !== this.generation || epoch !== this.auth.currentAuthEpoch?.()
        || csrf !== this.auth.getCsrfToken()) { controller.abort(); throw agentAbortError(); }
    };
    let dispatched = false;
    try {
      check();
      if (write && !csrf) throw new AgentApiError("Authentication is required.", "unauthenticated", 401, { dispatched: false, write });
      const headers: Record<string, string> = { Accept: "application/json", ...options.headers };
      if (write) headers["X-CSRF-Token"] = csrf;
      if (options.idempotencyKey !== undefined) headers["Idempotency-Key"] = agentIdempotencyKey(options.idempotencyKey);
      let body: string | undefined;
      if (options.body !== undefined) {
        try { body = JSON.stringify(options.body); }
        catch { throw new AgentApiError("Invalid request body.", "invalid_request", 400, { dispatched: false, write }); }
        headers["Content-Type"] = "application/json";
      }
      check();
      dispatched = true;
      const response = await agentAbortable(this.fetchImpl(path, {
        method, headers, body, signal: controller.signal, credentials: "include", cache: "no-store", redirect: "error",
      }), controller.signal);
      check();
      if (response.status === 204) return undefined as T;
      if (response.status === 401 || response.status === 403) {
        const { body, timedOut } = await readAgentAuthErrorBody(response, controller.signal, this.options);
        check();
        const error = parseAgentApiError(response, body, { dispatched, write });
        // A completed Viewer denial retains its existing contract. An unclosed
        // auth response cannot keep private state and an open request alive.
        throw timedOut ? new AgentApiError(error.message, error.code, error.status, { ...error, authLost: true }) : error;
      }
      let data: unknown;
      try { data = await agentAbortable(response.json(), controller.signal); }
      catch {
        check();
        if (!response.ok) throw parseAgentApiError(response, undefined, { dispatched, write });
        throw new AgentApiError("Invalid server response.", "invalid_response", response.status, { dispatched, write });
      }
      check();
      if (!response.ok) throw parseAgentApiError(response, data, { dispatched, write });
      try {
        if (!agentObject(data)) throw new Error("Expected object");
        return options.parse ? options.parse(data) : data as T;
      } catch {
        throw new AgentApiError("Invalid server response.", "invalid_response", response.status, { dispatched, write });
      }
    } catch (failure) {
      check();
      if (isAgentAbortError(failure)) throw failure;
      const error = failure instanceof AgentApiError ? failure
        : new AgentApiError("Unable to reach the server.", "network_error", 0, { dispatched, write });
      if (error.authLost) {
        this.cancelPending();
        try { this.auth.onAuthLost?.(error); }
        finally { if (this.options.onAuthLost !== this.auth.onAuthLost) this.options.onAuthLost?.(error); }
      }
      throw error;
    } finally {
      options.signal?.removeEventListener("abort", abort);
      this.controllers.delete(controller);
    }
  }
}

function requiredString(value: unknown): string {
  if (typeof value !== "string") throw new Error("Expected string");
  return value;
}
/** Current runtime rows contain UNIX seconds and source_refs_json; Pass 2 DTOs use camelCase. */
export function normalizeAgentSessionDetail(value: unknown, expectedSessionId?: string): AgentSessionDetail {
  if (!agentObject(value) || !Array.isArray(value.messages)) throw new Error("Invalid session");
  const sessionId = requiredString(value.sessionId);
  if ((expectedSessionId !== undefined && sessionId !== expectedSessionId) || typeof value.title !== "string"
    || (value.studyId !== null && typeof value.studyId !== "string")
    || !["confirm_first", "auto_commit_with_undo"].includes(String(value.memoryMode))) throw new Error("Invalid session");
  const messages = value.messages.map((row): AgentMessage => {
    if (!agentObject(row)) throw new Error("Invalid message");
    const messageId = requiredString(row.messageId ?? row.message_id);
    const turnId = requiredString(row.turnId ?? row.turn_id);
    const owner = requiredString(row.sessionId ?? row.session_id);
    if (owner !== sessionId || !["user", "assistant", "system"].includes(String(row.role))) throw new Error("Invalid message");
    const refs: unknown = row.sourceRefs ?? (typeof row.source_refs_json === "string" ? JSON.parse(row.source_refs_json) : undefined);
    if (!Array.isArray(refs) || refs.some(ref => typeof ref !== "string")) throw new Error("Invalid references");
    const stamp = row.createdAt ?? row.created_at;
    const createdAt = typeof stamp === "number" ? new Date(stamp * 1000).toISOString() : requiredString(stamp);
    if (!Number.isFinite(Date.parse(createdAt))) throw new Error("Invalid timestamp");
    const redacted = row.sourceRedacted ?? row.source_redacted;
    if (redacted !== undefined && typeof redacted !== "boolean") throw new Error("Invalid redaction");
    if (row.citations !== undefined && !Array.isArray(row.citations)) throw new Error("Invalid citations");
    if (row.references !== undefined && !Array.isArray(row.references)) throw new Error("Invalid references");
    return {
      messageId, turnId, sessionId: owner, role: row.role as AgentMessage["role"],
      body: redacted ? "" : requiredString(row.body), sourceRefs: redacted ? [] : refs, createdAt,
      ...(redacted !== undefined ? { sourceRedacted: redacted } : {}),
      ...(!redacted && row.citations !== undefined ? { citations: row.citations as AgentMessage["citations"] } : {}),
      ...(!redacted && row.references !== undefined ? { references: row.references as AgentMessage["references"] } : {}),
    };
  });
  return { ...value, messages } as AgentSessionDetail;
}

export class WorkbenchAgentApi extends AgentHttpClient {
  listSessions(params: { studyId?: string | null; standaloneOnly?: boolean; limit?: number; offset?: number } = {}, signal?: AbortSignal): Promise<AgentSessionListPage> {
    return this.request(`/api/agent/sessions${agentQuery(params)}`, { signal });
  }
  createSession(input: { title?: string; studyId?: string | null; memoryMode?: MemoryMode; consentVersion?: string | null }, signal?: AbortSignal): Promise<AgentSession> {
    return this.request("/api/agent/sessions", { method: "POST", body: input, signal });
  }
  getSession(sessionId: string, signal?: AbortSignal): Promise<AgentSessionDetail> {
    return this.request(`/api/agent/sessions/${agentPathId(sessionId)}`, { signal, parse: value => normalizeAgentSessionDetail(value, sessionId) });
  }
  renameSession(sessionId: string, title: string, signal?: AbortSignal): Promise<AgentSession> {
    return this.request(`/api/agent/sessions/${agentPathId(sessionId)}`, { method: "PATCH", body: { title }, signal });
  }
  async deleteSession(sessionId: string, signal?: AbortSignal): Promise<void> {
    await this.request(`/api/agent/sessions/${agentPathId(sessionId)}`, { method: "DELETE", signal });
  }
  createTurn(sessionId: string, input: CreateAgentTurnInput, options: AgentWriteOptions): Promise<AgentTurn> {
    // references are part of the frozen Pass 2 input; never flatten them into message text.
    return this.request(`/api/agent/sessions/${agentPathId(sessionId)}/turns`, { method: "POST", body: input, ...options });
  }
  getTurn(turnId: string, signal?: AbortSignal): Promise<AgentTurn> {
    return this.request(`/api/agent/turns/${agentPathId(turnId)}`, { signal });
  }
  cancelTurn(turnId: string, signal?: AbortSignal): Promise<AgentTurn> {
    return this.request(`/api/agent/turns/${agentPathId(turnId)}/cancel`, { method: "POST", signal });
  }
  getUsage(signal?: AbortSignal): Promise<AgentUsageSummary> { return this.request("/api/agent/usage", { signal }); }
  getProjectSettings(studyId: string, signal?: AbortSignal): Promise<ProjectKnowledgeSettings> {
    return this.request(`/api/agent/projects/${agentPathId(studyId)}/settings`, { signal });
  }
  updateProjectSettings(studyId: string, patch: Partial<ProjectKnowledgeSettings>, signal?: AbortSignal): Promise<ProjectKnowledgeSettings> {
    return this.request(`/api/agent/projects/${agentPathId(studyId)}/settings`, { method: "PATCH", body: patch, signal });
  }
  createResearchDraft(sessionId: string, input: { projectId: string; query: string; days?: ResearchDays; turnId?: string; callId?: string }, signal?: AbortSignal): Promise<ResearchCard> {
    return this.request(`/api/agent/sessions/${agentPathId(sessionId)}/research-drafts`, { method: "POST", body: input, signal });
  }
  getToolCall(callId: string, signal?: AbortSignal): Promise<ResearchCard> {
    return this.request(`/api/agent/tool-calls/${agentPathId(callId)}`, { signal });
  }
  confirmResearchToolCall(callId: string, input: { confirmationHash: string; argumentsDigest?: string; projectId?: string; query?: string; days?: ResearchDays }, signal?: AbortSignal): Promise<ResearchCard> {
    return this.request(`/api/agent/tool-calls/${agentPathId(callId)}/confirm`, { method: "POST", body: input, signal });
  }
  rejectResearchToolCall(callId: string, reason?: string, signal?: AbortSignal): Promise<ResearchCard> {
    return this.request(`/api/agent/tool-calls/${agentPathId(callId)}/reject`, { method: "POST", body: reason === undefined ? undefined : { reason }, signal });
  }
  listSessionResearchCards(sessionId: string, signal?: AbortSignal): Promise<{ sessionId: string; cards: ResearchCard[] }> {
    return this.request(`/api/agent/sessions/${agentPathId(sessionId)}/research-cards`, { signal });
  }
}
