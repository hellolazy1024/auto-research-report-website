import { researchValidator as validator } from "./workbench-research-validator";
import {
  AgentHttpClient, agentAbortable, agentAbortError, agentPathId, parseAgentApiError,
  readAgentAuthErrorBody, resolveAgentAuth, type AgentClientOptions,
} from "./workbench-agent-api";
import { AgentApiError, isAgentAbortError, type AgentClientAuthProvider } from "./workbench-agent-contracts";
import type { WorkbenchApi } from "./workbench-api";
import type {
  CancelSkillRun, CreateSkillRun, ResumeSkillRun, SkillArtifact, SkillRunView, SkillSseEnvelope,
} from "./workbench-research-contracts";

export type ProjectEpochToken = { readonly epoch: number; readonly signal: AbortSignal; isCurrent: () => boolean };
/** One guard per mounted project scope. Advancing also cancels readers and pending HTTP. */
export function createProjectEpochGuard() {
  let epoch = 0, controller = new AbortController();
  return {
    capture(): ProjectEpochToken {
      const captured = epoch, signal = controller.signal;
      return { epoch: captured, signal, isCurrent: () => captured === epoch && !signal.aborted };
    },
    advance(): void { controller.abort(); epoch++; controller = new AbortController(); },
  };
}

export type SkillRunInvalidation = { reason: "authorization_expired" | "not_found" | "source_revoked"; runId?: string };
export type SkillRunRequestOptions = {
  signal?: AbortSignal;
  epoch?: ProjectEpochToken;
  projectId?: string;
  onInvalidated?: (notice: SkillRunInvalidation) => void;
};
export type SkillRunStreamOptions = SkillRunRequestOptions & {
  lastEventId?: string | null;
  // Keep delivery synchronous: a slow artifact GET must never hold up a revocation frame.
  onEvent?: (event: SkillSseEnvelope) => void;
  onSnapshotRequired?: (event: Extract<SkillSseEnvelope, { type: "snapshot_required" }>) => void | Promise<void>;
  onSnapshot?: (snapshot: SkillRunView) => void | Promise<void>;
};
export type SkillRunStreamResult = {
  lastEventId: string | null;
  reason: "closed" | "terminal" | "snapshot_required" | "source_revoked";
};
export type SkillRunErrorKind = "authorization_expired" | "write_forbidden" | "not_found" | "conflict"
  | "validation" | "executor_unavailable" | "network" | "unknown";
export function classifySkillRunError(error: unknown): SkillRunErrorKind {
  if (!(error instanceof AgentApiError)) return "unknown";
  const kinds: Partial<Record<number, SkillRunErrorKind>> = { 0: "network", 401: "authorization_expired", 403: "write_forbidden", 404: "not_found",
    409: "conflict", 422: "validation", 503: "executor_unavailable" };
  return kinds[error.status] ?? "unknown";
}
export function isSkillRunBillingPending(code: string | null | undefined): boolean {
  return code === "unknown_pending" || code === "billing_reconciliation_required";
}
export function skillRunErrorMessage(error: unknown): string {
  if (error instanceof AgentApiError && isSkillRunBillingPending(error.code)) return "费用待核销，已禁止自动重跑。请等待费用核销。";
  const messages: Record<SkillRunErrorKind, string> = {
    authorization_expired: "登录授权已过期，请重新登录。", write_forbidden: "当前为只读权限，无法恢复或取消运行。",
    not_found: "运行不存在或已无权访问，已清除本地内容。", conflict: "运行版本或请求标识冲突，请重新读取状态后再操作。",
    validation: "提交内容不符合要求，请检查运行版本和请求参数。", executor_unavailable: "科研执行器尚未接入，暂时无法启动或恢复。",
    network: "连接中断，请重新读取持久状态。", unknown: "读取未完成，请稍后重新读取。",
  };
  return messages[classifySkillRunError(error)];
}

const validRun = validator<SkillRunView>("SkillRunView"), validArtifact = validator<SkillArtifact>("SkillArtifact");
const validEvent = validator<SkillSseEnvelope>("SkillSseEnvelope");
const validCreate = validator<CreateSkillRun>("CreateSkillRun"), validResume = validator<ResumeSkillRun>("ResumeSkillRun");
const validCancel = validator<CancelSkillRun>("CancelSkillRun");
const root = (id: string) => `/api/agent/skill-runs/${agentPathId(id)}`;
const invalidResponse = () => new AgentApiError("Invalid skill run response.", "invalid_response", 200);
function cursor(value: string): number {
  if (!/^[0-9]{1,16}$/.test(value) || !Number.isSafeInteger(Number(value))) {
    throw new AgentApiError("Invalid event cursor.", "invalid_event_cursor", 422, { dispatched: false });
  }
  return Number(value);
}
function runView(value: unknown, scope: { id?: string; sessionId?: string; projectId?: string; manifestId?: string }): SkillRunView {
  if (!validRun(value) || Object.entries(scope).some(([key, expected]) => expected !== undefined && value[key as keyof SkillRunView] !== expected)) throw invalidResponse();
  return value;
}
// Reuse Pilot-1's cookie/CSRF/error transport, including its no-write-retry rule.
class SkillRunTransport extends AgentHttpClient {
  send<T>(path: string, method: "GET" | "POST", body: unknown, signal: AbortSignal, parse: (value: unknown) => T): Promise<T> {
    return this.request(path, { method, body, signal, parse });
  }
}

