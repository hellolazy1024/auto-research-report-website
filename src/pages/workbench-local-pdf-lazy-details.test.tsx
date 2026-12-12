// @vitest-environment jsdom
import { StrictMode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import WorkbenchLocalFileReader from "./WorkbenchLocalFileReader";
import WorkbenchLocalPdfDetails from "./WorkbenchLocalPdfDetails";
import { AgentApiError, type NotesClientLike } from "./workbench-agent-contracts";
import type { WorkbenchLocalFilesApi } from "./workbench-local-files-api";
import type { LocalFileReaderMetadata, LocalFileRecord, LocalFileSegment } from "./workbench-local-files-types";
vi.mock("./WorkbenchLocalPdfPage", () => ({ default: ({ location }: { location: unknown }) => <output aria-label="PDF 原页位置">{JSON.stringify(location)}</output> }));
afterEach(cleanup);
const file: LocalFileRecord = { fileId: "f1", filename: "sample.pdf", format: "pdf", byteLength: 4000000, state: "ready", phase: "complete", parseVersion: "v2", error: null, bindings: [], createdAt: 0, updatedAt: 0, coverage: { totalPages: 24, usablePages: [1, 17, 18], missing: [], issues: [] } };
const metadata: LocalFileReaderMetadata = { fileId: file.fileId, filename: file.filename, format: file.format, byteLength: file.byteLength, parseVersion: file.parseVersion, totalPages: file.coverage.totalPages };
const segment: LocalFileSegment = { fileId: "f1", parseVersion: "v1", locationId: "l17", text: "saved old version text", representation: "native", location: { kind: "pdf", page: 17, bbox: [10, 20, 90, 60], pageWidth: 200, pageHeight: 300 } };
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(yes => { resolve = yes; }); return { promise, resolve }; }
function fixture() {
  const content = vi.fn<WorkbenchLocalFilesApi["content"]>().mockResolvedValue({ fileId: "f1", parseVersion: "v1", coverage: file.coverage, segments: [segment], total: 1 });
  const api = { reader: vi.fn().mockResolvedValue(metadata), detail: vi.fn(), location: vi.fn().mockResolvedValue(segment), content, original: vi.fn(), originalRange: vi.fn() };
  const notes = { listItems: vi.fn().mockResolvedValue({ items: [], nextCursor: null, hasMore: false }), upsertItem: vi.fn(), getItem: vi.fn(), deleteItem: vi.fn() };
  const props = { api: api as unknown as WorkbenchLocalFilesApi, notesApi: notes as unknown as NotesClientLike, fileId: "f1", context: { sessionId: "s1" } as const, canWrite: true, onChanged: vi.fn() };
  return { api, notes, props };
}
function toggle(container: HTMLElement, open = true) {
  const node = container.querySelector("details")!; node.open = open; fireEvent(node, new Event("toggle"));
}
it("waits for fresh compact metadata and location authorization, then mounts the PDF without reading parsed content", async () => {
  const { api, notes, props } = fixture(), detail = deferred<LocalFileReaderMetadata>(), location = deferred<LocalFileSegment>();
  api.reader.mockReturnValue(detail.promise); api.location.mockReturnValue(location.promise);
  const view = render(<WorkbenchLocalFileReader {...props} anchor={segment} />);
  expect(screen.queryByLabelText("PDF 原页位置")).toBeNull();
  await act(async () => detail.resolve(metadata));
  expect(api.location).toHaveBeenCalledOnce(); expect(screen.queryByLabelText("PDF 原页位置")).toBeNull();
  await act(async () => location.resolve(segment)); await screen.findByLabelText("PDF 原页位置");
  expect(api.content).not.toHaveBeenCalled(); expect(notes.listItems).not.toHaveBeenCalled();
  expect(view.container.querySelector(".wb-local-parsed")).toBeNull();
  toggle(view.container);
  await screen.findByText(segment.text);
  expect(api.content).toHaveBeenCalledWith("f1", { sessionId: "s1" }, { parseVersion: "v1", limit: 100, offset: 0 }, expect.any(AbortSignal));
});
it("opens management without an anchor at page one without creating a citation area or fetching parsed text", async () => {
  const { api, props } = fixture(); render(<WorkbenchLocalFileReader {...props} context={{ manage: true }} />);
  const page = await screen.findByLabelText("PDF 原页位置");
  expect(JSON.parse(page.textContent!)).toEqual({ kind: "pdf", page: 1 });
  expect(api.location).not.toHaveBeenCalled(); expect(api.content).not.toHaveBeenCalled();
});
it("does no file work before a hidden reader is opened", async () => {
  const { api, props } = fixture(); const view = render(<WorkbenchLocalFileReader {...props} anchor={segment} active={false} />);
  await act(async () => {}); expect(api.reader).not.toHaveBeenCalled(); expect(api.detail).not.toHaveBeenCalled(); expect(api.content).not.toHaveBeenCalled(); expect(screen.queryByLabelText("PDF 原页位置")).toBeNull();
  view.rerender(<WorkbenchLocalFileReader {...props} anchor={segment} active />);
  await screen.findByLabelText("PDF 原页位置"); expect(api.content).not.toHaveBeenCalled();
});
it("keeps the original visible on a parsed-text failure and retries only the expanded details", async () => {
  const { api, props } = fixture(); api.content.mockRejectedValueOnce(new AgentApiError("busy", "service_busy", 503));
  const view = render(<WorkbenchLocalFileReader {...props} anchor={segment} />); await screen.findByLabelText("PDF 原页位置"); toggle(view.container);
  await screen.findByRole("alert"); expect(screen.getByLabelText("PDF 原页位置")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "重试读取解析内容" })); await screen.findByText(segment.text);
  expect(api.reader).toHaveBeenCalledOnce(); expect(api.content).toHaveBeenCalledTimes(2);
});
it("clears the original and excerpt when expansion discovers revoked permission", async () => {
  const { api, props } = fixture(); api.content.mockRejectedValueOnce(new AgentApiError("scope lost", "file_scope_unavailable", 403));
  const view = render(<WorkbenchLocalFileReader {...props} anchor={segment} />); await screen.findByLabelText("PDF 原页位置"); toggle(view.container);
  await screen.findByText(/当前范围已不可用/); expect(screen.queryByLabelText("PDF 原页位置")).toBeNull(); expect(screen.queryByText(segment.text)).toBeNull();
});
it("closes old details on a page turn and waits for a new expansion to load the new page", async () => {
  const { api, props } = fixture(), next: LocalFileSegment = { ...segment, locationId: "l18", text: "page eighteen", location: { kind: "pdf", page: 18 } };
  api.content.mockResolvedValue({ fileId: "f1", parseVersion: "v1", coverage: file.coverage, total: 2, segments: [segment, next] });
  const view = render(<WorkbenchLocalFileReader {...props} anchor={segment} />); await screen.findByLabelText("PDF 原页位置"); toggle(view.container); await screen.findByText(segment.text);
  expect(screen.queryByText(next.text)).toBeNull(); fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  expect(JSON.parse(screen.getByLabelText("PDF 原页位置").textContent!)).toEqual({ kind: "pdf", page: 18 });
  expect(view.container.querySelector("details")!.open).toBe(false); expect(api.content).toHaveBeenCalledOnce(); expect(screen.queryByText(segment.text)).toBeNull();
  toggle(view.container); await screen.findByText(next.text); expect(api.content).toHaveBeenCalledTimes(2);
});
it("revalidates a legacy PDF note's saved version and location without loading collapsed details", async () => {
  const { api, notes, props } = fixture(); notes.listItems.mockResolvedValue({ items: [{ operation: "upsert", noteId: "n1", externalNoteId: "n1", sourceApp: "workbench", target: { fileId: "f1", parseVersion: "v1", locationId: "l17", sessionId: "s1" }, highlightText: segment.text, noteMarkdown: "old PDF note", tags: [], updatedAt: "2026-12-08" }], nextCursor: null, hasMore: false } as never);
  render(<WorkbenchLocalFileReader {...props} />); await screen.findByLabelText("PDF 原页位置"); fireEvent.click(screen.getByRole("button", { name: /^笔记/ })); await screen.findByText("old PDF note"); fireEvent.click(screen.getByRole("button", { name: "查看原文" }));
  await waitFor(() => expect(JSON.parse(screen.getByLabelText("PDF 原页位置").textContent!).page).toBe(17));
  expect(api.location).toHaveBeenCalledWith(expect.objectContaining({ parseVersion: "v1", locationId: "l17" }), { sessionId: "s1" }, expect.any(AbortSignal)); expect(api.content).not.toHaveBeenCalled();
});
it("finishes a page group across pagination and never renders the other pages", async () => {
  const { api, props } = fixture(); const earlier = { ...segment, locationId: "l1", location: { kind: "pdf" as const, page: 1 } }, later = { ...segment, locationId: "l18", location: { kind: "pdf" as const, page: 18 } };
  const data = [...Array.from({ length: 99 }, (_, i) => ({ ...earlier, locationId: "a" + i })), segment, { ...segment, locationId: "l17b" }, later];
  api.content.mockImplementation(async (_id, _ctx, options) => ({ fileId: "f1", parseVersion: "v1", coverage: file.coverage, total: data.length, segments: data.slice(options?.offset || 0, (options?.offset || 0) + 100) }));
  const renderSegment = vi.fn((s: LocalFileSegment) => <p key={s.locationId}>{s.locationId}</p>);
  const view = render(<WorkbenchLocalPdfDetails {...props} parseVersion="v1" page={17} active renderSegment={renderSegment} onUnavailable={vi.fn()} />);
  expect(api.content).not.toHaveBeenCalled(); expect(renderSegment).not.toHaveBeenCalled(); toggle(view.container);
  await screen.findByText("l17b"); expect(api.content).toHaveBeenCalledTimes(2); expect([...new Set(renderSegment.mock.calls.map(([s]) => s.locationId))]).toEqual(["l17", "l17b"]);
});
it("aborts a closed expansion, ignores its late result, and reauthorizes when reopened", async () => {
  const { api, props } = fixture(), pending = deferred<Awaited<ReturnType<WorkbenchLocalFilesApi["content"]>>>(); api.content.mockReturnValueOnce(pending.promise);
  const renderSegment = vi.fn((s: LocalFileSegment) => <p key={s.locationId}>{s.text}</p>);
  const view = render(<WorkbenchLocalPdfDetails {...props} parseVersion="v1" page={17} active renderSegment={renderSegment} onUnavailable={vi.fn()} />); toggle(view.container);
  await waitFor(() => expect(api.content).toHaveBeenCalledOnce()); const signal = api.content.mock.calls[0][3]!; toggle(view.container, false);
  expect(signal.aborted).toBe(true); await act(async () => pending.resolve({ fileId: "f1", parseVersion: "v1", coverage: file.coverage, segments: [segment], total: 1 })); expect(renderSegment).not.toHaveBeenCalled();
  toggle(view.container); await screen.findByText(segment.text); expect(api.content).toHaveBeenCalledTimes(2);
});

