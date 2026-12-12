// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WorkbenchApi, WorkbenchError, parseMember, type Session } from "./workbench-api";
import {
  AgentApiError, classifyAgentFailure, createAgentAuthProvider,
  type AgentClientAuthProvider, type AgentMemoryItem, type AgentSession, type AgentSSEEvent,
  type AgentSSEEventType, type AgentSSEPayloads, type AgentUsageSummary,
  type CreateAgentTurnInput, type PrivateNoteUpsertEvent, type ResearchCard,
} from "./workbench-agent-contracts";
import { WorkbenchAgentApi } from "./workbench-agent-api";
import { AGENT_SKILL_LABELS } from "./workbench-agent-skills";
import {
  MAX_SSE_FRAME_BYTES, WorkbenchAgentStreamClient, streamAgentTurn,
  type AgentStreamOptions, type AgentTurnStreamHandle,
} from "./workbench-agent-stream";
import { WorkbenchNotesApi } from "./workbench-notes-api";
import { WorkbenchMemoryApi } from "./workbench-memory-api";

const AT = "2026-12-01T00:00:00.000Z";
const TURN = "turn-a";
const EVENTS = "/api/agent/turns/turn-a/events";
const CSRF = "csrf-account-a";
const encoder = new TextEncoder();
const githubMember = {
  user_id: "account-a", github_id: 42, github_login: "alice", is_admin: false,
  status: "active", daily_generation_limit: 5, active_job_limit: 1,
};
const localMember = {
  ...githubMember, auth_provider: "local", github_id: null, github_login: null,
  username: "alice.local", display_name: "Alice",
};
const session: AgentSession = {
  sessionId: "session-a", title: "Research", studyId: "study-a", memoryMode: "confirm_first",
  consentVersion: "consent-v1", createdAt: AT, lastActiveAt: AT, archivedAt: null, messageCount: 1,
};
const turn = {
  turnId: TURN, sessionId: session.sessionId, state: "running", eventsUrl: EVENTS,
  errorCode: null, retryable: false, settlementState: "pending", lastEventId: null, createdAt: AT, completedAt: null,
  userMessageId: "message-user", references: [], referencesUnavailable: false, replayStartSeq: 1, retryInput: null,
  requestedSkill: null,
} as const;
const references: NonNullable<CreateAgentTurnInput["references"]> = [
  { id: "@报告：report-a", kind: "report", label: "Report A", reportId: "report-a", reportVersion: "v2", studyId: "study-a" },
  { id: "@章节：report-a:section-1", kind: "section", label: "Methods", reportId: "report-a",
    reportVersion: "v2", sectionId: "section-1", sectionTitle: "Methods", jsonPointer: "/sections/0", nodeId: "node-a" },
];
const counters = { turns: 3, tokens: 100, costNusd: 1234, activeExecutions: 1, activeStreams: 1, burst60s: 2 };
const usage: AgentUsageSummary = {
  track1: { timezone: "Asia/Shanghai", day: "2026-12-01", resetsAt: AT, dailyGenerationLimit: 5,
    activeJobLimit: 1, charged: 2, refunded: 1, succeeded: 1, failed: 1, active: 0, accepted: 3 },
  track2: { timezone: "UTC", day: "2026-12-01", resetsAt: AT, currency: "USD", configured: true,
    state: "ready", limits: { ...counters }, used: { ...counters }, remaining: { ...counters } },
};
const settings = { use_reports: true, use_notes: true, use_global_memory: false, use_public_daily: false };
const research: ResearchCard = {
  callId: "call-a", sessionId: session.sessionId, turnId: TURN, toolName: "research_query",
  createdAt: 1_796_083_200, projectId: "project-a", query: "中文 research", days: 30,
  draft: { projectId: "project-a", query: "中文 research", days: 30 }, status: "pending_confirmation",
  draftVersion: 2, authzVersion: 4, argumentsDigest: "digest-a", confirmationExpiresAt: 1_796_083_800,
  confirmationHash: "hash-a", researchIdempotencyKey: "research-key-a",
  quota: { dailyGenerationLimit: 5, charged: 1, active: 0, activeJobLimit: 1, day: "2026-12-01",
    resetsAt: AT, remainingDaily: 4, remainingActive: 1, timezone: "Asia/Shanghai" },
};
const note: PrivateNoteUpsertEvent = {
  externalNoteId: "note-a", sourceApp: "clipper.app", version: 2, visibility: "private", operation: "upsert",
  projectId: "project-a", target: { reportId: "report-a", sectionId: "section-1", anchor: "paragraph-2", reportVersion: "v2" },
  highlightText: "中文 highlight", noteMarkdown: "**Private** note", tags: ["research"], color: "yellow",
  createdAt: AT, updatedAt: AT,
};
const receipt = {
  requestId: "request-a", externalNoteId: note.externalNoteId, sourceApp: note.sourceApp,
  version: note.version, status: "applied", noteId: "note-internal-a", indexState: "pending",
} as const;
const memory: AgentMemoryItem = {
  memoryId: "memory-a", sessionId: session.sessionId, body: "Remember this conclusion", state: "proposed",
  status: "proposed", version: 2, consentVersion: null, sourceRefs: ["report-a"], createdAt: AT,
  updatedAt: AT, deletedAt: null, memoryType: "conclusion", retentionPolicy: "private",
};

function json(value: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(status === 204 ? null : JSON.stringify(value), {
    status, headers: { "Content-Type": "application/json", ...headers },
  });
}
function errorResponse(status: number, code: string, extra: Record<string, unknown> = {}, headers: Record<string, string> = {}): Response {
  return json({ error: { code, message: "SDK request denied", ...extra } }, status, headers);
}
function fetchMock() {
  return vi.fn<typeof fetch>().mockRejectedValue(new Error("Unexpected fetchImpl request"));
}
type FetchMock = ReturnType<typeof fetchMock>;
function requestAt(fetcher: FetchMock, index = 0) {
  const [url, init] = fetcher.mock.calls[index];
  return {
    url: String(url), init: init!, headers: new Headers(init?.headers),
    body: init?.body === undefined ? undefined : JSON.parse(String(init.body)) as unknown,
    signal: init?.signal,
  };
}
function expectRequest(fetcher: FetchMock, path: string, method = "GET", body?: unknown, index = 0) {
  const request = requestAt(fetcher, index);
  expect(request.url).toBe(path);
  expect(request.init).toMatchObject({ method, credentials: "include", cache: "no-store", redirect: "error" });
  expect(request.signal).toBeInstanceOf(AbortSignal);
  expect(request.headers.get("Accept")).toBe("application/json");
  expect(request.headers.get("X-CSRF-Token")).toBe(method === "GET" ? null : CSRF);
  expect(request.headers.get("Content-Type")).toBe(body === undefined ? null : "application/json");
  expect(request.body).toEqual(body);
  return request;
}
function deferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
function authFixture() {
  const state = { csrf: CSRF, epoch: 0 };
  const onAuthLost = vi.fn<(error: AgentApiError) => void>();
  const auth: AgentClientAuthProvider = {
    getCsrfToken: () => state.csrf, currentAuthEpoch: () => state.epoch, onAuthLost,
  };
  return { auth, state, onAuthLost };
}
function clockFixture() {
  let elapsed = 0;
  return {
    now: vi.fn(() => elapsed),
    sleep: vi.fn(async (milliseconds: number, signal?: AbortSignal) => {
      if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
      elapsed += milliseconds;
    }),
    advance: (milliseconds: number) => { elapsed += milliseconds; },
  };
}
function sseFrame<K extends AgentSSEEventType>(event: K, seq: number, payload: AgentSSEPayloads[K], eol = "\n", turnId = TURN): string {
  return [
    "id: " + turnId + ":" + seq, "event: " + event,
    "data: " + JSON.stringify({ v: 1, turnId, seq, at: AT, payload }), "", "",
  ].join(eol);
}
function delta(seq: number, text = "hello", eol = "\n", turnId = TURN): string {
  return sseFrame("message.delta", seq, { messageId: "message-a", text }, eol, turnId);
}
function completed(seq: number, status: "completed" | "cancelled" | "failed" = "completed", eol = "\n", turnId = TURN): string {
  return sseFrame("turn.completed", seq, { status, settlementState: "settled" }, eol, turnId);
}
function bytesInChunks(text: string, widths: number[]): Uint8Array[] {
  const bytes = encoder.encode(text), chunks: Uint8Array[] = [];
  let offset = 0, index = 0;
  while (offset < bytes.length) {
    const end = Math.min(bytes.length, offset + widths[index++ % widths.length]);
    chunks.push(bytes.slice(offset, end));
    offset = end;
  }
  return chunks;
}
function sse(chunks: (string | Uint8Array)[] = [], close = false) {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const cancel = vi.fn();
  const body = new ReadableStream<Uint8Array>({
    start(next) {
      controller = next;
      chunks.forEach(chunk => next.enqueue(typeof chunk === "string" ? encoder.encode(chunk) : chunk));
      if (close) next.close();
    },
    cancel,
  });
  return {
    response: new Response(body, { headers: { "Content-Type": "text/event-stream; charset=utf-8" } }),
    cancel,
    enqueue: (chunk: string | Uint8Array) => controller.enqueue(typeof chunk === "string" ? encoder.encode(chunk) : chunk),
    close: () => controller.close(),
    fail: (reason: unknown) => controller.error(reason),
  };
}
let activeStreams: AgentTurnStreamHandle[] = [];
function openStream(options: Omit<AgentStreamOptions, "turnId"> & { turnId?: string }, auth = authFixture().auth) {
  const clock = clockFixture();
  const handle = streamAgentTurn(auth, { turnId: TURN, now: clock.now, sleep: clock.sleep, ...options });
  activeStreams.push(handle);
  return { handle, clock };
}

let eventSource: ReturnType<typeof vi.fn>;
let storageAccess: ReturnType<typeof vi.fn<(...args: unknown[]) => never>>;
let fallbackFetch: ReturnType<typeof vi.fn>;
beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date(AT));
  activeStreams = [];
  eventSource = vi.fn(function ForbiddenEventSource() { throw new Error("EventSource is forbidden"); });
  fallbackFetch = vi.fn(() => { throw new Error("Inject fetchImpl; real fetch is forbidden"); });
  storageAccess = vi.fn(() => { throw new Error("Browser storage is forbidden"); });
  vi.stubGlobal("EventSource", eventSource);
  vi.stubGlobal("fetch", fallbackFetch);
  // Trap the global property itself, so even retrieving a storage object fails.
  for (const name of ["localStorage", "sessionStorage"]) {
    vi.stubGlobal(name, undefined);
    Object.defineProperty(globalThis, name, {
      configurable: true, get: () => storageAccess(name, "read"),
      set: (value: unknown) => { storageAccess(name, "write", value); },
    });
  }
});
afterEach(async () => {
  activeStreams.forEach(handle => handle.abort());
  await Promise.allSettled(activeStreams.map(handle => handle.done));
  try {
    expect(eventSource).not.toHaveBeenCalled();
    expect(storageAccess).not.toHaveBeenCalled();
    expect(fallbackFetch).not.toHaveBeenCalled();
  } finally {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.useRealTimers();
  }
});

