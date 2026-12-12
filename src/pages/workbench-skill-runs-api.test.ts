// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import {
  WorkbenchSkillRunsApi, classifySkillRunError, createProjectEpochGuard, isSkillRunBillingPending, skillRunErrorMessage,
} from "./workbench-skill-runs-api";
import { AgentApiError } from "./workbench-agent-contracts";
import {
  encodeSkillRunEvent as encode, skillRunEventFixture as event,
  skillRunPartialFixture as partial, skillRunArtifactFixture as artifact,
} from "./workbench-skill-runs-fixtures";

const auth = () => ({ getCsrfToken: () => "csrf", currentAuthEpoch: () => 1, onAuthLost: vi.fn() });
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
const sse = (...chunks: string[]) => new Response(new ReadableStream<Uint8Array>({ start(controller) {
  for (const chunk of chunks) controller.enqueue(new TextEncoder().encode(chunk)); controller.close();
} }), { headers: { "Content-Type": "text/event-stream; charset=utf-8" } });
function setup(...responses: Response[]) {
  const fetchImpl = vi.fn<typeof fetch>(); responses.forEach(response => fetchImpl.mockResolvedValueOnce(response));
  const identity = auth();
  return { fetchImpl, identity, api: new WorkbenchSkillRunsApi(identity, { fetchImpl, errorBodyTimeoutMs: 5 }) };
}

