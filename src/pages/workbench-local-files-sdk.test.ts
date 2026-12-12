import type { LocalFileSegment } from "./workbench-local-files-types";
// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import { WorkbenchLocalFilesApi } from "./workbench-local-files-api";
import { WorkbenchAgentApi, normalizeAgentTurn } from "./workbench-agent-api";
import { WorkbenchNotesApi } from "./workbench-notes-api";
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
const limits = { singleFileBytes: { pdf: 20 * 1048576, txt: 2097152, md: 2097152, html: 2097152 }, accountBytes: 209715200, accountFiles: 100 };
const file = { fileId: "f1", filename: "sample.txt", format: "txt", byteLength: 18, state: "ready", phase: "complete", parseVersion: "v1", error: null, bindings: [], coverage: { totalPages: 0, usablePages: [], missing: [], issues: [] }, createdAt: 0, updatedAt: 0 };
const segment: LocalFileSegment = { fileId: "f1", parseVersion: "v1", locationId: "l1", location: { kind: "text", lineStart: 1, lineEnd: 2 }, text: "甲 12 ms，乙 9 ms。", representation: "native" };
afterEach(() => vi.unstubAllGlobals());
describe("local file transport contract", () => {
  it("uses authenticated JSON routes, actual envelopes and only the supplied read context", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (url, init) => {
      const path = String(url);
      if (path === "/api/admin/local-files/limits") return json({ limits });
      if (path.includes("/locations/")) return json({ segment });
      if (path.includes("/content")) return json({ file, segments: [segment], coverage: file.coverage, total: 1, parseVersion: "v1" });
      if (path.includes("/original")) return new Response("part", { status: 206 });
      if (path.endsWith("/bindings") || path.endsWith("/retry") || path.includes("/f1")) return json({ file });
      return json({ files: [file], total: 1, offset: 0, limit: 20 });
    });
    const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "csrf-test" }, { fetchImpl });
    expect(await api.limits()).toEqual(limits);
    expect(await api.saveLimits(limits)).toEqual(limits);
    expect(await api.detail("f1", { manage: true })).toEqual(file);
    expect(await api.location(segment, { sessionId: "s1" })).toEqual(segment);
    await api.bind("f1", { scope: "global" });
    await api.content("f1", { sessionId: "s1" }, { parseVersion: "v1", limit: 20 });
    await api.originalRange("f1", { sessionId: "s1" }, 0, 4);
    expect(fetchImpl.mock.calls.map(call => call[0])).toContain("/api/agent/local-files/f1/locations/l1?sessionId=s1");
    expect(fetchImpl.mock.calls.map(call => call[0])).toContain("/api/agent/local-files/f1");
    const write = fetchImpl.mock.calls.find(call => call[1]?.method === "PUT")![1]!;
    expect(write).toMatchObject({ credentials: "include", cache: "no-store", headers: { "X-CSRF-Token": "csrf-test" }, body: JSON.stringify(limits) });
    expect(fetchImpl.mock.calls.at(-1)![1]?.headers).toMatchObject({ Range: "bytes=0-3" });
  });
  it("sends raw file bytes with real upload progress and the same supplied key", async () => {
    vi.stubGlobal("location", { origin: "http://localhost" });
    const sent: unknown[] = [], headers: Record<string, string> = {}, progress = vi.fn();
    class Xhr {
      upload: { onprogress?: (event: { loaded: number; total: number; lengthComputable: boolean }) => void } = {};
      status = 202; response = new TextEncoder().encode(JSON.stringify({ file: { ...file, state: "processing", parseVersion: null, coverage: {} }, reused: true })).buffer;
      responseURL = ""; onload?: () => void;
      open = vi.fn(); setRequestHeader(key: string, value: string) { headers[key] = value; }
      getAllResponseHeaders() { return "Content-Type: application/json"; }
      send(body: unknown) { sent.push(body); this.upload.onprogress?.({ loaded: 3, total: 3, lengthComputable: true }); this.onload?.(); }
      abort = vi.fn();
    }
    const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "csrf-test" }, { xhrFactory: () => new Xhr() as unknown as XMLHttpRequest });
    const raw = new File(["ABC"], "资料.txt", { type: "text/plain" });
    await api.upload(raw, { sessionId: "s1" }, "same-key", progress);
    await api.upload(raw, { sessionId: "s1" }, "same-key", progress);
    expect(sent).toEqual([raw, raw]); expect(headers).toMatchObject({ "Content-Type": "text/plain", "X-CSRF-Token": "csrf-test", "Idempotency-Key": "same-key" });
    expect(progress).toHaveBeenCalledWith(3, 3);
  });
  it("does not convert scope denial or deletion into a logged-out session", async () => {
    const onAuthLost = vi.fn(), fetchImpl = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ detail: { code: "file_scope_unavailable", message: "scope lost" } }, 403)).mockResolvedValueOnce(json({ detail: { code: "source_deleted", message: "deleted" } }, 410));
    const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "csrf-test", onAuthLost }, { fetchImpl });
    await expect(api.location(segment, { sessionId: "s1" })).rejects.toMatchObject({ code: "file_scope_unavailable", status: 403 });
    await expect(api.detail("f1")).rejects.toMatchObject({ code: "source_deleted", status: 410 }); expect(onAuthLost).not.toHaveBeenCalled();
  });
  it("rejects a response for a different parse version without guessing a new location", async () => {
    const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "csrf-test" }, { fetchImpl: vi.fn().mockResolvedValue(json({ segment: { ...segment, parseVersion: "v2" } })) });
    await expect(api.location(segment, { sessionId: "s1" })).rejects.toMatchObject({ code: "location_unavailable" });
  });
  it("keeps mixed references and exclusions in turn recovery and writes", async () => {
    const references = [{ id: "local:f1", kind: "local_file", fileId: "f1", parseVersion: "v1", label: "sample.txt" }, { id: "r1", kind: "report", reportId: "r1", label: "Report" }, { id: "n1", kind: "note", noteId: "n1", label: "Note" }];
    const input = { message: "Which is faster?", references, excludedFileIds: ["f2"] };
    const turn = { turnId: "t1", sessionId: "s1", state: "failed", settlementState: "settled", errorCode: "tool_failed", retryable: true, ...input, retryInput: input };
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(json(turn)), api = new WorkbenchAgentApi({ getCsrfToken: () => "csrf-test" }, { fetchImpl });
    const result = await api.createTurn("s1", input as Parameters<typeof api.createTurn>[1], { idempotencyKey: "turn-key" });
    expect(result.retryInput).toEqual(input); expect(result.excludedFileIds).toEqual(["f2"]);
    expect(JSON.parse(String(fetchImpl.mock.calls[0][1]?.body))).toEqual(input);
    expect(() => normalizeAgentTurn({ ...turn, retryInput: { ...input, excludedFileIds: [3] } })).toThrow();
  });
  it("lists file notes by a bounded page and original session without downloading originals", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(json({ items: [], hasMore: false, nextCursor: null }));
    const api = new WorkbenchNotesApi({ getCsrfToken: () => "csrf-test" }, { fetchImpl });
    await api.listItems({ fileId: "f1", sessionId: "s1", limit: 20, cursor: "next-page" });
    expect(fetchImpl).toHaveBeenCalledOnce(); expect(fetchImpl.mock.calls[0][0]).toBe("/api/notes/v1/items?sessionId=s1&limit=20&cursor=next-page");
  });
});