describe("parseMember v3/v4 and WorkbenchApi auth bridge", () => {
  it.each([["GitHub", githubMember], ["local", localMember]])("preserves a v3 %s member without inventing authorization keys", (_kind, raw) => {
    const result = parseMember(raw);
    expect(result.role).toBeUndefined();
    expect(result.authz_version).toBeUndefined();
    expect(Object.hasOwn(result, "role")).toBe(false);
    expect(Object.hasOwn(result, "authz_version")).toBe(false);
    expect(result.user_id).toBe(raw.user_id);
    expect(result.auth_provider).toBe(raw === githubMember ? "github" : "local");
  });
  for (const raw of [githubMember, localMember]) {
    it.each(["viewer", "researcher", "maintainer", "admin"] as const)("preserves v4 role %s for " + (raw === githubMember ? "GitHub" : "local"), role => {
      for (const authz_version of [1, 17, Number.MAX_SAFE_INTEGER]) {
        expect(parseMember({ ...raw, role, authz_version })).toMatchObject({ role, authz_version });
      }
    });
  }
  it("allows either v4 field independently and treats undefined fields as absent", () => {
    expect(parseMember({ ...githubMember, role: "viewer" })).toMatchObject({ role: "viewer" });
    expect(Object.hasOwn(parseMember({ ...githubMember, role: "viewer" }), "authz_version")).toBe(false);
    expect(parseMember({ ...githubMember, authz_version: 3 }).authz_version).toBe(3);
    const result = parseMember({ ...githubMember, role: undefined, authz_version: undefined });
    expect(Object.hasOwn(result, "role")).toBe(false);
    expect(Object.hasOwn(result, "authz_version")).toBe(false);
  });
  it.each(["superadmin", 123, null, "", true, {}, []])("rejects invalid role %j", role => {
    const parse = () => parseMember({ ...githubMember, role });
    expect(parse).toThrow(WorkbenchError);
    expect(parse).toThrowError(expect.objectContaining({ code: "invalid_response" }));
  });
  it.each([0, -1, 1.5, "2", null, NaN, Infinity, Number.MAX_SAFE_INTEGER + 1])("rejects invalid authz_version %j", authz_version => {
    const parse = () => parseMember({ ...localMember, authz_version });
    expect(parse).toThrow(WorkbenchError);
    expect(parse).toThrowError(expect.objectContaining({ code: "invalid_response" }));
  });
  it("tracks credentials, account switches, clear, and login epochs entirely in memory", () => {
    const api = new WorkbenchApi(), auth = createAgentAuthProvider(api);
    const adopt = (owner: string, csrf: string) => api.adoptSession({
      authenticated: true, member: parseMember({ ...githubMember, user_id: owner }),
      csrf_token: csrf, expires_at: "2099-01-01T00:00:00Z",
    });
    expect(api.getCsrfToken()).toBe("");
    expect(api.getSessionOwner()).toBe("");
    expect(auth.currentAuthEpoch!()).toBe(0);
    adopt("account-a", CSRF);
    expect(api.getCsrfToken()).toBe(CSRF);
    expect(api.getSessionOwner()).toBe("account-a");
    expect(auth.getCsrfToken()).toBe(CSRF);
    expect(auth.currentAuthEpoch!()).toBe(1);
    expect(auth.currentAuthEpoch!()).toBe(1);
    adopt("account-a", CSRF);
    expect(auth.currentAuthEpoch!()).toBe(1);
    adopt("account-b", CSRF); // Owner changes must count even if a token is reused.
    expect(api.getSessionOwner()).toBe("account-b");
    expect(auth.currentAuthEpoch!()).toBe(2);
    adopt("account-b", "csrf-rotated");
    expect(auth.currentAuthEpoch!()).toBe(3);
    const loginEpoch = api.currentAuthEpoch();
    api.clear();
    expect(api.getCsrfToken()).toBe("");
    expect(api.getSessionOwner()).toBe("");
    expect(api.currentAuthEpoch()).toBe(loginEpoch);
    expect(auth.currentAuthEpoch!()).toBe(4);
    api.clear();
    expect(auth.currentAuthEpoch!()).toBe(4);
    api.cancelAuth();
    expect(api.currentAuthEpoch()).toBe(loginEpoch + 1);
    expect(auth.currentAuthEpoch!()).toBe(5);
  });
  it("forwards auth rejection as WorkbenchError and still runs external cleanup if the observer throws", () => {
    const api = new WorkbenchApi();
    const observerFailure = new Error("observer failed");
    api.onSessionRejected = vi.fn(() => { throw observerFailure; });
    const cleanup = vi.fn(), auth = createAgentAuthProvider(api, cleanup);
    const error = new AgentApiError("Expired", "authz_stale", 401, { failureCategory: "status_unknown" });
    expect(() => auth.onAuthLost!(error)).toThrow(observerFailure);
    expect(api.onSessionRejected).toHaveBeenCalledWith(expect.any(WorkbenchError));
    expect(api.onSessionRejected).toHaveBeenCalledWith(expect.objectContaining({ code: "authz_stale", status: 401, uncertain: true }));
    expect(cleanup).toHaveBeenCalledExactlyOnceWith(error);
  });
});

