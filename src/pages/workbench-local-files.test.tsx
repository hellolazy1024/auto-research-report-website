import WorkbenchLocalNotesLibrary from "./WorkbenchLocalNotesLibrary";
// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import WorkbenchLocalFilesPanel from "./WorkbenchLocalFilesPanel";
import WorkbenchLocalFileReader from "./WorkbenchLocalFileReader";
import WorkbenchLocalFileStatus from "./WorkbenchLocalFileStatus";
import { AgentCitations } from "./WorkbenchAgentMessage";
import { AgentApiError, type NotesClientLike } from "./workbench-agent-contracts";
import type { WorkbenchLocalFilesApi } from "./workbench-local-files-api";
import type { LocalFileRecord, LocalFileSegment } from "./workbench-local-files-types";
const file: LocalFileRecord = { fileId: "f1", filename: "无敏感样例.txt", format: "txt", byteLength: 42, state: "ready", phase: "complete", parseVersion: "v1", error: null, bindings: [], coverage: { totalPages: 0, usablePages: [], missing: [], issues: [] }, createdAt: 0, updatedAt: 0 };
const rawText = "  引言保持缩进\n\n实验😀：甲 12 ms，乙 9 ms。\n\n末尾保留。\n";
const segment: LocalFileSegment = { fileId: "f1", parseVersion: "v1", locationId: "l1", text: "实验😀：甲 12 ms，乙 9 ms。", representation: "native", location: { kind: "text", lineStart: 3, lineEnd: 3 } };
function filesApi() { return { quota: vi.fn().mockResolvedValue({ usage: { bytes: 42, files: 1 }, remaining: { bytes: 209715158, files: 99 } }), list: vi.fn().mockResolvedValue({ files: [file], total: 1 }), detail: vi.fn().mockResolvedValue(file), reader: vi.fn().mockResolvedValue({ fileId: file.fileId, filename: file.filename, format: file.format, byteLength: file.byteLength, parseVersion: file.parseVersion, totalPages: 0 }), content: vi.fn().mockResolvedValue({ segments: [segment], total: 1 }), location: vi.fn().mockResolvedValue(segment), bind: vi.fn().mockResolvedValue(file), unbind: vi.fn().mockResolvedValue(file), remove: vi.fn().mockResolvedValue({ fileId: "f1", state: "deleted" }), retry: vi.fn().mockResolvedValue(file), original: vi.fn().mockResolvedValue(new Blob([rawText], { type: "text/plain" })), originalRange: vi.fn() }; }
function notesApi() { return { listItems: vi.fn().mockResolvedValue({ items: [], hasMore: false, nextCursor: null }), upsertItem: vi.fn().mockResolvedValue({ status: "applied" }), deleteItem: vi.fn(), getItem: vi.fn() }; }
afterEach(() => cleanup());
describe("file lifecycle controls", () => {
  it("separates zero bindings from deleting, and uses the service for scope changes", async () => {
    const api = filesApi(), changed = vi.fn();
    render(<WorkbenchLocalFilesPanel api={api as unknown as WorkbenchLocalFilesApi} context={{ manage: true }} projects={[{ id: "p1", name: "项目 P" }]} sessions={[{ sessionId: "s1", title: "对话 A" }]} canWrite onChanged={changed} onOpen={vi.fn()} />);
    await screen.findByText("零关联");
    fireEvent.click(screen.getByRole("button", { name: "展开 无敏感样例.txt 详情" }));
    await screen.findByText(/零关联：原件仍占额度/);
    fireEvent.click(screen.getByRole("button", { name: "加入全局" })); await waitFor(() => expect(api.bind).toHaveBeenCalledWith("f1", { scope: "global" }, expect.any(AbortSignal)));
    expect(api.remove).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "删除文件" })); expect(screen.getByText(/历史引用和笔记的来源处将显示/)).toBeTruthy(); expect(api.remove).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "确认删除文件" })); await waitFor(() => expect(api.remove).toHaveBeenCalledWith("f1", expect.any(AbortSignal)));
  });
  it("shows partial coverage separately from service configuration failures", () => {
    render(<WorkbenchLocalFileStatus file={{ ...file, format: "pdf", coverage: { totalPages: 10, usablePages: [1, 2, 3, 4, 5, 6, 8, 9, 10], missing: [7], issues: [{ page: 9, code: "vision_unconfigured", category: "configuration", message: "视觉服务尚未配置" }] } }} />);
    expect(screen.getByText("已入库")).toBeTruthy(); expect(screen.getByText("第 7 页未能识别")).toBeTruthy(); expect(screen.getByText(/配置或页图传输许可未就绪/)).toBeTruthy();
  });
  it("opens only the service-issued location from a citation and displays deletion", () => {
    const open = vi.fn(); render(<AgentCitations citations={[{ ...segment, title: "实验数据" }, { ...segment, citationId: "deleted", sourceDeleted: true }]} onOpenLocalFile={open} />);
    fireEvent.click(screen.getByRole("button", { name: "实验数据" })); expect(open).toHaveBeenCalledWith(expect.objectContaining({ fileId: "f1", parseVersion: "v1", locationId: "l1" })); expect(screen.getByText("来源已删除")).toBeTruthy();
  });
});
function selectText(element: HTMLElement, start: number, end: number) {
  const node = element.firstChild!, range = document.createRange();
  range.setStart(node, start); range.setEnd(node, end);
  window.getSelection()!.removeAllRanges(); window.getSelection()!.addRange(range);
  fireEvent.mouseUp(element);
}
describe("file reading and notes", () => {
  it("reads continuous original text with whitespace, keeps authenticated anchors, and loads notes on demand", async () => {
    const api = filesApi(), notes = notesApi();
    render(<WorkbenchLocalFileReader api={api as unknown as WorkbenchLocalFilesApi} notesApi={notes} fileId="f1" context={{ sessionId: "s1" }} anchor={segment} canWrite onChanged={vi.fn()} />);
    const raw = await screen.findByRole("document", { name: "完整 TXT 原文" });
    expect(raw.textContent).toBe(rawText); expect(api.original).toHaveBeenCalledTimes(1);
    expect(api.location).toHaveBeenCalledWith(segment, { sessionId: "s1" }, expect.any(AbortSignal));
    expect(notes.listItems).not.toHaveBeenCalled();
    expect(screen.queryByText("文字层原文")).toBeNull(); expect(screen.queryByRole("button", { name: /第.*行|为这一段做笔记/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "添加笔记" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^笔记/ }));
    await waitFor(() => expect(notes.listItems).toHaveBeenCalledOnce());
    expect(api.original).toHaveBeenCalledTimes(1);
  });
  it("saves Unicode original coordinates across paragraph boundaries using the shared editor", async () => {
    const api = filesApi(), notes = notesApi();
    render(<WorkbenchLocalFileReader api={api as unknown as WorkbenchLocalFilesApi} notesApi={notes} fileId="f1" context={{ sessionId: "s1" }} canWrite onChanged={vi.fn()} />);
    const raw = await screen.findByRole("document", { name: "完整 TXT 原文" });
    const begin = rawText.indexOf("😀"), end = rawText.indexOf("末尾") + 2;
    selectText(raw, begin, end);
    fireEvent.click(await screen.findByRole("button", { name: "添加笔记" }));
    await screen.findByRole("form", { name: "新建私有笔记" });
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "对比记录" } });
    fireEvent.click(screen.getByRole("button", { name: "保存笔记" }));
    await waitFor(() => expect(notes.upsertItem).toHaveBeenCalledOnce());
    expect(notes.upsertItem.mock.calls[0][0]).toMatchObject({
      sourceApp: "workbench-web", highlightText: rawText.slice(begin, end), noteMarkdown: "对比记录",
      target: { fileId: "f1", parseVersion: "v1", locationId: "l1", sessionId: "s1", textSelection: { start: [...rawText.slice(0, begin)].length, end: [...rawText.slice(0, end)].length } },
    });
  });
  it("clears cached original content when permissions change, without downloading it again", async () => {
    const api = filesApi(), notes = notesApi();
    render(<WorkbenchLocalFileReader api={api as unknown as WorkbenchLocalFilesApi} notesApi={notes} fileId="f1" context={{ sessionId: "s1" }} canWrite onChanged={vi.fn()} />);
    await screen.findByRole("document", { name: "完整 TXT 原文" });
    api.reader.mockRejectedValue(new AgentApiError("scope lost", "file_scope_unavailable", 403));
    fireEvent.focus(window);
    await screen.findByText(/当前范围已不可用/);
    expect(screen.queryByRole("document")).toBeNull(); expect(api.original).toHaveBeenCalledTimes(1);
  });
  it("jumps a legacy note into the full original and reuses the original download", async () => {
    const api = filesApi(), notes = notesApi();
    notes.listItems.mockResolvedValue({ items: [{ operation: "upsert", noteId: "n1", externalNoteId: "n1", target: { fileId: "f1", parseVersion: "v1", locationId: "l1", sessionId: "s1", selection: { start: 5, end: 12 } }, highlightText: "甲 12 ms", noteMarkdown: "原有笔记", tags: [], updatedAt: "2026-12-08" }], nextCursor: "cursor-2", hasMore: true });
    render(<WorkbenchLocalFileReader api={api as unknown as WorkbenchLocalFilesApi} notesApi={notes} fileId="f1" context={{ sessionId: "s1" }} canWrite onChanged={vi.fn()} />);
    await screen.findByRole("document", { name: "完整 TXT 原文" }); fireEvent.click(screen.getByRole("button", { name: /^笔记/ }));
    await screen.findByText("原有笔记"); expect(notes.getItem).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "查看原文" }));
    await waitFor(() => expect(api.location).toHaveBeenCalled());
    const raw = await screen.findByRole("document", { name: "完整 TXT 原文" });
    expect(raw.textContent).toBe(rawText); expect(raw.querySelector("mark")?.textContent).toBe([...segment.text].slice(5,12).join(""));
    expect(api.original).toHaveBeenCalledTimes(1);
  });
  it("switches between two verified citation landings without replacing the surrounding original", async () => {
    const api = filesApi(), notes = notesApi(), next = { ...segment, locationId: "l2", text: "末尾保留。", location: { kind: "text" as const, lineStart: 5, lineEnd: 5, charStart: 0, charEnd: 6 } };
    api.content.mockResolvedValue({ segments: [segment, next], total: 2 });
    api.location.mockImplementation(async anchor => anchor.locationId === "l2" ? next : segment);
    const view = render(<WorkbenchLocalFileReader api={api as unknown as WorkbenchLocalFilesApi} notesApi={notes} fileId="f1" context={{ sessionId: "s1" }} anchor={segment} canWrite onChanged={vi.fn()} />);
    let raw = await screen.findByRole("document", { name: "完整 TXT 原文" }); expect(raw.querySelector("mark")?.textContent).toBe(segment.text);
    view.rerender(<WorkbenchLocalFileReader api={api as unknown as WorkbenchLocalFilesApi} notesApi={notes} fileId="f1" context={{ sessionId: "s1" }} anchor={{ ...next, location: { ...next.location, charStart: 0, charEnd: 2 } }} canWrite onChanged={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole("document", { name: "完整 TXT 原文" }).querySelector("mark")?.textContent).toBe("末尾"));
    raw = screen.getByRole("document", { name: "完整 TXT 原文" }); expect(raw.textContent).toBe(rawText); expect(raw.querySelectorAll("mark")).toHaveLength(1); expect(api.original).toHaveBeenCalledTimes(1);
  });
});