describe("PR-5 SkillRun HTTP contract", () => {
  it("uses all five exact HTTP routes, DTOs, status codes and shared CSRF transport", async () => {
    const { api, fetchImpl } = setup(json(partial, 202), json(partial), json(partial, 202), json(partial), json(artifact));
    const create = { skillKey: "paper_reading" as const, workflowVersion: "v1", manifestId: "m1", requestKey: "create-1" };
    expect(await api.createSkillRun("s1", create, { projectId: "p1" })).toEqual(partial);
    await api.getSkillRun("run-A");
    await api.resumeSkillRun("run-A", { expectedRevision: 5, requestKey: "resume-1" });
    await api.cancelSkillRun("run-A", { expectedRevision: 5 });
    expect(await api.getSkillArtifact("run-A", "reading-A")).toEqual(artifact);
    expect(fetchImpl.mock.calls.map(([path]) => path)).toEqual([
      "/api/agent/sessions/s1/skill-runs", "/api/agent/skill-runs/run-A", "/api/agent/skill-runs/run-A/resume",
      "/api/agent/skill-runs/run-A/cancel", "/api/agent/skill-runs/run-A/artifacts/reading-A",
    ]);
    expect(fetchImpl.mock.calls[0][1]).toMatchObject({ method: "POST", credentials: "include", cache: "no-store", redirect: "error",
      body: JSON.stringify(create), headers: { "X-CSRF-Token": "csrf", "Content-Type": "application/json" } });
    expect(JSON.parse(String(fetchImpl.mock.calls[2][1]?.body))).toEqual({ expectedRevision: 5, requestKey: "resume-1" });
    expect(JSON.parse(String(fetchImpl.mock.calls[3][1]?.body))).toEqual({ expectedRevision: 5 });
  });
  it("keeps cancellation idempotent and never supplies extra wire fields", async () => {
    const cancelled = { ...partial, state: "cancelled", revision: 6 };
    const { api, fetchImpl } = setup(json(cancelled), json(cancelled));
    const payload = { expectedRevision: 5 };
    expect(await api.cancelSkillRun("run-A", payload)).toEqual(await api.cancelSkillRun("run-A", payload));
    expect(fetchImpl.mock.calls.every(([, init]) => init?.body === JSON.stringify(payload))).toBe(true);
  });
  it.each([
    [401, "authz_stale", "authorization_expired"], [403, "viewer_read_only", "write_forbidden"],
    [404, "not_found", "not_found"], [409, "revision_conflict", "conflict"], [409, "request_key_conflict", "conflict"],
    [409, "billing_reconciliation_required", "conflict"], [422, "invalid_request", "validation"], [503, "stage_executor_unavailable", "executor_unavailable"],
  ])("classifies %s / %s and does not retry writes", async (status, code, kind) => {
    const { api, fetchImpl } = setup(json({ detail: { code } }, Number(status)));
    const failure = await api.resumeSkillRun("run-A", { expectedRevision: 5, requestKey: "resume-2" }).catch(error => error);
    expect(failure).toMatchObject({ status, code }); expect(classifySkillRunError(failure)).toBe(kind);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });
  it.each(["unknown_pending", "billing_reconciliation_required"])("honestly blocks billing state %s", code => {
    expect(isSkillRunBillingPending(code)).toBe(true);
    expect(skillRunErrorMessage(new AgentApiError("private diagnostic", code, 409))).toContain("费用待核销，已禁止自动重跑");
  });
  it.each([
    { ...partial, projectId: "p2" }, { ...partial, id: "another" }, { ...partial, revision: "5" },
    { ...partial, ownerId: "owner-B" }, { ...partial, completedStages: "ingest_evidence" },
  ])("rejects contract drift and foreign snapshots", async invalid => {
    const { api } = setup(json(invalid));
    await expect(api.getSkillRun("run-A", { projectId: "p1" })).rejects.toMatchObject({ code: "invalid_response" });
  });
  it("rejects foreign artifact/run bindings and unexpected 2xx", async () => {
    const { api } = setup(json({ ...artifact, runId: "run-B" }), json(partial, 201));
    await expect(api.getSkillArtifact("run-A", "reading-A")).rejects.toMatchObject({ code: "invalid_response" });
    await expect(api.getSkillRun("run-A")).rejects.toMatchObject({ code: "invalid_response" });
  });
  it("validates write revisions/request keys with the generated schema before dispatch", async () => {
    const { api, fetchImpl } = setup();
    await expect(api.resumeSkillRun("run-A", { expectedRevision: 0, requestKey: "x" })).rejects.toMatchObject({ status: 422 });
    await expect(api.resumeSkillRun("run-A", { expectedRevision: 5, requestKey: "" })).rejects.toMatchObject({ status: 422 });
    await expect(api.cancelSkillRun("run-A", { expectedRevision: -1 })).rejects.toMatchObject({ status: 422 });
    expect(fetchImpl).not.toHaveBeenCalled();
  });
  it.each([401, 404])("erases immediately on HTTP %s, before consuming an unclosed error body", async status => {
    const { api } = setup(new Response(new ReadableStream(), { status }));
    const invalidated = vi.fn();
    const pending = api.getSkillRun("run-A", { onInvalidated: invalidated }).catch(error => error);
    await vi.waitFor(() => expect(invalidated).toHaveBeenCalledTimes(1));
    expect(await pending).toMatchObject({ status });
  });
});

