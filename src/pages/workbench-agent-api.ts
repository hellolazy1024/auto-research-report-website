import { normalizeAgentParagraphs } from "./workbench-agent-paragraphs";
import { WorkbenchApi } from "./workbench-api";
import { AGENT_SKILL_LABELS, normalizeRequestedSkill } from "./workbench-agent-skills";
import {
  AgentApiError, createAgentAuthProvider, isAgentAbortError,
  type AgentClientAuthProvider, type AgentSession, type AgentSessionDetail, type AgentSessionListPage,
  type AgentMessage, type AgentTurn, type AgentUsageSummary, type CreateAgentTurnInput, type MemoryMode,
  type ProjectKnowledgeSettings, type ResearchCard, type ResearchDays, type AgentWriteOptions,
  type StructuredReferenceChip, type AgentSkillName, type TurnEvidence,
} from "./workbench-agent-contracts";

export interface AgentClientOptions {
  fetchImpl?: typeof fetch; onAuthLost?: (error: AgentApiError) => void;
  errorBodyTimeoutMs?: number;
  sleep?: (milliseconds: number, signal?: AbortSignal) => Promise<void>;
  xhrFactory?: () => XMLHttpRequest;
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
  return new AgentApiError(code === "local_file_context_too_large" ? "所选内容超出本轮可处理范围，请缩小页码或问题范围；如勾选了多份文件，可适当减少选中文件。" : typeof detail.message === "string" ? detail.message : "The request could not be completed.", code, response.status, {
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
  method?: "GET" | "HEAD" | "POST" | "PUT" | "PATCH" | "DELETE"; body?: unknown; signal?: AbortSignal;
  idempotencyKey?: string; headers?: Record<string, string>; parse?: (value: unknown) => T;
  rawBody?: Blob; responseType?: "blob" | "none"; priority?: "auto" | "low"; onUploadProgress?: (loaded: number, total: number) => void;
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
  private uploadRequest(path: string, init: RequestInit, progress: (loaded: number, total: number) => void): Promise<Response> {
    return new Promise((resolve, reject) => {
      const xhr = this.options.xhrFactory?.() ?? new XMLHttpRequest(), signal = init.signal;
      const abort = () => { xhr.abort(); reject(agentAbortError()); };
      const cleanup = () => signal?.removeEventListener("abort", abort);
      xhr.open(init.method || "POST", path); xhr.withCredentials = true; xhr.responseType = "arraybuffer";
      for (const [key, value] of Object.entries(init.headers || {})) xhr.setRequestHeader(key, String(value));
      xhr.upload.onprogress = event => { if (!signal?.aborted) progress(event.loaded, event.lengthComputable ? event.total : (init.body as Blob).size); };
      xhr.onerror = () => { cleanup(); reject(new TypeError("Upload connection failed")); };
      xhr.onabort = () => { cleanup(); reject(agentAbortError()); };
      xhr.onload = () => {
        cleanup();
        // XHR follows redirects; reject a redirected upload instead of accepting an HTML login page.
        if (xhr.responseURL && xhr.responseURL !== new URL(path, location.origin).href) { reject(new TypeError("Upload redirected")); return; }
        resolve(new Response(xhr.response, { status: xhr.status, headers: Object.fromEntries(xhr.getAllResponseHeaders().trim().split(/[\r\n]+/).filter(Boolean).map(line => {
          const colon = line.indexOf(":"); return [line.slice(0, colon).trim(), line.slice(colon + 1).trim()];
        })) }));
      };
      signal?.addEventListener("abort", abort, { once: true });
      if (signal?.aborted) abort(); else xhr.send(init.body as Blob);
    });
  }

  protected async request<T>(path: string, options: RequestOptions<T> = {}): Promise<T> {
    if (!/^\/api\/(?:agent\/|notes\/|admin\/local-files\/)/.test(path) || /[\u0000-\u001f\u007f\\#]/.test(path)) {
      throw new AgentApiError("Invalid request path.", "invalid_request", 400, { dispatched: false });
    }
    const method = options.method ?? "GET", write = method !== "GET" && method !== "HEAD";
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
      let body: string | Blob | undefined = options.rawBody;
      if (options.body !== undefined) {
        try { body = JSON.stringify(options.body); }
        catch { throw new AgentApiError("Invalid request body.", "invalid_request", 400, { dispatched: false, write }); }
        headers["Content-Type"] = "application/json";
      }
      check();
      dispatched = true;
      const init = { method, headers, body, signal: controller.signal, credentials: "include" as const, cache: "no-store" as const, redirect: "error" as const, ...(options.priority ? { priority: options.priority } : {}) };
      const response = await agentAbortable(options.onUploadProgress && options.rawBody
        ? this.uploadRequest(path, init, options.onUploadProgress) : this.fetchImpl(path, init), controller.signal);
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
      if (response.ok && options.responseType === "none") return undefined as T;
      if (response.ok && options.responseType === "blob") {
        const blob = await agentAbortable(response.blob(), controller.signal); check(); return blob as T;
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
      } catch (cause) {
        if (cause instanceof AgentApiError) throw cause;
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

function stringIds(value: unknown): string[] {
  if (!Array.isArray(value) || value.length > 100 || value.some(id => typeof id !== "string" || !id)) throw new Error("Invalid excluded file IDs");
  return [...new Set(value)] as string[];
}
function requiredString(value: unknown): string {
  if (typeof value !== "string") throw new Error("Expected string");
  return value;
}
function normalizeTurnReferences(value: unknown): StructuredReferenceChip[] {
  if (!Array.isArray(value)) throw new Error("Invalid turn references");
  return value.map(ref => {
    if (!agentObject(ref) || typeof ref.id !== "string" || typeof ref.label !== "string"
      || !["report", "section", "note", "daily_report", "public_selection", "local_file"].includes(String(ref.kind))) throw new Error("Invalid reference");
    const chip: Record<string, string> = { id: ref.id, label: ref.label, kind: String(ref.kind) };
    for (const key of ["reportId", "reportVersion", "jsonPointer", "sectionId", "sectionTitle", "nodeId", "noteId", "dailyReportId", "studyId", "anchor", "fileId", "parseVersion"]) {
      if (ref[key] !== undefined) chip[key] = requiredString(ref[key]);
    }
    return chip as unknown as StructuredReferenceChip;
  });
}
/** Only the public recovery DTO crosses into UI state, never runtime metadata. */
export function normalizeAgentTurn(value: unknown, expectedSessionId?: string, expectedTurnId?: string): AgentTurn {
  if (!agentObject(value)) throw new Error("Invalid turn");
  const turnId = requiredString(value.turnId), sessionId = requiredString(value.sessionId);
  const state = value.state === "reserved" ? "prepared" : value.state;
  if ((expectedSessionId !== undefined && sessionId !== expectedSessionId) || (expectedTurnId !== undefined && turnId !== expectedTurnId)
    || !["prepared", "running", "completed", "failed", "cancelled"].includes(String(state))) throw new Error("Invalid turn");
  const nullableString = (key: string) => value[key] == null ? null : requiredString(value[key]);
  const boolean = (key: string) => { if (value[key] !== undefined && typeof value[key] !== "boolean") throw new Error("Invalid boolean"); return value[key] === true; };
  const eventsUrl = value.eventsUrl === undefined ? `/api/agent/turns/${agentPathId(turnId)}/events` : requiredString(value.eventsUrl);
  if (eventsUrl !== `/api/agent/turns/${agentPathId(turnId)}/events`) throw new Error("Invalid events URL");
  const lastEventId = nullableString("lastEventId");
  if (lastEventId !== null && (!lastEventId.startsWith(`${turnId}:`) || !/^[1-9]\d*$/.test(lastEventId.slice(turnId.length + 1)))) throw new Error("Invalid event cursor");
  const settlementState = value.settlementState ?? "pending", replayStartSeq = value.replayStartSeq ?? 1;
  if (!["pending", "settled"].includes(String(settlementState)) || !Number.isSafeInteger(replayStartSeq) || Number(replayStartSeq) < 1) throw new Error("Invalid recovery state");
  const createdAt = value.createdAt === undefined ? "" : requiredString(value.createdAt), completedAt = nullableString("completedAt");
  if ((createdAt && !Number.isFinite(Date.parse(createdAt))) || (completedAt !== null && !Number.isFinite(Date.parse(completedAt)))) throw new Error("Invalid timestamp");
  const references = normalizeTurnReferences(value.references ?? []), referencesUnavailable = boolean("referencesUnavailable");
  let retryInput: AgentTurn["retryInput"] = null;
  if (value.retryInput != null) {
    const input = value.retryInput;
    if (!agentObject(input) || typeof input.message !== "string" || !input.message.trim()
      || (input.tool !== undefined && (typeof input.tool !== "string" || !Object.hasOwn(AGENT_SKILL_LABELS, input.tool)))
      || (input.arguments !== undefined && !agentObject(input.arguments))) throw new Error("Invalid retry input");
    retryInput = { message: input.message, references: normalizeTurnReferences(input.references),
      ...(input.excludedFileIds !== undefined ? { excludedFileIds: stringIds(input.excludedFileIds) } : {}),
      ...(input.tool !== undefined ? { tool: input.tool as AgentSkillName } : {}), ...(input.arguments !== undefined ? { arguments: input.arguments as Record<string, unknown> } : {}) };
  }
  const retryable = boolean("retryable") && ["failed", "cancelled"].includes(String(state)) && settlementState === "settled" && !referencesUnavailable && retryInput !== null;
  return { turnId, sessionId, state: state as AgentTurn["state"], errorCode: nullableString("errorCode"), retryable,
    settlementState: settlementState as AgentTurn["settlementState"], lastEventId, eventsUrl, createdAt, completedAt,
    userMessageId: nullableString("userMessageId"), requestedSkill: normalizeRequestedSkill(value.requestedSkill),
    ...(value.sourceNotices !== undefined ? { sourceNotices: (() => {
      if (!Array.isArray(value.sourceNotices) || value.sourceNotices.length > 100 || value.sourceNotices.some(notice => !agentObject(notice) || typeof notice.fileId !== "string" || !["deleted", "scope_unavailable"].includes(String(notice.sourceState)))) throw new Error("Invalid source notices");
      return value.sourceNotices.map(notice => ({ fileId: notice.fileId, sourceState: notice.sourceState, message: notice.sourceState === "deleted" ? "来源已删除" : "当前范围不可用" }));
    })() } : {}), references, ...(value.excludedFileIds !== undefined ? { excludedFileIds: stringIds(value.excludedFileIds) } : {}), referencesUnavailable, replayStartSeq: Number(replayStartSeq), retryInput: retryable ? retryInput : null };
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
      requestedSkill: !redacted && row.role === "user" ? normalizeRequestedSkill(row.requestedSkill) : null,
      ...(redacted !== undefined ? { sourceRedacted: redacted } : {}),
      ...(!redacted && row.paragraphs !== undefined ? { paragraphs: normalizeAgentParagraphs(row.paragraphs) } : {}),
      ...(!redacted && row.citations !== undefined ? { citations: row.citations as AgentMessage["citations"] } : {}),
      ...(!redacted && typeof row.citationNotice === "string" ? { citationNotice: row.citationNotice } : {}),
      ...(!redacted && row.references !== undefined ? { references: row.references as AgentMessage["references"] } : {}),
    };
  });
  if (value.turns !== undefined && !Array.isArray(value.turns)) throw new Error("Invalid turns");
  const turns = (value.turns ?? []) as unknown[];
  if (value.turnsNextCursor != null && typeof value.turnsNextCursor !== "string") throw new Error("Invalid turns cursor");
  return { ...value, messages, turns: turns.map(turn => normalizeAgentTurn(turn, sessionId)), turnsNextCursor: value.turnsNextCursor ?? null } as AgentSessionDetail;
}

export interface ResearchReportOrigin { sessionId: string; projectId: string | null; callId: string; }
export class WorkbenchAgentApi extends AgentHttpClient {
  getReportOrigin(projectId: string, jobId: string, signal?: AbortSignal): Promise<ResearchReportOrigin | null> {
    return this.request(`/api/agent/projects/${agentPathId(projectId)}/jobs/${agentPathId(jobId)}/origin`, { signal, parse: value => {
      if (!agentObject(value)) throw new Error("Invalid report origin");
      if (value.source === null) return null;
      if (!agentObject(value.source)) throw new Error("Invalid report origin");
      const { sessionId, projectId, callId } = value.source;
      const id = (value: unknown) => { const result = requiredString(value); agentPathId(result); return result; };
      return { sessionId: id(sessionId), projectId: projectId === null ? null : id(projectId), callId: id(callId) };
    } });
  }
  listSessions(params: { studyId?: string | null; standaloneOnly?: boolean; limit?: number; offset?: number } = {}, signal?: AbortSignal): Promise<AgentSessionListPage> {
    return this.request(`/api/agent/sessions${agentQuery(params)}`, { signal });
  }
  createSession(input: { title?: string; studyId?: string | null; memoryMode?: MemoryMode; consentVersion?: string | null; reuseEmpty?: boolean }, signal?: AbortSignal): Promise<AgentSession> {
    return this.request("/api/agent/sessions", { method: "POST", body: input, signal });
  }
  getSession(sessionId: string, signal?: AbortSignal, params: { turnsLimit?: number; turnsCursor?: string } = {}): Promise<AgentSessionDetail> {
    if (params.turnsLimit !== undefined && (!Number.isSafeInteger(params.turnsLimit) || params.turnsLimit < 1)) {
      throw new AgentApiError("Invalid turns limit.", "invalid_request", 400, { dispatched: false });
    }
    const query = agentQuery({ turns_limit: params.turnsLimit === undefined ? undefined : Math.min(100, params.turnsLimit), turns_cursor: params.turnsCursor });
    return this.request(`/api/agent/sessions/${agentPathId(sessionId)}${query}`, { signal, parse: value => normalizeAgentSessionDetail(value, sessionId) });
  }
  renameSession(sessionId: string, title: string, signal?: AbortSignal): Promise<AgentSession> {
    return this.request(`/api/agent/sessions/${agentPathId(sessionId)}`, { method: "PATCH", body: { title }, signal });
  }
  moveSession(sessionId: string, studyId: string | null, signal?: AbortSignal, expectedStudyId?: string | null): Promise<AgentSession> {
    const target = studyId === null ? null : agentPathId(studyId);
    const expected = expectedStudyId == null ? expectedStudyId : agentPathId(expectedStudyId);
    return this.request(`/api/agent/sessions/${agentPathId(sessionId)}/project`, {
      method: "PATCH", body: { studyId: target, ...(expected !== undefined ? { expectedStudyId: expected } : {}) },
      signal, parse: value => {
        if (!agentObject(value) || value.sessionId !== sessionId || value.studyId !== studyId) throw new Error("Invalid moved session");
        return value as unknown as AgentSession;
      },
    });
  }
  async deleteSession(sessionId: string, signal?: AbortSignal): Promise<void> {
    await this.request(`/api/agent/sessions/${agentPathId(sessionId)}`, { method: "DELETE", signal });
  }
  createTurn(sessionId: string, input: CreateAgentTurnInput, options: AgentWriteOptions): Promise<AgentTurn> {
    // These tools resolve report IDs from the chips. Omitting arguments makes the
    // server default to { query: message }, which neither report tool accepts.
    const reportTool = input.tool === "decompose_report" || input.tool === "compare_reports";
    const body = reportTool && input.arguments === undefined && input.references?.some(ref => ref.kind === "report" || ref.kind === "section")
      ? { ...input, arguments: {} } : input;
    return this.request(`/api/agent/sessions/${agentPathId(sessionId)}/turns`, { method: "POST", body, ...options, parse: value => normalizeAgentTurn(value, sessionId) });
  }
  getTurn(turnId: string, signal?: AbortSignal): Promise<AgentTurn> {
    return this.request(`/api/agent/turns/${agentPathId(turnId)}`, { signal, parse: value => normalizeAgentTurn(value, undefined, turnId) });
  }
  getTurnSources(turnId: string, signal?: AbortSignal): Promise<TurnEvidence> {
    return this.request(`/api/agent/turns/${agentPathId(turnId)}/sources`, { signal, parse: value => {
      if (!agentObject(value) || value.turnId !== turnId || typeof value.sessionId !== "string" || !Array.isArray(value.hits)
        || !["ready", "unavailable", "not_recorded"].includes(String(value.status))) throw new Error("Invalid turn evidence");
      if (value.hits.length > 50 || (value.status !== "ready" && value.hits.length > 0) || value.hits.some(hit =>
        !agentObject(hit) || ["resourceId", "text", "sourceId", "sourcePath", "title"].some(key => typeof hit[key] !== "string")
        || typeof hit.sourceArchived !== "boolean" || !Number.isInteger(hit.level))) throw new Error("Invalid evidence hit");
      return value as unknown as TurnEvidence;
    } });
  }
  cancelTurn(turnId: string, signal?: AbortSignal): Promise<AgentTurn> {
    return this.request(`/api/agent/turns/${agentPathId(turnId)}/cancel`, { method: "POST", signal, parse: value => normalizeAgentTurn(value, undefined, turnId) });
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
