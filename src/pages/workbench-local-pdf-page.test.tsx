// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import WorkbenchLocalPdfPage, { rotatedFileBox } from "./WorkbenchLocalPdfPage";
import { AgentApiError } from "./workbench-agent-contracts";
import type { WorkbenchLocalFilesApi } from "./workbench-local-files-api";
import type { LocalFileLocation, LocalFileRecord } from "./workbench-local-files-types";

const pdf = vi.hoisted(() => ({ getDocument: vi.fn() }));
vi.mock("pdfjs-dist", () => ({
  getDocument: pdf.getDocument, GlobalWorkerOptions: {},
  PDFDataRangeTransport: class { onDataRange = vi.fn(); },
}));
vi.mock("pdfjs-dist/build/pdf.worker.min.mjs?url", () => ({ default: "pdf-worker-test" }));
type PdfLocation = Extract<LocalFileLocation, { kind: "pdf" }>;
type Range = { requestDataRange: (begin: number, end: number) => void; onDataRange: ReturnType<typeof vi.fn> };
const file: LocalFileRecord = { fileId: "pdf1", filename: "实验原件.pdf", format: "pdf", byteLength: 1048576, state: "ready", phase: "complete", parseVersion: "v1", error: null, bindings: [], coverage: { totalPages: 4, usablePages: [1, 2, 3, 4], missing: [], issues: [] }, createdAt: 0, updatedAt: 0 };
const first: PdfLocation = { kind: "pdf", page: 2, bbox: [20, 40, 80, 100], pageWidth: 200, pageHeight: 400 };
const second: PdfLocation = { ...first, bbox: [100, 240, 160, 300] };
const scroll = vi.fn();
function deferred<T>() {
  let resolve!: (value: T) => void, reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
function makePage(rotate = 90) {
  return {
    rotate,
    getViewport: vi.fn(({ scale, rotation }: { scale: number; rotation: number }) => ({ width: (rotation % 180 ? 400 : 200) * scale, height: (rotation % 180 ? 200 : 400) * scale, rotation })),
    render: vi.fn(() => ({ promise: Promise.resolve(), cancel: vi.fn() })),
  };
}
function fixture() {
  const pages = [makePage(), makePage(), makePage(0), makePage()];
  const document = { getPage: vi.fn(async (page: number) => pages[page - 1]) };
  const tasks: { promise: Promise<typeof document>; destroy: ReturnType<typeof vi.fn> }[] = [];
  pdf.getDocument.mockImplementation(() => {
    const task = { promise: Promise.resolve(document), destroy: vi.fn().mockResolvedValue(undefined) }; tasks.push(task); return task;
  });
  const api = { original: vi.fn(), originalRange: vi.fn<WorkbenchLocalFilesApi["originalRange"]>().mockResolvedValue({ arrayBuffer: async () => new Uint8Array([1, 2, 3]).buffer } as Blob) };
  const props = { api: api as unknown as WorkbenchLocalFilesApi, file, context: { sessionId: "s1" }, location: first, onUnavailable: vi.fn() };
  return { pages, document, tasks, api, props };
}
async function ready(page = 2) {
  await waitFor(() => expect(screen.getByRole("region", { name: `PDF 第 ${page} 页` }).getAttribute("aria-busy")).toBe("false"));
}
beforeEach(() => {
  pdf.getDocument.mockReset(); scroll.mockReset();
  Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { configurable: true, value: scroll });
});
afterEach(cleanup);

