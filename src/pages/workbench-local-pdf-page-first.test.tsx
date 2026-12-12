// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import WorkbenchLocalPdfPage from "./WorkbenchLocalPdfPage";
import { AgentApiError } from "./workbench-agent-contracts";
import type { WorkbenchLocalFilesApi } from "./workbench-local-files-api";
import type { LocalFileLocation, LocalFileRecord } from "./workbench-local-files-types";

const pdf = vi.hoisted(() => ({ getDocument: vi.fn() }));
vi.mock("pdfjs-dist", () => ({ getDocument: pdf.getDocument, GlobalWorkerOptions: {}, PDFDataRangeTransport: class { onDataRange = vi.fn(); } }));
vi.mock("pdfjs-dist/build/pdf.worker.min.mjs?url", () => ({ default: "pdf-worker-test" }));
type PdfLocation = Extract<LocalFileLocation, { kind: "pdf" }>;
const file: LocalFileRecord = { fileId: "f1", filename: "source.pdf", format: "pdf", byteLength: 24, state: "ready", phase: "complete", parseVersion: "v2", error: null, bindings: [], createdAt: 0, updatedAt: 0, coverage: { totalPages: 4, usablePages: [1, 2, 3, 4], missing: [], issues: [] } };
const location: PdfLocation = { kind: "pdf", page: 2, bbox: [20, 40, 80, 100], pageWidth: 200, pageHeight: 400 };
function bytes(page: number): Blob { return { arrayBuffer: async () => new Uint8Array([page]).buffer } as Blob; }
function deferred<T>() { let resolve!: (value: T) => void, reject!: (cause: unknown) => void; const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; }
const idle = new Map<number, () => void>(); let idleId = 0;
function fixture() {
  const pages = Array.from({ length: 4 }, (_, index) => ({
    rotate: index === 1 ? 90 : 0,
    getViewport: vi.fn(({ rotation }: { rotation: number }) => ({ width: rotation % 180 ? 520 : 260, height: rotation % 180 ? 260 : 520, rotation })),
    render: vi.fn(() => ({ promise: Promise.resolve(), cancel: vi.fn() })),
  }));
  const documents: { numPages: number; getPage: ReturnType<typeof vi.fn> }[] = [];
  const tasks: { promise: Promise<(typeof documents)[number]>; destroy: ReturnType<typeof vi.fn> }[] = [];
  pdf.getDocument.mockImplementation((options: { data?: Uint8Array }) => {
    const physicalPage = options.data?.[0];
    const document = { numPages: physicalPage ? 1 : 4, getPage: vi.fn(async (page: number) => pages[(physicalPage || page) - 1]) };
    const task = { promise: Promise.resolve(document), destroy: vi.fn().mockResolvedValue(undefined) }; documents.push(document); tasks.push(task); return task;
  });
  const api = {
    pdfPage: vi.fn<WorkbenchLocalFilesApi["pdfPage"]>().mockImplementation(async (_id, _context, page) => bytes(page)),
    checkPdfPage: vi.fn<WorkbenchLocalFilesApi["checkPdfPage"]>().mockResolvedValue(undefined),
    original: vi.fn(), originalRange: vi.fn<WorkbenchLocalFilesApi["originalRange"]>().mockResolvedValue(bytes(1)),
  };
  const props = { api: api as unknown as WorkbenchLocalFilesApi, file, context: { sessionId: "s1" }, location, parseVersion: "old-v1", onUnavailable: vi.fn() };
  return { api, props, pages, documents, tasks };
}
async function ready(page = 2) { await waitFor(() => expect(screen.getByRole("region", { name: `PDF 第 ${page} 页` }).getAttribute("aria-busy")).toBe("false")); }
async function runIdle() {
  await waitFor(() => expect(idle.size).toBeGreaterThan(0));
  const [id, callback] = idle.entries().next().value!; idle.delete(id);
  await act(async () => callback());
}
beforeEach(() => {
  pdf.getDocument.mockReset(); idle.clear(); idleId = 0;
  vi.stubGlobal("requestIdleCallback", vi.fn((callback: () => void) => { idle.set(++idleId, callback); return idleId; }));
  vi.stubGlobal("cancelIdleCallback", vi.fn((id: number) => idle.delete(id)));
  Object.defineProperty(navigator, "connection", { configurable: true, value: undefined });
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("target page before speculative PDF bytes", () => {
  it("loads only the cited physical page even for a tiny PDF, renders internal page one and preserves its geometry", async () => {
    const { api, props, documents, pages } = fixture();
    render(<WorkbenchLocalPdfPage {...props} />); await ready();
    expect(api.pdfPage).toHaveBeenCalledOnce();
    expect(api.pdfPage).toHaveBeenCalledWith("f1", { sessionId: "s1" }, 2, "old-v1", expect.any(AbortSignal));
    expect(api.original).not.toHaveBeenCalled(); expect(api.originalRange).not.toHaveBeenCalled();
    expect(documents[0].getPage.mock.calls).toEqual([[1]]);
    expect(pdf.getDocument.mock.calls[0][0]).toMatchObject({ data: new Uint8Array([2]), disableRange: true, disableAutoFetch: true, disableStream: true });
    expect(pages[1].render).toHaveBeenCalledOnce();
    const hit = screen.getByLabelText("引用原文区域");
    expect([hit.style.left, hit.style.top, hit.style.width, hit.style.height]).toEqual(["75%", "10%", "15%", "30%"]);
    await waitFor(() => expect(idle.size).toBe(1)); expect(api.pdfPage).toHaveBeenCalledOnce();
    await runIdle();
    expect(api.pdfPage).toHaveBeenCalledTimes(2);
    expect(api.pdfPage.mock.calls[1]).toEqual(["f1", { sessionId: "s1" }, 3, "old-v1", expect.any(AbortSignal), "low"]);
    expect(pdf.getDocument).toHaveBeenCalledOnce(); expect(idle.size).toBe(0);
  });

  it("does not prefetch while the target render or its highlight is still pending", async () => {
    const { api, props, pages } = fixture(), pending = deferred<void>();
    pages[1].render.mockReturnValueOnce({ promise: pending.promise, cancel: vi.fn() });
    render(<WorkbenchLocalPdfPage {...props} />);
    await waitFor(() => expect(pages[1].render).toHaveBeenCalledOnce());
    expect(screen.queryByLabelText("引用原文区域")).toBeNull(); expect(idle.size).toBe(0); expect(api.pdfPage).toHaveBeenCalledOnce();
    await act(async () => pending.resolve()); await ready();
    expect(screen.getByLabelText("引用原文区域")).toBeTruthy(); await runIdle(); expect(api.pdfPage).toHaveBeenCalledTimes(2);
  });

  it("reuses at most one completed neighbor only after HEAD authorizes its saved scope and version", async () => {
    const { api, props, documents } = fixture(), authorized = deferred<void>();
    const view = render(<WorkbenchLocalPdfPage {...props} />); await ready(); await runIdle();
    api.checkPdfPage.mockReturnValueOnce(authorized.promise);
    view.rerender(<WorkbenchLocalPdfPage {...props} location={{ kind: "pdf", page: 3 }} />);
    await waitFor(() => expect(api.checkPdfPage).toHaveBeenCalledWith("f1", { sessionId: "s1" }, 3, "old-v1", expect.any(AbortSignal)));
    expect(screen.queryByLabelText("引用原文区域")).toBeNull(); expect(documents).toHaveLength(1);
    await act(async () => authorized.resolve()); await ready(3);
    expect(api.pdfPage).toHaveBeenCalledTimes(2); expect(documents[1].getPage.mock.calls).toEqual([[1]]);
    await runIdle(); expect(api.pdfPage.mock.calls.at(-1)?.[2]).toBe(4);
    view.rerender(<WorkbenchLocalPdfPage {...props} location={location} />); await ready();
    // Page two was the displayed page, never an additional memory cache.
    expect(api.pdfPage.mock.calls.at(-1)?.[2]).toBe(2); expect(api.checkPdfPage).toHaveBeenCalledOnce();
  });

  it.each([403, 404, 410])("clears cached bytes and the old screen on HEAD %i without Range fallback", async status => {
    const { api, props } = fixture(); const view = render(<WorkbenchLocalPdfPage {...props} />); await ready(); await runIdle();
    const cause = new AgentApiError("unavailable", "file_scope_unavailable", status); api.checkPdfPage.mockRejectedValueOnce(cause);
    view.rerender(<WorkbenchLocalPdfPage {...props} location={{ kind: "pdf", page: 3 }} />);
    await screen.findByRole("alert"); expect(props.onUnavailable).toHaveBeenCalledWith(cause);
    expect(screen.queryByLabelText("引用原文区域")).toBeNull(); expect((screen.getByLabelText("原件第 3 页") as HTMLCanvasElement).width).toBe(0);
    expect(api.originalRange).not.toHaveBeenCalled(); expect(pdf.getDocument).toHaveBeenCalledOnce();
  });

  it("does not wait for a background page and discards its response after foreground navigation", async () => {
    const { api, props } = fixture(), pending = deferred<Blob>();
    api.pdfPage.mockResolvedValueOnce(bytes(2)).mockReturnValueOnce(pending.promise);
    const view = render(<WorkbenchLocalPdfPage {...props} />); await ready(); await runIdle();
    const signal = api.pdfPage.mock.calls[1][4]!;
    view.rerender(<WorkbenchLocalPdfPage {...props} location={{ kind: "pdf", page: 4 }} />); await ready(4);
    expect(signal.aborted).toBe(true); expect(api.pdfPage.mock.calls.at(-1)?.[2]).toBe(4);
    await act(async () => pending.resolve(bytes(3)));
    view.rerender(<WorkbenchLocalPdfPage {...props} location={{ kind: "pdf", page: 3 }} />); await ready(3);
    expect(api.checkPdfPage).not.toHaveBeenCalled(); expect(api.pdfPage.mock.calls.at(-1)?.[2]).toBe(3);
  });

  it("cancels work and clears the single-page memory cache when hidden or when scope changes", async () => {
    const { api, props } = fixture(), pending = deferred<Blob>();
    api.pdfPage.mockResolvedValueOnce(bytes(2)).mockReturnValueOnce(pending.promise);
    const view = render(<WorkbenchLocalPdfPage {...props} />); await ready(); await runIdle(); const signal = api.pdfPage.mock.calls[1][4]!;
    view.rerender(<WorkbenchLocalPdfPage {...props} active={false} />);
    expect(signal.aborted).toBe(true); expect(screen.queryByLabelText("引用原文区域")).toBeNull();
    await act(async () => pending.resolve(bytes(3)));
    view.rerender(<WorkbenchLocalPdfPage {...props} context={{ sessionId: "s2" }} location={{ kind: "pdf", page: 3 }} />); await ready(3);
    expect(api.pdfPage.mock.calls.at(-1)?.slice(0, 4)).toEqual(["f1", { sessionId: "s2" }, 3, "old-v1"]); expect(api.checkPdfPage).not.toHaveBeenCalled();
  });

  it("drops a late foreground response after another target has rendered", async () => {
    const { api, props, pages } = fixture(), pending = deferred<Blob>(); api.pdfPage.mockReturnValueOnce(pending.promise);
    const view = render(<WorkbenchLocalPdfPage {...props} />); await waitFor(() => expect(api.pdfPage).toHaveBeenCalledOnce());
    const signal = api.pdfPage.mock.calls[0][4]!;
    view.rerender(<WorkbenchLocalPdfPage {...props} location={{ kind: "pdf", page: 4 }} />); await ready(4);
    expect(signal.aborted).toBe(true); await act(async () => pending.resolve(bytes(2)));
    expect(pages[1].render).not.toHaveBeenCalled(); expect(pages[3].render).toHaveBeenCalledOnce(); expect(pdf.getDocument).toHaveBeenCalledOnce();
  });

  it("prefetches only the preceding page at the end of a file", async () => {
    const { api, props } = fixture(); render(<WorkbenchLocalPdfPage {...props} location={{ kind: "pdf", page: 4 }} />); await ready(4); await runIdle();
    expect(api.pdfPage.mock.calls.map(call => call[2])).toEqual([4, 3]); expect(pdf.getDocument).toHaveBeenCalledOnce();
  });

  it.each([{ saveData: true }, { effectiveType: "3g" }, { downlink: 0.5 }])("skips optional prefetch for constrained connections %j", async connection => {
    const { api, props } = fixture(); Object.defineProperty(navigator, "connection", { configurable: true, value: connection });
    render(<WorkbenchLocalPdfPage {...props} />); await ready();
    expect(idle.size).toBe(0); expect(api.pdfPage).toHaveBeenCalledOnce();
  });

  it("clears the displayed page if a background read discovers revoked permission", async () => {
    const { api, props, tasks } = fixture(), cause = new AgentApiError("deleted", "source_deleted", 410);
    api.pdfPage.mockResolvedValueOnce(bytes(2)).mockRejectedValueOnce(cause);
    render(<WorkbenchLocalPdfPage {...props} />); await ready(); await runIdle();
    await screen.findByRole("alert"); expect(props.onUnavailable).toHaveBeenCalledWith(cause); expect(tasks[0].destroy).toHaveBeenCalled();
    expect(screen.queryByLabelText("引用原文区域")).toBeNull(); expect(api.originalRange).not.toHaveBeenCalled();
  });
});

describe("controlled compatibility fallback", () => {
  it("starts Range only after a completed 503 and continues using physical pages", async () => {
    const { api, props, documents } = fixture(), pending = deferred<Blob>(); api.pdfPage.mockReturnValueOnce(pending.promise);
    render(<WorkbenchLocalPdfPage {...props} />); await waitFor(() => expect(api.pdfPage).toHaveBeenCalledOnce());
    expect(pdf.getDocument).not.toHaveBeenCalled(); expect(api.originalRange).not.toHaveBeenCalled();
    const signal = api.pdfPage.mock.calls[0][4]!;
    await act(async () => pending.reject(new AgentApiError("resource limit", "page_unavailable", 503))); await ready();
    expect(signal.aborted).toBe(true); expect(documents[0].getPage.mock.calls).toEqual([[2]]);
    expect(pdf.getDocument.mock.calls[0][0]).toMatchObject({ range: expect.anything(), length: file.byteLength, disableAutoFetch: true, disableStream: true });
    expect(api.pdfPage).toHaveBeenCalledOnce(); expect(idle.size).toBe(0); expect(props.onUnavailable).not.toHaveBeenCalled();
  });
  it.each([403, 404, 410, 409])("clears an unavailable target on status %i and never falls back", async status => {
    const { api, props } = fixture(), cause = new AgentApiError("unavailable", status === 409 ? "location_unavailable" : "file_scope_unavailable", status);
    api.pdfPage.mockRejectedValueOnce(cause); render(<WorkbenchLocalPdfPage {...props} />);
    await screen.findByRole("alert"); expect(props.onUnavailable).toHaveBeenCalledWith(cause); expect(pdf.getDocument).not.toHaveBeenCalled(); expect(api.originalRange).not.toHaveBeenCalled();
  });
  it("keeps old callers without a parse version on the existing Range path", async () => {
    const { api, props, documents } = fixture(); render(<WorkbenchLocalPdfPage {...props} parseVersion={undefined} file={{ ...file, parseVersion: null }} />); await ready();
    expect(api.pdfPage).not.toHaveBeenCalled(); expect(documents[0].getPage.mock.calls).toEqual([[2]]);
  });
});
