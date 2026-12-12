import type { WorkbenchApi } from "./workbench-api";
import { normalizeRequestedSkill } from "./workbench-agent-skills";
import {
  AGENT_SSE_EVENT_TYPES, AgentApiError, isAgentAbortError,
  type AgentClientAuthProvider, type AgentSSEEvent, type AgentTurn,
} from "./workbench-agent-contracts";
import {
  WorkbenchAgentApi, agentAbortable, agentAbortError, agentObject, agentPathId,
  parseAgentApiError, readAgentAuthErrorBody, resolveAgentAuth, type AgentClientOptions,
} from "./workbench-agent-api";

export const MAX_SSE_FRAME_BYTES = 65_536;
const RECONNECT_DELAYS = [250, 500, 1000, 2000, 3000] as const;
export type AgentStreamState = "reconnecting" | "connected" | "completed" | "cancelled" | "failed";
export interface AgentTurnStreamResult {
  state: "completed" | "cancelled";
  lastEventId: string | null;
  completion?: Extract<AgentSSEEvent, { event: "turn.completed" }>;
}
export interface AgentTurnStreamHandle {
  cancelTurn(): Promise<AgentTurn | void>;
  abort(): void;
  done: Promise<AgentTurnStreamResult>;
  getLastEventId(): string | null;
}
export interface AgentStreamOptions extends AgentClientOptions {
  turnId: string; eventsUrl?: string; lastEventId?: string | null; signal?: AbortSignal;
  onEvent?: (event: AgentSSEEvent) => void;
  onStateChange?: (state: AgentStreamState) => void;
  onError?: (error: AgentApiError) => void;
  reconnectWindowMs?: number;
  initialConnectTimeoutMs?: number;
  sleep?: (milliseconds: number, signal?: AbortSignal) => Promise<void>;
  now?: () => number;
}
function invalidFrame(): AgentApiError {
  return new AgentApiError("Invalid event stream frame.", "invalid_response", 200, { failureCategory: "status_unknown", retryable: false });
}
function oversizedFrame(): AgentApiError {
  return new AgentApiError("Event stream frame exceeds the byte limit.", "frame_too_large", 200, { failureCategory: "status_unknown", retryable: false });
}
export function validateAgentEventsUrl(turnId: string, eventsUrl?: string): string {
  const expected = `/api/agent/turns/${agentPathId(turnId)}/events`;
  if (eventsUrl !== undefined && eventsUrl !== expected) {
    throw new AgentApiError("Invalid event stream URL.", "invalid_request", 400, { dispatched: false });
  }
  return expected;
}
export function parseAgentLastEventId(turnId: string, id: string): number {
  const prefix = `${turnId}:`;
  if (!id.startsWith(prefix) || !/^[1-9]\d*$/.test(id.slice(prefix.length))) throw invalidFrame();
  const seq = Number(id.slice(prefix.length));
  if (!Number.isSafeInteger(seq)) throw invalidFrame();
  return seq;
}
/** The backend puts id/event in SSE fields, not in the JSON data envelope. */
export function parseAgentSSEFrame(frame: string, turnId: string): AgentSSEEvent | null {
  if (new TextEncoder().encode(frame).byteLength > MAX_SSE_FRAME_BYTES) throw oversizedFrame();
  let id: string | undefined, event: string | undefined;
  const data: string[] = [];
  for (const line of frame.split(/\r\n|\r|\n/)) {
    if (!line || line.startsWith(":")) continue;
    const colon = line.indexOf(":");
    const field = colon < 0 ? line : line.slice(0, colon);
    const raw = colon < 0 ? "" : line.slice(colon + 1);
    const value = raw.startsWith(" ") ? raw.slice(1) : raw;
    if (field === "data") data.push(value);
    if (field === "id") { if (id !== undefined) throw invalidFrame(); id = value; }
    if (field === "event") { if (event !== undefined) throw invalidFrame(); event = value; }
  }
  if (!data.length) return null;
  let envelope: unknown;
  try { envelope = JSON.parse(data.join("\n")); } catch { throw invalidFrame(); }
  if (!agentObject(envelope) || envelope.v !== 1 || envelope.turnId !== turnId
    || !Number.isSafeInteger(envelope.seq) || (envelope.seq as number) < 1
    || id !== `${turnId}:${envelope.seq}` || typeof envelope.at !== "string"
    || !AGENT_SSE_EVENT_TYPES.includes(event as typeof AGENT_SSE_EVENT_TYPES[number])
    || !agentObject(envelope.payload)) throw invalidFrame();
  // If a future producer repeats metadata inside data, it must agree with the frame.
  if ((envelope.id !== undefined && envelope.id !== id) || (envelope.event !== undefined && envelope.event !== event)) throw invalidFrame();
  const payload = envelope.payload;
  if (event === "thinking.delta" && (Object.keys(payload).length !== 2
    || !["planning", "searching", "retrieving", "synthesizing", "verifying", "finalizing"].includes(String(payload.phase))
    || !["started", "in_progress", "completed"].includes(String(payload.status)))) throw invalidFrame();
  if (event === "turn.completed" && (Object.keys(payload).length !== 2
    || !["completed", "cancelled", "failed"].includes(String(payload.status))
    || !["pending", "settled"].includes(String(payload.settlementState)))) throw invalidFrame();
  if (event === "message.delta" && (typeof payload.messageId !== "string" || typeof payload.text !== "string")) throw invalidFrame();
  if ((event === "message.delta" || event === "citation.attached") && payload.paragraphIndex !== undefined
    && (!Number.isSafeInteger(payload.paragraphIndex) || Number(payload.paragraphIndex) < 0)) throw invalidFrame();
  if (event === "error" && (typeof payload.code !== "string" || typeof payload.message !== "string")) throw invalidFrame();
  if (event === "turn.started" && payload.requestedSkill !== undefined) payload.requestedSkill = normalizeRequestedSkill(payload.requestedSkill);
  return { id, event, v: 1, turnId, seq: envelope.seq, at: envelope.at, payload } as AgentSSEEvent;
}