describe("complete PDF page and citation targets", () => {
  it("reuses the document and full page for two targets on the same rotated page", async () => {
    const { props, api, document, pages, tasks } = fixture();
    const view = render(<WorkbenchLocalPdfPage {...props} />); await ready();
    const canvas = screen.getByLabelText("原件第 2 页") as HTMLCanvasElement;
    expect([canvas.width, canvas.height]).toEqual([520, 260]);
    expect(pages[1].getViewport).toHaveBeenCalledWith({ scale: 1.3, rotation: 90 });
    const hit = screen.getByLabelText("引用原文区域");
    expect([hit.style.left, hit.style.top, hit.style.width, hit.style.height]).toEqual(["75%", "10%", "15%", "30%"]);
    await waitFor(() => expect(scroll).toHaveBeenCalledWith({ block: "center" })); scroll.mockClear();

    view.rerender(<WorkbenchLocalPdfPage {...props} file={{ ...file }} context={{ sessionId: "s1" }} location={second} />);
    expect(screen.getAllByLabelText("引用原文区域")).toHaveLength(1);
    expect([hit.style.left, hit.style.top, hit.style.width, hit.style.height]).toEqual(["25%", "50%", "15%", "30%"]);
    await waitFor(() => expect(scroll).toHaveBeenCalledWith({ block: "center" }));
    expect(pdf.getDocument).toHaveBeenCalledOnce(); expect(document.getPage.mock.calls).toEqual([[2]]);
    expect(pages[1].render).toHaveBeenCalledOnce(); expect(tasks[0].destroy).not.toHaveBeenCalled(); expect(api.original).not.toHaveBeenCalled();
    expect(pdf.getDocument.mock.calls[0][0]).toMatchObject({ length: file.byteLength, disableAutoFetch: true, disableStream: true, rangeChunkSize: 65536, isEvalSupported: false });
  });

  it("opens a second cited page, clears the prior area while loading, and fetches no intervening page", async () => {
    const { props, document, pages } = fixture();
    const view = render(<WorkbenchLocalPdfPage {...props} />); await ready();
    view.rerender(<WorkbenchLocalPdfPage {...props} location={{ ...second, page: 4, rotation: 180 }} />);
    expect(screen.queryByLabelText("引用原文区域")).toBeNull(); await ready(4);
    const hit = screen.getByLabelText("引用原文区域");
    expect([hit.style.left, hit.style.top, hit.style.width, hit.style.height]).toEqual(["20%", "25%", "30%", "15%"]);
    expect(pages[3].getViewport).toHaveBeenCalledWith({ scale: 1.3, rotation: 180 });
    expect(document.getPage.mock.calls).toEqual([[2], [4]]); expect(pdf.getDocument).toHaveBeenCalledOnce();
  });

  it("navigates by page number without inventing or retaining a citation highlight", async () => {
    const { props, document } = fixture();
    const view = render(<WorkbenchLocalPdfPage {...props} />); await ready();
    view.rerender(<WorkbenchLocalPdfPage {...props} location={{ kind: "pdf", page: 3 }} />);
    expect(screen.queryByLabelText("引用原文区域")).toBeNull(); await ready(3);
    expect(screen.queryByLabelText("引用原文区域")).toBeNull();
    await waitFor(() => expect(scroll).toHaveBeenLastCalledWith({ block: "start" }));
    expect((screen.getByLabelText("原件第 3 页") as HTMLCanvasElement).width).toBe(260);
    view.rerender(<WorkbenchLocalPdfPage {...props} location={{ kind: "pdf", page: 2 }} />); await ready();
    expect(screen.queryByLabelText("引用原文区域")).toBeNull();
    view.rerender(<WorkbenchLocalPdfPage {...props} location={first} />); await ready();
    expect(screen.getByLabelText("引用原文区域").style.left).toBe("75%");
    expect(document.getPage.mock.calls).toEqual([[2], [3], [2]]); expect(pdf.getDocument).toHaveBeenCalledOnce();
  });

  it("cancels and waits for an obsolete canvas render before drawing the next target", async () => {
    const { props, pages } = fixture(), pending = deferred<void>(), cancel = vi.fn();
    pages[1].render.mockReturnValueOnce({ promise: pending.promise, cancel });
    const view = render(<WorkbenchLocalPdfPage {...props} />);
    await waitFor(() => expect(pages[1].render).toHaveBeenCalledOnce());
    view.rerender(<WorkbenchLocalPdfPage {...props} location={{ ...second, page: 4 }} />);
    await waitFor(() => expect(cancel).toHaveBeenCalled());
    expect(pages[3].render).not.toHaveBeenCalled(); expect(screen.queryByLabelText("引用原文区域")).toBeNull();
    await act(async () => pending.reject(new Error("RenderingCancelledException"))); await ready(4);
    expect(screen.getByLabelText("引用原文区域").style.left).toBe("25%"); expect(screen.queryByRole("alert")).toBeNull();
  });

  it("ignores a page that finishes loading after another target has rendered", async () => {
    const { props, document, pages } = fixture(), pending = deferred<ReturnType<typeof makePage>>();
    document.getPage.mockReturnValueOnce(pending.promise);
    const view = render(<WorkbenchLocalPdfPage {...props} />);
    await waitFor(() => expect(document.getPage).toHaveBeenCalledWith(2));
    view.rerender(<WorkbenchLocalPdfPage {...props} location={{ ...second, page: 4 }} />); await ready(4);
    await act(async () => pending.resolve(pages[1]));
    expect(pages[1].render).not.toHaveBeenCalled();
    expect(screen.getByLabelText("引用原文区域").style.left).toBe("25%");
  });

  it("can read another page after a target-page failure using the opened document", async () => {
    const { props, document } = fixture(); document.getPage.mockRejectedValueOnce(new Error("bad page"));
    const view = render(<WorkbenchLocalPdfPage {...props} />); await screen.findByRole("alert");
    expect(screen.queryByLabelText("引用原文区域")).toBeNull();
    view.rerender(<WorkbenchLocalPdfPage {...props} location={{ kind: "pdf", page: 3 }} />); await ready(3);
    expect(screen.queryByRole("alert")).toBeNull(); expect(pdf.getDocument).toHaveBeenCalledOnce();
  });
});