describe("typed authenticated SkillRun SSE", () => {
  it("parses all four normal event types, UTF-8/chunked CRLF, comments and independent heartbeat data", async () => {
    const frames = [event("run.phase", { phase: "causal_chain_reading" }, 1),
      event("run.heartbeat", { heartbeatAt: "2026-12-10T02:00:00Z" }, 2),
      event("artifact.updated", { artifactId: "reading-A", artifactRevision: 1, state: "partial" }, 3),
      event("run.terminal", { state: "partial", nextStage: "ppt_outline_synthesis", errorCode: "stage_timeout" }, 4)];
    const wire = (": keepalive\n\n" + frames.map(encode).join("")).replaceAll("\n", "\r\n");
    const { api, fetchImpl } = setup(sse(...Array.from(wire)));
    const received: unknown[] = [];
    const result = await api.streamSkillRunEvents("run-A", { onEvent: value => { received.push(value); } });
    expect(received).toEqual(frames); expect(result).toEqual({ lastEventId: "4", reason: "terminal" });
    expect(frames[1].data).not.toHaveProperty("phase");
    expect(fetchImpl.mock.calls[0]).toMatchObject(["/api/agent/skill-runs/run-A/events", {
      credentials: "include", redirect: "error", cache: "no-store", headers: { Accept: "text/event-stream" },
    }]);
  });
  it("resumes with Last-Event-ID and discards duplicate events", async () => {
    const one = event("run.phase", { phase: "ingest_evidence" }, 1), two = event("run.heartbeat", { heartbeatAt: "2026-12-10T02:00:00Z" }, 2);
    const { api, fetchImpl } = setup(sse(encode(one)), sse(encode(one), encode(two)));
    const onEvent = vi.fn();
    const first = await api.streamSkillRunEvents("run-A", { onEvent });
    await api.streamSkillRunEvents("run-A", { lastEventId: first.lastEventId, onEvent });
    expect(fetchImpl.mock.calls[1][1]?.headers).toMatchObject({ "Last-Event-ID": "1" });
    expect(onEvent.mock.calls.map(([value]) => value.seq)).toEqual([1, 2]);
  });
  it("automatically fetches a durable snapshot on expired replay without sourceRedacted", async () => {
    const snapshot = event("snapshot_required", { snapshotPath: "/api/agent/skill-runs/run-A" }, 10, 5);
    const { api, fetchImpl } = setup(sse(encode(snapshot)), json(partial));
    const onSnapshotRequired = vi.fn(), onSnapshot = vi.fn(), onInvalidated = vi.fn();
    const result = await api.streamSkillRunEvents("run-A", { lastEventId: "90", onSnapshotRequired, onSnapshot, onInvalidated });
    expect(result).toEqual({ lastEventId: "10", reason: "snapshot_required" });
    expect(onSnapshotRequired).toHaveBeenCalledWith(snapshot); expect(onSnapshot).toHaveBeenCalledWith(partial);
    expect(onSnapshot.mock.calls[0][0].sourceRedacted).toBe(false); expect(onInvalidated).not.toHaveBeenCalled();
    expect(fetchImpl.mock.calls[1][0]).toBe("/api/agent/skill-runs/run-A");
  });
  it("rejects a snapshot redirect without fetching an arbitrary URL", async () => {
    const { api, fetchImpl } = setup(sse(encode(event("snapshot_required", { snapshotPath: "https://evil.example/private" }))));
    await expect(api.streamSkillRunEvents("run-A")).rejects.toMatchObject({ code: "invalid_response" });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });
  it("revocation cancels the reader, ignores its trailing buffered artifact and honors even an old receipt seq", async () => {
    const onEvent = vi.fn(), onInvalidated = vi.fn(), cancel = vi.fn();
    const wire = encode(event("source.revoked", { sourceKey: "local_file:private-pdf", reason: "deleted" }, 1))
      + encode(event("artifact.updated", { artifactId: "reading-A", artifactRevision: 2, state: "ready" }, 12));
    const response = new Response(new ReadableStream({ start(controller) { controller.enqueue(new TextEncoder().encode(wire)); }, cancel }),
      { headers: { "Content-Type": "text/event-stream" } });
    const { api } = setup(response);
    expect((await api.streamSkillRunEvents("run-A", { lastEventId: "9", onEvent, onInvalidated })).reason).toBe("source_revoked");
    expect(onInvalidated).toHaveBeenCalledWith({ reason: "source_revoked", runId: "run-A" });
    expect(onEvent).not.toHaveBeenCalled(); expect(cancel).toHaveBeenCalledTimes(1);
  });
  it.each([401, 404])("closes and clears state on an SSE HTTP %s", async status => {
    const { api } = setup(json({ detail: { code: "access_lost" } }, status));
    const onInvalidated = vi.fn();
    await expect(api.streamSkillRunEvents("run-A", { onInvalidated })).rejects.toMatchObject({ status });
    expect(onInvalidated).toHaveBeenCalledTimes(1);
  });
  it.each([
    "data: {\"broken\":true}\n\n", "data: not-json\n\n",
    encode({ ...event("run.phase", { phase: "x" }), runId: "run-B" }),
    "id: 99\nevent: run.phase\ndata: " + JSON.stringify(event("run.phase", { phase: "x" })) + "\n\n",
  ])("rejects malformed or foreign wire events", async wire => {
    const { api } = setup(sse(wire));
    await expect(api.streamSkillRunEvents("run-A")).rejects.toMatchObject({ code: "invalid_response" });
  });
  it("bounds an unterminated SSE line", async () => {
    const { api } = setup(sse("data: " + "x".repeat(1_048_577)));
    await expect(api.streamSkillRunEvents("run-A")).rejects.toMatchObject({ code: "invalid_response" });
  });
  it("aborts a reader waiting for a frame", async () => {
    const cancel = vi.fn(), controller = new AbortController();
    const response = new Response(new ReadableStream({ cancel }), { headers: { "Content-Type": "text/event-stream" } });
    const { api } = setup(response);
    const reading = api.streamSkillRunEvents("run-A", { signal: controller.signal });
    await vi.waitFor(() => expect(response.body?.locked).toBe(true)); controller.abort();
    await expect(reading).rejects.toMatchObject({ name: "AbortError" });
    await vi.waitFor(() => expect(cancel).toHaveBeenCalledTimes(1));
  });
});