export class WorkbenchSkillRunsApi {
  private readonly auth: AgentClientAuthProvider;
  private readonly fetchImpl: typeof fetch;
  private readonly controllers = new Set<AbortController>();
  private generation = 0;
  constructor(auth: WorkbenchApi | AgentClientAuthProvider, private readonly options: AgentClientOptions = {}) {
    this.auth = resolveAgentAuth(auth);
    this.fetchImpl = options.fetchImpl ?? globalThis.fetch.bind(globalThis);
  }
  cancelPending(): void { this.generation++; for (const controller of this.controllers) controller.abort(); this.controllers.clear(); }
  clear(): void { this.cancelPending(); }

  private async scoped<T>(options: SkillRunRequestOptions, work: (signal: AbortSignal, check: () => void) => Promise<T>): Promise<T> {
    const controller = new AbortController(), generation = this.generation;
    const authEpoch = this.auth.currentAuthEpoch?.(), csrf = this.auth.getCsrfToken();
    const signals = [options.signal, options.epoch?.signal].filter((signal): signal is AbortSignal => !!signal);
    const abort = () => controller.abort();
    for (const signal of signals) { signal.addEventListener("abort", abort, { once: true }); if (signal.aborted) abort(); }
    this.controllers.add(controller);
    const check = () => {
      if (controller.signal.aborted || generation !== this.generation || options.epoch?.isCurrent() === false
        || authEpoch !== this.auth.currentAuthEpoch?.() || csrf !== this.auth.getCsrfToken()) { abort(); throw agentAbortError(); }
    };
    try { check(); const result = await agentAbortable(work(controller.signal, check), controller.signal); check(); return result; }
    finally { controller.abort(); for (const signal of signals) signal.removeEventListener("abort", abort); this.controllers.delete(controller); }
  }
  private invalidate(response: Response, options: SkillRunRequestOptions, check: () => void, runId?: string) {
    check();
    if (response.status === 401 || response.status === 404) {
      options.onInvalidated?.({ reason: response.status === 401 ? "authorization_expired" : "not_found", runId });
    }
  }
  private http<T>(path: string, method: "GET" | "POST", body: unknown, status: number,
    options: SkillRunRequestOptions, parse: (value: unknown) => T, runId?: string): Promise<T> {
    return this.scoped(options, async (signal, check) => {
      const network = new AbortController(), abortNetwork = () => network.abort();
      signal.addEventListener("abort", abortNetwork, { once: true });
      const fetchImpl: typeof fetch = async (input, init) => {
        const response = await this.fetchImpl(input, { ...init, signal: network.signal }); check();
        // Erase before waiting for an optional error body, which can be slow or unclosed.
        this.invalidate(response, options, check, runId);
        if (response.status === 401 || response.status === 404) {
          const { body } = await readAgentAuthErrorBody(response, signal, this.options); check();
          throw parseAgentApiError(response, body, { dispatched: true, write: method === "POST" });
        }
        if (response.ok && response.status !== status) throw invalidResponse();
        return response;
      };
      try { return await new SkillRunTransport(this.auth, { ...this.options, fetchImpl }).send(path, method, body, signal, parse); }
      finally { network.abort(); signal.removeEventListener("abort", abortNetwork); }
    });
  }
  createSkillRun(sessionId: string, payload: CreateSkillRun, options: SkillRunRequestOptions = {}): Promise<SkillRunView> {
    if (!validCreate(payload)) return Promise.reject(new AgentApiError("Invalid create payload.", "invalid_request", 422, { dispatched: false }));
    return this.http(`/api/agent/sessions/${agentPathId(sessionId)}/skill-runs`, "POST", payload, 202, options,
      value => runView(value, { sessionId, projectId: options.projectId, manifestId: payload.manifestId }));
  }
  getSkillRun(runId: string, options: SkillRunRequestOptions = {}): Promise<SkillRunView> {
    return this.http(root(runId), "GET", undefined, 200, options, value => runView(value, { id: runId, projectId: options.projectId }), runId);
  }
  resumeSkillRun(runId: string, payload: ResumeSkillRun, options: SkillRunRequestOptions = {}): Promise<SkillRunView> {
    if (!validResume(payload)) return Promise.reject(new AgentApiError("Invalid resume payload.", "invalid_request", 422, { dispatched: false }));
    return this.http(`${root(runId)}/resume`, "POST", payload, 202, options, value => runView(value, { id: runId, projectId: options.projectId }), runId);
  }
  cancelSkillRun(runId: string, payload: CancelSkillRun, options: SkillRunRequestOptions = {}): Promise<SkillRunView> {
    if (!validCancel(payload)) return Promise.reject(new AgentApiError("Invalid cancel payload.", "invalid_request", 422, { dispatched: false }));
    return this.http(`${root(runId)}/cancel`, "POST", payload, 200, options, value => runView(value, { id: runId, projectId: options.projectId }), runId);
  }
  getSkillArtifact(runId: string, artifactId: string, options: SkillRunRequestOptions = {}): Promise<SkillArtifact> {
    return this.http(`${root(runId)}/artifacts/${agentPathId(artifactId)}`, "GET", undefined, 200, options, value => {
      if (!validArtifact(value) || value.runId !== runId || value.id !== artifactId) throw invalidResponse();
      return value;
    }, runId);
  }

