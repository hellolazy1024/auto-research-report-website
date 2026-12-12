// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import WorkbenchLocalFileReader from "./WorkbenchLocalFileReader";
import type { NotesClientLike } from "./workbench-agent-contracts";
import type { WorkbenchLocalFilesApi } from "./workbench-local-files-api";
import type { LocalFileAnchor, LocalFileRecord, LocalFileSegment } from "./workbench-local-files-types";

vi.mock("./WorkbenchLocalPdfPage", () => ({
  default: ({ location }: { location: unknown }) => <output aria-label="PDF 原页位置">{JSON.stringify(location)}</output>,
}));
afterEach(cleanup);
const file: LocalFileRecord = {
  fileId: "f1", filename: "safe.html", format: "html", byteLength: 100, state: "ready", phase: "complete",
  parseVersion: "v1", error: null, bindings: [], createdAt: 0, updatedAt: 0,
  coverage: { totalPages: 3, usablePages: [1, 2, 3], missing: [], issues: [] },
};
const notes = { listItems: vi.fn(), upsertItem: vi.fn(), getItem: vi.fn(), deleteItem: vi.fn() } as unknown as NotesClientLike;
const segments: LocalFileSegment[] = Array.from({ length: 65 }, (_, i) => ({
  fileId: "f1", parseVersion: "v1", locationId: "l" + i, representation: "native",
  text: i === 43 ? 'CONTENT 43 <img src="https://invalid.example/a" onerror="alert(1)">' : "CONTENT " + i,
  location: { kind: "text", paragraph: i + 1 },
}));
function fixture(format: LocalFileRecord["format"]) {
  const content = vi.fn<WorkbenchLocalFilesApi["content"]>().mockImplementation(async (_id, _ctx, options) => ({
    fileId: "f1", parseVersion: "v1", coverage: file.coverage, total: segments.length,
    segments: segments.slice(options?.offset || 0, (options?.offset || 0) + (options?.limit || 20)),
  }));
  const location = vi.fn<WorkbenchLocalFilesApi["location"]>().mockImplementation(async anchor => segments.find(s => s.locationId === anchor.locationId)!);
  const original = vi.fn();
  return { api: { reader: vi.fn().mockResolvedValue({ fileId: file.fileId, filename: file.filename, format, byteLength: file.byteLength, parseVersion: file.parseVersion, totalPages: file.coverage.totalPages }), detail: vi.fn(), content, location, original } as unknown as WorkbenchLocalFilesApi, content, location, original };
}
it.each(["md", "html"] as const)("reads %s around a citation, loads both directions, and renders source as escaped text", async format => {
  const f = fixture(format), anchor = segments[43];
  const view = render(<WorkbenchLocalFileReader api={f.api} notesApi={notes} fileId="f1" context={{ sessionId: "s1" }} anchor={anchor} canWrite onChanged={vi.fn()} />);
  await waitFor(() => expect(view.container.querySelector("mark")?.textContent).toBe(anchor.text));
  expect(f.content).toHaveBeenCalledWith("f1", { sessionId: "s1" }, { parseVersion: "v1", limit: 20, offset: 40 }, expect.any(AbortSignal));
  expect(screen.getByText("CONTENT 40")).toBeTruthy(); expect(screen.getByText("CONTENT 59")).toBeTruthy();
  expect(view.container.querySelector("img,iframe,script")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "读取前文" }));
  await screen.findByText("CONTENT 20");
  fireEvent.click(screen.getByRole("button", { name: "读取前文" }));
  await screen.findByText("CONTENT 0");
  expect(screen.queryByRole("button", { name: "读取前文" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "继续阅读" }));
  await screen.findByText("CONTENT 64");
  expect(view.container.querySelectorAll(".wb-local-parsed")).toHaveLength(65);
  expect(view.container.querySelectorAll("mark")).toHaveLength(1);
  expect(f.original).not.toHaveBeenCalled();
});
it("changes a late HTML citation to its own exact range without rendering unsafe markup", async () => {
  const f = fixture("html");
  const view = render(<WorkbenchLocalFileReader api={f.api} notesApi={notes} fileId="f1" context={{ sessionId: "s1" }} anchor={segments[43]} canWrite onChanged={vi.fn()} />);
  await waitFor(() => expect(view.container.querySelector("mark")?.textContent).toBe(segments[43].text));
  const anchor: LocalFileAnchor = { ...segments[64], location: { kind: "text", paragraph: 65, charStart: 0, charEnd: 7 } };
  view.rerender(<WorkbenchLocalFileReader api={f.api} notesApi={notes} fileId="f1" context={{ sessionId: "s1" }} anchor={anchor} canWrite onChanged={vi.fn()} />);
  await waitFor(() => expect(view.container.querySelector("mark")?.textContent).toBe("CONTENT"));
  expect(screen.getByText("CONTENT 60")).toBeTruthy();
  expect(view.container.querySelectorAll("mark")).toHaveLength(1);
  expect(f.content).toHaveBeenLastCalledWith("f1", { sessionId: "s1" }, { parseVersion: "v1", limit: 20, offset: 60 }, expect.any(AbortSignal));
});
it("keeps page-only PDF citations page-only after validating the service location", async () => {
  const f = fixture("pdf"), stored: LocalFileSegment = { ...segments[0], location: { kind: "pdf", page: 2, bbox: [10, 20, 90, 60], pageWidth: 200, pageHeight: 300 } };
  f.location.mockResolvedValue(stored);
  render(<WorkbenchLocalFileReader api={f.api} notesApi={notes} fileId="f1" context={{ sessionId: "s1" }} anchor={{ ...stored, location: { kind: "pdf", page: 2 } }} canWrite onChanged={vi.fn()} />);
  const page = await screen.findByLabelText("PDF 原页位置");
  await waitFor(() => expect(JSON.parse(page.textContent!)).toMatchObject({ kind: "pdf", page: 2 }));
  expect(JSON.parse(page.textContent!).bbox).toBeUndefined();
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  expect(JSON.parse(page.textContent!)).toEqual({ kind: "pdf", page: 3 });
});
it("rejects a PDF citation region outside the service-verified region", async () => {
  const f = fixture("pdf"), stored: LocalFileSegment = { ...segments[0], location: { kind: "pdf", page: 2, bbox: [10, 20, 90, 60], pageWidth: 200, pageHeight: 300 } };
  f.location.mockResolvedValue(stored);
  render(<WorkbenchLocalFileReader api={f.api} notesApi={notes} fileId="f1" context={{ sessionId: "s1" }} anchor={{ ...stored, location: { kind: "pdf", page: 2, bbox: [0, 0, 190, 290] } }} canWrite onChanged={vi.fn()} />);
  await screen.findByRole("alert");
  expect(screen.queryByLabelText("PDF 原页位置")).toBeNull(); expect(f.original).not.toHaveBeenCalled();
});