describe("strict fetch SSE transport and byte framing", () => {
  it.each(["note_lookup", "unknown", "__proto__", ["note_lookup"]])("normalizes selected skill metadata in turn.started: %j", async requestedSkill => {
    const source = sse([sseFrame("turn.started", 1, { sessionId: session.sessionId, messageId: "answer", reservationId: TURN,
      requestedSkill: requestedSkill as AgentSSEPayloads["turn.started"]["requestedSkill"] }), completed(2)], true);
    const onEvent = vi.fn(), fetcher = fetchMock().mockResolvedValue(source.response);
    const { handle } = openStream({ fetchImpl: fetcher, onEvent }); await handle.done;
    expect(onEvent.mock.calls[0][0].payload.requestedSkill).toBe(requestedSkill === "note_lookup" ? "note_lookup" : null);
  });
  it("uses authenticated fetch with the strict browser flags and never EventSource or storage", async () => {
    const source = sse([completed(1)]), fetcher = fetchMock().mockResolvedValue(source.response);
    const { handle, clock } = openStream({ fetchImpl: fetcher, eventsUrl: EVENTS });
    await expect(handle.done).resolves.toMatchObject({ state: "completed", lastEventId: TURN + ":1" });
    expect(fetcher).toHaveBeenCalledTimes(1);
    const request = requestAt(fetcher);
    expect(request.url).toBe(EVENTS);
    expect(request.init).toMatchObject({ method: "POST", credentials: "include", cache: "no-store", redirect: "error" });
    expect(Object.fromEntries(request.headers)).toEqual({ accept: "text/event-stream", "x-csrf-token": CSRF });
    expect(request.init.body).toBeUndefined();
    expect(request.signal?.aborted).toBe(true);
    expect(source.cancel).toHaveBeenCalledTimes(1);
    expect(clock.sleep).not.toHaveBeenCalled();
    expect(eventSource).not.toHaveBeenCalled();
    expect(storageAccess).not.toHaveBeenCalled();
  });
  it.each([
    "https://evil.example/api/agent/turns/turn-a/events",
    "https://workbench.example/api/agent/turns/turn-a/events",
    "//evil.example/api/agent/turns/turn-a/events", EVENTS + "?",
    EVENTS + "?csrf=secret", EVENTS + "#fragment", EVENTS + "/",
    "/api/agent/turns/other-turn/events", "/api/agent/turns/turn-a/../turn-a/events",
    "/api/agent\\turns/turn-a/events", "", "javascript:alert(1)",
  ])("rejects eventsUrl %j before dispatch", eventsUrl => {
    const fetcher = fetchMock(), open = () => openStream({ eventsUrl, fetchImpl: fetcher });
    expect(open).toThrow(AgentApiError);
    expect(open).toThrowError(expect.objectContaining({ code: "invalid_request", failureCategory: "not_sent" }));
    expect(fetcher).not.toHaveBeenCalled();
  });
  it.each(["other:1", TURN + ":0", TURN + ":01", TURN + ":-1", TURN + ":1.5", TURN + ":9007199254740992"])("rejects invalid Last-Event-ID %j before dispatch", lastEventId => {
    const fetcher = fetchMock();
    expect(() => openStream({ lastEventId, fetchImpl: fetcher })).toThrowError(expect.objectContaining({ code: "invalid_response" }));
    expect(fetcher).not.toHaveBeenCalled();
  });
  for (const eol of ["\n", "\r\n", "\r"]) {
    it.each([{ widths: [1] }, { widths: [2, 7, 1, 5, 3] }, { widths: [17, 4, 31] }])("decodes Chinese and emoji across chunk widths $widths with " + JSON.stringify(eol), async ({ widths }) => {
      const text = "中文研究 🧪🚀 mixed UTF-8";
      const source = sse(bytesInChunks(": ping" + eol + eol + delta(1, text, eol) + completed(2, "completed", eol), widths));
      const fetcher = fetchMock().mockResolvedValue(source.response), events: AgentSSEEvent[] = [];
      const { handle } = openStream({ fetchImpl: fetcher, onEvent: event => events.push(event) });
      await expect(handle.done).resolves.toMatchObject({ state: "completed", lastEventId: TURN + ":2" });
      expect(events.map(event => event.seq)).toEqual([1, 2]);
      expect(events[0]).toMatchObject({ event: "message.delta", payload: { text } });
      expect(fetcher).toHaveBeenCalledTimes(1);
      expect(source.cancel).toHaveBeenCalledTimes(1);
    });
  }
  it("ignores comment heartbeats and id-only frames without changing the reconnect cursor", async () => {
    const first = sse([delta(1), ": ping\r\n\r\nid: " + TURN + ":99\r\n: ping\r\n\r\n"], true);
    const second = sse([completed(2)]);
    const fetcher = fetchMock().mockResolvedValueOnce(first.response).mockResolvedValueOnce(second.response);
    const onEvent = vi.fn(), { handle, clock } = openStream({ fetchImpl: fetcher, onEvent });
    await expect(handle.done).resolves.toMatchObject({ lastEventId: TURN + ":2" });
    expect(requestAt(fetcher, 0).headers.get("Last-Event-ID")).toBeNull();
    expect(requestAt(fetcher, 1).headers.get("Last-Event-ID")).toBe(TURN + ":1");
    expect(onEvent.mock.calls.map(([event]) => event.seq)).toEqual([1, 2]);
    expect(clock.sleep.mock.calls.map(([milliseconds]) => milliseconds)).toEqual([250]);
  });
  it("reconnects after a heartbeat-only EOF without manufacturing a Last-Event-ID", async () => {
    const fetcher = fetchMock()
      .mockResolvedValueOnce(sse([": ping\n\n"], true).response)
      .mockResolvedValueOnce(sse([completed(1)]).response);
    const { handle } = openStream({ fetchImpl: fetcher });
    await handle.done;
    expect(requestAt(fetcher, 1).headers.get("Last-Event-ID")).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
  function frameWithBytes(size: number, eol: string): string {
    const spare = size - encoder.encode(delta(1, "", eol)).byteLength;
    const text = "研".repeat(Math.floor(spare / 3)) + "x".repeat(spare % 3);
    const frame = delta(1, text, eol);
    expect(encoder.encode(frame).byteLength).toBe(size);
    return frame;
  }
  for (const eol of ["\n", "\r\n"]) {
    it.each([65_535, 65_536])("accepts a %i-byte frame including delimiters with " + JSON.stringify(eol), async size => {
      expect(MAX_SSE_FRAME_BYTES).toBe(65_536);
      const frame = frameWithBytes(size, eol);
      expect(frame.length).toBeLessThan(size); // Verify a byte budget, rather than a character budget.
      const fetcher = fetchMock().mockResolvedValue(sse([...bytesInChunks(frame, [4093, 1, 17]), completed(2)]).response);
      const onEvent = vi.fn(), { handle } = openStream({ fetchImpl: fetcher, onEvent });
      await expect(handle.done).resolves.toMatchObject({ state: "completed" });
      expect(onEvent.mock.calls.map(([event]) => event.seq)).toEqual([1, 2]);
    });
  }
  it("aborts at byte 65,537 without waiting for EOF or consuming a later frame", async () => {
    const bytes = encoder.encode(frameWithBytes(MAX_SSE_FRAME_BYTES + 1, "\n"));
    const source = sse([bytes.slice(0, MAX_SSE_FRAME_BYTES)]);
    const connected = deferred<void>(), onEvent = vi.fn(), onError = vi.fn();
    const fetcher = fetchMock().mockResolvedValue(source.response);
    const { handle, clock } = openStream({
      fetchImpl: fetcher, onEvent, onError,
      onStateChange: state => { if (state === "connected") connected.resolve(); },
    });
    await connected.promise;
    source.enqueue(bytes.slice(MAX_SSE_FRAME_BYTES));
    const failure = handle.done.catch(error => error);
    expect(await failure).toBeInstanceOf(AgentApiError);
    expect(await failure).toMatchObject({ code: "frame_too_large", failureCategory: "status_unknown", retryable: false });
    expect(source.cancel).toHaveBeenCalledTimes(1);
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    expect(onEvent).not.toHaveBeenCalled();
    expect(onError).toHaveBeenCalledTimes(1);
    expect(clock.sleep).not.toHaveBeenCalled();
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it("deduplicates seq <= lastSeq both within a connection and after replay", async () => {
    const fetcher = fetchMock()
      .mockResolvedValueOnce(sse([delta(1, "old"), delta(2, "old"), delta(3, "new"), delta(3, "duplicate")], true).response)
      .mockResolvedValueOnce(sse([delta(2, "old"), delta(3, "replayed"), completed(4)]).response);
    const onEvent = vi.fn(), { handle } = openStream({ fetchImpl: fetcher, lastEventId: TURN + ":2", onEvent });
    await expect(handle.done).resolves.toMatchObject({ lastEventId: TURN + ":4" });
    expect(requestAt(fetcher).headers.get("Last-Event-ID")).toBe(TURN + ":2");
    expect(requestAt(fetcher, 1).headers.get("Last-Event-ID")).toBe(TURN + ":3");
    expect(onEvent.mock.calls.map(([event]) => event.seq)).toEqual([3, 4]);
    expect(handle.getLastEventId()).toBe(TURN + ":4");
  });
  it.each(["completed", "cancelled", "failed"] as const)("resolves only on turn.completed (%s), cancels the reader, and ignores the remaining bytes", async status => {
    // Oversized, invalid trailing data in the same chunk must never enter the parser.
    const source = sse([delta(1) + completed(2, status) + "x".repeat(MAX_SSE_FRAME_BYTES + 1), delta(3, "too late")]);
    const onEvent = vi.fn(), onStateChange = vi.fn(), fetcher = fetchMock().mockResolvedValue(source.response);
    const { handle, clock } = openStream({ fetchImpl: fetcher, onEvent, onStateChange });
    await expect(handle.done).resolves.toEqual({
      state: "completed", lastEventId: TURN + ":2",
      completion: { id: TURN + ":2", event: "turn.completed", v: 1, turnId: TURN, seq: 2, at: AT,
        payload: { status, settlementState: "settled" } },
    });
    expect(onEvent.mock.calls.map(([event]) => event.seq)).toEqual([1, 2]);
    expect(onStateChange.mock.calls.map(([state]) => state)).toEqual(["connected", "completed"]);
    expect(source.cancel).toHaveBeenCalledTimes(1);
    await handle.cancelTurn();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(clock.sleep).not.toHaveBeenCalled();
  });
  it("keeps all other event types, including a non-auth error, nonterminal", async () => {
    const frames: [AgentSSEEventType, AgentSSEPayloads[AgentSSEEventType]][] = [
      ["turn.started", { sessionId: session.sessionId, messageId: "message-a", reservationId: "reservation-a" }],
      ["thinking.delta", { phase: "finalizing", status: "completed" }],
      ["tool.called", { callId: "call-a", tool: "note_lookup", status: "started" }],
      ["tool.result", { callId: "call-a", status: "completed", result: { hits: [] }, sourceArchived: false }],
      ["message.delta", { messageId: "message-a", text: "answer" }],
      ["citation.attached", { reportId: "report-a", title: "Source" }],
      ["memory.proposed", { proposalId: "memory-a", body: "proposal", memoryType: "hypothesis" }],
      ["memory.updated", { memoryId: "memory-a", version: 2, operation: "confirmed" }],
      ["usage.recorded", { usageId: "usage-a", inputTokens: 1, outputTokens: 2, cachedTokens: 0, tokens: 3,
        costNusd: 1, currency: "USD", priceVersion: "v1", state: "settled" }],
      ["error", { code: "tool_failed", message: "Tool failed", retryable: false, traceId: "trace-a" }],
    ];
    const source = sse(frames.map(([event, payload], index) => sseFrame(event, index + 1, payload)));
    const receivedAll = deferred<void>(), onEvent = vi.fn((event: AgentSSEEvent) => {
      if (event.seq === frames.length) receivedAll.resolve();
    });
    const fetcher = fetchMock().mockResolvedValue(source.response), { handle } = openStream({ fetchImpl: fetcher, onEvent });
    let settled = false;
    void handle.done.then(() => { settled = true; });
    await receivedAll.promise;
    expect(settled).toBe(false);
    expect(source.cancel).not.toHaveBeenCalled();
    source.enqueue(completed(frames.length + 1, "failed"));
    await expect(handle.done).resolves.toMatchObject({ state: "completed", completion: { payload: { status: "failed" } } });
    expect(onEvent.mock.calls.map(([event]) => event.event)).toEqual([...frames.map(([event]) => event), "turn.completed"]);
  });
  it.each([
    ["malformed JSON", "id: turn-a:1\nevent: message.delta\ndata: {\n\n"],
    ["mismatched turn", completed(1, "completed", "\n", "other-turn")],
    ["duplicate id", "id: turn-a:1\n" + completed(1)],
    ["unknown event", completed(1).replace("event: turn.completed", "event: unknown")],
    ["bad thinking payload", sseFrame("thinking.delta", 1, { phase: "planning", status: "started", text: "private reasoning" } as AgentSSEPayloads["thinking.delta"])],
    ["bad terminal payload", sseFrame("turn.completed", 1, { status: "completed", settlementState: "settled", extra: true } as AgentSSEPayloads["turn.completed"])],
  ])("fails closed on %s without reconnecting", async (_name, frame) => {
    const source = sse([frame]), fetcher = fetchMock().mockResolvedValue(source.response);
    const { handle, clock } = openStream({ fetchImpl: fetcher });
    await expect(handle.done).rejects.toMatchObject({ code: "invalid_response", retryable: false, failureCategory: "status_unknown" });
    expect(source.cancel).toHaveBeenCalledTimes(1);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(clock.sleep).not.toHaveBeenCalled();
  });
  it("rejects invalid UTF-8 rather than silently replacing bytes", async () => {
    const source = sse([new Uint8Array([0xff, 0x0a, 0x0a])]), fetcher = fetchMock().mockResolvedValue(source.response);
    const { handle } = openStream({ fetchImpl: fetcher });
    await expect(handle.done).rejects.toMatchObject({ code: "invalid_response" });
    expect(source.cancel).toHaveBeenCalledTimes(1);
  });
  it("discards an unterminated EOF frame and requests replay from the last complete event", async () => {
    const fetcher = fetchMock()
      .mockResolvedValueOnce(sse([delta(1), delta(2, "incomplete").slice(0, -1)], true).response)
      .mockResolvedValueOnce(sse([delta(2, "replayed completely"), completed(3)]).response);
    const onEvent = vi.fn(), { handle } = openStream({ fetchImpl: fetcher, onEvent });
    await handle.done;
    expect(requestAt(fetcher, 1).headers.get("Last-Event-ID")).toBe(TURN + ":1");
    expect(onEvent.mock.calls.map(([event]) => event.seq)).toEqual([1, 2, 3]);
    expect(onEvent.mock.calls[1][0]).toMatchObject({ payload: { text: "replayed completely" } });
  });
  it.each(["application/json", "text/plain"])("rejects the non-SSE Content-Type %s", async contentType => {
    const fetcher = fetchMock().mockResolvedValue(new Response(completed(1), { headers: { "Content-Type": contentType } }));
    const { handle, clock } = openStream({ fetchImpl: fetcher });
    await expect(handle.done).rejects.toMatchObject({ code: "invalid_response" });
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(clock.sleep).not.toHaveBeenCalled();
  });
});

describe("SSE bounded resumption and auth failures", () => {
  it("automatically resumes the same handle after a non-auth SSE error and EOF without emitting connecting", async () => {
    const first = sse([
      sseFrame("thinking.delta", 1, { phase: "retrieving", status: "started" }),
      sseFrame("error", 2, { code: "tool_failed", message: "Tool failed", retryable: false, traceId: "trace" }),
    ], true);
    const resumed = sse([sseFrame("thinking.delta", 3, { phase: "searching", status: "started" }), delta(4, "recovered answer"), completed(5)], true);
    const fetcher = fetchMock().mockResolvedValueOnce(first.response).mockResolvedValueOnce(resumed.response);
    const events: AgentSSEEvent[] = [], onStateChange = vi.fn(), onError = vi.fn();
    const { handle } = openStream({ fetchImpl: fetcher, onEvent: event => events.push(event), onStateChange, onError });
    await expect(handle.done).resolves.toMatchObject({ state: "completed", lastEventId: TURN + ":5" });
    expect(onStateChange.mock.calls.map(([state]) => state)).toEqual(["connected", "reconnecting", "connected", "completed"]);
    expect(events.map(event => [event.seq, event.event])).toEqual([[1, "thinking.delta"], [2, "error"], [3, "thinking.delta"], [4, "message.delta"], [5, "turn.completed"]]);
    expect(requestAt(fetcher, 1).headers.get("Last-Event-ID")).toBe(TURN + ":2");
    expect(fetcher).toHaveBeenCalledTimes(2); expect(onError).not.toHaveBeenCalled();
  });
  it.each(["EOF", "reader network error", "fetch network error", "HTTP 503"] as const)("resumes the existing turn after %s", async failure => {
    const first = sse([delta(1)], failure === "EOF"), resume = sse([completed(2)]);
    const fetcher = fetchMock(), received = deferred<void>(), events: AgentSSEEvent[] = [];
    if (failure === "fetch network error") fetcher.mockRejectedValueOnce(new TypeError("offline"));
    else if (failure === "HTTP 503") fetcher.mockResolvedValueOnce(errorResponse(503, "temporarily_unavailable"));
    else fetcher.mockResolvedValueOnce(first.response);
    fetcher.mockResolvedValueOnce(resume.response);
    const { handle, clock } = openStream({
      fetchImpl: fetcher, onEvent: event => { events.push(event); if (event.seq === 1) received.resolve(); },
    });
    if (failure === "reader network error") {
      await received.promise;
      first.fail(new TypeError("connection reset"));
    }
    await expect(handle.done).resolves.toMatchObject({ state: "completed", lastEventId: TURN + ":2" });
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(requestAt(fetcher, 1).headers.get("Last-Event-ID")).toBe(
      failure === "EOF" || failure === "reader network error" ? TURN + ":1" : null,
    );
    for (let index = 0; index < 2; index++) {
      const request = requestAt(fetcher, index);
      expect(request.url).toBe(EVENTS);
      expect(request.init).toMatchObject({ method: "POST", credentials: "include", cache: "no-store", redirect: "error" });
      expect(request.headers.get("X-CSRF-Token")).toBe(CSRF);
      expect(request.headers.get("Accept")).toBe("text/event-stream");
      expect(request.headers.get("Origin")).toBeNull(); // The browser supplies Origin.
      expect(request.init.body).toBeUndefined();
      expect(request.url).not.toMatch(/\/sessions\/[^/]+\/turns$/); // Never POST another turn.
    }
    expect(clock.now()).toBe(250);
  });
  it("accepts a resumed completion at 14,999ms within the 15s window", async () => {
    const clock = clockFixture();
    const sleep = vi.fn(async () => { clock.advance(14_999); });
    const fetcher = fetchMock().mockResolvedValueOnce(sse([delta(1)], true).response)
      .mockResolvedValueOnce(sse([completed(2)]).response);
    const { handle } = openStream({ fetchImpl: fetcher, now: clock.now, sleep });
    await expect(handle.done).resolves.toMatchObject({ state: "completed", lastEventId: TURN + ":2" });
    expect(clock.now()).toBe(14_999);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(requestAt(fetcher, 1).headers.get("Last-Event-ID")).toBe(TURN + ":1");
  });
  it.each([undefined, 60_000])("bounds all reconnect attempts to 15s (requested window %j)", async reconnectWindowMs => {
    const clock = clockFixture(), attempts: number[] = [], onError = vi.fn(), onAuthLost = vi.fn();
    const fetcher = fetchMock().mockImplementation(async () => {
      attempts.push(clock.now());
      return sse([delta(1)], true).response;
    });
    const { handle } = openStream({
      fetchImpl: fetcher, reconnectWindowMs, now: clock.now, sleep: clock.sleep, onError, onAuthLost,
    });
    const failure = await handle.done.catch(error => error);
    expect(failure).toBeInstanceOf(AgentApiError);
    expect(failure).toMatchObject({ code: "stream_disconnected", failureCategory: "status_unknown", retryable: false });
    expect(clock.now()).toBe(15_000);
    expect(attempts).toEqual([0, 250, 750, 1750, 3750, 6750, 9750, 12750]);
    expect(clock.sleep.mock.calls.map(([milliseconds]) => milliseconds)).toEqual([250, 500, 1000, 2000, 3000, 3000, 3000, 2250]);
    expect(onError).toHaveBeenCalledExactlyOnceWith(failure);
    expect(onAuthLost).not.toHaveBeenCalled();
    for (let index = 0; index < fetcher.mock.calls.length; index++) {
      expect(requestAt(fetcher, index).url).toBe(EVENTS);
      expect(requestAt(fetcher, index).init.method).toBe("POST");
      expect(requestAt(fetcher, index).url).not.toMatch(/\/sessions\/[^/]+\/turns$/); // Never POST another turn.
      expect(requestAt(fetcher, index).init.body).toBeUndefined();
      if (index > 0) expect(requestAt(fetcher, index).headers.get("Last-Event-ID")).toBe(TURN + ":1");
    }
  });
  it("uses the reconnect deadline even when a resumed fetch never settles", async () => {
    const first = sse([delta(1)], true), secondFetch = deferred<void>(), clock = clockFixture();
    const fetcher = fetchMock().mockResolvedValueOnce(first.response).mockImplementationOnce(() => {
      secondFetch.resolve();
      return new Promise<Response>(() => undefined);
    });
    const { handle } = openStream({ fetchImpl: fetcher, now: clock.now, sleep: clock.sleep });
    await secondFetch.promise;
    clock.advance(14_750);
    await vi.advanceTimersByTimeAsync(14_750);
    await expect(handle.done).rejects.toMatchObject({ code: "stream_disconnected", failureCategory: "status_unknown", retryable: false });
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(requestAt(fetcher, 1).signal?.aborted).toBe(true);
  });
  it("aborts the first fetch at 15s without headers and reports status_unknown without opening another turn", async () => {
    const pending = deferred<Response>(), onError = vi.fn(), onEvent = vi.fn(), { auth, onAuthLost } = authFixture();
    const fetcher = fetchMock().mockReturnValue(pending.promise);
    const { handle } = openStream({ fetchImpl: fetcher, onError, onEvent, now: Date.now, sleep: undefined }, auth);
    await vi.advanceTimersByTimeAsync(14_999);
    expect(requestAt(fetcher).signal?.aborted).toBe(false);
    expect(onError).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    const failure = await handle.done.catch(error => error);
    expect(failure).toMatchObject({ code: "stream_disconnected", failureCategory: "status_unknown", retryable: false, authLost: false });
    expect(onError).toHaveBeenCalledExactlyOnceWith(failure);
    expect(onAuthLost).not.toHaveBeenCalled();
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    expect(requestAt(fetcher).url).toBe(EVENTS); // Never POST another turn.
    expect(requestAt(fetcher).init.method).toBe("POST");
    expect(requestAt(fetcher).init.body).toBeUndefined();
    const late = sse([completed(1)]);
    pending.resolve(late.response);
    await vi.advanceTimersByTimeAsync(30_000);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(onEvent).not.toHaveBeenCalled();
    expect(onError).toHaveBeenCalledTimes(1);
    await late.response.body?.cancel();
  });
  it("waits for explicit-file preparation beyond 15s without resubmitting the turn", async () => {
    const pending = deferred<Response>(), fetcher = fetchMock().mockReturnValue(pending.promise), onError = vi.fn();
    const { handle } = openStream({ fetchImpl: fetcher, initialConnectTimeoutMs: 60_000, onError, now: Date.now, sleep: undefined });
    await vi.advanceTimersByTimeAsync(30_000);
    expect(requestAt(fetcher).signal?.aborted).toBe(false);
    expect(onError).not.toHaveBeenCalled();
    pending.resolve(sse([delta(1, "Prepared full files"), completed(2)]).response);
    await expect(handle.done).resolves.toMatchObject({ state: "completed" });
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(requestAt(fetcher).url).toBe(EVENTS);
    expect(vi.getTimerCount()).toBe(0);
  });
  it("caps explicit-file initial connection waiting at one minute", async () => {
    const fetcher = fetchMock().mockImplementation(() => new Promise<Response>(() => undefined));
    const { handle } = openStream({ fetchImpl: fetcher, initialConnectTimeoutMs: 120_000, now: Date.now, sleep: undefined });
    const failure = handle.done.catch(error => error);
    await vi.advanceTimersByTimeAsync(59_999);
    expect(requestAt(fetcher).signal?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    expect(await failure).toMatchObject({ code: "stream_disconnected", failureCategory: "status_unknown" });
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it("clears the initial headers deadline once connected so an active stream can last beyond 15s", async () => {
    const source = sse(), onError = vi.fn(), fetcher = fetchMock().mockResolvedValue(source.response);
    const { handle } = openStream({ fetchImpl: fetcher, onError, now: Date.now, sleep: undefined });
    await vi.advanceTimersByTimeAsync(60_000);
    expect(requestAt(fetcher).signal?.aborted).toBe(false);
    expect(onError).not.toHaveBeenCalled();
    source.enqueue(completed(1));
    await expect(handle.done).resolves.toMatchObject({ state: "completed", lastEventId: TURN + ":1" });
    expect(vi.getTimerCount()).toBe(0);
  });
  it.each(["event", "heartbeat"] as const)("gives a later independent disconnect a fresh 15s window after recovery by %s", async recovery => {
    const first = sse([delta(1)]), resumed = sse(), onError = vi.fn(), onEvent = vi.fn();
    const fetcher = fetchMock().mockResolvedValueOnce(first.response).mockResolvedValueOnce(resumed.response)
      .mockImplementationOnce(() => new Promise<Response>(() => undefined));
    const { handle } = openStream({ fetchImpl: fetcher, onEvent, onError, now: Date.now, sleep: undefined });
    await vi.advanceTimersByTimeAsync(0);
    first.fail(new TypeError("first disconnect"));
    await vi.advanceTimersByTimeAsync(14_999);
    expect(fetcher).toHaveBeenCalledTimes(2);
    resumed.enqueue(recovery === "event" ? delta(2) : ": ping\n\n");
    await vi.advanceTimersByTimeAsync(60_000);
    expect(requestAt(fetcher, 1).signal?.aborted).toBe(false);
    expect(onError).not.toHaveBeenCalled();
    expect(handle.getLastEventId()).toBe(TURN + (recovery === "event" ? ":2" : ":1"));
    resumed.fail(new TypeError("independent second disconnect"));
    await vi.advanceTimersByTimeAsync(249);
    expect(fetcher).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1);
    expect(fetcher).toHaveBeenCalledTimes(3); // Recovery also resets the retry backoff to 250ms.
    await vi.advanceTimersByTimeAsync(14_749);
    expect(requestAt(fetcher, 2).signal?.aborted).toBe(false);
    expect(onError).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await expect(handle.done).rejects.toMatchObject({ code: "stream_disconnected", failureCategory: "status_unknown", retryable: false });
    expect(requestAt(fetcher, 2).signal?.aborted).toBe(true);
    expect(requestAt(fetcher, 2).headers.get("Last-Event-ID")).toBe(handle.getLastEventId());
    expect(onEvent.mock.calls.map(([event]) => event.seq)).toEqual(recovery === "event" ? [1, 2] : [1]);
    expect(fetcher.mock.calls.every(([url, init]) => url === EVENTS && init?.method === "POST" && init.body === undefined)).toBe(true);
    expect(onError).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });
  it.each(["", "id: " + TURN + ":99\n\n", ": ping\n"])("does not extend the reconnect deadline for a 200 response with no complete recovery frame (%j)", async frame => {
    const first = sse([delta(1)], true), resumed = sse(frame ? [frame] : []), onError = vi.fn();
    const fetcher = fetchMock().mockResolvedValueOnce(first.response).mockResolvedValueOnce(resumed.response);
    const { handle } = openStream({ fetchImpl: fetcher, onError, now: Date.now, sleep: undefined });
    await vi.advanceTimersByTimeAsync(14_999);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(requestAt(fetcher, 1).signal?.aborted).toBe(false);
    expect(onError).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await expect(handle.done).rejects.toMatchObject({ code: "stream_disconnected", failureCategory: "status_unknown", retryable: false });
    expect(handle.getLastEventId()).toBe(TURN + ":1");
    expect(requestAt(fetcher, 1).signal?.aborted).toBe(true);
    expect(resumed.cancel).toHaveBeenCalledTimes(1);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(onError).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });
  it("bounds repeated empty HTTP 200 streams to one 15s reconnect window", async () => {
    const fetcher = fetchMock().mockImplementation(async () => sse([], true).response), onError = vi.fn();
    const { handle, clock } = openStream({ fetchImpl: fetcher, onError });
    await expect(handle.done).rejects.toMatchObject({ code: "stream_disconnected", failureCategory: "status_unknown", retryable: false });
    expect(clock.now()).toBe(15_000);
    expect(fetcher).toHaveBeenCalledTimes(8);
    expect(fetcher.mock.calls.every(([url, init]) => url === EVENTS && init?.method === "POST" && init.body === undefined)).toBe(true);
    expect(onError).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });
  it.each([401, 403])("preserves authLost for HTTP %i received just before the reconnect deadline even with a stalled error body", async status => {
    const pending = deferred<Response>(), { auth, onAuthLost } = authFixture(), external = new Map([["private", "secret"]]);
    onAuthLost.mockImplementation(() => external.clear());
    const fetcher = fetchMock().mockResolvedValueOnce(sse([delta(1)], true).response).mockReturnValueOnce(pending.promise);
    const { handle } = openStream({ fetchImpl: fetcher, now: Date.now, sleep: undefined }, auth);
    await vi.advanceTimersByTimeAsync(14_999);
    pending.resolve(new Response(new ReadableStream(), { status }));
    await vi.advanceTimersByTimeAsync(999);
    expect(onAuthLost).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    const failure = await handle.done.catch(error => error);
    expect(failure).toMatchObject({ status, authLost: true, retryable: false });
    expect(onAuthLost).toHaveBeenCalledExactlyOnceWith(failure);
    expect(external.size).toBe(0);
    expect(requestAt(fetcher, 1).signal?.aborted).toBe(true);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(vi.getTimerCount()).toBe(0);
  });
  it("stops on 409 stream_resume_unavailable without reconnecting or opening a turn", async () => {
    const fetcher = fetchMock().mockResolvedValue(errorResponse(409, "stream_resume_unavailable", { retryable: true }));
    const { handle, clock } = openStream({ fetchImpl: fetcher, lastEventId: TURN + ":5" });
    const failure = await handle.done.catch(error => error);
    expect(failure).toBeInstanceOf(AgentApiError);
    expect(failure).toMatchObject({ status: 409, code: "stream_resume_unavailable", failureCategory: "status_unknown", retryable: false, authLost: false });
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(requestAt(fetcher).init.method).toBe("POST");
    expect(requestAt(fetcher).headers.get("Last-Event-ID")).toBe(TURN + ":5");
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    expect(clock.sleep).not.toHaveBeenCalled();
  });
  it.each([
    [401, "unauthenticated"], [401, "authz_stale"], [403, "forbidden"],
    [403, "authz_stale"], [409, "authz_stale"],
  ])("treats HTTP %i %s as stream auth loss, with immediate cleanup", async (status, code) => {
    const { auth, onAuthLost } = authFixture(), external = new Map([["private-session", "secret"]]);
    onAuthLost.mockImplementation(() => external.clear());
    const fetcher = fetchMock().mockResolvedValue(errorResponse(status, code)), onError = vi.fn();
    const { handle, clock } = openStream({ fetchImpl: fetcher, onAuthLost, onError, sleep: undefined }, auth);
    const failure = await handle.done.catch(error => error);
    expect(failure).toBeInstanceOf(AgentApiError);
    expect(failure).toMatchObject({ status, code, authLost: true, retryable: false });
    expect(onAuthLost).toHaveBeenCalledExactlyOnceWith(failure); // Same callback on auth and options is deduplicated.
    expect(onError).toHaveBeenCalledExactlyOnceWith(failure);
    expect(external.size).toBe(0);
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(clock.sleep).not.toHaveBeenCalled();
    expect(storageAccess).not.toHaveBeenCalled();
  });
  it.each(["authz_stale", "forbidden", "unauthenticated"])("treats an SSE error %s as auth loss and cancels its reader", async code => {
    const { auth, onAuthLost } = authFixture(), external = { messages: ["private"], notes: ["private"] };
    onAuthLost.mockImplementation(() => { external.messages = []; external.notes = []; });
    const source = sse([sseFrame("error", 1, { code, message: "Authorization changed", retryable: true, traceId: "trace-auth" }) + completed(2)]);
    const fetcher = fetchMock().mockResolvedValue(source.response), onEvent = vi.fn();
    const { handle, clock } = openStream({ fetchImpl: fetcher, onEvent }, auth);
    const failure = await handle.done.catch(error => error);
    expect(failure).toMatchObject({ code, status: code === "forbidden" ? 403 : 401, authLost: true, retryable: false, traceId: "trace-auth" });
    expect(onAuthLost).toHaveBeenCalledExactlyOnceWith(failure);
    expect(external).toEqual({ messages: [], notes: [] });
    expect(source.cancel).toHaveBeenCalledTimes(1);
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    expect(onEvent).not.toHaveBeenCalled();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(clock.sleep).not.toHaveBeenCalled();
    expect(storageAccess).not.toHaveBeenCalled();
  });
  it("rejects missing CSRF without dispatching a stream", async () => {
    const { auth, state, onAuthLost } = authFixture(), fetcher = fetchMock();
    state.csrf = "";
    const { handle } = openStream({ fetchImpl: fetcher }, auth);
    await expect(handle.done).rejects.toMatchObject({ code: "unauthenticated", failureCategory: "not_sent", authLost: true });
    expect(fetcher).not.toHaveBeenCalled();
    expect(onAuthLost).toHaveBeenCalledTimes(1);
  });
  it.each(["epoch", "csrf"] as const)("cancels at the next frame when the auth %s changes, without auth-loss callbacks", async field => {
    const { auth, state, onAuthLost } = authFixture(), source = sse([delta(1) + delta(2) + completed(3)]);
    const fetcher = fetchMock().mockResolvedValue(source.response), onEvent = vi.fn(() => {
      if (field === "epoch") state.epoch++;
      else state.csrf = "csrf-account-b";
    });
    const onError = vi.fn(), { handle, clock } = openStream({ fetchImpl: fetcher, onEvent, onError }, auth);
    await expect(handle.done).resolves.toEqual({ state: "cancelled", lastEventId: TURN + ":1" });
    expect(onEvent).toHaveBeenCalledTimes(1);
    expect(onAuthLost).not.toHaveBeenCalled();
    expect(onError).not.toHaveBeenCalled();
    expect(source.cancel).toHaveBeenCalledTimes(1);
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    expect(clock.sleep).not.toHaveBeenCalled();
  });
  it.each(["switch", "clear"] as const)("detects a WorkbenchApi %s before processing another frame", async action => {
    const api = new WorkbenchApi(), onAuthLost = vi.fn();
    const login: Session = { authenticated: true, member: parseMember(githubMember), csrf_token: CSRF, expires_at: AT };
    api.adoptSession(login);
    const source = sse([delta(1) + completed(2)]), fetcher = fetchMock().mockResolvedValue(source.response);
    const { handle } = openStream({
      fetchImpl: fetcher, onEvent: () => {
        if (action === "clear") api.clear();
        else api.adoptSession({ ...login, member: { ...login.member, user_id: "account-b" } });
      },
    }, createAgentAuthProvider(api, onAuthLost));
    await expect(handle.done).resolves.toMatchObject({ state: "cancelled", lastEventId: TURN + ":1" });
    expect(onAuthLost).not.toHaveBeenCalled();
    expect(source.cancel).toHaveBeenCalledTimes(1);
  });
  it.each(["frame", "partial chunk", "EOF"] as const)("aborts an idle read after an authEpoch increment on the next %s without auth loss", async next => {
    const { auth, state, onAuthLost } = authFixture(), connected = deferred<void>();
    const source = sse(), fetcher = fetchMock().mockResolvedValue(source.response), onEvent = vi.fn(), onError = vi.fn();
    const { handle, clock } = openStream({
      fetchImpl: fetcher, onEvent, onError, onAuthLost,
      onStateChange: state => { if (state === "connected") connected.resolve(); },
    }, auth);
    await connected.promise;
    expect(requestAt(fetcher).signal?.aborted).toBe(false);
    state.epoch++;
    if (next === "EOF") source.close();
    else source.enqueue(next === "frame" ? delta(1) : delta(1).slice(0, -1));
    await expect(handle.done).resolves.toEqual({ state: "cancelled", lastEventId: null });
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    if (next !== "EOF") expect(source.cancel).toHaveBeenCalledTimes(1);
    expect(onEvent).not.toHaveBeenCalled();
    expect(onAuthLost).not.toHaveBeenCalled();
    expect(onError).not.toHaveBeenCalled();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(clock.sleep).not.toHaveBeenCalled();
  });
});

describe("SSE active cancellation", () => {
  it("posts cancel with CSRF exactly once and aborts the stream while awaiting the receipt", async () => {
    const connected = deferred<void>(), cancelReceipt = deferred<Response>(), source = sse();
    const fetcher = fetchMock().mockResolvedValueOnce(source.response).mockImplementationOnce(() => cancelReceipt.promise);
    const { auth, onAuthLost } = authFixture(), onError = vi.fn();
    const { handle } = openStream({
      fetchImpl: fetcher, onError, onStateChange: state => { if (state === "connected") connected.resolve(); },
    }, auth);
    await connected.promise;
    const cancellation = handle.cancelTurn();
    expect(handle.cancelTurn()).toBe(cancellation);
    await expect(handle.done).resolves.toEqual({ state: "cancelled", lastEventId: null });
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    expect(source.cancel).toHaveBeenCalledTimes(1);
    const cancelRequest = expectRequest(fetcher, "/api/agent/turns/turn-a/cancel", "POST", undefined, 1);
    expect(cancelRequest.signal?.aborted).toBe(false); // Cancelling the stream must preserve this POST.
    cancelReceipt.resolve(json({ ...turn, state: "cancelled" }));
    await expect(cancellation).resolves.toMatchObject({ turnId: TURN, state: "cancelled" });
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(onAuthLost).not.toHaveBeenCalled();
    expect(onError).not.toHaveBeenCalled();
  });
  it.each(["handle", "external signal"] as const)("immediately aborts an idle read via %s without waiting for chunks, POST, or auth loss", async method => {
    const connected = deferred<void>(), external = new AbortController(), source = sse();
    const { auth, onAuthLost } = authFixture(), fetcher = fetchMock().mockResolvedValue(source.response), onError = vi.fn();
    const { handle, clock } = openStream({
      fetchImpl: fetcher, signal: external.signal, onError,
      onStateChange: state => { if (state === "connected") connected.resolve(); },
    }, auth);
    await connected.promise;
    expect(requestAt(fetcher).signal?.aborted).toBe(false);
    if (method === "handle") handle.abort(); else external.abort();
    expect(source.cancel).toHaveBeenCalledTimes(1);
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    await expect(handle.done).resolves.toEqual({ state: "cancelled", lastEventId: null });
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(onAuthLost).not.toHaveBeenCalled();
    expect(onError).not.toHaveBeenCalled();
    expect(clock.sleep).not.toHaveBeenCalled();
  });
  it("does not fetch for an already-aborted external signal", async () => {
    const controller = new AbortController(), fetcher = fetchMock();
    controller.abort();
    const { handle } = openStream({ fetchImpl: fetcher, signal: controller.signal });
    await expect(handle.done).resolves.toEqual({ state: "cancelled", lastEventId: null });
    expect(fetcher).not.toHaveBeenCalled();
  });
  it("aborts even when fetchImpl ignores its AbortSignal and never settles", async () => {
    const fetcher = fetchMock().mockImplementation(() => new Promise<Response>(() => undefined));
    const { handle } = openStream({ fetchImpl: fetcher });
    handle.abort();
    await expect(handle.done).resolves.toMatchObject({ state: "cancelled" });
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it("aborts a pending injected reconnect sleep cleanly", async () => {
    const sleeping = deferred<void>(), fetcher = fetchMock().mockResolvedValue(sse([], true).response);
    const { handle } = openStream({ fetchImpl: fetcher, sleep: () => {
      sleeping.resolve();
      return new Promise<void>(() => undefined);
    } });
    await sleeping.promise;
    handle.abort();
    await expect(handle.done).resolves.toMatchObject({ state: "cancelled" });
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it.each(["cancelPending", "clear"] as const)("WorkbenchAgentStreamClient.%s immediately aborts every idle read without waiting for chunks", async method => {
    const connected = deferred<void>(), { auth, onAuthLost } = authFixture();
    const sources = [sse(), sse()], fetcher = fetchMock().mockResolvedValueOnce(sources[0].response).mockResolvedValueOnce(sources[1].response);
    let count = 0;
    const clock = clockFixture(), client = new WorkbenchAgentStreamClient(auth, {
      fetchImpl: fetcher, now: clock.now, sleep: clock.sleep,
      onStateChange: state => { if (state === "connected" && ++count === 2) connected.resolve(); },
    });
    const handles = [client.streamTurn(TURN), client.streamTurn("turn-b")];
    activeStreams.push(...handles);
    await connected.promise;
    fetcher.mock.calls.forEach((_call, index) => expect(requestAt(fetcher, index).signal?.aborted).toBe(false));
    client[method]();
    sources.forEach(source => expect(source.cancel).toHaveBeenCalledTimes(1));
    fetcher.mock.calls.forEach((_call, index) => expect(requestAt(fetcher, index).signal?.aborted).toBe(true));
    expect(await Promise.all(handles.map(handle => handle.done))).toEqual([
      { state: "cancelled", lastEventId: null }, { state: "cancelled", lastEventId: null },
    ]);
    expect(onAuthLost).not.toHaveBeenCalled();
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(clock.sleep).not.toHaveBeenCalled();
  });
});

describe("WorkbenchAgentApi session, turn, usage, settings, and research endpoints", () => {
  it("encodes turn cursors and caps every requested page at 100 turns", async () => {
    const fetcher = fetchMock().mockImplementation(async () => json({ ...session, messages: [] }));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    const cursor = "private+/cursor==&turns_limit=900";
    await api.getSession(session.sessionId, undefined, { turnsLimit: 500, turnsCursor: cursor });
    const url = new URL(String(fetcher.mock.calls[0][0]), "https://fixture.test");
    expect(url.searchParams.getAll("turns_limit")).toEqual(["100"]);
    expect(url.searchParams.get("turns_cursor")).toBe(cursor);
    expect([...url.searchParams.keys()]).toEqual(["turns_limit", "turns_cursor"]);
    await api.getSession(session.sessionId, undefined, { turnsLimit: 1 });
    expect(new URL(String(fetcher.mock.calls[1][0]), "https://fixture.test").searchParams.get("turns_limit")).toBe("1");
  });
  it.each([0, -1, 1.5, NaN, Infinity])("rejects an invalid turn page limit %s before dispatch", limit => {
    const fetcher = fetchMock(), api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    expect(() => api.getSession(session.sessionId, undefined, { turnsLimit: limit })).toThrowError(expect.objectContaining({ code: "invalid_request" }));
    expect(fetcher).not.toHaveBeenCalled();
  });
  it.each(["prepared", "running", "failed", "cancelled", "completed"] as const)("parses the exact 16-field durable %s turn in session detail", async state => {
    const dto = { ...turn, state, lastEventId: `${TURN}:40`, replayStartSeq: 3, references,
      completedAt: state === "completed" || state === "failed" || state === "cancelled" ? AT : null };
    const fetcher = fetchMock().mockResolvedValue(json({ ...session, messages: [], turns: [{ ...dto, _runtime: { secret: "never retain" }, reservationId: "private" }], turnsNextCursor: "next-page" }));
    const result = await new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher }).getSession(session.sessionId);
    expect(result.turns).toEqual([dto]); expect(Object.keys(result.turns![0])).toHaveLength(16); expect(result.turnsNextCursor).toBe("next-page");
    expect(result.turns![0].references[1]).toMatchObject({ reportVersion: "v2", sectionId: "section-1" });
    expect(JSON.stringify(result.turns)).not.toContain("never retain");
  });
  it("defaults missing legacy turns to an empty page", async () => {
    const fetcher = fetchMock().mockResolvedValue(json({ ...session, messages: [] }));
    await expect(new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher }).getSession(session.sessionId)).resolves.toMatchObject({ turns: [], turnsNextCursor: null });
  });
  it.each(Object.keys(AGENT_SKILL_LABELS))("restores the allowlisted %s from durable turns and older message DTOs", async requestedSkill => {
    const message = { messageId: "old-user", turnId: "old-turn", sessionId: session.sessionId, role: "user", body: "Old question", sourceRefs: [], createdAt: AT, requestedSkill };
    const fetcher = fetchMock().mockResolvedValue(json({ ...session, messages: [message], turns: [{ ...turn, requestedSkill }] }));
    const result = await new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher }).getSession(session.sessionId);
    expect(result.turns![0].requestedSkill).toBe(requestedSkill); expect(result.messages[0].requestedSkill).toBe(requestedSkill);
  });
  it.each([undefined, null, "unknown", "research_query_draft", "__proto__", "constructor", ["note_lookup"], { private: "secret" }, true, 7])("filters untrusted requestedSkill %j without losing recovery", async requestedSkill => {
    const message = { messageId: "user", turnId: TURN, sessionId: session.sessionId, role: "user", body: "Question", sourceRefs: [], createdAt: AT, requestedSkill };
    const fetcher = fetchMock().mockResolvedValue(json({ ...session, messages: [message], turns: [{ ...turn, requestedSkill, arguments: { private: "secret" } }] }));
    const result = await new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher }).getSession(session.sessionId);
    expect(result.turns![0].requestedSkill).toBeNull(); expect(result.messages[0].requestedSkill).toBeNull();
    expect(JSON.stringify(result.turns)).not.toContain("secret");
  });
  it.each([
    { sessionId: "another-session" }, { state: "invented" }, { eventsUrl: "https://other.test/events" },
    { eventsUrl: `/api/agent/turns/another-turn/events` }, { lastEventId: "other:12" }, { lastEventId: `${TURN}:NaN` },
    { replayStartSeq: 0 }, { replayStartSeq: 1.2 }, { retryable: "true" }, { settlementState: "unknown" },
    { references: [{}] }, { retryInput: { message: "x", tool: "unknown", references: [] } },
  ])("rejects malformed or cross-session recovery DTO %j", async patch => {
    const fetcher = fetchMock().mockResolvedValue(json({ ...session, messages: [], turns: [{ ...turn, ...patch }] }));
    await expect(new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher }).getSession(session.sessionId)).rejects.toMatchObject({ code: "invalid_response" });
  });
  it.each(["failed", "cancelled"] as const)("keeps the revalidated %s retry body intact and drops unrelated metadata", async state => {
    const retryInput = { message: " 原问题 ", tool: "decompose_report", arguments: { reportId: "report-a", includeContext: false }, references };
    const fetcher = fetchMock().mockResolvedValue(json({ ...turn, state, settlementState: "settled", retryable: true, retryInput: { ...retryInput, _runtime: "secret" } }));
    const dto = await new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher }).getTurn(TURN);
    expect(dto.retryable).toBe(true); expect(dto.retryInput).toEqual(retryInput); expect(Object.keys(dto)).toHaveLength(16);
  });
  it.each([{ settlementState: "pending" }, { referencesUnavailable: true }, { state: "running" }, { retryable: false }])("closes unsafe retry material for %j", async patch => {
    const fetcher = fetchMock().mockResolvedValue(json({ ...turn, state: "failed", settlementState: "settled", retryable: true,
      retryInput: { message: "private question", references }, ...patch }));
    const dto = await new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher }).getTurn(TURN);
    expect(dto.retryable).toBe(false); expect(dto.retryInput).toBeNull();
  });
  it.each(["get", "cancel", "create"] as const)("rejects a mismatched %s turn receipt", async operation => {
    const fetcher = fetchMock().mockResolvedValue(json({ ...turn, turnId: operation === "create" ? TURN : "another", sessionId: "another-session" }));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    const result = operation === "get" ? api.getTurn(TURN) : operation === "cancel" ? api.cancelTurn(TURN) : api.createTurn(session.sessionId, { message: "x" }, { idempotencyKey: "new-key" });
    await expect(result).rejects.toMatchObject({ code: "invalid_response" });
  });
  it("lists sessions with studyId, standaloneOnly, limit, and offset exactly as supplied", async () => {
    const page = { sessions: [session], total: 12, limit: 5, offset: 0, hasMore: true };
    const fetcher = fetchMock().mockResolvedValue(json(page)), api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.listSessions({ studyId: "study & 中文", standaloneOnly: false, limit: 5, offset: 0 })).resolves.toEqual(page);
    const request = expectRequest(fetcher, "/api/agent/sessions?studyId=study+%26+%E4%B8%AD%E6%96%87&standaloneOnly=false&limit=5&offset=0");
    expect(Object.fromEntries(new URL(request.url, "https://workbench.test").searchParams)).toEqual({
      studyId: "study & 中文", standaloneOnly: "false", limit: "5", offset: "0",
    });
  });
  it("supports standalone sessions and omits a null studyId and omitted defaults", async () => {
    const fetcher = fetchMock().mockImplementation(async () => json({ sessions: [] }));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await api.listSessions({ studyId: null, standaloneOnly: true });
    await api.listSessions();
    expectRequest(fetcher, "/api/agent/sessions?standaloneOnly=true");
    expectRequest(fetcher, "/api/agent/sessions", "GET", undefined, 1);
  });
  it("creates a session with title, study, memory mode, and consent", async () => {
    const fetcher = fetchMock().mockResolvedValue(json(session, 201)), api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    const input = { title: "中文 research", studyId: "study-a", memoryMode: "auto_commit_with_undo", consentVersion: "consent-v2" } as const;
    await expect(api.createSession(input)).resolves.toEqual(session);
    expectRequest(fetcher, "/api/agent/sessions", "POST", input);
  });
  it("accepts WorkbenchApi directly and reads the adopted session CSRF", async () => {
    const workbench = new WorkbenchApi(), fetcher = fetchMock().mockResolvedValue(json(session, 201));
    workbench.adoptSession({ authenticated: true, member: parseMember(localMember), csrf_token: CSRF, expires_at: AT });
    const api = new WorkbenchAgentApi(workbench, { fetchImpl: fetcher });
    await api.createSession({});
    expectRequest(fetcher, "/api/agent/sessions", "POST", {});
  });
  it.each(["camelCase", "snake_case"] as const)("normalizes %s message rows and masks redacted sources", async shape => {
    const createdAt = "2026-01-01T00:00:00.000Z", common = { role: "assistant", body: "Private answer", citations: [{ reportId: "report-a" }], references };
    const readable = shape === "camelCase"
      ? { ...common, messageId: "message-a", turnId: TURN, sessionId: session.sessionId, sourceRefs: ["report-a"], createdAt, sourceRedacted: false }
      : { ...common, message_id: "message-a", turn_id: TURN, session_id: session.sessionId, source_refs_json: '["report-a"]', created_at: 1_767_225_600, source_redacted: false };
    const hidden = shape === "camelCase"
      ? { ...readable, messageId: "message-hidden", sourceRedacted: true }
      : { ...readable, message_id: "message-hidden", source_redacted: true };
    const fetcher = fetchMock().mockResolvedValue(json({ ...session, messages: [readable, hidden] }));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    const result = await api.getSession(session.sessionId);
    expect(result).toMatchObject(session);
    expect(result.messages[0]).toEqual({
      messageId: "message-a", turnId: TURN, sessionId: session.sessionId, role: "assistant", body: "Private answer",
      sourceRefs: ["report-a"], createdAt, sourceRedacted: false, citations: [{ reportId: "report-a" }], references, requestedSkill: null,
    });
    expect(result.messages[1]).toEqual({
      messageId: "message-hidden", turnId: TURN, sessionId: session.sessionId, role: "assistant", body: "",
      sourceRefs: [], createdAt, sourceRedacted: true, requestedSkill: null,
    });
    expect(Object.hasOwn(result.messages[1], "citations")).toBe(false);
    expect(Object.hasOwn(result.messages[1], "references")).toBe(false);
    expectRequest(fetcher, "/api/agent/sessions/session-a");
  });
  it.each([
    { sessionId: "another-session" }, { role: "tool" }, { sourceRefs: ["report-a", 3] },
    { createdAt: "not-a-date" }, { sourceRedacted: "true" }, { citations: {} }, { references: {} },
  ])("rejects malformed or cross-session messages %j", async patch => {
    const message = { messageId: "message-a", turnId: TURN, sessionId: session.sessionId, role: "user",
      body: "question", sourceRefs: [], createdAt: AT, ...patch };
    const fetcher = fetchMock().mockResolvedValue(json({ ...session, messages: [message] }));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.getSession(session.sessionId)).rejects.toMatchObject({ code: "invalid_response", status: 200 });
  });
  it("reads saved retrieval evidence and rejects a receipt for a different turn", async () => {
    const evidence = { turnId: TURN, sessionId: session.sessionId, status: "ready", hits: [] };
    const fetcher = fetchMock().mockResolvedValueOnce(json(evidence)).mockResolvedValueOnce(json({ ...evidence, turnId: "other-turn" }));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.getTurnSources(TURN)).resolves.toEqual(evidence);
    expectRequest(fetcher, `/api/agent/turns/${TURN}/sources`);
    await expect(api.getTurnSources(TURN)).rejects.toMatchObject({ code: "invalid_response" });
  });
  it("rejects a response belonging to another session", async () => {
    const fetcher = fetchMock().mockResolvedValue(json({ ...session, sessionId: "session-other", messages: [] }));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.getSession(session.sessionId)).rejects.toMatchObject({ code: "invalid_response" });
  });
  it("renames with PATCH and discards the HTTP 200 DELETE receipt", async () => {
    const renamed = { ...session, title: "New name" };
    const fetcher = fetchMock().mockResolvedValueOnce(json(renamed)).mockResolvedValueOnce(json({ sessionId: session.sessionId, deleted: true }, 200));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.renameSession(session.sessionId, renamed.title)).resolves.toEqual(renamed);
    await expect(api.deleteSession(session.sessionId)).resolves.toBeUndefined();
    expectRequest(fetcher, "/api/agent/sessions/session-a", "PATCH", { title: "New name" });
    expectRequest(fetcher, "/api/agent/sessions/session-a", "DELETE", undefined, 1);
  });
  it("moves the existing session with CSRF and a project ID", async () => {
    const moved = { ...session, studyId: "study-b" };
    const fetcher = fetchMock().mockResolvedValue(json(moved));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.moveSession(session.sessionId, "study-b", new AbortController().signal)).resolves.toEqual(moved);
    expectRequest(fetcher, "/api/agent/sessions/session-a/project", "PATCH", { studyId: "study-b" });
  });
  it("honors the legacy third-argument signal for an in-flight project move", async () => {
    const fetcher = fetchMock().mockImplementation(() => new Promise(() => {}));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    const controller = new AbortController();
    const pending = api.moveSession(session.sessionId, "study-b", controller.signal);
    expectRequest(fetcher, "/api/agent/sessions/session-a/project", "PATCH", { studyId: "study-b" });
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(fetcher.mock.calls[0][1]?.signal?.aborted).toBe(true);
  });
  it("sends an optional expected scope while ungrouping without shifting the signal", async () => {
    const moved = { ...session, studyId: null };
    const fetcher = fetchMock().mockResolvedValue(json(moved));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.moveSession(session.sessionId, null, new AbortController().signal, "study-a")).resolves.toEqual(moved);
    expectRequest(fetcher, "/api/agent/sessions/session-a/project", "PATCH", { studyId: null, expectedStudyId: "study-a" });
  });
  it.each([{ sessionId: "other-session" }, { studyId: "other-study" }])("rejects a mismatched project move receipt %j", async patch => {
    const fetcher = fetchMock().mockResolvedValue(json({ ...session, studyId: "study-b", ...patch }));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.moveSession(session.sessionId, "study-b")).rejects.toMatchObject({ code: "invalid_response", failureCategory: "status_unknown" });
  });
  it("creates a turn with idempotency, CSRF, optional tool arguments, and structured @report/@section chips", async () => {
    const fetcher = fetchMock().mockResolvedValue(json(turn, 201)), api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    const input: CreateAgentTurnInput = {
      message: "Compare @报告：report-a and @章节：report-a:section-1", tool: "report_section_reader",
      arguments: { reportId: "report-a", jsonPointer: "/sections/0", includeContext: false }, references,
    };
    const before = JSON.stringify(input);
    await expect(api.createTurn(session.sessionId, input, { idempotencyKey: "turn-key-a" })).resolves.toEqual(turn);
    const request = expectRequest(fetcher, "/api/agent/sessions/session-a/turns", "POST", input);
    expect(request.headers.get("Idempotency-Key")).toBe("turn-key-a");
    expect(JSON.stringify(input)).toBe(before);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it("does not add optional fields to a plain message turn", async () => {
    const fetcher = fetchMock().mockResolvedValue(json(turn)), api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await api.createTurn(session.sessionId, { message: "Hello" }, { idempotencyKey: "plain-turn" });
    expectRequest(fetcher, "/api/agent/sessions/session-a/turns", "POST", { message: "Hello" });
  });
  it("gets and cancels the existing turn without creating another", async () => {
    const cancelled = { ...turn, state: "cancelled" };
    const fetcher = fetchMock().mockResolvedValueOnce(json(turn)).mockResolvedValueOnce(json(cancelled));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.getTurn(TURN)).resolves.toEqual(turn);
    await expect(api.cancelTurn(TURN)).resolves.toEqual(cancelled);
    expectRequest(fetcher, "/api/agent/turns/turn-a");
    expectRequest(fetcher, "/api/agent/turns/turn-a/cancel", "POST", undefined, 1);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
  it("gets both quota tracks and gets/updates project knowledge settings", async () => {
    const patch = { use_global_memory: true, use_notes: false }, updated = { ...settings, ...patch };
    const fetcher = fetchMock().mockResolvedValueOnce(json(usage)).mockResolvedValueOnce(json(settings)).mockResolvedValueOnce(json(updated));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.getUsage()).resolves.toEqual(usage);
    await expect(api.getProjectSettings("project:a")).resolves.toEqual(settings);
    await expect(api.updateProjectSettings("project:a", patch)).resolves.toEqual(updated);
    expectRequest(fetcher, "/api/agent/usage");
    expectRequest(fetcher, "/api/agent/projects/project%3Aa/settings", "GET", undefined, 1);
    expectRequest(fetcher, "/api/agent/projects/project%3Aa/settings", "PATCH", patch, 2);
  });
  it("creates a research draft and retrieves its tool call", async () => {
    const input = { projectId: research.projectId, query: research.query, days: research.days, turnId: TURN, callId: research.callId };
    const fetcher = fetchMock().mockImplementation(async () => json(research));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.createResearchDraft(session.sessionId, input)).resolves.toEqual(research);
    await expect(api.getToolCall(research.callId)).resolves.toEqual(research);
    expectRequest(fetcher, "/api/agent/sessions/session-a/research-drafts", "POST", input);
    expectRequest(fetcher, "/api/agent/tool-calls/call-a", "GET", undefined, 1);
  });
  it("confirms research with the exact hash, digest, and reviewed arguments", async () => {
    const confirmed = { ...research, status: "confirmed", jobId: "job-a", reused: false };
    const fetcher = fetchMock().mockResolvedValue(json(confirmed)), api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    const input = { confirmationHash: research.confirmationHash, argumentsDigest: research.argumentsDigest,
      projectId: research.projectId, query: research.query, days: research.days };
    await expect(api.confirmResearchToolCall(research.callId, input)).resolves.toEqual(confirmed);
    expectRequest(fetcher, "/api/agent/tool-calls/call-a/confirm", "POST", input);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it.each([undefined, "User declined"])("rejects a research tool call with reason %j", async reason => {
    const rejected = { ...research, status: "rejected" }, fetcher = fetchMock().mockResolvedValue(json(rejected));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.rejectResearchToolCall(research.callId, reason)).resolves.toEqual(rejected);
    expectRequest(fetcher, "/api/agent/tool-calls/call-a/reject", "POST", reason === undefined ? undefined : { reason });
  });
  it("lists research cards without changing their confirmation or progress metadata", async () => {
    const page = { sessionId: session.sessionId, cards: [{ ...research, progressPhase: "searching", stageHistory: ["queued", "searching"], reportReady: false }] };
    const fetcher = fetchMock().mockResolvedValue(json(page)), api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.listSessionResearchCards(session.sessionId)).resolves.toEqual(page);
    expectRequest(fetcher, "/api/agent/sessions/session-a/research-cards");
  });
  it.each(["../session", "a/b", "a?b", "a%b", "", "a".repeat(201)])("rejects unsafe resource identifier %j before fetch", id => {
    const fetcher = fetchMock(), api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    expect(() => api.getSession(id)).toThrowError(expect.objectContaining({ code: "invalid_request", failureCategory: "not_sent" }));
    expect(fetcher).not.toHaveBeenCalled();
  });
});