it("keeps a deleted source note available without showing its old excerpt", async () => {
  const api = notesApi(); api.listItems.mockResolvedValue({ items: [{ operation: "upsert", noteId: "n-deleted", target: { fileId: "f1", sessionId: "s1", parseVersion: "v1", locationId: "l1" }, sourceState: "deleted", highlightText: "DO NOT DISPLAY DELETED EXCERPT", noteMarkdown: "保留的自写批注" }], hasMore: false, nextCursor: null });
  render(<WorkbenchLocalNotesLibrary api={api} onOpen={vi.fn()} />);
  expect(api.listItems).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("文献笔记（含已删除来源）"));
  await screen.findByText("来源已删除"); expect(screen.getByText("保留的自写批注")).toBeTruthy(); expect(screen.queryByText("DO NOT DISPLAY DELETED EXCERPT")).toBeNull(); expect(screen.queryByRole("button", { name: "查看笔记原文" })).toBeNull();
});

it("anchors an authored figure annotation without quoting an AI image description", async () => {
 const api = filesApi(), notes = notesApi(); api.reader.mockResolvedValue({ fileId: file.fileId, filename: file.filename, format: "html", byteLength: file.byteLength, parseVersion: file.parseVersion, totalPages: 0 }); api.content.mockResolvedValue({ segments: [{ ...segment, representation: "visual_description", text: "AI-visible trend description" }], total: 1 }); api.location.mockResolvedValue({ ...segment, representation: "visual_description", text: "AI-visible trend description" });
 render(<WorkbenchLocalFileReader api={api as unknown as WorkbenchLocalFilesApi} notesApi={notes} fileId="f1" context={{ sessionId: "s1" }} anchor={segment} canWrite onChanged={vi.fn()} />);
 fireEvent.click(await screen.findByRole("button", { name: "为此图写批注" }));
 fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "我对该图的批注" } }); fireEvent.click(screen.getByRole("button", { name: "保存笔记" }));
 await waitFor(() => expect(notes.upsertItem).toHaveBeenCalled()); expect(notes.upsertItem.mock.calls[0][0]).toMatchObject({ highlightText: "", noteMarkdown: "我对该图的批注", target: { locationId: "l1", parseVersion: "v1" } }); expect(notes.upsertItem.mock.calls[0][0].target.selection).toBeUndefined();
});