it("requests supplementary parsing only explicitly and preserves sanitized source notices", async () => {
  const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(json({ file })); const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "csrf-test" }, { fetchImpl });
  await api.retryMissing("f1"); expect(JSON.parse(String(fetchImpl.mock.calls[0][1]?.body))).toEqual({ retryMissing: true });
  const turn = normalizeAgentTurn({ turnId: "t1", sessionId: "s1", state: "completed", sourceNotices: [{ fileId: "f1", sourceState: "deleted", message: "untrusted excerpt must not echo", ignoredExcerpt: "private" }] });
  expect(turn.sourceNotices).toEqual([{ fileId: "f1", sourceState: "deleted", message: "来源已删除" }]);
});


describe("physical PDF page transport", () => {
  it("fetches only one complete page with the saved version, private credentials and low priority when asked", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(new Response("%PDF-one-page", { headers: { "Content-Type": "application/pdf" } }));
    const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "csrf-test" }, { fetchImpl });
    const controller = new AbortController();
    expect((await api.pdfPage("f1", { sessionId: "s1" }, 17, "old-v1", controller.signal, "low")).type).toBe("application/pdf");
    expect(fetchImpl.mock.calls[0][0]).toBe("/api/agent/local-files/f1/pages/17?sessionId=s1&parseVersion=old-v1");
    expect(fetchImpl.mock.calls[0][1]).toMatchObject({ method: "GET", credentials: "include", cache: "no-store", redirect: "error", priority: "low", headers: { Accept: "application/pdf" } });
    expect(fetchImpl.mock.calls[0][1]?.headers).not.toHaveProperty("Range");
  });
  it("reauthorizes a cached page with HEAD and accepts a bodyless response without CSRF or JSON", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(new Response(null, { status: 200 }));
    const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "" }, { fetchImpl });
    await expect(api.checkPdfPage("f1", { manage: true }, 2, "v1")).resolves.toBeUndefined();
    expect(fetchImpl.mock.calls[0][0]).toBe("/api/agent/local-files/f1/pages/2?manage=true&parseVersion=v1");
    expect(fetchImpl.mock.calls[0][1]).toMatchObject({ method: "HEAD", credentials: "include", cache: "no-store" });
    expect(fetchImpl.mock.calls[0][1]?.headers).not.toHaveProperty("X-CSRF-Token");
  });
  it.each([403, 404, 410, 503])("preserves bodyless HEAD status %i for authorization and fallback decisions", async status => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(new Response(null, { status }));
    const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "" }, { fetchImpl });
    await expect(api.checkPdfPage("f1", { sessionId: "s1" }, 2, "v1")).rejects.toMatchObject({ status });
  });
  it.each([0, -1, 1.5, Number.NaN])("rejects invalid physical page %s before dispatch", async page => {
    const fetchImpl = vi.fn<typeof fetch>();
    const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "" }, { fetchImpl });
    expect(() => api.pdfPage("f1", { manage: true }, page, "v1")).toThrow();
    expect(fetchImpl).not.toHaveBeenCalled();
  });
  it("requires a parse version and cancels an obsolete page response", async () => {
    let resolve!: (response: Response) => void;
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(() => new Promise<Response>(yes => { resolve = yes; }));
    const api = new WorkbenchLocalFilesApi({ getCsrfToken: () => "" }, { fetchImpl });
    expect(() => api.pdfPage("f1", { manage: true }, 2, "")).toThrow();
    const controller = new AbortController();
    const request = api.pdfPage("f1", { manage: true }, 2, "v1", controller.signal);
    const rejected = expect(request).rejects.toMatchObject({ name: "AbortError" });
    controller.abort(); resolve(new Response("old private bytes")); await rejected;
    expect(fetchImpl.mock.calls[0][1]?.signal?.aborted).toBe(true);
  });
});