describe("AgentApiError classification and shared in-memory HTTP transport", () => {
  it.each([
    { status: 0, code: "network_error", options: { dispatched: false, write: true }, category: "not_sent" },
    { status: 422, code: "validation_failed", options: { write: true }, category: "not_sent" },
    { status: 409, code: "not_ready", options: { write: true }, category: "not_sent" },
    { status: 0, code: "network_error", options: { dispatched: true, write: true }, category: "status_unknown" },
    { status: 503, code: "request_failed", options: { write: true }, category: "status_unknown" },
    { status: 201, code: "invalid_response", options: { write: true }, category: "status_unknown" },
    { status: 409, code: "stream_resume_unavailable", options: {}, category: "status_unknown" },
    { status: 503, code: "provider_unavailable", options: { write: true }, category: "execution_failed" },
    { status: 422, code: "tool_failed", options: { write: true }, category: "execution_failed" },
    { status: 500, code: "request_failed", options: { write: false }, category: "execution_failed" },
    { status: 429, code: "quota_exceeded", options: { write: true }, category: "quota_exceeded" },
  ])("classifies $status $code as $category", ({ status, code, options, category }) => {
    expect(classifyAgentFailure(status, code, options)).toBe(category);
    expect(new AgentApiError("failure", code, status, options).failureCategory).toBe(category);
  });
  it.each(["quota_exceeded", "daily_limit", "daily_limit_exceeded", "daily_limit_reached", "active_job_limit", "active_limit", "active_limit_reached"])("recognizes quota code %s", code => {
    expect(classifyAgentFailure(429, code, { write: true })).toBe("quota_exceeded");
  });
  it.each([
    { status: 503, code: "request_failed", category: "status_unknown", retryable: false },
    { status: 503, code: "provider_unavailable", category: "execution_failed", retryable: true },
    { status: 422, code: "tool_failed", category: "execution_failed", retryable: false },
    { status: 429, code: "quota_exceeded", category: "quota_exceeded", retryable: true },
    { status: 409, code: "stream_resume_unavailable", category: "status_unknown", retryable: false },
    { status: 409, code: "not_ready", category: "not_sent", retryable: false },
  ])("preserves $code from a write without automatically retrying it", async ({ status, code, category, retryable }) => {
    const fetcher = fetchMock().mockResolvedValue(errorResponse(status, code));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    const failure = await api.createTurn(session.sessionId, { message: "One turn" }, { idempotencyKey: "one-turn" }).catch(error => error);
    expect(failure).toBeInstanceOf(AgentApiError);
    expect(failure).toMatchObject({ name: "AgentApiError", status, code, failureCategory: category, retryable, authLost: false });
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it.each(["GET", "POST"] as const)("classifies a network failure after %s dispatch", async method => {
    const fetcher = fetchMock().mockRejectedValue(new TypeError("connection lost"));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    const request = method === "GET" ? api.getUsage() : api.createSession({ title: "Research" });
    await expect(request).rejects.toMatchObject({
      code: "network_error", status: 0, failureCategory: method === "POST" ? "status_unknown" : "not_sent",
      retryable: method === "GET",
    });
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it.each(["", "contains space", "line\nbreak", "x".repeat(129)])("does not send invalid idempotency key %j", async idempotencyKey => {
    const fetcher = fetchMock(), api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.createTurn(session.sessionId, { message: "Hello" }, { idempotencyKey })).rejects.toMatchObject({
      code: "invalid_request", failureCategory: "not_sent",
    });
    expect(fetcher).not.toHaveBeenCalled();
  });
  it("classifies an unserializable body as not_sent", async () => {
    const fetcher = fetchMock(), api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    const args: Record<string, unknown> = {};
    args.circular = args;
    await expect(api.createTurn(session.sessionId, { message: "Hello", arguments: args }, { idempotencyKey: "circular" })).rejects.toMatchObject({
      code: "invalid_request", failureCategory: "not_sent",
    });
    expect(fetcher).not.toHaveBeenCalled();
  });
  for (const method of ["GET", "POST"] as const) {
    it.each(["invalid JSON", "non-object JSON"] as const)("treats " + method + " %s as an invalid response with the correct certainty", async malformed => {
      const response = malformed === "invalid JSON" ? new Response("{", { status: 200 }) : json([]);
      const fetcher = fetchMock().mockResolvedValue(response), api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
      const request = method === "GET" ? api.getUsage() : api.createSession({});
      await expect(request).rejects.toMatchObject({ code: "invalid_response", status: 200,
        failureCategory: method === "POST" ? "status_unknown" : "not_sent", retryable: false });
      expect(fetcher).toHaveBeenCalledTimes(1);
    });
  }
  it.each(["error", "detail"])("decodes the %s envelope and preserves body diagnostic IDs", async envelope => {
    const detail = { code: "version_conflict", message: "Changed elsewhere", requestId: "body-request", traceId: "body-trace", currentVersion: 7, retryable: false };
    const fetcher = fetchMock().mockResolvedValue(json({ [envelope]: detail }, 409, { "X-Request-ID": "header-request", "X-Trace-ID": "header-trace" }));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.getTurn(TURN)).rejects.toMatchObject({
      name: "AgentApiError", message: detail.message, code: detail.code, status: 409,
      requestId: detail.requestId, traceId: detail.traceId, details: detail, retryable: false,
    });
  });
  it("uses diagnostic response headers when the body omits IDs", async () => {
    const fetcher = fetchMock().mockResolvedValue(errorResponse(500, "execution_failed", {}, { "X-Request-ID": "request-header", "X-Trace-ID": "trace-header" }));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.getUsage()).rejects.toMatchObject({ requestId: "request-header", traceId: "trace-header", failureCategory: "execution_failed" });
  });
  it.each([
    { header: "12", seconds: 12 }, { header: "1.25", seconds: 2 }, { header: " 3 ", seconds: 3 },
    { header: "0", seconds: 0 }, { header: "Tue, 01 Dec 2026 00:00:08 GMT", seconds: 8 },
    { header: "Mon, 30 Nov 2026 23:59:00 GMT", seconds: 0 }, { header: "not-a-delay", seconds: 7 },
  ])("parses Retry-After $header deterministically", async ({ header, seconds }) => {
    const fetcher = fetchMock().mockResolvedValue(errorResponse(429, "quota_exceeded", { retryAfterSeconds: 7 }, { "Retry-After": header }));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.getUsage()).rejects.toMatchObject({ retryAfterSeconds: seconds, failureCategory: "quota_exceeded" });
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it.each([7, -1])("validates body retryAfterSeconds %i without a header", async seconds => {
    const fetcher = fetchMock().mockResolvedValue(errorResponse(429, "quota_exceeded", { retryAfterSeconds: seconds }));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.getUsage()).rejects.toHaveProperty("retryAfterSeconds", seconds >= 0 ? seconds : undefined);
  });
  it("handles a non-JSON HTTP 401 as auth loss", async () => {
    const { auth, onAuthLost } = authFixture();
    const fetcher = fetchMock().mockResolvedValue(new Response("unauthorized", { status: 401 }));
    const api = new WorkbenchAgentApi(auth, { fetchImpl: fetcher });
    await expect(api.getUsage()).rejects.toMatchObject({ code: "unauthenticated", status: 401, authLost: true });
    expect(onAuthLost).toHaveBeenCalledTimes(1);
  });
  it("does not treat Viewer 403 forbidden as auth loss or cancel another request", async () => {
    const pending = deferred<Response>(), { auth, onAuthLost } = authFixture(), optionsAuthLost = vi.fn();
    const fetcher = fetchMock().mockImplementationOnce(() => pending.promise)
      .mockResolvedValueOnce(errorResponse(403, "forbidden"));
    const api = new WorkbenchAgentApi(auth, { fetchImpl: fetcher, onAuthLost: optionsAuthLost });
    const usageRequest = api.getUsage();
    await expect(api.createSession({})).rejects.toMatchObject({ status: 403, code: "forbidden", authLost: false, failureCategory: "not_sent", retryable: false });
    expect(requestAt(fetcher).signal?.aborted).toBe(false);
    expect(onAuthLost).not.toHaveBeenCalled();
    expect(optionsAuthLost).not.toHaveBeenCalled();
    pending.resolve(json(usage));
    await expect(usageRequest).resolves.toEqual(usage);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
  it("401 authz_stale clears external memory, cancels other requests, and rejects late responses", async () => {
    const pending = deferred<Response>(), { auth, onAuthLost } = authFixture(), optionsAuthLost = vi.fn();
    const external = new Map([["private", "data"]]);
    onAuthLost.mockImplementation(() => external.clear());
    const fetcher = fetchMock().mockImplementationOnce(() => pending.promise)
      .mockResolvedValueOnce(errorResponse(401, "authz_stale"));
    const api = new WorkbenchAgentApi(auth, { fetchImpl: fetcher, onAuthLost: optionsAuthLost });
    const cancelled = expect(api.getUsage()).rejects.toMatchObject({ name: "AbortError" });
    const failure = await api.getTurn(TURN).catch(error => error);
    expect(failure).toMatchObject({ status: 401, code: "authz_stale", authLost: true, retryable: false });
    await cancelled;
    expect(external.size).toBe(0);
    expect(onAuthLost).toHaveBeenCalledExactlyOnceWith(failure);
    expect(optionsAuthLost).toHaveBeenCalledExactlyOnceWith(failure);
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    expect(requestAt(fetcher, 1).signal?.aborted).toBe(true);
    pending.resolve(json(usage));
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(storageAccess).not.toHaveBeenCalled();
  });
  it("does not double-call a shared auth-loss callback", async () => {
    const { auth, onAuthLost } = authFixture(), fetcher = fetchMock().mockResolvedValue(errorResponse(401, "authz_stale"));
    const api = new WorkbenchAgentApi(auth, { fetchImpl: fetcher, onAuthLost });
    await expect(api.getUsage()).rejects.toMatchObject({ code: "authz_stale" });
    expect(onAuthLost).toHaveBeenCalledTimes(1);
  });
  it.each(["cancelPending", "clear", "external"] as const)("cancels a fetch that ignores AbortSignal through %s", async method => {
    const fetcher = fetchMock().mockImplementation(() => new Promise<Response>(() => undefined));
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher }), controller = new AbortController();
    const cancelled = expect(api.getUsage(controller.signal)).rejects.toMatchObject({ name: "AbortError" });
    if (method === "external") controller.abort(); else api[method]();
    await cancelled;
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it("prevents dispatch with an already-aborted HTTP signal", async () => {
    const controller = new AbortController(), fetcher = fetchMock();
    controller.abort();
    const api = new WorkbenchAgentApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.getUsage(controller.signal)).rejects.toMatchObject({ name: "AbortError" });
    expect(fetcher).not.toHaveBeenCalled();
  });
  it("ignores a late HTTP response from a previous auth epoch", async () => {
    const response = deferred<Response>(), { auth, state, onAuthLost } = authFixture();
    const fetcher = fetchMock().mockImplementationOnce(() => response.promise), api = new WorkbenchAgentApi(auth, { fetchImpl: fetcher });
    const cancelled = expect(api.getUsage()).rejects.toMatchObject({ name: "AbortError" });
    state.epoch++;
    response.resolve(json(usage));
    await cancelled;
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    expect(onAuthLost).not.toHaveBeenCalled();
  });
});

describe("WorkbenchNotesApi", () => {
  it("lists with the exact projectId parameter, all filters, and an opaque cursor", async () => {
    const item = { ...note, noteId: "note-internal-a", indexState: "indexed" };
    const page = { items: [item], nextCursor: "next-cursor", hasMore: true };
    const fetcher = fetchMock().mockResolvedValue(json(page)), api = new WorkbenchNotesApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.listItems({
      sourceApp: "clipper.app", projectId: "project & 中文", reportId: "report-a",
      includeTombstones: true, limit: 25, cursor: "a+b/=%",
    })).resolves.toEqual(page);
    const request = requestAt(fetcher), url = new URL(request.url, "https://workbench.test");
    expect(url.pathname).toBe("/api/notes/v1/items");
    expect(Object.fromEntries(url.searchParams)).toEqual({
      sourceApp: "clipper.app", projectId: "project & 中文", reportId: "report-a",
      includeTombstones: "true", limit: "25", cursor: "a+b/=%",
    });
    expect(url.searchParams.has("studyId")).toBe(false);
    expect(url.searchParams.has("study_id")).toBe(false);
    expectRequest(fetcher, request.url);
  });
  it("omits unspecified filters and preserves includeTombstones=false", async () => {
    const fetcher = fetchMock().mockImplementation(async () => json({ items: [], nextCursor: null, hasMore: false }));
    const api = new WorkbenchNotesApi(authFixture().auth, { fetchImpl: fetcher });
    await api.listItems();
    await api.listItems({ includeTombstones: false, limit: 1 });
    expectRequest(fetcher, "/api/notes/v1/items");
    expectRequest(fetcher, "/api/notes/v1/items?includeTombstones=false&limit=1", "GET", undefined, 1);
  });
  it.each(["100% complete", "opaque%2Fnote", "%", "项目%🧪"])("get/upsert/delete encode and round-trip the opaque externalNoteId %j exactly once", async externalNoteId => {
    const event = { ...note, externalNoteId }, item = { ...event, noteId: "internal-note", indexState: "indexed" };
    const applied = { ...receipt, externalNoteId }, deleted = { ...applied, status: "deleted", indexState: "deleted" };
    const fetcher = fetchMock().mockResolvedValueOnce(json(item)).mockResolvedValueOnce(json(applied)).mockResolvedValueOnce(json(deleted));
    const api = new WorkbenchNotesApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.getItem(externalNoteId, note.sourceApp)).resolves.toEqual(item);
    await expect(api.upsertItem(event, { idempotencyKey: "note-upsert-key" })).resolves.toEqual(applied);
    await expect(api.deleteItem({ externalNoteId, sourceApp: note.sourceApp, version: 3 }, { idempotencyKey: "note-delete-key" })).resolves.toEqual(deleted);
    const path = "/api/notes/v1/items/" + encodeURIComponent(externalNoteId) + "?sourceApp=" + encodeURIComponent(note.sourceApp);
    expectRequest(fetcher, path);
    const upsert = expectRequest(fetcher, path, "PUT", event, 1);
    const deletion = expectRequest(fetcher, path, "DELETE", undefined, 2);
    expect(upsert.headers.get("Idempotency-Key")).toBe("note-upsert-key");
    expect(upsert.headers.get("X-Note-Version")).toBeNull();
    expect(deletion.headers.get("X-Note-Version")).toBe("3");
    expect(deletion.headers.get("Idempotency-Key")).toBe("note-delete-key");
    for (let index = 0; index < 3; index++) {
      const url = new URL(requestAt(fetcher, index).url, "https://workbench.test");
      expect(decodeURIComponent(url.pathname.slice("/api/notes/v1/items/".length))).toBe(externalNoteId);
      expect(url.searchParams.get("sourceApp")).toBe(note.sourceApp);
    }
    expect(fetcher).toHaveBeenCalledTimes(3);
  });
  it.each([
    { visibility: "public" }, { visibility: undefined }, { operation: "delete" }, { operation: undefined },
  ])("enforces private upserts before dispatch for %j", patch => {
    const fetcher = fetchMock(), api = new WorkbenchNotesApi(authFixture().auth, { fetchImpl: fetcher });
    const write = () => api.upsertItem({ ...note, ...patch } as unknown as PrivateNoteUpsertEvent, { idempotencyKey: "invalid-note" });
    expect(write).toThrow(AgentApiError);
    expect(write).toThrowError(expect.objectContaining({ code: "validation_failed", status: 422, failureCategory: "not_sent" }));
    expect(fetcher).not.toHaveBeenCalled();
  });
  it.each(["", ".", "..", "a/b", "a\\b", "a\u0000b", "x".repeat(201)])("rejects unsafe externalNoteId %j before any request", externalNoteId => {
    const fetcher = fetchMock(), api = new WorkbenchNotesApi(authFixture().auth, { fetchImpl: fetcher });
    expect(() => api.getItem(externalNoteId, note.sourceApp)).toThrowError(expect.objectContaining({ code: "validation_failed" }));
    expect(fetcher).not.toHaveBeenCalled();
  });
  it.each([0, -1, 1.5, NaN, Number.MAX_SAFE_INTEGER + 1])("rejects an invalid delete version %j", version => {
    const fetcher = fetchMock(), api = new WorkbenchNotesApi(authFixture().auth, { fetchImpl: fetcher });
    expect(() => api.deleteItem({ externalNoteId: note.externalNoteId, sourceApp: note.sourceApp, version }, { idempotencyKey: "delete-key" }))
      .toThrowError(expect.objectContaining({ code: "validation_failed", failureCategory: "not_sent" }));
    expect(fetcher).not.toHaveBeenCalled();
  });
  it.each([
    { status: 401, code: "authz_stale", authLost: true },
    { status: 403, code: "forbidden", authLost: false },
    { status: 409, code: "version_conflict", authLost: false },
    { status: 410, code: "source_deleted", authLost: false },
    { status: 410, code: "report_archived", authLost: false },
  ])("preserves $status $code and distinguishes Viewer denial from auth loss", async ({ status, code, authLost }) => {
    const { auth, onAuthLost } = authFixture();
    const fetcher = fetchMock().mockResolvedValue(errorResponse(status, code, { currentVersion: 7 }));
    const api = new WorkbenchNotesApi(auth, { fetchImpl: fetcher });
    const failure = await api.upsertItem(note, { idempotencyKey: "one-note-write" }).catch(error => error);
    expect(failure).toBeInstanceOf(AgentApiError);
    expect(failure).toMatchObject({ status, code, authLost, retryable: false, failureCategory: "not_sent", details: { currentVersion: 7 } });
    expect(onAuthLost).toHaveBeenCalledTimes(authLost ? 1 : 0);
    if (authLost) expect(onAuthLost).toHaveBeenCalledWith(failure);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(storageAccess).not.toHaveBeenCalled();
  });
  const tokenMetadata = {
    tokenId: "pat:a", prefix: "notes_pat_", scopes: ["notes:read", "notes:write"],
    createdAt: AT, expiresAt: "2026-12-08T00:00:00.000Z", revokedAt: null,
  };
  it("lists PAT metadata without manufacturing a token secret", async () => {
    const response = { tokens: [tokenMetadata] }, fetcher = fetchMock().mockResolvedValue(json(response));
    const api = new WorkbenchNotesApi(authFixture().auth, { fetchImpl: fetcher });
    const result = await api.listTokens();
    expect(result).toEqual(response);
    expect(Object.hasOwn(result.tokens[0], "token")).toBe(false);
    expectRequest(fetcher, "/api/notes/v1/tokens");
  });
  it.each(["expiresInDays", "expiresAt"] as const)("issues a scoped token with %s and CSRF", async expiry => {
    const input = expiry === "expiresInDays"
      ? { scopes: ["notes:read" as const, "notes:write" as const], expiresInDays: 7 }
      : { scopes: ["notes:read" as const], expiresAt: tokenMetadata.expiresAt };
    const created = { ...tokenMetadata, token: "notes_pat_once-only-secret" };
    const fetcher = fetchMock().mockResolvedValue(json(created, 201)), api = new WorkbenchNotesApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.issueToken(input)).resolves.toEqual(created);
    expectRequest(fetcher, "/api/notes/v1/tokens", "POST", input);
    expect(storageAccess).not.toHaveBeenCalled();
  });
  it("revokes a token with DELETE and accepts an empty 204 response", async () => {
    const fetcher = fetchMock().mockResolvedValue(json(undefined, 204)), api = new WorkbenchNotesApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.revokeToken("pat:a")).resolves.toBeUndefined();
    expectRequest(fetcher, "/api/notes/v1/tokens/pat%3Aa", "DELETE");
  });
});