describe("permission-scoped PDF Range loading", () => {
  it("keeps API authentication and bounds each Range request to the original length", async () => {
    const { props, api, tasks } = fixture(), view = render(<WorkbenchLocalPdfPage {...props} />); await ready();
    const range = pdf.getDocument.mock.calls[0][0].range as Range;
    await act(async () => range.requestDataRange(file.byteLength - 16, file.byteLength + 100));
    expect(api.originalRange).toHaveBeenCalledWith(file.fileId, { sessionId: "s1" }, file.byteLength - 16, file.byteLength, expect.any(AbortSignal));
    expect(range.onDataRange).toHaveBeenCalledWith(file.byteLength - 16, new Uint8Array([1, 2, 3]));
    const signal = api.originalRange.mock.calls[0][4]!; view.unmount();
    expect(signal.aborted).toBe(true); expect(tasks[0].destroy).toHaveBeenCalled(); expect(api.original).not.toHaveBeenCalled();
  });

  it("discards old-context bytes and opens a fresh permission-scoped transport", async () => {
    const { props, api, tasks } = fixture(), pending = deferred<Blob>(); api.originalRange.mockReturnValueOnce(pending.promise);
    const view = render(<WorkbenchLocalPdfPage {...props} />); await ready();
    const oldRange = pdf.getDocument.mock.calls[0][0].range as Range;
    oldRange.requestDataRange(0, 65536); const signal = api.originalRange.mock.calls[0][4]!;
    view.rerender(<WorkbenchLocalPdfPage {...props} context={{ sessionId: "s2" }} />); await ready();
    expect(signal.aborted).toBe(true); expect(tasks[0].destroy).toHaveBeenCalled(); expect(pdf.getDocument).toHaveBeenCalledTimes(2);
    await act(async () => pending.resolve({ arrayBuffer: async () => new Uint8Array([9]).buffer } as Blob));
    expect(oldRange.onDataRange).not.toHaveBeenCalled();
    await act(async () => (pdf.getDocument.mock.calls[1][0].range as Range).requestDataRange(0, 65536));
    expect(api.originalRange.mock.calls[1][1]).toEqual({ sessionId: "s2" });
  });

  it("hides the page and reports permission loss instead of exposing a cached highlight", async () => {
    const { props, api, tasks } = fixture(), cause = new AgentApiError("scope lost", "file_scope_unavailable", 403);
    api.originalRange.mockRejectedValue(cause); render(<WorkbenchLocalPdfPage {...props} />); await ready();
    await act(async () => (pdf.getDocument.mock.calls[0][0].range as Range).requestDataRange(65536, 131072));
    expect(props.onUnavailable).toHaveBeenCalledWith(cause); expect(screen.getByRole("alert").textContent).toContain("当前范围已不可用");
    expect(screen.queryByLabelText("引用原文区域")).toBeNull(); expect(screen.getByLabelText("原件第 2 页").parentElement!.style.visibility).toBe("hidden");
    expect(tasks[0].destroy).toHaveBeenCalled(); expect(api.originalRange.mock.calls[0][4]!.aborted).toBe(true);
  });
});

it.each([
  { kind: "pdf", page: 2 },
  { ...first, pageWidth: undefined },
  { ...first, bbox: [20, 40, 20, 100] },
  { ...first, bbox: [-1, 40, 80, 100] },
  { ...first, bbox: [20, 40, 201, 100] },
  { ...first, bbox: [20, 40, Number.NaN, 100] },
  { ...first, rotation: 45 },
] as PdfLocation[])("draws no area without usable source geometry: %j", location => {
  expect(rotatedFileBox(location)).toBeNull();
});