it("preserves the PDF reading page when management refreshes and resumes the same source", async () => {
  const f = fixture("pdf"), first = { ...segments[0], location: { kind: "pdf" as const, page: 1 } };
  f.content.mockResolvedValue({ fileId: "f1", parseVersion: "v1", coverage: file.coverage, total: 1, segments: [first] });
  const props = { api: f.api, notesApi: notes, fileId: "f1", context: { sessionId: "s1" } as const, canWrite: true, onChanged: vi.fn() };
  const view = render(<WorkbenchLocalFileReader {...props} />);
  await screen.findByLabelText("PDF 原页位置");
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  expect(JSON.parse(screen.getByLabelText("PDF 原页位置").textContent!).page).toBe(2);
  view.rerender(<WorkbenchLocalFileReader {...props} active={false} />);
  view.rerender(<WorkbenchLocalFileReader {...props} active />);
  await waitFor(() => expect(f.api.reader).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.getByLabelText("PDF 原页位置")).toBeTruthy());
  expect(JSON.parse(screen.getByLabelText("PDF 原页位置").textContent!).page).toBe(2);
  expect(f.content).not.toHaveBeenCalled();
});

it("retains text scroll while the hidden reader is reauthorized after management refresh", async () => {
  const f = fixture("txt");
  f.original.mockResolvedValue(new Blob([Array.from({ length: 100 }, (_, n) => "line " + n).join("\n")]));
  const props = { api: f.api, notesApi: notes, fileId: "f1", context: { sessionId: "s1" } as const, canWrite: true, onChanged: vi.fn() };
  const view = render(<WorkbenchLocalFileReader {...props} />);
  await screen.findByRole("document", { name: "完整 TXT 原文" });
  const sheet = view.container.querySelector<HTMLElement>(".wb-local-reader-sheet")!;
  sheet.scrollTop = 300; fireEvent.scroll(sheet);
  view.rerender(<WorkbenchLocalFileReader {...props} active={false} />);
  sheet.scrollTop = 0; fireEvent.scroll(sheet);
  view.rerender(<WorkbenchLocalFileReader {...props} active />);
  await waitFor(() => expect(f.api.reader).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(sheet.scrollTop).toBe(300));
  expect(f.original).toHaveBeenCalledTimes(1);
});