describe("WorkbenchMemoryApi", () => {
  it.each(["studyId", "projectId"] as const)("maps %s to its snake_case query parameter with pagination", async field => {
    const page = { items: [memory], limit: 10, offset: 0, hasMore: false };
    const fetcher = fetchMock().mockResolvedValue(json(page)), api = new WorkbenchMemoryApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.listMemories({ [field]: "project & 中文", status: "committed", limit: 10, offset: 0 })).resolves.toEqual(page);
    const request = requestAt(fetcher), url = new URL(request.url, "https://workbench.test");
    expect(url.pathname).toBe("/api/agent/memories");
    expect(Object.fromEntries(url.searchParams)).toEqual({
      [field === "studyId" ? "study_id" : "project_id"]: "project & 中文", status: "committed", limit: "10", offset: "0",
    });
    expect(url.searchParams.has("studyId")).toBe(false);
    expect(url.searchParams.has("projectId")).toBe(false);
    expectRequest(fetcher, request.url);
  });
  it("rejects both studyId and projectId without issuing fetch", () => {
    const fetcher = fetchMock(), api = new WorkbenchMemoryApi(authFixture().auth, { fetchImpl: fetcher });
    const list = () => api.listMemories({ studyId: "study-a", projectId: "project-a" });
    expect(list).toThrow(AgentApiError);
    expect(list).toThrowError(expect.objectContaining({ status: 422, code: "validation_failed", failureCategory: "not_sent" }));
    expect(fetcher).not.toHaveBeenCalled();
  });
  it("omits default list filters", async () => {
    const fetcher = fetchMock().mockResolvedValue(json({ items: [], limit: 20, offset: 0, hasMore: false }));
    const api = new WorkbenchMemoryApi(authFixture().auth, { fetchImpl: fetcher });
    await api.listMemories();
    expectRequest(fetcher, "/api/agent/memories");
  });
  it.each([
    { method: "confirmMemory", suffix: "/confirm", verb: "POST", state: "committed", status: "confirmed" },
    { method: "rejectMemory", suffix: "/reject", verb: "POST", state: "retracted", status: "retracted" },
    { method: "undoMemory", suffix: "/undo", verb: "POST", state: "retracted", status: "retracted" },
    { method: "deleteMemory", suffix: "", verb: "DELETE", state: "retracted", status: "retracted" },
  ] as const)("$method sends $verb and returns the updated memory", async ({ method, suffix, verb, state, status }) => {
    const result = { ...memory, state, status, version: 3 };
    const fetcher = fetchMock().mockResolvedValue(json(result)), api = new WorkbenchMemoryApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api[method](memory.memoryId)).resolves.toEqual(result);
    expectRequest(fetcher, "/api/agent/memories/memory-a" + suffix, verb);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it.each([true, false, undefined])("edits with PATCH, version, memoryType, and confirm=%j", async confirm => {
    const input = { body: "Revised 中文 preference", version: 2, memoryType: "preference" as const,
      ...(confirm === undefined ? {} : { confirm }) };
    const result = { ...memory, ...input, version: 3 };
    const fetcher = fetchMock().mockResolvedValue(json(result)), api = new WorkbenchMemoryApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.editMemory(memory.memoryId, input)).resolves.toEqual(result);
    expectRequest(fetcher, "/api/agent/memories/memory-a", "PATCH", input);
  });
  it("omits optional edit fields rather than inventing confirmation or type changes", async () => {
    const fetcher = fetchMock().mockResolvedValue(json(memory)), api = new WorkbenchMemoryApi(authFixture().auth, { fetchImpl: fetcher });
    await api.editMemory(memory.memoryId, { body: "Updated", version: 2 });
    expectRequest(fetcher, "/api/agent/memories/memory-a", "PATCH", { body: "Updated", version: 2 });
  });
  it.each([
    { memoryMode: "auto_commit_with_undo", consentVersion: "consent-v2" },
    { memoryMode: "confirm_first", consentVersion: null },
    { memoryMode: "confirm_first" },
  ] as const)("sets session memory mode and consent using $memoryMode", async input => {
    const result = { sessionId: session.sessionId, memoryMode: input.memoryMode, consentVersion: input.consentVersion ?? null };
    const fetcher = fetchMock().mockResolvedValue(json(result)), api = new WorkbenchMemoryApi(authFixture().auth, { fetchImpl: fetcher });
    await expect(api.setSessionMemoryMode(session.sessionId, input)).resolves.toEqual(result);
    expectRequest(fetcher, "/api/agent/sessions/session-a/memory-mode", "PATCH", input);
  });
  it.each([
    { status: 409, code: "version_conflict", authLost: false },
    { status: 409, code: "state_conflict", authLost: false },
    { status: 403, code: "forbidden", authLost: false },
    { status: 401, code: "authz_stale", authLost: true },
  ])("handles $status $code without conflating conflicts/Viewer denial with auth loss", async ({ status, code, authLost }) => {
    const { auth, onAuthLost } = authFixture(), fetcher = fetchMock().mockResolvedValue(errorResponse(status, code, { currentVersion: 3 }));
    const api = new WorkbenchMemoryApi(auth, { fetchImpl: fetcher });
    const failure = await api.editMemory(memory.memoryId, { body: "Updated", version: 2, confirm: true }).catch(error => error);
    expect(failure).toBeInstanceOf(AgentApiError);
    expect(failure).toMatchObject({ status, code, authLost, failureCategory: "not_sent", retryable: false, details: { currentVersion: 3 } });
    expect(onAuthLost).toHaveBeenCalledTimes(authLost ? 1 : 0);
    if (authLost) expect(onAuthLost).toHaveBeenCalledWith(failure);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(storageAccess).not.toHaveBeenCalled();
  });
});