  /** One authenticated connection. Reconnect with the returned cursor; never rerun a stage. */
  streamSkillRunEvents(runId: string, options: SkillRunStreamOptions = {}): Promise<SkillRunStreamResult> {
    const path = `${root(runId)}/events`;
    let lastEventId = options.lastEventId ?? null;
    if (lastEventId !== null) cursor(lastEventId);
    return this.scoped(options, async (signal, check) => {
      const response = await agentAbortable(this.fetchImpl(path, {
        method: "GET", headers: { Accept: "text/event-stream", ...(lastEventId !== null ? { "Last-Event-ID": lastEventId } : {}) },
        credentials: "include", cache: "no-store", redirect: "error", signal,
      }), signal);
      check(); this.invalidate(response, options, check, runId);
      if (!response.ok) {
        const { body } = await readAgentAuthErrorBody(response, signal, this.options); check();
        const error = parseAgentApiError(response, body);
        if (error.authLost) { this.auth.onAuthLost?.(error); if (this.options.onAuthLost !== this.auth.onAuthLost) this.options.onAuthLost?.(error); }
        throw error;
      }
      if (response.status !== 200 || !/^text\/event-stream(?:;|$)/i.test(response.headers.get("Content-Type") ?? "") || !response.body) throw invalidResponse();
      const reader = response.body.getReader(), decoder = new TextDecoder();
      let buffer = "", frame: string[] = [], frameSize = 0, terminal = false;
      const cancel = () => { void reader.cancel().catch(() => undefined); };
      signal.addEventListener("abort", cancel, { once: true });
      const dispatch = async (): Promise<SkillRunStreamResult["reason"] | undefined> => {
        const lines = frame; frame = []; frameSize = 0;
        let id: string | undefined, name: string | undefined;
        const data: string[] = [];
        for (const line of lines) {
          if (line.startsWith(":")) continue;
          const colon = line.indexOf(":"), field = colon < 0 ? line : line.slice(0, colon);
          const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "");
          if (field === "data") data.push(value); else if (field === "id") id = value; else if (field === "event") name = value;
        }
        if (!data.length) return;
        let event: unknown;
        try { event = JSON.parse(data.join("\n")); } catch { throw invalidResponse(); }
        if (!validEvent(event) || event.runId !== runId || (name !== undefined && name !== event.type)
          || (id !== undefined && cursor(id) !== event.seq)) throw invalidResponse();
        check();
        // Privacy receipts take priority over replay cursors and buffered later frames.
        if (event.type === "source.revoked") {
          buffer = ""; frame = [];
          options.onInvalidated?.({ reason: "source_revoked", runId });
          return "source_revoked";
        }
        if (event.type === "snapshot_required") {
          if (event.data.snapshotPath !== root(runId)) throw invalidResponse();
          await options.onSnapshotRequired?.(event); check();
          const snapshot = await this.getSkillRun(runId, { ...options, signal }); check();
          await options.onSnapshot?.(snapshot); check();
          lastEventId = String(event.seq);
          return "snapshot_required";
        }
        if (lastEventId !== null && event.seq <= cursor(lastEventId)) return;
        lastEventId = String(event.seq);
        options.onEvent?.(event); check();
        if (event.type === "run.terminal") terminal = true;
      };
      try {
        while (true) {
          const { done, value } = await agentAbortable(reader.read(), signal); check();
          if (done) return { lastEventId, reason: terminal ? "terminal" : "closed" };
          buffer += decoder.decode(value, { stream: true });
          // Bound incomplete lines and frames, rather than the size of a network chunk.
          while (true) {
            const end = buffer.search(/[\r\n]/);
            if (end < 0 || (buffer[end] === "\r" && end === buffer.length - 1)) break;
            const line = buffer.slice(0, end), width = buffer.slice(end, end + 2) === "\r\n" ? 2 : 1;
            buffer = buffer.slice(end + width);
            frameSize += line.length;
            if (frameSize > 1_048_576) throw invalidResponse();
            if (line) frame.push(line);
            else { const reason = await dispatch(); if (reason) return { lastEventId, reason }; }
          }
          if (buffer.length > 1_048_576) throw invalidResponse();
        }
      } catch (error) {
        check();
        if (isAgentAbortError(error) || error instanceof AgentApiError) throw error;
        throw new AgentApiError("Event stream interrupted.", "network_error", 0);
      } finally {
        buffer = ""; frame = []; signal.removeEventListener("abort", cancel);
        await reader.cancel().catch(() => undefined); reader.releaseLock();
      }
    });
  }
}