/** Bounded byte framing, independent of fetch. Delimiters count toward the limit.
 * CR is held until the next byte, so a split CRLF counts as one line ending.
 * The generator lets consumers stop at a terminal frame even in a large chunk.
 */
export class AgentSSEFrameParser {
  private readonly bytes = new Uint8Array(MAX_SSE_FRAME_BYTES);
  private decoder = new TextDecoder("utf-8", { fatal: true });
  private decoded = "";
  private decodedBytes = 0;
  private size = 0;
  private lineSize = 0;
  private pendingCR = false;
  private append(byte: number): void {
    if (this.size === MAX_SSE_FRAME_BYTES) throw oversizedFrame();
    this.bytes[this.size++] = byte;
  }
  private endLine(): string | undefined {
    const blank = this.lineSize === 0;
    this.lineSize = 0;
    if (!blank) return;
    let frame: string;
    try {
      frame = this.decoded + this.decoder.decode(this.bytes.subarray(this.decodedBytes, this.size), { stream: true }) + this.decoder.decode();
    } catch { throw invalidFrame(); }
    this.size = this.decodedBytes = 0;
    this.decoded = "";
    return frame;
  }
  *push(chunk: Uint8Array): Generator<string> {
    for (const byte of chunk) {
      const previousCR = this.pendingCR;
      if (this.pendingCR) {
        this.pendingCR = false;
        if (byte === 10) {
          this.append(byte);
          const frame = this.endLine();
          if (frame !== undefined) yield frame;
          continue;
        }
        const frame = this.endLine();
        if (frame !== undefined) yield frame;
      }
      this.append(byte);
      if (byte === 13) {
        // Consecutive CRs are a complete CR-only delimiter immediately; do not
        // wait for another network chunk to deliver a terminal event.
        if (previousCR && this.lineSize === 0) {
          const frame = this.endLine();
          if (frame !== undefined) yield frame;
        } else this.pendingCR = true;
      }
      else if (byte === 10) {
        const frame = this.endLine();
        if (frame !== undefined) yield frame;
      } else this.lineSize++;
    }
    // Decode only bytes already admitted by the frame budget. TextDecoder keeps
    // incomplete UTF-8 code points across reads, including one-byte chunks.
    try { this.decoded += this.decoder.decode(this.bytes.subarray(this.decodedBytes, this.size), { stream: true }); }
    catch { throw invalidFrame(); }
    this.decodedBytes = this.size;
  }
  *finish(): Generator<string> {
    if (this.pendingCR) {
      this.pendingCR = false;
      const frame = this.endLine();
      if (frame !== undefined) yield frame;
    }
    // EOF without a blank line is incomplete and must be replayed by the server.
    this.size = this.lineSize = this.decodedBytes = 0;
    this.decoded = "";
    this.decoder = new TextDecoder("utf-8", { fatal: true });
  }
}
function sleepWithAbort(milliseconds: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const cleanup = () => signal?.removeEventListener("abort", abort);
    const timer = setTimeout(() => { cleanup(); resolve(); }, milliseconds);
    const abort = () => { clearTimeout(timer); cleanup(); reject(agentAbortError()); };
    signal?.addEventListener("abort", abort, { once: true });
    if (signal?.aborted) abort();
  });
}
function disconnected(): AgentApiError {
  return new AgentApiError("The stream ended before completion; check the existing turn status.", "stream_disconnected", 0, { failureCategory: "status_unknown", retryable: false });
}