describe("bounded authentication error bodies", () => {
  it.each([401, 403])("aborts an unclosed HTTP %i stream response at the injected deadline", async status => {
    const { auth, onAuthLost } = authFixture();
    const timeout = deferred<void>(), reading = deferred<void>();
    const sleep = vi.fn((_ms: number, _signal?: AbortSignal) => { reading.resolve(); return timeout.promise; });
    const body = new ReadableStream<Uint8Array>({ start(controller) { controller.enqueue(encoder.encode('{"error":')); } });
    const fetcher = fetchMock().mockResolvedValue(new Response(body, { status }));
    const { handle } = openStream({ fetchImpl: fetcher, sleep, errorBodyTimeoutMs: 25, onAuthLost }, auth);
    await reading.promise;
    expect(onAuthLost).not.toHaveBeenCalled();
    expect(sleep).toHaveBeenCalledWith(25, expect.any(AbortSignal));
    timeout.resolve();
    const failure = await handle.done.catch(error => error);
    expect(failure).toMatchObject({ status, authLost: true });
    expect(onAuthLost).toHaveBeenCalledExactlyOnceWith(failure);
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });
  it.each([401, 403])("aborts an unclosed HTTP %i API response at the injected deadline", async status => {
    const { auth, onAuthLost } = authFixture();
    const timeout = deferred<void>(), reading = deferred<void>();
    const sleep = vi.fn((_ms: number, _signal?: AbortSignal) => { reading.resolve(); return timeout.promise; });
    const body = new ReadableStream<Uint8Array>({ start(controller) { controller.enqueue(encoder.encode('{"error":')); } });
    const fetcher = fetchMock().mockResolvedValue(new Response(body, { status }));
    const api = new WorkbenchAgentApi(auth, { fetchImpl: fetcher, sleep, onAuthLost });
    const result = api.getUsage().catch(error => error);
    await reading.promise;
    expect(onAuthLost).not.toHaveBeenCalled();
    expect(sleep).toHaveBeenCalledWith(1000, expect.any(AbortSignal));
    timeout.resolve();
    const failure = await result;
    expect(failure).toMatchObject({ status, authLost: true });
    expect(onAuthLost).toHaveBeenCalledExactlyOnceWith(failure);
    expect(requestAt(fetcher).signal?.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });
});