describe("project epochs", () => {
  it("rejects a late HTTP promise and ignores even a late 401 from the old project", async () => {
    let finish!: (response: Response) => void;
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    const api = new WorkbenchSkillRunsApi(auth(), { fetchImpl }), guard = createProjectEpochGuard(), onInvalidated = vi.fn();
    const request = api.getSkillRun("run-A", { epoch: guard.capture(), onInvalidated });
    guard.advance(); finish(json({ detail: { code: "authz_stale" } }, 401));
    await expect(request).rejects.toMatchObject({ name: "AbortError" }); expect(onInvalidated).not.toHaveBeenCalled();
  });
  it("rejects a late frame after project switch, including a fetch that ignores AbortSignal", async () => {
    let finish!: (response: Response) => void;
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    const api = new WorkbenchSkillRunsApi(auth(), { fetchImpl }), guard = createProjectEpochGuard(), onEvent = vi.fn();
    const reading = api.streamSkillRunEvents("run-A", { epoch: guard.capture(), onEvent });
    guard.advance(); finish(sse(encode(event("run.phase", { phase: "OLD-PROJECT" }))));
    await expect(reading).rejects.toMatchObject({ name: "AbortError" }); expect(onEvent).not.toHaveBeenCalled();
  });
  it("cancelPending and auth epoch changes also fence late results", async () => {
    const guard = createProjectEpochGuard(), token = guard.capture(); guard.advance();
    const { api, fetchImpl } = setup();
    await expect(api.getSkillRun("run-A", { epoch: token })).rejects.toMatchObject({ name: "AbortError" }); expect(fetchImpl).not.toHaveBeenCalled();
    let resolve!: (response: Response) => void, epoch = 1;
    const delayed = vi.fn<typeof fetch>().mockImplementation(() => new Promise(done => { resolve = done; }));
    const other = new WorkbenchSkillRunsApi({ getCsrfToken: () => "csrf", currentAuthEpoch: () => epoch }, { fetchImpl: delayed });
    const promise = other.getSkillRun("run-A"); epoch++; resolve(json(partial));
    await expect(promise).rejects.toMatchObject({ name: "AbortError" });
    const next = other.getSkillRun("run-A"); other.cancelPending(); resolve(json(partial));
    await expect(next).rejects.toMatchObject({ name: "AbortError" });
  });
});