export function streamAgentTurn(auth: WorkbenchApi | AgentClientAuthProvider, options: AgentStreamOptions): AgentTurnStreamHandle {
  return startStream(resolveAgentAuth(auth), options);
}
function startStream(auth: AgentClientAuthProvider, options: AgentStreamOptions, cancellationApi?: WorkbenchAgentApi): AgentTurnStreamHandle {
  const url = validateAgentEventsUrl(options.turnId, options.eventsUrl);
  let lastEventId = options.lastEventId ?? null;
  let lastSeq = lastEventId ? parseAgentLastEventId(options.turnId, lastEventId) : 0;
  const epoch = auth.currentAuthEpoch?.(), csrf = auth.getCsrfToken();
  const controller = new AbortController();
  const fetchImpl = options.fetchImpl ?? globalThis.fetch.bind(globalThis);
  const now = options.now ?? Date.now, sleep = options.sleep ?? sleepWithAbort;
  const reconnectWindow = Math.min(15_000, Math.max(0, options.reconnectWindowMs ?? 15_000));
  if (!Number.isFinite(reconnectWindow)) throw new AgentApiError("Invalid reconnect window.", "invalid_request", 400, { dispatched: false });
  const initialConnectTimeout = Math.min(60_000, Math.max(1, options.initialConnectTimeoutMs ?? 15_000));
  if (!Number.isFinite(initialConnectTimeout)) throw new AgentApiError("Invalid initial connect timeout.", "invalid_request", 400, { dispatched: false });
  const api = cancellationApi ?? new WorkbenchAgentApi(auth, options);
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
  let completion: Extract<AgentSSEEvent, { event: "turn.completed" }> | undefined;
  let cancellation: Promise<AgentTurn | void> | undefined;
  let state: AgentStreamState | undefined;
  let disconnectAt: number | undefined, retry = 0;
  const changeState = (next: AgentStreamState) => {
    if (state !== next) { state = next; options.onStateChange?.(next); }
  };
  const closeReader = () => { if (reader) void reader.cancel().catch(() => undefined); };
  const stopStream = () => { controller.abort(); closeReader(); };
  const abort = () => { stopStream(); if (!cancellationApi) api.cancelPending(); };
  const currentAuth = () => epoch === auth.currentAuthEpoch?.() && csrf === auth.getCsrfToken();
  const check = () => {
    if (!currentAuth()) { abort(); throw agentAbortError(); }
    if (controller.signal.aborted) throw agentAbortError();
  };
  const notifyAuthLost = (error: AgentApiError) => {
    abort();
    try { auth.onAuthLost?.(error); }
    finally { if (options.onAuthLost !== auth.onAuthLost) options.onAuthLost?.(error); }
  };
  const consume = (frame: string, recovered: () => void): void => {
    check();
    const event = parseAgentSSEFrame(frame, options.turnId);
    if (!event) {
      // Only a complete server heartbeat proves recovery; id-only or partial
      // frames must not extend the reconnect budget or advance the cursor.
      if (/^: ping(?:\r\n|\r|\n){2}$/.test(frame)) recovered();
      return;
    }
    if (completion || event.seq <= lastSeq) return;
    recovered();
    lastSeq = event.seq;
    lastEventId = event.id;
    if (event.event === "error" && ["unauthenticated", "authz_stale", "forbidden"].includes(event.payload.code)) {
      throw new AgentApiError(event.payload.message, event.payload.code, event.payload.code === "forbidden" ? 403 : 401, {
        authLost: true, traceId: event.payload.traceId, details: { ...event.payload },
      });
    }
    if (event.event === "turn.completed") { completion = event; closeReader(); }
    options.onEvent?.(event);
  };
  if (options.signal?.aborted) abort(); else options.signal?.addEventListener("abort", abort, { once: true });
  const done = (async (): Promise<AgentTurnStreamResult> => {
    try {
      while (!completion) {
        check();
        if (!csrf) throw new AgentApiError("Authentication is required.", "unauthenticated", 401, { dispatched: false });
        if (disconnectAt !== undefined && now() - disconnectAt >= reconnectWindow) throw disconnected();
        const connection = new AbortController();
        const abortConnection = () => connection.abort();
        controller.signal.addEventListener("abort", abortConnection, { once: true });
        let timedOut = false;
        const connectTimer = setTimeout(() => { timedOut = true; abortConnection(); },
          disconnectAt === undefined ? initialConnectTimeout : Math.max(0, reconnectWindow - (now() - disconnectAt)));
        const recovered = () => { disconnectAt = undefined; retry = 0; clearTimeout(connectTimer); };
        let failure: unknown;
        try {
          const headers: Record<string, string> = { Accept: "text/event-stream", "X-CSRF-Token": csrf };
          if (lastEventId) headers["Last-Event-ID"] = lastEventId;
          const response = await agentAbortable(fetchImpl(url, {
            method: "POST", headers, signal: connection.signal, credentials: "include", cache: "no-store", redirect: "error",
          }), connection.signal);
          check();
          // Initial headers have their own deadline. A reconnect must still
          // deliver an event/heartbeat; HTTP 200 alone cannot reset its budget.
          // Auth errors retain their separate bounded diagnostic-body timeout.
          if (disconnectAt === undefined || response.status === 401 || response.status === 403) clearTimeout(connectTimer);
          if (response.status !== 200) {
            let body: unknown;
            if (response.status === 401 || response.status === 403) {
              ({ body } = await readAgentAuthErrorBody(response, connection.signal, { ...options, sleep }));
            } else {
              try { body = await agentAbortable(response.json(), connection.signal); } catch { check(); }
            }
            check();
            const error = parseAgentApiError(response, body, { dispatched: true });
            if (response.status === 401 || response.status === 403) {
              throw new AgentApiError(error.message, error.code, error.status, { ...error, authLost: true });
            }
            throw error;
          }
          if (!response.headers.get("Content-Type")?.toLowerCase().startsWith("text/event-stream") || !response.body) throw invalidFrame();
          reader = response.body.getReader();
          changeState("connected");
          const parser = new AgentSSEFrameParser();
          while (!completion) {
            check();
            const chunk = await agentAbortable(reader.read(), connection.signal);
            check();
            if (chunk.done) {
              for (const frame of parser.finish()) { consume(frame, recovered); if (completion) break; }
              break;
            }
            for (const frame of parser.push(chunk.value)) { consume(frame, recovered); if (completion) break; }
          }
        } catch (error) { failure = error; }
        finally {
          clearTimeout(connectTimer);
          controller.signal.removeEventListener("abort", abortConnection);
          closeReader();
          reader = undefined;
          connection.abort();
        }
        check();
        if (failure instanceof AgentApiError && (failure.authLost || failure.code === "stream_resume_unavailable"
          || failure.code === "frame_too_large" || failure.code === "invalid_response"
          || (failure.status > 0 && failure.status < 500 && failure.status !== 429))) throw failure;
        if (completion) break;
        if (timedOut) throw disconnected();
        if (failure && !(failure instanceof AgentApiError) && !(failure instanceof TypeError) && !isAgentAbortError(failure)) {
          throw new AgentApiError("The stream could not be processed.", "stream_failed", 0, { failureCategory: "status_unknown", retryable: false });
        }
        disconnectAt ??= now();
        const remaining = reconnectWindow - (now() - disconnectAt);
        if (remaining <= 0) throw disconnected();
        changeState("reconnecting");
        check();
        await agentAbortable(sleep(Math.min(RECONNECT_DELAYS[Math.min(retry++, RECONNECT_DELAYS.length - 1)], remaining), controller.signal), controller.signal);
      }
      changeState("completed");
      return { state: "completed", lastEventId, completion };
    } catch (failure) {
      if (isAgentAbortError(failure) || (!currentAuth() && !(failure instanceof AgentApiError && failure.authLost))) {
        // A user cancellation may still be awaiting its POST receipt.
        stopStream();
        changeState("cancelled");
        return { state: "cancelled", lastEventId };
      }
      const error = failure instanceof AgentApiError ? failure : disconnected();
      if (error.authLost) notifyAuthLost(error); else abort();
      changeState("failed");
      options.onError?.(error);
      throw error;
    } finally {
      closeReader();
      options.signal?.removeEventListener("abort", abort);
    }
  })();
  // Callers can observe rejection through done or onError without an unhandled rejection.
  void done.catch(() => undefined);
  return {
    done, abort, getLastEventId: () => lastEventId,
    cancelTurn: () => {
      if (cancellation) return cancellation;
      if (completion) return Promise.resolve();
      if (!currentAuth()) { abort(); return Promise.reject(agentAbortError()); }
      controller.abort();
      closeReader();
      cancellation = api.cancelTurn(options.turnId);
      return cancellation;
    },
  };
}

export class WorkbenchAgentStreamClient {
  private readonly auth: AgentClientAuthProvider;
  private readonly api: WorkbenchAgentApi;
  private readonly handles = new Set<AgentTurnStreamHandle>();
  constructor(auth: WorkbenchApi | AgentClientAuthProvider, private readonly options: Omit<AgentStreamOptions, "turnId" | "eventsUrl" | "lastEventId" | "signal"> = {}) {
    this.auth = resolveAgentAuth(auth);
    this.api = new WorkbenchAgentApi(this.auth, options);
  }
  streamTurn(turnId: string, options: Omit<AgentStreamOptions, "turnId"> = {}): AgentTurnStreamHandle {
    const handle = startStream(this.auth, { ...this.options, ...options, turnId }, this.api);
    this.handles.add(handle);
    const cleanup = () => { this.handles.delete(handle); };
    void handle.done.then(cleanup, cleanup);
    return handle;
  }
  cancelPending(): void { for (const handle of this.handles) handle.abort(); this.handles.clear(); this.api.cancelPending(); }
  clear(): void { this.cancelPending(); }
}