it("StrictMode replays the metadata effect and aborts its first read without requesting detail", async () => {
  const { api, props } = fixture();
  render(<StrictMode><WorkbenchLocalFileReader {...props} anchor={segment} /></StrictMode>);
  await screen.findByLabelText("PDF 原页位置");
  expect(api.reader).toHaveBeenCalledTimes(2);
  expect(api.reader.mock.calls[0][2].aborted).toBe(true);
  expect(api.reader.mock.calls[1][2].aborted).toBe(false);
  expect(api.detail).not.toHaveBeenCalled(); expect(api.content).not.toHaveBeenCalled();
});
it.each([401, 403, 404, 410])("removes an already open PDF when compact metadata revalidation fails with %s", async status => {
  const { api, props } = fixture();
  render(<WorkbenchLocalFileReader {...props} anchor={segment} />);
  await screen.findByLabelText("PDF 原页位置");
  api.reader.mockRejectedValue(new AgentApiError("unavailable", status === 410 ? "source_deleted" : "file_scope_unavailable", status));
  fireEvent.focus(window); await screen.findByRole("alert");
  expect(screen.queryByLabelText("PDF 原页位置")).toBeNull();
  expect(api.detail).not.toHaveBeenCalled(); expect(api.content).not.toHaveBeenCalled();
});
