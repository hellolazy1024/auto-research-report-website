// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { StrictMode, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { WorkbenchApi, WorkbenchError, type Job } from "./workbench-api";
import { AgentApiError, type AgentMemoryItem, type MemoryClientLike, type NotesClientLike, type PrivateNoteItem,
  type PrivateNoteUpsertEvent, type PrivateNoteWriteReceipt, type WorkbenchReportPanelAgentProps } from "./workbench-agent-contracts";
import WorkbenchReportPanel, { raceAbort } from "./WorkbenchReportPanel";
import { AgentSelectionProvider } from "./AgentSelectionContext";
import WorkbenchStructuredReport from "./WorkbenchStructuredReport";
import WorkbenchReportOutline from "./WorkbenchReportOutline";
import WorkbenchNotesPanel, { evaluateNoteStatus, WORKBENCH_NOTES_SOURCE_APP } from "./WorkbenchNotesPanel";
import WorkbenchMemoryPanel from "./WorkbenchMemoryPanel";
import WorkbenchMemoryProposal from "./WorkbenchMemoryProposal";
import { WorkbenchNotesApi } from "./workbench-notes-api";
import { WorkbenchMemoryApi } from "./workbench-memory-api";
import { appendJsonPointer, decodeJsonPointer, parseStructuredReport, parseStructuredReportJsonText, sanitizeHttpUrl } from "./workbench-report-model";
import * as reportModel from "./workbench-report-model";
import speculativeReport from "../../public/word-reports/topic-reports/speculative-decoding/e5a303f8d4534cc4d0ff3ed17051e44bf26c9dc952df51e9a3a8ace7dcee399d/report.json";
import { ancestorJsonPointers, isJsonPointerWithinScope, noteMatchesSectionScope, buildReportTargetPayload, buildSelectionSelectors, captureDomSelection, codePointOffsetToUtf16Offset,
  decodeReportSelectionAnchor, encodeReportSelectionAnchor, normalizeReportTargetForWrite, normalizeSelectors, reportLocationForWrite, resolveHighlightInBlock,
  utf16OffsetToCodePointOffset, type CapturedReportSelection, type HighlightSelector } from "./WorkbenchReportSelection";

const NOW = Date.parse("2026-12-01T00:00:00Z"), DEADLINE = new Date(NOW + 30 * 86400000).toISOString();
const TEXT = "甲📝乙🚀𠀀👩‍💻终点";
const fixture = {
  title: "Track C report", version: "v1", abstract: "摘要正文",
  researchQuestions: ["研究问题？"],
  sections: [{ title: "证据章节", paragraphs: [{ text: TEXT, sourceIds: ["paper:1", "missing/raw~id"] }, { text: "Literal citation [999]" }] }],
  taxonomy: [{ problem: "问题", approach: "方法", tradeoff: "权衡" }],
  gaps: [{ title: "可检验假设", observation: "观察", question: "待验证", validation: "验证方法", status: "hypothesis" }],
  prProgress: [{ sourceId: "pr:42", problem: "瓶颈", optimization: "优化", effects_and_limits: "边界" }],
  papers: [{ id: "paper:1", title: "原始文献", authors: ["Author"], abstract: "文献摘要", url: "https://example.org/paper" }],
  pullRequests: [{ id: "pr:42", title: "PR 标题", summary: "PR 摘要", repository: "org/repo", number: 42, url: "https://example.org/pr/42" }],
  coverage: { startDate: "2026-11-01", endDate: "2026-12-01" }, review: { status: "reviewed", issues: [] },
};
function model(raw: unknown = fixture) {
  const parsed = parseStructuredReport(raw, { reportId: "r1" });
  if (!parsed.ok) throw new Error(parsed.error);
  return parsed.report;
}
const pointer = "/sections/0/paragraphs/0/text";
function selection(start = 1, end = 4): CapturedReportSelection {
  const selectors = buildSelectionSelectors(TEXT, start, end);
  return { sectionPointer: "/sections/0", blockPointer: pointer, sectionTitle: "证据章节", exact: selectors[0].exact,
    selectors, anchor: encodeReportSelectionAnchor(pointer, selectors), startCodePoint: selectors[1].start, endCodePoint: selectors[1].end };
}
function note(overrides: Partial<PrivateNoteUpsertEvent> = {}): Extract<PrivateNoteItem, { operation: "upsert" }> {
  const selected = selection();
  return { noteId: "n1", externalNoteId: "external-1", sourceApp: WORKBENCH_NOTES_SOURCE_APP, operation: "upsert", visibility: "private",
    version: 1, createdAt: new Date(NOW).toISOString(), updatedAt: new Date(NOW).toISOString(), indexState: "indexed",
    target: buildReportTargetPayload({ reportId: "r1", reportVersion: "v1", sectionId: selected.sectionPointer, blockPointer: pointer, selectors: selected.selectors }),
    highlightText: selected.exact, noteMarkdown: "我的私有想法", color: "yellow", tags: [], ...overrides };
}
function receipt(event: { externalNoteId: string; sourceApp: string; version: number }, status: PrivateNoteWriteReceipt["status"] = "applied"): PrivateNoteWriteReceipt {
  return { ...event, requestId: "req1", status, noteId: "n1", indexState: status === "deleted" ? "deleted" : "indexed" };
}
function notesClient(items: PrivateNoteItem[] = []) {
  return {
    listItems: vi.fn<NotesClientLike["listItems"]>().mockResolvedValue({ items, hasMore: false, nextCursor: null }),
    getItem: vi.fn<NotesClientLike["getItem"]>().mockResolvedValue(items[0] ?? note()),
    upsertItem: vi.fn<NotesClientLike["upsertItem"]>().mockImplementation(async event => receipt(event)),
    deleteItem: vi.fn<NotesClientLike["deleteItem"]>().mockImplementation(async event => receipt(event, "deleted")),
  };
}
function job(overrides: Partial<Job> = {}): Job {
  return { id: "j1", reportId: "r1", studyId: "s1", number: 1, query: "研究主题", days: 30, status: "complete",
    report: { html: "report.html", json: "report.json", pdf: "report.pdf" }, userReadableUntil: DEADLINE, ...overrides } as Job;
}
function blob(value: unknown = fixture) { return new Response(typeof value === "string" ? value : JSON.stringify(value)).blob(); }
let api: WorkbenchApi;
let reportRead: MockInstance<WorkbenchApi["report"]>;
let storageWrite: ReturnType<typeof vi.spyOn<Storage, "setItem">>;
let storageRead: ReturnType<typeof vi.spyOn<Storage, "getItem">>;
const settle = () => act(async () => { for (let n = 0; n < 25; n++) await Promise.resolve(); });
async function click(name: string | RegExp, role: "button" | "tab" = "button") {
  // Privacy actions now share one explicitly confirmed deletion flow.
  const deleting = typeof name === "string" && ["删除", "拒绝", "一键撤销"].includes(name) && !!document.querySelector(".wb-memory-panel")
    && !screen.queryByRole("button", { name: name === "删除" ? "__unused" : name });
  if (deleting) {
    fireEvent.click(screen.getAllByRole("button", { name: "删除" })[0]); await settle();
    if (screen.queryByRole("alertdialog", { name: "删除记忆" })) { fireEvent.click(screen.getByRole("button", { name: "确认删除" })); await settle(); }
    return;
  }
  for (const element of document.querySelectorAll<HTMLDetailsElement>("details")) {
    if ([...element.querySelectorAll("button")].some(button => typeof name === "string" ? button.textContent === name : name.test(button.textContent || ""))) {
      if (!element.open) fireEvent.click(element.querySelector("summary")!);
    }
  }
  fireEvent.click(screen.getByRole(role, { name })); await settle();
}
function display(agent?: WorkbenchReportPanelAgentProps, selectedJob = job(), deleted = false) {
  return <WorkbenchReportPanel api={api} available job={selectedJob} jobId={selectedJob.id} context="测试对话" onClose={vi.fn()} agent={agent} deleted={deleted} />;
}
function requests(format: string) { return reportRead.mock.calls.filter(call => call[2] === format); }
function deferred<T>() { let resolve!: (value: T) => void, reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; }
function selectInReader(container: HTMLElement, start = 1, end = 4, blockPointer = pointer) {
  const block = container.querySelector<HTMLElement>(`[data-report-pointer="${blockPointer}"]`)!;
  const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
  const nodes: Text[] = []; while (walker.nextNode()) if (!walker.currentNode.parentElement?.closest('[data-selection-ignore="true"]')) nodes.push(walker.currentNode as Text);
  function boundary(offset: number): [Text, number] { for (const node of nodes) { if (offset <= node.length) return [node, offset]; offset -= node.length; } throw new Error("Bad range"); }
  const range = document.createRange(); range.setStart(...boundary(start)); range.setEnd(...boundary(end));
  window.getSelection()!.removeAllRanges(); window.getSelection()!.addRange(range);
  fireEvent.mouseUp(block);
}
beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(NOW);
  api = new WorkbenchApi(); reportRead = vi.spyOn(api, "report").mockImplementation(async (_study, _job, format) => blob(format === "html" ? "<h1>Sandbox report</h1>" : fixture));
  // jsdom's Blob lacks text(); use the same native Blob implementation as fetch.
  const bufferModule = "node:buffer";
  const { Blob: FetchBlob } = await import(/* @vite-ignore */ bufferModule);
  vi.stubGlobal("Blob", FetchBlob);
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:reader-test"); static revokeObjectURL = vi.fn(); });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  storageWrite = vi.spyOn(Storage.prototype, "setItem"); storageRead = vi.spyOn(Storage.prototype, "getItem");
});
afterEach(() => {
  cleanup();
  expect(storageWrite).not.toHaveBeenCalled(); expect(storageRead).not.toHaveBeenCalled();
  window.getSelection()?.removeAllRanges(); vi.unstubAllGlobals(); vi.restoreAllMocks(); vi.useRealTimers();
});

describe("issue 184 note locations", () => {
  it("retries failed chapter structure from notes without remounting the draft and saves its original chapter", async () => {
    const pending = deferred<Blob>(), original = note(), notesApi = notesClient([original]);
    let attempts = 0;
    reportRead.mockImplementation(async (_s, _j, format) => {
      if (format !== "json") return blob("HTML");
      if (++attempts === 1) throw new Error("chapter request failed");
      return pending.promise;
    });
    const view = render(display({ enabled: true, notesApi })); await settle(); await click(/笔记/, "tab");
    expect(screen.getByText(/报告章节加载失败/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "跳转原文" }) as HTMLButtonElement).disabled).toBe(true);
    await click("编辑");
    const body = screen.getByLabelText("自写笔记正文") as HTMLTextAreaElement, form = body.closest("form");
    expect(screen.getByRole("option", { name: "原章节待加载（保留当前位置）" })).toBeTruthy();
    fireEvent.change(body, { target: { value: "重试前的草稿" } });
    fireEvent.change(screen.getByLabelText("标签"), { target: { value: "before, kept" } });
    await click("紫色"); await click("保存笔记");
    expect(notesApi.upsertItem).not.toHaveBeenCalled();
    await click("重试加载结构化报告");
    expect(requests("json")).toHaveLength(2);
    expect(screen.getByText(/正在加载报告章节/)).toBeTruthy();
    expect(screen.getByRole("option", { name: "原章节待加载（保留当前位置）" })).toBeTruthy();
    expect(screen.getByLabelText("自写笔记正文")).toBe(body);
    expect(body.closest("form")).toBe(form); expect(body.disabled).toBe(false);
    expect(body.value).toBe("重试前的草稿");
    expect((screen.getByLabelText("标签") as HTMLInputElement).value).toBe("before, kept");
    expect(screen.getByRole("button", { name: /紫色/ }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByLabelText("原文摘录（只读）").textContent).toContain(original.highlightText);
    fireEvent.change(body, { target: { value: "重试期间继续编辑的草稿" } });
    fireEvent.change(screen.getByLabelText("标签"), { target: { value: "during, kept" } }); await click("绿色");
    await act(async () => pending.resolve(await blob())); await settle();
    expect(screen.getByLabelText("自写笔记正文")).toBe(body); expect(body.closest("form")).toBe(form);
    expect(screen.queryByText(/报告章节加载失败|正在加载报告章节/)).toBeNull();
    expect((screen.getByLabelText("笔记位置") as HTMLSelectElement).value).toBe(original.target.sectionId);
    await click("保存笔记");
    expect(notesApi.upsertItem).toHaveBeenCalledTimes(1);
    expect(notesApi.upsertItem.mock.calls[0][0]).toMatchObject({ noteMarkdown: "重试期间继续编辑的草稿",
      highlightText: original.highlightText, color: "green", tags: ["during", "kept"], target: original.target });
    await click("跳转原文");
    expect(screen.getByRole("article", { name: "结构化报告" })).toBeTruthy();
    expect(view.container.querySelector(`[data-report-pointer="${pointer}"]`)).toBeTruthy();
    expect(requests("json")).toHaveLength(2);
  });
  it("uses Chinese chapter choices without changing pointers or discarding authored text on reassociation", async () => {
    const original = note({ tags: ["original"] }), notesApi = notesClient([original]);
    const report = model({ ...fixture, methodology: "测试方法" });
    // Raw producer titles and position identifiers remain canonical.
    const toc = report.toc.map(entry => entry.sectionId === "/methodology" ? { ...entry, title: "Methodology" } : entry);
    render(<WorkbenchNotesPanel notesApi={notesApi} reportId="r1" reportVersion="v1" reportArchived={false} reportDeleted={false}
      notes={[original]} structuredReport={{ ...report, toc }} />);
    await click("编辑");
    const body = screen.getByLabelText("自写笔记正文");
    fireEvent.change(body, { target: { value: "改位置时保留这段正文" } });
    fireEvent.change(screen.getByRole("textbox", { name: "标签" }), { target: { value: "changed, retained" } });
    await click("紫色");
    const location = screen.getByLabelText("笔记位置");
    expect(within(location).getByRole("option", { name: "研究方法" }).getAttribute("value")).toBe("/methodology");
    expect(within(location).queryByRole("option", { name: "Methodology" })).toBeNull();
    fireEvent.change(location, { target: { value: "/methodology" } }); await settle();
    expect(screen.getByLabelText("自写笔记正文")).toBe(body);
    expect(screen.queryByLabelText("原文摘录（只读）")).toBeNull();
    await click("保存笔记");
    expect(notesApi.upsertItem.mock.calls[0][0]).toMatchObject({
      externalNoteId: original.externalNoteId, version: 2, noteMarkdown: "改位置时保留这段正文",
      tags: ["changed", "retained"], color: "purple", highlightText: "",
      target: { reportId: "r1", sectionId: "/methodology", anchor: "/methodology", reportVersion: "v1" },
    });
    expect(toc.find(entry => entry.sectionId === "/methodology")?.title).toBe("Methodology");
  });
  it("explains report-only note locations when no structured JSON exists", async () => {
    const notesApi = notesClient();
    render(display({ enabled: true, notesApi }, job({ report: { html: "report.html" } }))); await settle(); await click(/笔记/, "tab");
    expect(screen.getByText(/没有结构化章节.*只能选择整份报告/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "重试加载结构化报告" })).toBeNull();
    await click("新建笔记");
    const location = screen.getByLabelText("笔记位置") as HTMLSelectElement;
    expect(Array.from(location.options, option => option.value)).toEqual(["/"]);
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "无章节也能记笔记" } }); await click("保存笔记");
    expect(notesApi.upsertItem.mock.calls[0][0].target).toMatchObject({ sectionId: "/", anchor: "/" });
    expect(requests("json")).toHaveLength(0);
  });
  it("revalidates a section removed while editing and retains the authored draft for repair", async () => {
    const notesApi = notesClient();
    const panel = (report: ReturnType<typeof model>) => <WorkbenchNotesPanel notesApi={notesApi} reportId="r1" reportArchived={false} reportDeleted={false} notes={[]} structuredReport={report} />;
    const view = render(panel(model())); await settle(); await click("新建笔记");
    fireEvent.change(screen.getByLabelText("笔记位置"), { target: { value: "/abstract" } });
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "结构更新后仍保留的草稿" } });
    view.rerender(panel(model({ ...fixture, abstract: "" }))); await settle(); await click("保存笔记");
    expect(notesApi.upsertItem).not.toHaveBeenCalled();
    expect((screen.getByLabelText("自写笔记正文") as HTMLTextAreaElement).value).toBe("结构更新后仍保留的草稿");
    fireEvent.change(screen.getByLabelText("笔记位置"), { target: { value: "/" } }); await click("保存笔记");
    expect(notesApi.upsertItem.mock.calls[0][0]).toMatchObject({ noteMarkdown: "结构更新后仍保留的草稿", target: { sectionId: "/", anchor: "/" } });
  });
  it("creates a report-level note without an abstract and allows a real section instead", async () => {
    const report = model({ ...fixture, abstract: "" }); const notesApi = notesClient();
    render(<WorkbenchNotesPanel notesApi={notesApi} reportId="r1" reportVersion="v1" reportArchived={false} reportDeleted={false} notes={[]} structuredReport={report} />);
    await settle(); await click("新建笔记");
    expect((screen.getByLabelText("笔记位置") as HTMLSelectElement).value).toBe("/");
    expect(within(screen.getByLabelText("笔记位置")).queryByRole("option", { name: "摘要" })).toBeNull();
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "报告级想法" } }); await click("保存笔记");
    expect(notesApi.upsertItem.mock.calls[0][0].target).toMatchObject({ sectionId: "/", anchor: "/" });
    expect(screen.getByText("报告级笔记 · 不关联具体章节")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "跳转原文" })).toBeNull();
    await click("编辑"); fireEvent.change(screen.getByLabelText("笔记位置"), { target: { value: "/sections/0" } }); await click("保存笔记");
    expect(notesApi.upsertItem.mock.calls[1][0].target).toMatchObject({ sectionId: "/sections/0", anchor: "/sections/0" });
  });
  it("marks missing text-only locations invalid and lets the user reassociate without losing their writing", async () => {
    const missing = note({ highlightText: "", tags: ["keep"], target: { reportId: "r1", sectionId: "/abstract", anchor: "/abstract" } });
    const notesApi = notesClient([missing]); const onJumpToNote = vi.fn();
    render(<WorkbenchNotesPanel notesApi={notesApi} reportId="r1" reportVersion="v1" reportArchived={false} reportDeleted={false} notes={[missing]} structuredReport={model({ ...fixture, abstract: "" })} onJumpToNote={onJumpToNote} />);
    await settle(); expect(screen.getByText("定位失效 (orphaned)")).toBeTruthy(); expect(screen.queryByRole("button", { name: "跳转原文" })).toBeNull();
    await click("重新关联位置"); await click("保存笔记"); expect(notesApi.upsertItem).not.toHaveBeenCalled();
    expect(screen.getAllByText("原章节已不存在，请重新选择笔记位置。").length).toBeGreaterThan(0);
    fireEvent.change(screen.getByLabelText("笔记位置"), { target: { value: "/sections/0" } }); await click("保存笔记");
    expect(notesApi.upsertItem.mock.calls[0][0]).toMatchObject({ noteMarkdown: missing.noteMarkdown, color: "yellow", tags: ["keep"], target: { sectionId: "/sections/0", anchor: "/sections/0" } });
    await click("跳转原文"); expect(onJumpToNote).toHaveBeenCalledTimes(1);
  });
});

describe("deterministic report projections and safe rendering", () => {
  it("maps real fields and preserves declared source IDs without inventing prose citations", () => {
    const report = model(); expect(report).toEqual(model());
    expect(report.abstract?.canonicalText).toBe("摘要正文"); expect(report.researchQuestions[0].pointer).toBe("/researchQuestions/0");
    expect(report.sections[0].paragraphs[0].canonicalText).toBe(TEXT);
    expect(report.taxonomy[0]).toMatchObject({ problem: "问题", approach: "方法", tradeoff: "权衡" });
    expect(report.prProgress[0]).toMatchObject({ sourceId: "pr:42", problem: "瓶颈", optimization: "优化", effects_and_limits: "边界" });
    expect(report.papers[0]).toMatchObject({ id: "paper:1", authors: ["Author"], abstract: "文献摘要" });
    expect(report.pullRequests[0]).toMatchObject({ id: "pr:42", repository: "org/repo", number: 42 });
    expect(report.coverage).toEqual(fixture.coverage); expect(report.review).toEqual(fixture.review);
    expect(report.gaps[0]).toMatchObject({ isHypothesis: true, gapKind: "hypothesis", validation: "验证方法" });
    expect(report.unresolvedSourceIds).toEqual(["missing/raw~id"]); expect(report.knownSources["999"]).toBeUndefined();
    expect(report.claims.every(claim => claim.projectionBadge === "派生阅读投影")).toBe(true);
    expect(report.claims.find(claim => claim.pointer === pointer)?.sources).toEqual([expect.objectContaining({ id: "paper:1", status: "resolved" }), { id: "missing/raw~id", status: "unresolved", resolved: false }]);
    render(<WorkbenchReportOutline report={report} />);
    expect(screen.getAllByText("报告要点").length).toBeGreaterThan(0); expect(screen.getAllByText("假设 / 研究空白").length).toBeGreaterThan(0);
  });
  it("escapes RFC 6901 dictionary keys deterministically", () => {
    const report = model({ taxonomy: { "a/b~c": { problem: "P" } }, pullRequests: { "entry/42~main": { id: "PR", summary: "S" } } });
    expect(report.taxonomy[0].pointer).toBe("/taxonomy/a~1b~0c"); expect(report.pullRequests[0].pointer).toBe("/pullRequests/entry~142~0main");
    expect(decodeJsonPointer(report.taxonomy[0].pointer)).toEqual(["taxonomy", "a/b~c"]);
    expect(appendJsonPointer("/pullRequests", "entry/42~main")).toBe(report.pullRequests[0].pointer);
  });
  it("rejects malformed, oversized, deep, cyclic, accessor and invalid Unicode inputs", () => {
    expect(parseStructuredReportJsonText("{").ok).toBe(false); expect(parseStructuredReportJsonText("[]").ok).toBe(false);
    expect(parseStructuredReportJsonText('"' + "a".repeat(16 * 1024 * 1024) + '"').ok).toBe(false);
    let deep: unknown = "leaf"; for (let i = 0; i < 66; i++) deep = { nested: deep };
    expect(parseStructuredReport(deep).ok).toBe(false);
    const cyclic: Record<string, unknown> = {}; cyclic.self = cyclic; expect(parseStructuredReport(cyclic).ok).toBe(false);
    const getter = vi.fn(); expect(parseStructuredReport(Object.defineProperty({}, "abstract", { enumerable: true, get: getter })).ok).toBe(false); expect(getter).not.toHaveBeenCalled();
    expect(parseStructuredReport({ abstract: "\ud800" }).ok).toBe(false);
  });
  it("renders malicious markup as inert text and never creates unsafe links", () => {
    const malicious = '<script>alert(1)</script><img src=x onerror="alert(1)">';
    const urls = ["javascript:alert(1)", "data:text/html,attack", "https://user:secret@example.org", "https://example.org\\evil", "https://example.org/ok"];
    const report = model({ abstract: malicious, sections: [{ title: malicious, body: urls.map(url => ({ text: url, href: url })) }],
      papers: urls.map((url, i) => ({ id: String(i), title: malicious, url })) });
    const { container } = render(<WorkbenchStructuredReport report={report} canWriteNotes={false} />);
    expect(container.textContent).toContain(malicious); expect(container.querySelector("script, img, [onerror]")).toBeNull();
    expect([...container.querySelectorAll("a")].every(link => link.href === "https://example.org/ok")).toBe(true);
    for (const url of urls.slice(0, -1)) expect(sanitizeHttpUrl(url)).toBeNull();
  });
  it("has no unsafe DOM sinks or browser storage references in any Track C implementation file", () => {
    const files = ["WorkbenchReport.tsx", "WorkbenchReportPanel.tsx", "workbench-report-model.ts", "WorkbenchReportSelection.tsx", "WorkbenchStructuredReport.tsx",
      "WorkbenchReportOutline.tsx", "WorkbenchNoteEditor.tsx", "WorkbenchNotesPanel.tsx", "WorkbenchMemoryProposal.tsx", "WorkbenchMemoryPanel.tsx", "workbench-reader.css"];
    const sources = import.meta.glob<string>(["./WorkbenchReport.tsx", "./WorkbenchReportPanel.tsx", "./workbench-report-model.ts", "./WorkbenchReportSelection.tsx", "./WorkbenchStructuredReport.tsx",
      "./WorkbenchReportOutline.tsx", "./WorkbenchNoteEditor.tsx", "./WorkbenchNotesPanel.tsx", "./WorkbenchMemoryProposal.tsx", "./WorkbenchMemoryPanel.tsx", "./workbench-reader.css"], { query: "?raw", import: "default", eager: true });
    expect(Object.keys(sources)).toHaveLength(files.length);
    for (const file of files) expect(sources[`./${file}`], file).not.toMatch(/dangerouslySetInnerHTML|innerHTML|localStorage|sessionStorage/);
  });
});

describe("lazy integration and request lifecycle", () => {
  it("starts in readable text for the redesigned workspace", async () => {
    render(display({ enabled: true, defaultStructured: true })); await settle();
    expect(screen.getByRole("article", { name: "结构化报告" })).toBeTruthy(); expect(requests("json")).toHaveLength(1); expect(requests("html")).toHaveLength(0);
  });
  it("falls back to the original when readable text is unavailable", async () => {
    reportRead.mockImplementation(async (_study, _job, format) => blob(format === "html" ? "<h1>原版报告</h1>" : "{"));
    render(display({ enabled: true, defaultStructured: true })); await settle();
    expect(screen.getByTitle("当前报告预览")).toBeTruthy(); expect(screen.getByText("本报告暂不支持划词，已自动显示原版。")).toBeTruthy();
    expect(requests("json")).toHaveLength(1); expect(requests("html")).toHaveLength(1);
  });
  it.each([undefined, { enabled: false }, { enabled: true }] as const)("opens only report.html in the default view (%j)", async agent => {
    render(display(agent)); await settle(); expect(reportRead.mock.calls.map(call => call[2])).toEqual(["html"]);
    expect(screen.getByTitle("当前报告预览").getAttribute("sandbox")).not.toContain("allow-scripts");
    expect(screen.getAllByRole("button", { name: /^下载 / })).toHaveLength(3);
    expect(screen.queryByRole("tablist") !== null).toBe(!!agent?.enabled);
  });
  it("fetches structured content once and shares one notes list across all tabs", async () => {
    const notesApi = notesClient([note()]); const view = render(display({ enabled: true, notesApi })); await settle();
    expect(notesApi.listItems).not.toHaveBeenCalled(); await click("阅读与笔记");
    expect(requests("json")).toHaveLength(1); expect(screen.getByRole("article", { name: "结构化报告" })).toBeTruthy();
    expect(view.container.querySelector("mark")?.textContent).toBe(selection().exact);
    await click("要点", "tab"); expect(requests("json")).toHaveLength(1); expect(screen.getAllByText("关联笔记 (1)").length).toBeGreaterThan(0);
    await click(/笔记/, "tab"); expect(screen.getByText("我的私有想法")).toBeTruthy();
    await click("正文", "tab"); expect(view.container.querySelector("mark")?.textContent).toBe(selection().exact);
    expect(notesApi.listItems).toHaveBeenCalledTimes(1);
  });
  it("opens outline directly on demand and supports tab keyboard navigation", async () => {
    render(display({ enabled: true })); await settle(); expect(requests("json")).toHaveLength(0);
    fireEvent.keyDown(screen.getByRole("tab", { name: "正文" }), { key: "ArrowRight" }); await settle();
    expect(requests("json")).toHaveLength(1); expect(screen.getByRole("tab", { name: "要点" }).getAttribute("aria-selected")).toBe("true");
    const panel = screen.getByRole("tabpanel"); expect(panel.getAttribute("aria-labelledby")).toBe(document.activeElement?.id);
    fireEvent.keyDown(document.activeElement!, { key: "End" }); await settle(); expect(document.activeElement?.textContent).toContain("笔记");
    fireEvent.keyDown(document.activeElement!, { key: "Home" }); await settle(); expect(document.activeElement?.textContent).toBe("正文");
    fireEvent.keyDown(document.activeElement!, { key: "ArrowLeft" }); await settle(); expect(document.activeElement?.textContent).toContain("笔记");
  });
  it("honors controlled tabs and reports requested tab changes", async () => {
    const onTabChange = vi.fn(); const agent = { enabled: true, activeTab: "outline" as const, onTabChange };
    const view = render(display(agent)); await settle(); expect(requests("json")).toHaveLength(0);
    expect(onTabChange).toHaveBeenCalledWith("original");
    await click("要点", "tab"); expect(requests("json")).toHaveLength(1);
    await click("正文", "tab"); expect(onTabChange).toHaveBeenCalledWith("original"); expect(screen.getByRole("tab", { name: "要点" }).getAttribute("aria-selected")).toBe("true");
    view.rerender(display({ ...agent, activeTab: "original" })); await settle(); expect(screen.getByTitle("当前报告预览")).toBeTruthy();
  });
  it.each(["id", "reportId", "studyId"] as const)("aborts pending JSON and resets to sandbox when %s changes", async field => {
    const pending = deferred<Blob>(); reportRead.mockImplementation(async (_s, _j, format) => format === "json" ? pending.promise : blob("HTML"));
    const view = render(display({ enabled: true })); await settle(); await click("阅读与笔记");
    const signal = requests("json")[0][3]!; view.rerender(display({ enabled: true }, job({ [field]: "new-id" }))); await settle();
    expect(signal.aborted).toBe(true); expect(screen.getByRole("button", { name: "查看原版" }).getAttribute("aria-pressed")).toBe("true");
    await act(async () => pending.resolve(await blob())); await settle();
    expect(requests("json")).toHaveLength(1); expect(screen.queryByText(TEXT)).toBeNull();
  });
  it("aborts pending blob.text work on unmount and ignores late responses", async () => {
    const text = deferred<string>(); const pendingBlob = { text: () => text.promise } as Blob;
    reportRead.mockImplementation(async (_s, _j, format) => format === "json" ? pendingBlob : blob("HTML"));
    const view = render(display({ enabled: true })); await settle(); await click("阅读与笔记"); view.unmount();
    await act(async () => text.resolve(JSON.stringify(fixture))); expect(screen.queryByText(TEXT)).toBeNull();
  });
  it("retries malformed JSON explicitly without automatic request loops", async () => {
    reportRead.mockImplementation(async (_s, _j, format) => blob(format === "json" ? "{" : "HTML"));
    render(display({ enabled: true })); await settle(); await click("阅读与笔记"); expect(requests("json")).toHaveLength(1);
    await click("要点", "tab"); expect(requests("json")).toHaveLength(1);
    reportRead.mockImplementation(async () => blob()); await click("重试加载结构化报告"); expect(requests("json")).toHaveLength(2); expect(screen.getAllByText("Track C report").length).toBeGreaterThan(0);
  });
});

describe("Unicode selection anchors and orphaned highlights", () => {
  it("round-trips every Unicode code point boundary including emoji, CJK extension B and ZWJ", () => {
    const expected = [0, 1, 3, 4, 6, 8, 10, 11, 13, 14, 15];
    for (let i = 0; i < expected.length; i++) {
      expect(codePointOffsetToUtf16Offset(TEXT, i)).toBe(expected[i]); expect(utf16OffsetToCodePointOffset(TEXT, expected[i])).toBe(i);
    }
    for (const split of [2, 5, 7, 9, 12]) expect(() => utf16OffsetToCodePointOffset(TEXT, split)).toThrow(RangeError);
    expect(() => codePointOffsetToUtf16Offset(TEXT, 100)).toThrow(RangeError);
    expect(() => buildSelectionSelectors(TEXT, 2, 4)).toThrow(RangeError);
  });
  it.each(["TextQuoteSelector", "TextPositionSelector"] as const)("rejects duplicate %s selectors", type => {
    const selector: HighlightSelector = type === "TextQuoteSelector" ? { type, exact: "甲" } : { type, start: 0, end: 1 };
    expect(() => normalizeSelectors([selector, selector])).toThrow("Duplicate selector type");
  });
  it("captures native DOM ranges across existing marks and ignores UI badge text", async () => {
    const onCreateHighlight = vi.fn(); const n = note();
    const view = render(<WorkbenchStructuredReport report={model()} canWriteNotes onCreateHighlight={onCreateHighlight}
      highlights={[{ id: n.noteId, color: n.color, highlightText: n.highlightText, anchor: n.target.anchor, reportVersion: "v1" }]} />);
    const block = view.container.querySelector<HTMLElement>(`[data-report-pointer="${pointer}"]`)!;
    const badge = document.createElement("span"); badge.setAttribute("data-selection-ignore", "true"); badge.textContent = "DO NOT CAPTURE"; block.insertBefore(badge, block.lastChild);
    selectInReader(view.container, 0, TEXT.length); await click("记笔记");
    const captured = onCreateHighlight.mock.calls[0][0] as CapturedReportSelection;
    expect(captured.exact).toBe(TEXT); expect(captured.selectors).toEqual([
      { type: "TextQuoteSelector", exact: TEXT, prefix: "", suffix: "" }, { type: "TextPositionSelector", start: 0, end: 10 },
    ]);
    expect(captured.anchor.length).toBeLessThanOrEqual(1000); expect(decodeReportSelectionAnchor(captured.anchor)?.blockPointer).toBe(pointer);
    expect(captureDomSelection(view.container)?.exact).toBe(TEXT);
    const target = buildReportTargetPayload({ reportId: "r1", sectionId: captured.sectionPointer, blockPointer: pointer, selectors: captured.selectors });
    expect(target).not.toHaveProperty("selectors"); expect(target.sectionId).toBe("/sections/0");
  });
  it("bounds anchors using whole code points and rejects unresolvable oversized pointers", () => {
    const text = "𠀀".repeat(512) + "选区" + "🚀".repeat(512);
    const selectors = buildSelectionSelectors(text, 1024, 1026, 512);
    const anchor = encodeReportSelectionAnchor(pointer, selectors); expect(anchor.length).toBeLessThanOrEqual(1000);
    expect(decodeReportSelectionAnchor(anchor)).toMatchObject({ blockPointer: pointer, position: { start: 512, end: 514 } });
    expect(decodeReportSelectionAnchor(encodeReportSelectionAnchor("/" + "𠀀".repeat(1000), selectors))).toBeNull();
  });
  it("persists only positions and restores new and legacy quote-context anchors", () => {
    const text = "before-private-context repeated repeated after-private-context";
    const start = text.lastIndexOf("repeated"), end = start + "repeated".length;
    const selectors = buildSelectionSelectors(text, start, end);
    const anchor = encodeReportSelectionAnchor(pointer, selectors);
    expect(anchor).toBe(`wb-sel:v1?ptr=${encodeURIComponent(pointer)}&s=${start}&e=${end}`);
    expect([...new URLSearchParams(anchor.split("?")[1]).keys()]).toEqual(["ptr", "s", "e"]);
    for (const excerpt of [selectors[0].exact, selectors[0].prefix!, selectors[0].suffix!]) {
      expect(decodeURIComponent(anchor)).not.toContain(excerpt);
    }
    const legacy = `${anchor}&pre=${encodeURIComponent(selectors[0].prefix!)}&suf=${encodeURIComponent(selectors[0].suffix!)}`;
    expect(decodeReportSelectionAnchor(legacy)).toMatchObject({ prefix: selectors[0].prefix, suffix: selectors[0].suffix });
    for (const stored of [anchor, legacy]) {
      expect(resolveHighlightInBlock({ blockPointer: pointer, blockText: text, highlightText: "repeated", anchor: stored }))
        .toMatchObject({ status: "matched", startCodePoint: start, endCodePoint: end });
    }
    expect(() => decodeReportSelectionAnchor(`${anchor}&pre=%ZZ`)).not.toThrow();
    expect(decodeReportSelectionAnchor(`${anchor}&pre=%ZZ`)).toBeNull();
  });
  it.each(["position", "drift", "version", "ambiguous"] as const)("marks %s mismatches orphaned without guessed DOM marks", kind => {
    const repeated = "同文 同文";
    const current = kind === "ambiguous" ? model({ version: "v1", sections: [{ title: "S", paragraphs: [repeated] }] }) : model();
    const changed = kind === "position" ? encodeReportSelectionAnchor(pointer, [{ type: "TextPositionSelector", start: 0, end: 2 }])
      : kind === "ambiguous" ? pointer : note().target.anchor!;
    const n = note({ target: { reportId: "r1", sectionId: "/sections/0", anchor: changed, reportVersion: kind === "version" ? "old" : "v1" },
      highlightText: kind === "drift" ? "不存在的文字" : kind === "ambiguous" ? "同文" : selection().exact });
    expect(evaluateNoteStatus(n, current, false).status).toBe("orphaned");
    expect(resolveHighlightInBlock({ blockPointer: pointer, blockText: current.blocksByPointer[kind === "ambiguous" ? "/sections/0/paragraphs/0" : pointer].canonicalText, highlightText: n.highlightText,
      anchor: n.target.anchor, noteReportVersion: n.target.reportVersion, currentReportVersion: current.version }).status).toBe("orphaned");
    const view = render(<><WorkbenchStructuredReport report={current} canWriteNotes={false}
      highlights={[{ id: n.noteId, color: n.color, highlightText: n.highlightText, anchor: n.target.anchor, reportVersion: n.target.reportVersion }]} />
      <WorkbenchNotesPanel reportId="r1" reportArchived={false} reportDeleted={false} notes={[n]} structuredReport={current} /></>);
    expect(view.container.querySelector("mark")).toBeNull(); expect(screen.getByText("定位失效 (orphaned)")).toBeTruthy();
  });
});

describe("shared notes CRUD, privacy and role restrictions", () => {
  it.each(["create", "edit"])("preserves %s drafts across reading tabs and ignores Escape while hidden", async mode => {
    const notesApi = notesClient([note()]);
    const view = render(display({ enabled: true, notesApi }));
    await settle();
    if (mode === "create") {
      await click("阅读与笔记"); selectInReader(view.container); await click("记笔记");
    } else { await click(/笔记/, "tab"); await click("编辑"); }
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "未保存的草稿" } });
    fireEvent.change(screen.getByLabelText("标签"), { target: { value: "ui-test,draft-check" } });
    await click("蓝色");
    for (const tab of ["正文", "要点"]) {
      await click(tab, "tab");
      expect(screen.queryByRole("form", { name: /私有笔记/ })).toBeNull();
      fireEvent.keyDown(document, { key: "Escape" });
      await click(/笔记/, "tab");
      expect((screen.getByLabelText("自写笔记正文") as HTMLTextAreaElement).value).toBe("未保存的草稿");
      expect((screen.getByLabelText("标签") as HTMLInputElement).value).toBe("ui-test,draft-check");
      expect(screen.getByRole("button", { name: /蓝色/ }).getAttribute("aria-pressed")).toBe("true");
      expect(screen.getByLabelText("原文摘录（只读）").textContent).toContain(selection().exact);
    }
    expect(notesApi.upsertItem).not.toHaveBeenCalled();
    notesApi.upsertItem.mockRejectedValueOnce(new Error("offline"));
    await click("保存笔记"); await click("正文", "tab"); await click(/笔记/, "tab");
    expect((screen.getByLabelText("自写笔记正文") as HTMLTextAreaElement).value).toBe("未保存的草稿");
    await click("保存笔记");
    expect(notesApi.upsertItem.mock.calls[1][0]).toMatchObject({ noteMarkdown: "未保存的草稿", color: "blue", tags: ["ui-test", "draft-check"] });
    expect(screen.queryByRole("form", { name: /私有笔记/ })).toBeNull();
  });
  it("clears an explicitly cancelled draft before starting another note", async () => {
    render(display({ enabled: true, notesApi: notesClient() })); await settle();
    await click(/笔记/, "tab"); await click("新建笔记");
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "放弃的草稿" } });
    await click("取消"); await click("正文", "tab"); await click(/笔记/, "tab"); await click("新建笔记");
    expect((screen.getByLabelText("自写笔记正文") as HTMLTextAreaElement).value).toBe("");
  });
  it("creates a quick private highlight and updates marks, counts and notifications without extra lists", async () => {
    const notesApi = notesClient(), onNotesChanged = vi.fn(); const view = render(display({ enabled: true, notesApi, onNotesChanged }));
    await settle(); await click("阅读与笔记"); selectInReader(view.container); await click("仅高亮");
    expect(notesApi.upsertItem).toHaveBeenCalledTimes(1);
    const [event, options] = notesApi.upsertItem.mock.calls[0];
    expect(event).toMatchObject({ visibility: "private", operation: "upsert", sourceApp: WORKBENCH_NOTES_SOURCE_APP,
      highlightText: selection().exact, noteMarkdown: "", tags: [], version: 1, target: { reportId: "r1", sectionId: "/sections/0", reportVersion: "v1" } });
    expect(event.target).not.toHaveProperty("selectors"); expect(event.target.anchor!.length).toBeLessThanOrEqual(1000);
    const params = new URLSearchParams(event.target.anchor!.split("?")[1]);
    expect(params.has("pre")).toBe(false); expect(params.has("suf")).toBe(false);
    expect([...params.keys()]).toEqual(["ptr", "s", "e"]);
    for (const excerpt of [selection().exact, selection().selectors[0].prefix!, selection().selectors[0].suffix!]) expect(decodeURIComponent(event.target.anchor!)).not.toContain(excerpt);
    expect(options.idempotencyKey).toBeTruthy(); expect(options.signal).toBeInstanceOf(AbortSignal);
    expect(view.container.querySelector("mark")?.textContent).toBe(selection().exact); expect(onNotesChanged).toHaveBeenCalledWith(expect.objectContaining({ action: "upsert", reportId: "r1", noteId: "n1" }));
    await click("要点", "tab"); expect(screen.getAllByText("关联笔记 (1)").length).toBeGreaterThan(0);
    await click(/笔记/, "tab"); expect(notesApi.listItems).toHaveBeenCalledTimes(1);
  });
  it("opens highlight+note editor, saves, edits with increasing versions, deletes and updates shared highlights", async () => {
    const notesApi = notesClient(), onNotesChanged = vi.fn(); const view = render(display({ enabled: true, notesApi, onNotesChanged })); await settle();
    await click("阅读与笔记"); selectInReader(view.container); await click("记笔记");
    expect(notesApi.upsertItem).not.toHaveBeenCalled(); expect(screen.getByRole("tab", { name: /笔记/ }).getAttribute("aria-selected")).toBe("true");
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "创建自写正文" } }); await click("保存笔记");
    expect(notesApi.upsertItem.mock.calls[0][0]).toMatchObject({ version: 1, noteMarkdown: "创建自写正文", highlightText: selection().exact });
    await click("编辑"); fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "修改自写正文" } }); await click("保存笔记");
    expect(notesApi.upsertItem.mock.calls[1][0]).toMatchObject({ version: 2, noteMarkdown: "修改自写正文" });
    expect(notesApi.upsertItem.mock.calls[1][1].idempotencyKey).not.toBe(notesApi.upsertItem.mock.calls[0][1].idempotencyKey);
    await click("跳转原文"); expect(view.container.querySelector("mark")?.getAttribute("aria-pressed")).toBe("true");
    await click(/笔记/, "tab"); await click("删除"); await click("确认删除");
    expect(notesApi.deleteItem.mock.calls[0][0]).toMatchObject({ version: 3, sourceApp: WORKBENCH_NOTES_SOURCE_APP });
    expect(onNotesChanged).toHaveBeenLastCalledWith(expect.objectContaining({ action: "delete", noteId: "n1" }));
    await click("正文", "tab"); expect(view.container.querySelector("mark")).toBeNull(); expect(notesApi.listItems).toHaveBeenCalledTimes(1);
  });
  it("removes legacy context when editing an online report note", async () => {
    const current = note();
    current.target.anchor += `&pre=${encodeURIComponent(selection().selectors[0].prefix!)}&suf=${encodeURIComponent(selection().selectors[0].suffix!)}`;
    const notesApi = notesClient([current]);
    render(display({ enabled: true, notesApi })); await settle(); await click(/笔记/, "tab"); await click("编辑"); await click("保存笔记");
    expect(notesApi.upsertItem.mock.calls[0][0].target.anchor).toBe(selection().anchor);
  });
  it.each(['{"pre":"REPORT SECRET"}', "paragraph-one?pre=REPORT SECRET", "plain prose"])("never transmits opaque legacy context on an unchanged save: %s", async anchor => {
    const current = note({ target: { reportId: "r1", sectionId: "/sections/0", anchor } });
    expect(decodeReportSelectionAnchor(anchor)?.blockPointer).toBe(anchor);
    const notesApi = notesClient([current]);
    render(display({ enabled: true, notesApi })); await settle(); await click(/笔记/, "tab"); await click("编辑"); await click("保存笔记");
    expect(notesApi.upsertItem).toHaveBeenCalledTimes(1);
    expect(notesApi.upsertItem.mock.calls[0][0].target).toEqual({ reportId: "r1", sectionId: "/sections/0", anchor: "/sections/0" });
    expect(JSON.stringify(notesApi.upsertItem.mock.calls[0][0].target)).not.toContain(anchor);
  });
  it.each([false, true])("normalizes unverified legacy sections and pointers before save (archived=%s)", async reportArchived => {
    const current = note({ target: { reportId: "r1", sectionId: "retainedsecretexcerpt原文", anchor: "wb-sel:v1?ptr=%2Fretainedsecretexcerpt%20body&s=0&e=1" } });
    const notesApi = notesClient([current]);
    render(<WorkbenchNotesPanel notesApi={notesApi} reportId="r1" reportArchived={reportArchived} reportDeleted={false} notes={[current]} memberRole="researcher" />);
    await settle(); await click("编辑"); await click("保存笔记");
    if (!reportArchived) {
      expect(notesApi.upsertItem).not.toHaveBeenCalled();
      fireEvent.change(screen.getByLabelText("笔记位置"), { target: { value: "/" } }); await click("保存笔记");
    }
    expect(notesApi.upsertItem.mock.calls[0][0].target).toEqual({ reportId: "r1", sectionId: "/", anchor: "/" });
  });
  it("resolves trusted legacy section aliases to structural pointers and rejects arbitrary path tokens", () => {
    const report = model({ sections: [{ id: "trusted-legacy", title: "Section", paragraphs: ["Text"] }] });
    expect(normalizeReportTargetForWrite({ reportId: "r1", sectionId: "trusted-legacy", anchor: "trusted-legacy" }, report)).toEqual({ reportId: "r1", sectionId: "/sections/0", anchor: "/sections/0" });
    for (const value of ["/retainedsecretexcerpt body", "/sections/retainedsecretexcerpt", "正文", "retainedsecretexcerpt", "sec-1\n", "/sections/0\n"]) expect(reportLocationForWrite(value)).toBeNull();
    expect(reportLocationForWrite("#paragraph-one")).toBe("/sections/0/paragraphs/0");
    expect(reportLocationForWrite("blk-123")).toBe("blk-123");
    expect(reportLocationForWrite("/chapters/1/subsections/0/blocks/2/text")).toBe("/chapters/1/subsections/0/blocks/2/text");
  });
  it("handles 409 conflicts by loading the latest version before saving", async () => {
    const notesApi = notesClient([note()]); notesApi.upsertItem.mockRejectedValueOnce(new AgentApiError("冲突", "version_conflict", 409));
    render(display({ enabled: true, notesApi })); await settle(); await click(/笔记/, "tab"); await click("编辑"); await click("保存笔记");
    expect(screen.getAllByText(/笔记版本冲突/).length).toBeGreaterThan(0);
    notesApi.listItems.mockResolvedValueOnce({ items: [note({ version: 7, noteMarkdown: "服务器最新版" })], hasMore: false, nextCursor: null });
    await click("加载最新服务器版本"); expect((screen.getByLabelText("自写笔记正文") as HTMLTextAreaElement).value).toBe("服务器最新版");
    await click("保存笔记"); expect(notesApi.upsertItem.mock.calls[1][0].version).toBe(8);
  });
  it("viewer can read and delete private notes, with no create/edit/highlight-write controls", async () => {
    const notesApi = notesClient([note()]); const view = render(display({ enabled: true, notesApi, memberRole: "viewer" })); await settle();
    await click("阅读与笔记"); selectInReader(view.container); expect(screen.queryByRole("button", { name: "仅高亮" })).toBeNull();
    expect(screen.queryByRole("button", { name: "记笔记" })).toBeNull(); await click(/笔记/, "tab");
    expect(screen.getByText("我的私有想法")).toBeTruthy(); expect(screen.queryByRole("button", { name: "新建笔记" })).toBeNull(); expect(screen.queryByRole("button", { name: "编辑" })).toBeNull();
    await click("删除"); await click("确认删除"); expect(notesApi.deleteItem).toHaveBeenCalledTimes(1); expect(notesApi.upsertItem).not.toHaveBeenCalled();
  });
  it("loads pagination once and excludes other reports, tombstones and foreign source apps", async () => {
    const notesApi = notesClient(); notesApi.listItems.mockResolvedValueOnce({ items: [note()], hasMore: true, nextCursor: "page-2" })
      .mockResolvedValueOnce({ items: [note({ sourceApp: "elsewhere" }), note({ target: { reportId: "r2", sectionId: "/abstract", anchor: "/abstract" } })], hasMore: false, nextCursor: null });
    render(display({ enabled: true, notesApi })); await settle(); await click("要点", "tab"); await click(/笔记/, "tab");
    expect(screen.getAllByRole("article", { name: "私有笔记" })).toHaveLength(1); expect(notesApi.listItems).toHaveBeenCalledTimes(2);
    expect(notesApi.listItems.mock.calls[1][0]?.cursor).toBe("page-2");
  });
  it("sends actual private PUT and versioned DELETE headers through the SDK", async () => {
    let saved = note();
    const fetcher = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === "PUT") { const event = JSON.parse(String(init.body)) as PrivateNoteUpsertEvent; saved = { ...event, noteId: "n1", indexState: "indexed" }; return Response.json(receipt(event)); }
      if (init?.method === "DELETE") return Response.json(receipt({ ...saved, version: 2 }, "deleted"));
      return Response.json({ items: [], hasMore: false, nextCursor: null });
    });
    vi.stubGlobal("fetch", fetcher); const notesApi = new WorkbenchNotesApi({ getCsrfToken: () => "csrf-test" });
    const view = render(display({ enabled: true, notesApi })); await settle(); await click("阅读与笔记"); selectInReader(view.container); await click("记笔记");
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "持久私有笔记" } }); await click("保存笔记");
    const write = fetcher.mock.calls.find(([, init]) => init?.method === "PUT")!;
    expect(new Headers(write[1]?.headers).get("Idempotency-Key")).toBeTruthy(); expect(JSON.parse(String(write[1]?.body))).toMatchObject({ visibility: "private", operation: "upsert", target: { anchor: selection().anchor } });
    expect(JSON.parse(String(write[1]?.body)).target.selectors).toBeUndefined();
    await click("删除"); await click("确认删除");
    const deletion = fetcher.mock.calls.find(([, init]) => init?.method === "DELETE")!;
    expect(new Headers(deletion[1]?.headers).get("X-Note-Version")).toBe("2"); expect(new Headers(deletion[1]?.headers).get("Idempotency-Key")).toBeTruthy();
  });
});

describe("reader and notes integration", () => {
  it.each(["create", "edit"] as const)("keeps the %s note draft across reader tabs and ignores Escape while hidden", async mode => {
    const notesApi = notesClient(mode === "edit" ? [note()] : []);
    const view = render(display({ enabled: true, defaultStructured: true, notesApi }));
    await settle();
    if (mode === "create") {
      selectInReader(view.container);
      await click("记笔记");
    } else {
      await click(/笔记/, "tab");
      await click("编辑");
    }
    const formName = mode === "create" ? "新建私有笔记" : "编辑私有笔记";
    const editor = () => within(screen.getByRole("form", { name: formName }));
    const draft = "继续核对实验限制后再保存";
    fireEvent.change(editor().getByLabelText("自写笔记正文"), { target: { value: draft } });
    fireEvent.change(editor().getByLabelText("标签"), { target: { value: "草稿, 证据" } });
    fireEvent.click(editor().getByRole("button", { name: "紫色" }));
    await click("正文", "tab");
    expect(screen.queryByRole("form", { name: formName })).toBeNull();
    fireEvent.keyDown(document, { key: "Escape" });
    await click("要点", "tab");
    await click(/笔记/, "tab");
    expect((editor().getByLabelText("自写笔记正文") as HTMLTextAreaElement).value).toBe(draft);
    expect((editor().getByLabelText("标签") as HTMLInputElement).value).toBe("草稿, 证据");
    expect(editor().getByRole("button", { name: /紫色/ }).getAttribute("aria-pressed")).toBe("true");
    expect(editor().getByText(selection().exact, { selector: "blockquote" })).toBeTruthy();
    expect(notesApi.upsertItem).not.toHaveBeenCalled();
    await click("保存笔记");
    expect(notesApi.upsertItem).toHaveBeenCalledTimes(1);
    expect(notesApi.upsertItem.mock.calls[0][0]).toMatchObject({
      noteMarkdown: draft, tags: ["草稿", "证据"], color: "purple", highlightText: selection().exact,
      target: { sectionId: "/sections/0", anchor: selection().anchor },
    });
  });

  it("creates a report-level note from a list even when the report contains no abstract", async () => {
    const notesApi = notesClient();
    const noAbstract = model({ sections: [], methodology: "测试方法" });
    render(<WorkbenchNotesPanel notesApi={notesApi} reportId="r1" reportVersion="v1" reportArchived={false} reportDeleted={false}
      notes={[]} structuredReport={noAbstract} onJumpToNote={vi.fn()} />);
    await click("新建笔记");
    expect((screen.getByLabelText("笔记位置") as HTMLSelectElement).value).toBe("/");
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "报告级记录" } });
    await click("保存笔记");
    expect(notesApi.upsertItem.mock.calls[0][0].target).toMatchObject({ reportId: "r1", sectionId: "/", anchor: "/" });
    const card = within(screen.getByRole("article", { name: "私有笔记" }));
    expect(card.getByText("报告级笔记 · 不关联具体章节")).toBeTruthy();
    expect(card.queryByRole("button", { name: "跳转原文" })).toBeNull();
  });

  it("keeps a valid section note jump and lets readers explicitly repair an old missing-section note", async () => {
    const noAbstract = model({ sections: [], methodology: "测试方法" });
    const current = note({ externalNoteId: "valid", target: { reportId: "r1", sectionId: "/methodology", anchor: "/methodology" },
      highlightText: "", noteMarkdown: "方法章节笔记" });
    const broken = note({ externalNoteId: "broken", target: { reportId: "r1", sectionId: "/abstract", anchor: "/abstract" },
      highlightText: "", noteMarkdown: "旧摘要笔记" });
    const notesApi = notesClient([current, broken]);
    const onJumpToNote = vi.fn();
    render(<WorkbenchNotesPanel notesApi={notesApi} reportId="r1" reportArchived={false} reportDeleted={false}
      notes={[current, broken]} structuredReport={noAbstract} onJumpToNote={onJumpToNote} />);
    const oldNote = screen.getByText("旧摘要笔记").closest("article")!;
    expect(within(oldNote).queryByRole("button", { name: "跳转原文" })).toBeNull();
    expect(within(oldNote).getByText("原章节在当前报告中不可定位。")).toBeTruthy();
    await click("跳转原文");
    expect(onJumpToNote).toHaveBeenCalledWith(current, "/methodology");
    await click("重新关联位置");
    expect((screen.getByLabelText("笔记位置") as HTMLSelectElement).value).toBe("/abstract");
    fireEvent.change(screen.getByLabelText("笔记位置"), { target: { value: "/" } });
    expect((screen.getByLabelText("笔记位置") as HTMLSelectElement).value).toBe("/");
    expect((screen.getByLabelText("自写笔记正文") as HTMLTextAreaElement).value).toBe("旧摘要笔记");
    await click("保存笔记");
    expect(notesApi.upsertItem.mock.calls[0][0]).toMatchObject({
      externalNoteId: "broken", version: 2, noteMarkdown: "旧摘要笔记", target: { sectionId: "/", anchor: "/" },
    });
  });
});

describe("expiry, deletion, auth loss and late-response redaction", () => {
  it("naturally expires at the exact deadline, hides extracts and retains editable authored notes", async () => {
    vi.useFakeTimers(); vi.setSystemTime(NOW);
    const notesApi = notesClient([note()]); const selectedJob = job({ userReadableUntil: new Date(NOW + 1000).toISOString() });
    const view = render(display({ enabled: true, notesApi }, selectedJob)); await settle(); await click("阅读与笔记");
    expect(view.container.querySelector("mark")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(view.container.querySelector("mark")).toBeNull(); expect(screen.queryByRole("article", { name: "结构化报告" })).toBeNull();
    await click(/笔记/, "tab"); expect(screen.getByText("原文已归档")).toBeTruthy(); expect(screen.getByText("我的私有想法")).toBeTruthy(); expect(view.container.querySelector("blockquote")).toBeNull();
    await click("编辑"); fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "归档后的自写想法" } }); await click("保存笔记");
    expect(notesApi.upsertItem.mock.calls[0][0]).toMatchObject({ highlightText: "", noteMarkdown: "归档后的自写想法", target: { anchor: "/sections/0" } });
    await click("正文", "tab"); expect(screen.queryByTitle("当前报告预览")).toBeNull(); expect(requests("json")).toHaveLength(1);
  });
  it.each(["deadline", "reportExpired"] as const)("never loads original content for already archived reports (%s)", async mode => {
    const notesApi = notesClient([note()]); const selectedJob = job(mode === "deadline" ? { userReadableUntil: new Date(NOW - 1).toISOString() } : { reportExpired: true });
    const view = render(display({ enabled: true, notesApi }, selectedJob)); await settle();
    expect(screen.getByText("这份报告已超过 30 天，原文不再在线提供；摘要和你的笔记仍保留")).toBeTruthy(); await click("要点", "tab");
    expect(reportRead).not.toHaveBeenCalled(); await click(/笔记/, "tab"); expect(screen.getByText("我的私有想法")).toBeTruthy(); expect(view.container.querySelector("blockquote")).toBeNull();
  });
  it.each(["json", "html", "notes"] as const)("honors 410 report_archived from %s across the whole panel", async origin => {
    const notesApi = notesClient([note()]);
    if (origin !== "notes") reportRead.mockImplementation(async (_s, _j, format) => { if (format === origin) throw new WorkbenchError("archived", "report_archived", 410); return blob(fixture); });
    const view = render(display({ enabled: true, notesApi })); await settle();
    if (origin === "json") await click("阅读与笔记");
    if (origin === "notes") { await click(/笔记/, "tab"); await click("编辑"); notesApi.upsertItem.mockRejectedValueOnce(new AgentApiError("archived", "report_archived", 410)); await click("保存笔记"); }
    await click(/笔记/, "tab"); expect(screen.getByText("原文已归档")).toBeTruthy(); expect(view.container.querySelector("blockquote")).toBeNull();
    expect(screen.getByText("我的私有想法")).toBeTruthy();
    await click("正文", "tab"); expect(screen.queryByTitle("当前报告预览")).toBeNull(); expect((screen.getByRole("button", { name: "阅读与笔记" }) as HTMLButtonElement).disabled).toBe(true);
  });
  it("aborts JSON and pending note writes at natural expiry and ignores late successes", async () => {
    vi.useFakeTimers(); const pending = deferred<PrivateNoteWriteReceipt>(); const notesApi = notesClient([note()]); notesApi.upsertItem.mockReturnValue(pending.promise);
    const view = render(display({ enabled: true, notesApi }, job({ userReadableUntil: new Date(NOW + 100).toISOString() })));
    await settle(); await click("阅读与笔记"); selectInReader(view.container); await click("仅高亮"); const [event, options] = notesApi.upsertItem.mock.calls[0];
    await act(async () => { await vi.advanceTimersByTimeAsync(100); }); expect(options.signal?.aborted).toBe(true);
    await act(async () => pending.resolve(receipt(event))); await click(/笔记/, "tab"); expect(view.container.querySelector("blockquote")).toBeNull();
    expect(screen.getAllByRole("article", { name: "私有笔记" })).toHaveLength(1);
  });
  it.each(["source_deleted", "report_deleted"])("clears report and notes on server 410 %s", async code => {
    const notesApi = notesClient([note()]); const view = render(display({ enabled: true, notesApi })); await settle(); await click("阅读与笔记");
    await click(/笔记/, "tab"); notesApi.listItems.mockRejectedValueOnce(new AgentApiError("deleted", code, 410)); await click("刷新最新笔记");
    expect(screen.queryByText("我的私有想法")).toBeNull(); expect(screen.queryByRole("button", { name: "新建笔记" })).toBeNull();
    await click("正文", "tab"); expect(view.container.querySelector("mark, iframe")).toBeNull(); expect(screen.getByText("报告已删除，内容不可再读。")).toBeTruthy();
  });
  it.each(["prop", "pending", "complete"] as const)("aborts notes and JSON, clears private state and blocks writes on deletion (%s)", async mode => {
    const pending = deferred<Blob>(), pendingNotes = deferred<Awaited<ReturnType<NotesClientLike["listItems"]>>>();
    const notesApi = notesClient(); notesApi.listItems.mockReturnValue(pendingNotes.promise);
    reportRead.mockImplementation(async (_s, _j, format) => format === "json" ? pending.promise : blob("html"));
    const agent = { enabled: true, notesApi }; const view = render(display(agent)); await settle(); await click("阅读与笔记");
    const jsonSignal = requests("json")[0][3]!, notesSignal = notesApi.listItems.mock.calls[0][1]!;
    view.rerender(display(agent, job(mode === "prop" ? {} : { deleteState: mode }), mode === "prop")); await settle();
    expect(jsonSignal.aborted).toBe(true); expect(notesSignal.aborted).toBe(true);
    await act(async () => { pending.resolve(await blob()); pendingNotes.resolve({ items: [note()], hasMore: false, nextCursor: null }); });
    await click(/笔记/, "tab"); expect(screen.queryByText("我的私有想法")).toBeNull(); expect(screen.queryByRole("button", { name: "新建笔记" })).toBeNull();
  });
  it.each([401, 403])("wipes loaded report/notes and aborts requests on auth loss (%s)", async status => {
    const notesApi = notesClient([note()]), onAuthLost = vi.fn(); const view = render(display({ enabled: true, notesApi, onAuthLost }));
    await settle(); await click("阅读与笔记"); await click(/笔记/, "tab");
    notesApi.listItems.mockRejectedValueOnce(new AgentApiError("auth lost", "authz_stale", status)); await click("刷新最新笔记");
    expect(onAuthLost).toHaveBeenCalledTimes(1); expect(screen.queryByText("我的私有想法")).toBeNull(); expect(view.container.querySelector("mark, iframe")).toBeNull(); expect(screen.queryByRole("tablist")).toBeNull();
    expect(notesApi.listItems.mock.calls.at(-1)?.[1]?.aborted).toBe(true);
  });
  it("aborts the notes load and clears memory when JSON returns 401 authz_stale", async () => {
    const notesApi = notesClient(), onAuthLost = vi.fn(); notesApi.listItems.mockReturnValue(new Promise(() => {}));
    reportRead.mockImplementation(async (_s, _j, format) => { if (format === "json") throw new WorkbenchError("auth", "authz_stale", 401); return blob("html"); });
    render(display({ enabled: true, notesApi, onAuthLost })); await settle(); await click("阅读与笔记");
    expect(onAuthLost).toHaveBeenCalledTimes(1); expect(notesApi.listItems.mock.calls[0][1]?.aborted).toBe(true); expect(screen.queryByRole("tablist")).toBeNull();
  });
});

describe("section and selection callbacks", () => {
  it("jumps a note without an excerpt to its section when a legacy selection anchor no longer exists", async () => {
    const scrollIntoView = vi.fn();
    const previous = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "scrollIntoView");
    Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { configurable: true, value: scrollIntoView });
    try {
      const current = note({ highlightText: "", noteMarkdown: "保留章节笔记",
        target: { reportId: "r1", reportVersion: "v1", sectionId: "/sections/0",
          anchor: encodeReportSelectionAnchor("/sections/0/paragraphs/99/text", selection().selectors) } });
      const notesApi = notesClient([current]);
      const view = render(display({ enabled: true, defaultStructured: true, notesApi }));
      await settle(); await click(/笔记/, "tab");
      scrollIntoView.mockClear(); await click("跳转原文");
      expect(screen.getByRole("tab", { name: "正文" }).getAttribute("aria-selected")).toBe("true");
      expect(scrollIntoView).toHaveBeenCalledWith({ block: "start" });
      expect(scrollIntoView.mock.instances.at(-1)).toBe(view.container.querySelector('[data-section-pointer="/sections/0"]'));
      expect(notesApi.upsertItem).not.toHaveBeenCalled();
    } finally {
      if (previous) Object.defineProperty(HTMLElement.prototype, "scrollIntoView", previous);
      else Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
    }
  });
  it("emits deterministic reference drafts, jumps to structured DOM and filters section notes without paid calls", async () => {
    const onSelectSection = vi.fn(), onAskAgentAboutSection = vi.fn(), onDeriveSubResearch = vi.fn(), notesApi = notesClient([note()]);
    const fetcher = vi.fn(); vi.stubGlobal("fetch", fetcher);
    const agent = { enabled: true, projectId: "project-1", notesApi, onSelectSection, onAskAgentAboutSection, onDeriveSubResearch };
    const view = render(display(agent, job({ days: 42, reportVersion: "catalog-revision-27" }))); await settle(); await click("要点", "tab");
    const toc = screen.getByRole("region", { name: "目录（TOC）" });
    const section = within(toc).getByRole("heading", { name: "证据章节" }).closest("li")!;
    fireEvent.click(within(section).getByRole("button", { name: "就这节提问" })); await settle();
    const chip = { id: "section:r1:/sections/0", kind: "section", label: "证据章节", reportId: "r1", reportVersion: "catalog-revision-27",
      jsonPointer: "/sections/0", sectionId: "/sections/0", sectionTitle: "证据章节", studyId: "s1" };
    expect(onAskAgentAboutSection.mock.calls[0][0]).toMatchObject({ reference: chip, promptDraft: expect.any(String) });
    const outlineResearch = within(section).getByRole<HTMLButtonElement>("button", { name: "基于此节再做深度研究" });
    fireEvent.click(outlineResearch); await settle();
    expect(outlineResearch.disabled).toBe(true);
    expect(onDeriveSubResearch).not.toHaveBeenCalled();
    expect(within(section).getByText(/暂不支持携带报告章节来源/)).toBeTruthy();
    expect(document.getElementById(outlineResearch.getAttribute("aria-describedby")!)?.textContent)
      .toContain("暂不支持携带报告章节来源");
    fireEvent.click(within(section).getByRole("button", { name: "关联笔记 (1)" })); await settle();
    expect(screen.getByText("/sections/0")).toBeTruthy(); expect(screen.getByText("我的私有想法")).toBeTruthy();
    await click("跳转原文"); expect(onSelectSection).toHaveBeenCalledWith(chip);
    expect(screen.getByRole("button", { name: "阅读与笔记" }).getAttribute("aria-pressed")).toBe("true");
    const bodyResearch = screen.getAllByRole<HTMLButtonElement>("button", { name: "基于此节再做深度研究" });
    const descriptions = bodyResearch.map(button => button.getAttribute("aria-describedby"));
    expect(new Set(descriptions).size).toBe(bodyResearch.length);
    for (const button of bodyResearch) {
      expect(button.disabled).toBe(true);
      expect(document.getElementById(button.getAttribute("aria-describedby")!)?.textContent)
        .toContain("暂不支持携带报告章节来源");
      fireEvent.click(button);
    }
    expect(onDeriveSubResearch).not.toHaveBeenCalled();
    selectInReader(view.container); await click("就这段提问"); expect(onAskAgentAboutSection.mock.calls.at(-1)?.[0]).toMatchObject({ reference: { ...chip, id: expect.any(String), jsonPointer: pointer, sectionId: pointer, anchor: selection().anchor }, quote: selection().exact });
    expect(onAskAgentAboutSection.mock.calls.at(-1)?.[0].promptDraft).not.toContain(selection().exact);
    expect(fetcher).not.toHaveBeenCalled(); expect(notesApi.upsertItem).not.toHaveBeenCalled();
    view.rerender(display({ ...agent, activeSectionId: "/abstract" }, job({ reportVersion: "catalog-revision-27" }))); await settle();
    expect(view.container.querySelector('[data-section-pointer="/abstract"]')?.getAttribute("data-active")).toBe("true");
  });
  it("uses the catalog revision for a floating selection and retains the JSON revision for its note", async () => {
    const openSelection = vi.fn(), onAskAgentAboutSection = vi.fn(), notesApi = notesClient();
    const view = render(<AgentSelectionProvider value={{ openSelection }}>{display(
      { enabled: true, defaultStructured: true, notesApi, onAskAgentAboutSection },
      job({ reportVersion: "catalog-revision-27" }),
    )}</AgentSelectionProvider>);
    await settle(); selectInReader(view.container); await click("就这段提问");
    expect(openSelection).toHaveBeenCalledWith({ id: expect.any(String), kind: "section", label: "证据章节",
      reportId: "r1", reportVersion: "catalog-revision-27", jsonPointer: pointer, sectionId: pointer,
      sectionTitle: "证据章节", studyId: "s1", anchor: selection().anchor }, selection().exact);
    expect(onAskAgentAboutSection).not.toHaveBeenCalled(); expect(notesApi.upsertItem).not.toHaveBeenCalled();
    selectInReader(view.container); await click("记笔记");
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "分别保留引用版本与笔记原文版本" } });
    await click("保存笔记");
    expect(notesApi.upsertItem).toHaveBeenCalledTimes(1);
    expect(notesApi.upsertItem.mock.calls[0][0]).toMatchObject({
      highlightText: selection().exact, noteMarkdown: "分别保留引用版本与笔记原文版本",
      target: { reportId: "r1", reportVersion: "v1", sectionId: "/sections/0", anchor: selection().anchor },
    });
  });
  it.each([7, 30, 90, 180, 365])("keeps unsupported section research disabled for report window %s", async days => {
    reportRead.mockImplementation(async () => blob({ sections: [{ title: "  " + "𠀀".repeat(160) + "\n\u0000", paragraphs: ["body"] }] }));
    const onDeriveSubResearch = vi.fn(); render(display({ enabled: true, onDeriveSubResearch }, job({ days })));
    await settle(); await click("阅读与笔记"); await click("基于此节再做深度研究");
    expect((screen.getByRole("button", { name: "基于此节再做深度研究" }) as HTMLButtonElement).disabled).toBe(true);
    expect(onDeriveSubResearch).not.toHaveBeenCalled();
  });
});

function memory(overrides: Partial<AgentMemoryItem> = {}): AgentMemoryItem {
  return { memoryId: "m1", sessionId: "session-1", body: "记忆正文 ONE", state: "committed", status: "confirmed", version: 1,
    consentVersion: null, sourceRefs: ["report:r1"], createdAt: new Date(NOW).toISOString(), updatedAt: new Date(NOW).toISOString(),
    deletedAt: null, memoryType: "conclusion", ...overrides };
}
function memoryClient(items = [memory()]) {
  const get = (id: string) => items.find(item => item.memoryId === id) ?? items[0];
  const retracted = async (id: string) => ({ ...get(id), body: "must be redacted", state: "retracted" as const, status: "retracted" as const });
  return {
    getMemory: vi.fn<NonNullable<MemoryClientLike["getMemory"]>>().mockImplementation(async id => get(id)),
    listMemories: vi.fn<MemoryClientLike["listMemories"]>().mockResolvedValue({ items, limit: 100, offset: 0, hasMore: false }),
    confirmMemory: vi.fn<MemoryClientLike["confirmMemory"]>().mockImplementation(async id => ({ ...get(id), state: "committed", status: "confirmed", version: 2 })),
    editMemory: vi.fn<MemoryClientLike["editMemory"]>().mockImplementation(async (id, input) => ({ ...get(id), body: input.body, version: input.version + 1, state: "committed", status: "confirmed" })),
    rejectMemory: vi.fn<MemoryClientLike["rejectMemory"]>().mockImplementation(retracted),
    undoMemory: vi.fn<MemoryClientLike["undoMemory"]>().mockImplementation(retracted),
    deleteMemory: vi.fn<MemoryClientLike["deleteMemory"]>().mockImplementation(retracted),
    setSessionMemoryMode: vi.fn<MemoryClientLike["setSessionMemoryMode"]>().mockImplementation(async (sessionId, input) => ({ sessionId, memoryMode: input.memoryMode, consentVersion: input.consentVersion ?? null })),
  };
}
function memoryDisplay(client: MemoryClientLike, props: Partial<Parameters<typeof WorkbenchMemoryPanel>[0]> = {}) {
  return <WorkbenchMemoryPanel open memoryApi={client} onClose={vi.fn()} sessionId="session-1" studyId="s1" memoryMode="confirm_first" {...props} />;
}

describe("silent memory drawer", () => {

  const evidence = { reportId: "r1", reportVersion: "report-v7", studyId: "s1", nodeId: "kb:abc123", readableUntil: DEADLINE };
  function finding() { return memory({ evidenceStatus: "source_supported", kind: "research_finding", version: 3, evidenceSources: [evidence] }); }
  it("shows separate report and memory versions and rechecks evidence before opening", async () => {
    const client = memoryClient([finding()]), onOpenEvidence = vi.fn();
    render(memoryDisplay(client, { onOpenEvidence })); await settle();
    expect(screen.getByText("报告版本 report-v7")).toBeTruthy();
    expect(screen.getByText("记忆版本 v3")).toBeTruthy();
    expect(screen.getByText("证据位置 kb:abc123")).toBeTruthy();
    await click("查看来源报告");
    expect(client.getMemory).toHaveBeenCalledWith("m1", expect.any(AbortSignal));
    expect(onOpenEvidence).toHaveBeenCalledWith(evidence);
  });
  it.each([404, 410, 401])("removes source details when fresh authorization fails with %s", async status => {
    const client = memoryClient([finding()]), onOpenEvidence = vi.fn();
    client.getMemory.mockRejectedValueOnce(new AgentApiError("unavailable", status === 401 ? "authz_stale" : "not_found", status));
    render(memoryDisplay(client, { onOpenEvidence })); await settle(); await click("查看来源报告");
    expect(onOpenEvidence).not.toHaveBeenCalled();
    expect(screen.queryByText("报告版本 report-v7")).toBeNull();
    expect(screen.queryByText("记忆正文 ONE")).toBeNull();
  });
  it.each(["version", "deleted", "manual", "expired"])("does not open changed or invalid evidence: %s", async change => {
    const client = memoryClient([finding()]), onOpenEvidence = vi.fn();
    client.getMemory.mockResolvedValueOnce(change === "deleted" ? { ...finding(), state: "retracted", status: "retracted" }
      : change === "manual" ? { ...finding(), evidenceStatus: "manual", evidenceSources: [] }
      : { ...finding(), evidenceSources: [{ ...evidence, ...(change === "version" ? { reportVersion: "report-v8" } : { readableUntil: new Date(NOW - 1).toISOString() }) }] });
    render(memoryDisplay(client, { onOpenEvidence })); await settle(); await click("查看来源报告");
    expect(onOpenEvidence).not.toHaveBeenCalled();
    expect(screen.queryByText("报告版本 report-v7")).toBeNull();
  });
  it("ignores a source authorization response after the drawer closes", async () => {
    const client = memoryClient([finding()]), onOpenEvidence = vi.fn(), pending = deferred<AgentMemoryItem>();
    client.getMemory.mockReturnValueOnce(pending.promise);
    const view = render(memoryDisplay(client, { onOpenEvidence })); await settle(); await click("查看来源报告");
    view.rerender(memoryDisplay(client, { onOpenEvidence, open: false }));
    await act(async () => pending.resolve(finding()));
    expect(onOpenEvidence).not.toHaveBeenCalled();
    expect(client.getMemory.mock.calls[0][1]?.aborted).toBe(true);
  });
  it("clears evidence coordinates from permanent deletion receipts", async () => {
    const client = memoryClient([finding()]), onMemoryChanged = vi.fn();
    render(memoryDisplay(client, { onMemoryChanged, onOpenEvidence: vi.fn() })); await settle(); await click("删除");
    expect(onMemoryChanged).toHaveBeenCalledWith(expect.objectContaining({ evidenceSources: [], sourceRefs: [], body: "" }), "delete");
    expect(screen.queryByText("报告版本 report-v7")).toBeNull();
  });

  it("searches and filters saved memories on the server", async () => {
    const client = memoryClient(); render(memoryDisplay(client)); await settle();
    fireEvent.change(screen.getByLabelText("搜索记忆"), { target: { value: "实验" } }); await settle();
    fireEvent.change(screen.getByLabelText("类型"), { target: { value: "conclusion" } }); await settle();
    expect(client.listMemories).toHaveBeenLastCalledWith(expect.objectContaining({ q: "实验", kind: "research_finding", status: "committed" }), expect.any(AbortSignal));
  });
  it("edits saved memories with a version and replaces a superseded identity", async () => {
    const client = memoryClient(); client.editMemory.mockResolvedValue(memory({ memoryId: "m-new", body: "手动修改", version: 2, manualLock: true }));
    render(memoryDisplay(client)); await settle(); await click("编辑正文"); fireEvent.change(screen.getByLabelText("记忆正文"), { target: { value: "手动修改" } }); await click("保存修改");
    expect(client.editMemory).toHaveBeenCalledWith("m1", { body: "手动修改", version: 1 }, expect.any(AbortSignal));
    expect(screen.getByText("手动修改")).toBeTruthy(); expect(screen.queryByText("记忆正文 ONE")).toBeNull();
    await click("刷新记忆"); expect(screen.queryByText("记忆正文 ONE")).toBeNull();
  });
  it("reloads the latest version after an edit conflict", async () => {
    const client = memoryClient(); render(memoryDisplay(client)); await settle(); await click("编辑正文");
    client.editMemory.mockRejectedValueOnce(new AgentApiError("conflict", "version_conflict", 409));
    client.listMemories.mockResolvedValueOnce({ items: [memory({ version: 3, body: "新版" })], limit: 100, offset: 0, hasMore: false });
    await click("保存修改"); expect(screen.getByText("新版")).toBeTruthy(); expect(screen.queryByLabelText("记忆正文")).toBeNull();
  });
  it.each(["researcher", "viewer"] as const)("permanently deletes for %s and redacts receipts", async memberRole => {
    const client = memoryClient(), onMemoryChanged = vi.fn(); render(memoryDisplay(client, { memberRole, onMemoryChanged })); await settle();
    if (memberRole === "viewer") expect(screen.queryByRole("button", { name: "编辑正文" })).toBeNull();
    await click("删除"); expect(client.deleteMemory).toHaveBeenCalledWith("m1", expect.any(AbortSignal));
    expect(screen.queryByText("记忆正文 ONE")).toBeNull(); expect(screen.queryByText("must be redacted")).toBeNull();
    expect(onMemoryChanged).toHaveBeenCalledWith(expect.objectContaining({ body: "", sourceRefs: [] }), "delete");
  });
  it("closing aborts the request and ignores late responses", async () => {
    const pending = deferred<Awaited<ReturnType<MemoryClientLike["listMemories"]>>>(), client = memoryClient(); client.listMemories.mockReturnValueOnce(pending.promise);
    const view = render(memoryDisplay(client)); await settle(); const signal = client.listMemories.mock.calls[0][1]!;
    view.rerender(memoryDisplay(client, { open: false })); expect(signal.aborted).toBe(true);
    await act(async () => pending.resolve({ items: [memory({ body: "late secret" })], limit: 100, offset: 0, hasMore: false }));
    view.rerender(memoryDisplay(client)); await settle(); expect(screen.queryByText("late secret")).toBeNull(); expect(screen.getByText("记忆正文 ONE")).toBeTruthy();
  });
  it.each(["list", "edit", "delete"] as const)("auth loss during %s clears private state", async origin => {
    const client = memoryClient(), onAuthLost = vi.fn(); render(memoryDisplay(client, { onAuthLost })); await settle();
    const failure = new AgentApiError("expired", "authz_stale", 401);
    if (origin === "list") { client.listMemories.mockRejectedValueOnce(failure); await click("刷新记忆"); }
    if (origin === "edit") { client.editMemory.mockRejectedValueOnce(failure); await click("编辑正文"); await click("保存修改"); }
    if (origin === "delete") { client.deleteMemory.mockRejectedValueOnce(failure); await click("删除"); }
    expect(onAuthLost).toHaveBeenCalledOnce(); expect(screen.queryByText("记忆正文 ONE")).toBeNull(); expect(screen.getByText("访问已停止，当前记忆列表已清空。")).toBeTruthy();
  });
});

describe("inline memory proposals", () => {
  it("confirms a proposal, undoes it, and hides its body and edit controls", async () => {
    const onConfirm = vi.fn().mockResolvedValue(memory({ state: "committed", status: "confirmed" })), onUndo = vi.fn().mockResolvedValue(memory({ state: "retracted", status: "retracted" }));
    render(<WorkbenchMemoryProposal memoryId="m1" body="记忆正文 ONE" state="proposed" memoryType="hypothesis" onConfirm={onConfirm} onUndo={onUndo} />);
    expect(screen.getByText(/尚未证实/)).toBeTruthy(); await click("确认"); expect(onConfirm).toHaveBeenCalledWith("m1");
    await click("一键撤销"); expect(onUndo).toHaveBeenCalledWith("m1"); expect(screen.queryByText("记忆正文 ONE")).toBeNull(); expect(screen.getByText("已撤销并清除索引")).toBeTruthy();
  });
  it("passes edited body and exact version for edit-and-confirm without auto-confirming", async () => {
    const onEditAndConfirm = vi.fn(); render(<WorkbenchMemoryProposal memoryId="m1" body="待修改" state="proposed" version={7} onEditAndConfirm={onEditAndConfirm} />);
    expect(onEditAndConfirm).not.toHaveBeenCalled(); await click("修改后确认"); fireEvent.change(screen.getByLabelText("修改记忆正文"), { target: { value: " 手动修订 " } });
    await click("确认修改"); expect(onEditAndConfirm).toHaveBeenCalledWith("m1", "手动修订", 7); expect(screen.getByText("手动修订")).toBeTruthy();
  });
  it("viewer may reject or undo, and retracted bodies are always hidden", async () => {
    const onReject = vi.fn(), onUndo = vi.fn(); const view = render(<WorkbenchMemoryProposal memoryId="m1" body="viewer secret" state="proposed" memberRole="viewer" onReject={onReject} />);
    expect(screen.queryByRole("button", { name: "确认" })).toBeNull(); expect(screen.queryByRole("button", { name: "修改后确认" })).toBeNull(); await click("拒绝"); expect(onReject).toHaveBeenCalledWith("m1");
    expect(screen.queryByText("viewer secret")).toBeNull();
    view.rerender(<WorkbenchMemoryProposal memoryId="m2" body="auto secret" state="committed" autoCommitted memberRole="viewer" onUndo={onUndo} />);
    expect(screen.getByText("已自动写入（可一键撤销）")).toBeTruthy(); await click("一键撤销"); expect(onUndo).toHaveBeenCalledWith("m2");
    view.rerender(<WorkbenchMemoryProposal memoryId="m3" body="retracted secret" state="retracted" />); expect(screen.queryByText("retracted secret")).toBeNull();
  });
});

describe("request races and recovery regressions", () => {
  it("aborts a pending JSON response at expiry and never restores it", async () => {
    vi.useFakeTimers(); const pending = deferred<Blob>();
    reportRead.mockImplementation(async (_s, _j, format) => format === "json" ? pending.promise : blob("HTML"));
    render(display({ enabled: true }, job({ userReadableUntil: new Date(NOW + 10).toISOString() }))); await settle(); await click("阅读与笔记");
    const signal = requests("json")[0][3]!; await act(async () => { await vi.advanceTimersByTimeAsync(10); }); expect(signal.aborted).toBe(true);
    await act(async () => pending.resolve(await blob())); expect(screen.queryByText(TEXT)).toBeNull(); await click("要点", "tab"); expect(requests("json")).toHaveLength(1);
  });
  it("switching reports wipes already parsed content and notes without fetching the next JSON", async () => {
    const notesApi = notesClient([note()]), agent = { enabled: true, notesApi }, view = render(display(agent)); await settle(); await click("阅读与笔记");
    expect(view.container.querySelector("mark")).toBeTruthy(); view.rerender(display(agent, job({ id: "j2", reportId: "r2", query: "新报告" }))); await settle();
    expect(screen.queryByText(TEXT)).toBeNull(); expect(screen.getByRole("tab", { name: /笔记/ }).textContent).toBe("笔记0"); expect(requests("json")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "查看原版" }).getAttribute("aria-pressed")).toBe("true");
  });
  it("aborts pending notes writes on report switch and ignores late receipts", async () => {
    const pending = deferred<PrivateNoteWriteReceipt>(), notesApi = notesClient([note()]); notesApi.upsertItem.mockReturnValueOnce(pending.promise);
    const onNotesChanged = vi.fn(), agent = { enabled: true, notesApi, onNotesChanged }, view = render(display(agent)); await settle();
    await click(/笔记/, "tab"); await click("编辑"); await click("保存笔记");
    const [event, options] = notesApi.upsertItem.mock.calls[0]; view.rerender(display(agent, job({ reportId: "r2" }))); await settle();
    expect(options.signal?.aborted).toBe(true); await act(async () => pending.resolve(receipt(event)));
    expect(onNotesChanged).not.toHaveBeenCalled(); expect(screen.queryByText("我的私有想法")).toBeNull();
  });
  it("loads structure to validate note locations and reuses it when jumping", async () => {
    const notesApi = notesClient([note()]); render(display({ enabled: true, notesApi })); await settle(); await click(/笔记/, "tab");
    expect(requests("json")).toHaveLength(1); await click("跳转原文"); expect(requests("json")).toHaveLength(1);
    expect(screen.getByRole("article", { name: "结构化报告" })).toBeTruthy();
  });
  it.each(["missing_json", "offline"] as const)("does not fetch JSON when %s", async reason => {
    const selectedJob = reason === "missing_json" ? job({ report: { html: "report.html" } }) : job();
    render(<WorkbenchReportPanel api={api} available={reason !== "offline"} job={selectedJob} context="测试" onClose={vi.fn()} agent={{ enabled: true }} />); await settle();
    expect((screen.getByRole("button", { name: "阅读与笔记" }) as HTMLButtonElement).disabled).toBe(true);
    await click("要点", "tab"); expect(requests("json")).toHaveLength(0);
  });
  it("retries a notes list error explicitly and maintains one shared list", async () => {
    const notesApi = notesClient([note()]); notesApi.listItems.mockRejectedValueOnce(new AgentApiError("error", "unavailable", 503));
    render(display({ enabled: true, notesApi })); await settle(); await click(/笔记/, "tab"); expect(notesApi.listItems).toHaveBeenCalledTimes(1);
    await click("重试加载笔记"); expect(screen.getByText("我的私有想法")).toBeTruthy(); expect(notesApi.listItems).toHaveBeenCalledTimes(2);
  });
  it.each(["version_conflict", "report_archived", "source_deleted"] as const)("handles quick-highlight receipt %s as an error, never as success", async status => {
    const notesApi = notesClient(), onNotesChanged = vi.fn(); notesApi.upsertItem.mockImplementationOnce(async event => receipt(event, status));
    const view = render(display({ enabled: true, notesApi, onNotesChanged })); await settle(); await click("阅读与笔记"); selectInReader(view.container); await click("仅高亮");
    expect(onNotesChanged).not.toHaveBeenCalled(); expect(view.container.querySelector("mark")).toBeNull();
    if (status === "version_conflict") expect(screen.getByText(/笔记版本冲突/)).toBeTruthy();
    else { await click(/笔记/, "tab"); expect(screen.getByText(status === "report_archived" ? "原文已归档" : "报告已永久删除，无法继续读取或写入笔记。")).toBeTruthy(); }
  });
  it("does not derive an unbound draft for an absent window or a one-code-point title", async () => {
    reportRead.mockImplementation(async () => blob({ sections: [{ title: "🚀", paragraphs: ["内容"] }] })); const onDeriveSubResearch = vi.fn();
    render(display({ enabled: true, onDeriveSubResearch }, job({ days: undefined }))); await settle(); await click("阅读与笔记"); await click("基于此节再做深度研究");
    expect((screen.getByRole("button", { name: "基于此节再做深度研究" }) as HTMLButtonElement).disabled).toBe(true);
    expect(onDeriveSubResearch).not.toHaveBeenCalled();
  });
});

describe("verifier 1: identity boundaries and body-decoding cancellation", () => {
  it("settles an aborted Blob text race without waiting for the body promise", async () => {
    const body = deferred<string>(), controller = new AbortController();
    const outcome = raceAbort(body.promise, controller.signal).then(() => "resolved", error => error.name);
    controller.abort();
    expect(await outcome).toBe("AbortError");
    // A later rejection is consumed as well, with no unhandled promise rejection.
    body.reject(new Error("late body failure")); await settle();
  });

  it.each(["api", "notesApi", "epoch", "owner", "csrf"] as const)("%s rotation wipes cached reader/notes/editor state and aborts writes", async change => {
    let epoch = 0, owner = "owner-one", csrf = "csrf-one";
    vi.spyOn(api, "currentAuthEpoch").mockImplementation(() => epoch);
    vi.spyOn(api, "getSessionOwner").mockImplementation(() => owner);
    vi.spyOn(api, "getCsrfToken").mockImplementation(() => csrf);
    let notesApi = notesClient([note()]);
    const oldNotesApi = notesApi, pending = deferred<PrivateNoteWriteReceipt>(), onNotesChanged = vi.fn();
    const view = render(display({ enabled: true, notesApi, onNotesChanged }));
    await settle(); await click("阅读与笔记");
    expect(view.container.querySelector("mark")).not.toBeNull();
    selectInReader(view.container); await click("记笔记");
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "OLD PRIVATE DRAFT" } });
    notesApi.upsertItem.mockReturnValueOnce(pending.promise); await click("保存笔记");
    const [event, options] = notesApi.upsertItem.mock.calls[0];
    if (change === "api") {
      api = new WorkbenchApi(); reportRead = vi.spyOn(api, "report").mockImplementation(async (_s, _j, format) => blob(format === "html" ? "HTML" : { title: "NEW REPORT", sections: [{ paragraphs: ["NEW TEXT"] }] }));
    } else if (change === "notesApi") notesApi = notesClient();
    else if (change === "epoch") epoch++;
    else if (change === "owner") owner = "owner-two";
    else csrf = "csrf-two";
    notesApi.listItems.mockResolvedValue({ items: [note({ noteMarkdown: "NEW PRIVATE NOTE", highlightText: "" })], hasMore: false, nextCursor: null });
    view.rerender(display({ enabled: true, notesApi, onNotesChanged }));
    expect(options.signal?.aborted).toBe(true);
    expect(screen.queryByLabelText("自写笔记正文")).toBeNull();
    expect(view.container.textContent).not.toContain("OLD PRIVATE DRAFT");
    expect(view.container.textContent).not.toContain("我的私有想法");
    expect(view.container.textContent).not.toContain(TEXT);
    expect(screen.getByRole("tab", { name: /笔记/ }).textContent).toBe("笔记0");
    await act(async () => pending.resolve(receipt(event))); await settle();
    expect(onNotesChanged).not.toHaveBeenCalled();
    await click(/笔记/, "tab"); expect(screen.getByText("NEW PRIVATE NOTE")).toBeTruthy();
    expect(notesApi.listItems).toHaveBeenCalledTimes(notesApi === oldNotesApi ? 2 : 1);
    await click("正文", "tab"); await click("阅读与笔记");
    expect(requests("json")).toHaveLength(change === "api" ? 1 : 2);
  });

  it.each(["api", "notesApi", "epoch", "owner", "csrf"] as const)("%s rotation aborts a pending blob.text and notes list before parsing", async change => {
    let epoch = 0, owner = "one", csrf = "one";
    vi.spyOn(api, "currentAuthEpoch").mockImplementation(() => epoch);
    vi.spyOn(api, "getSessionOwner").mockImplementation(() => owner);
    vi.spyOn(api, "getCsrfToken").mockImplementation(() => csrf);
    const text = deferred<string>(), textCall = vi.fn(() => text.promise);
    const list = deferred<Awaited<ReturnType<NotesClientLike["listItems"]>>>();
    let notesApi = notesClient(); notesApi.listItems.mockReturnValueOnce(list.promise);
    reportRead.mockImplementation(async (_s, _j, format) => format === "json" ? { text: textCall } as unknown as Blob : blob("HTML"));
    const parse = vi.spyOn(reportModel, "parseStructuredReportJsonText");
    const view = render(display({ enabled: true, notesApi })); await settle(); await click("阅读与笔记");
    expect(textCall).toHaveBeenCalledOnce();
    const jsonSignal = requests("json")[0][3]!, notesSignal = notesApi.listItems.mock.calls[0][1]!;
    if (change === "api") { api = new WorkbenchApi(); vi.spyOn(api, "report").mockImplementation(async () => blob("HTML")); }
    else if (change === "notesApi") notesApi = notesClient();
    else if (change === "epoch") epoch++;
    else if (change === "owner") owner = "two";
    else csrf = "two";
    view.rerender(display({ enabled: true, notesApi }));
    expect(jsonSignal.aborted).toBe(true); expect(notesSignal.aborted).toBe(true);
    await settle(); expect(screen.getByTitle("当前报告预览")).toBeTruthy();
    await act(async () => { text.resolve(JSON.stringify(fixture)); list.resolve({ items: [note()], hasMore: false, nextCursor: null }); });
    expect(parse).not.toHaveBeenCalled(); expect(screen.queryByText(TEXT)).toBeNull();
    expect(screen.getByRole("tab", { name: /笔记/ }).textContent).toBe("笔记0");
  });

  it("checks live auth again after body decoding even without a parent render", async () => {
    let epoch = 0; vi.spyOn(api, "currentAuthEpoch").mockImplementation(() => epoch);
    const text = deferred<string>();
    reportRead.mockImplementation(async (_s, _j, format) => format === "json" ? { text: () => text.promise } as Blob : blob("HTML"));
    const parse = vi.spyOn(reportModel, "parseStructuredReportJsonText");
    render(display({ enabled: true })); await settle(); await click("阅读与笔记");
    epoch++; await act(async () => text.resolve(JSON.stringify(fixture)));
    expect(parse).not.toHaveBeenCalled(); expect(screen.queryByText(TEXT)).toBeNull();
  });
  it.each([true, false])("checks auth after a pending report response (parent rerenders=%s)", async rerender => {
    let epoch = 0; vi.spyOn(api, "currentAuthEpoch").mockImplementation(() => epoch);
    const pending = deferred<Blob>(), text = vi.fn().mockResolvedValue(JSON.stringify(fixture));
    reportRead.mockImplementation(async (_s, _j, format) => format === "json" ? pending.promise : blob("HTML"));
    const view = render(display({ enabled: true })); await settle(); await click("阅读与笔记");
    const signal = requests("json")[0][3]!;
    epoch++; if (rerender) { view.rerender(display({ enabled: true })); expect(signal.aborted).toBe(true); }
    await act(async () => pending.resolve({ text } as unknown as Blob));
    expect(text).not.toHaveBeenCalled(); expect(screen.queryByText(TEXT)).toBeNull();
  });

  it("a replacement notes client clears a previous list error and fetches afresh", async () => {
    const first = notesClient(); first.listItems.mockRejectedValue(new Error("offline"));
    const view = render(display({ enabled: true, notesApi: first, activeTab: "notes" })); await settle();
    expect(screen.getByText("笔记加载失败，请重试。")).toBeTruthy();
    const next = notesClient([note()]); view.rerender(display({ enabled: true, notesApi: next, activeTab: "notes" })); await settle();
    expect(screen.queryByText("笔记加载失败，请重试。")).toBeNull(); expect(next.listItems).toHaveBeenCalledOnce();
    expect(screen.getByText("我的私有想法")).toBeTruthy();
  });

  it.each(["epoch", "owner", "csrf"] as const)("the real memory SDK invalidates cached state when its provider's %s changes", async change => {
    let epoch = 0, owner = "one", csrf = "one";
    vi.spyOn(api, "currentAuthEpoch").mockImplementation(() => epoch); vi.spyOn(api, "getSessionOwner").mockImplementation(() => owner);
    vi.spyOn(api, "getCsrfToken").mockImplementation(() => csrf);
    const pending = deferred<Response>();
    const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({ items: [memory()], limit: 100, offset: 0, hasMore: false }))
      .mockReturnValueOnce(pending.promise).mockResolvedValue(Response.json({ items: [memory({ body: "NEW IDENTITY MEMORY" })], limit: 100, offset: 0, hasMore: false }));
    const client = new WorkbenchMemoryApi(api, { fetchImpl: fetcher });
    const view = render(memoryDisplay(client)); await settle(); await click("编辑正文"); await click("保存修改");
    const signal = fetcher.mock.calls[1][1]!.signal!;
    if (change === "epoch") epoch++; else if (change === "owner") owner = "two"; else csrf = "two";
    view.rerender(memoryDisplay(client)); expect(signal.aborted).toBe(true); expect(screen.queryByText("记忆正文 ONE")).toBeNull(); expect(screen.queryByLabelText("记忆正文")).toBeNull();
    await act(async () => pending.resolve(Response.json(memory({ body: "LATE OLD MEMORY" })))); await settle();
    expect(screen.queryByText("LATE OLD MEMORY")).toBeNull(); expect(screen.getByText("NEW IDENTITY MEMORY")).toBeTruthy(); expect(fetcher).toHaveBeenCalledTimes(3);
  });

  it("honors an optional public memory auth epoch and drops late list pages", async () => {
    let epoch = 0; const client = Object.assign(memoryClient(), { currentAuthEpoch: () => epoch });
    const pending = deferred<Awaited<ReturnType<MemoryClientLike["listMemories"]>>>(); client.listMemories.mockReturnValueOnce(pending.promise);
    const view = render(memoryDisplay(client)); await settle(); const signal = client.listMemories.mock.calls[0][1]!;
    epoch++; view.rerender(memoryDisplay(client)); expect(signal.aborted).toBe(true);
    await act(async () => pending.resolve({ items: [memory({ body: "OLD EPOCH" })], limit: 100, offset: 0, hasMore: false }));
    expect(screen.queryByText("OLD EPOCH")).toBeNull(); expect(screen.getByText("记忆正文 ONE")).toBeTruthy(); expect(client.listMemories).toHaveBeenCalledTimes(2);
  });

});

const unavailableErrors = [[409, "state_conflict"], [410, "report_archived"], [410, "source_deleted"], [404, "not_found"]] as const;
describe("verifier 2: source/state failures scrub memory before reconciliation", () => {
  it.each(unavailableErrors.flatMap(([status, code]) => ([false, true] as const).map(refreshFails => ({ status, code, refreshFails }))))(
    "$status $code scrubs the drawer before refresh (refreshFails=$refreshFails)", async ({ status, code, refreshFails }) => {
      const client = memoryClient(), reconciliation = deferred<Awaited<ReturnType<MemoryClientLike["listMemories"]>>>();
      render(memoryDisplay(client)); await settle(); await click("编辑正文");
      client.editMemory.mockRejectedValueOnce(new AgentApiError("PRIVATE SERVER DETAIL", code, status));
      client.listMemories.mockReturnValueOnce(reconciliation.promise);
      await click("保存修改");
      expect(client.listMemories).toHaveBeenCalledTimes(2);
      expect(screen.queryByLabelText("记忆正文")).toBeNull(); expect(screen.queryByText("记忆正文 ONE")).toBeNull();
      expect(screen.queryByText("report:r1")).toBeNull(); expect(screen.queryByText("PRIVATE SERVER DETAIL")).toBeNull();
      expect(screen.getByText(/记忆来源已过期或删除/)).toBeTruthy();
      await act(async () => {
        if (refreshFails) reconciliation.reject(new AgentApiError("unavailable", "unavailable", 503));
        else reconciliation.resolve({ items: [memory({ memoryId: "m2", body: "AUTHORITATIVE MEMORY", sourceRefs: [] })], limit: 100, offset: 0, hasMore: false });
      });
      expect(screen.queryByText("记忆正文 ONE")).toBeNull(); expect(screen.queryByText("report:r1")).toBeNull();
      expect(screen.queryByLabelText("记忆正文")).toBeNull(); expect(screen.getByText(/记忆来源已过期或删除/)).toBeTruthy();
      expect(screen.queryByText("AUTHORITATIVE MEMORY") !== null).toBe(!refreshFails);
    });

  it.each(["report_archived", "source_deleted"] as const)("a list 410 %s clears all cached bodies, sources and editor", async code => {
    const client = memoryClient([memory(), memory({ memoryId: "m2", body: "SECOND PRIVATE MEMORY", sourceRefs: ["private-second-source"] })]);
    render(memoryDisplay(client)); await settle(); fireEvent.click(screen.getAllByRole("button", { name: "编辑正文" })[0]);
    client.listMemories.mockRejectedValueOnce(new AgentApiError("private detail", code, 410)); await click("刷新记忆");
    expect(screen.queryByLabelText("记忆正文")).toBeNull(); expect(screen.queryAllByRole("article", { name: "个人私有记忆" })).toHaveLength(0);
    for (const text of ["记忆正文 ONE", "SECOND PRIVATE MEMORY", "report:r1", "private-second-source", "private detail"]) expect(screen.queryByText(text)).toBeNull();
    expect(screen.getByText(/记忆来源已过期或删除/)).toBeTruthy();
  });

  it.each(unavailableErrors.flatMap(([status, code]) => (["confirm", "edit"] as const).map(action => ({ status, code, action }))))(
    "inline $action redacts $status $code and cannot be reopened by stale props", async ({ status, code, action }) => {
      const failure = vi.fn().mockRejectedValue(new AgentApiError("PRIVATE ERROR DETAIL", code, status));
      const props = { memoryId: "m1", body: "PRIVATE PROPOSAL", sourceRefs: ["private-source-ref"], state: "proposed" as const, version: 1, onConfirm: failure, onEditAndConfirm: failure };
      const view = render(<WorkbenchMemoryProposal {...props} />);
      await click("修改后确认");
      await click(action === "confirm" ? "确认" : "确认修改");
      expect(screen.queryByLabelText("修改记忆正文")).toBeNull();
      for (const text of [props.body, props.sourceRefs[0], "PRIVATE ERROR DETAIL"]) expect(view.container.textContent).not.toContain(text);
      expect(screen.getByText("此条记忆已不可用")).toBeTruthy();
      expect(screen.queryByRole("button", { name: "确认" })).toBeNull(); expect(screen.queryByRole("button", { name: "修改后确认" })).toBeNull();
      view.rerender(<WorkbenchMemoryProposal {...props} body="STALE REFRESHED PROPOSAL" version={2} />);
      expect(view.container.textContent).not.toContain("STALE REFRESHED PROPOSAL"); expect(view.container.textContent).not.toContain(props.sourceRefs[0]);
    });
});

describe("verifier 3: controlled outline carryover never authorizes the next JSON", () => {
  it.each([true, false].flatMap(honors => (["outline", "structured"] as const).map(entry => ({ honors, entry }))))(
    "opens j2 as HTML only (parent honors=$honors, explicit entry=$entry)", async ({ honors, entry }) => {
      const onTabChange = vi.fn();
      function Controlled({ selectedJob }: { selectedJob: Job }) {
        const [activeTab, setActiveTab] = useState<"original" | "outline" | "notes">("outline");
        return display({ enabled: true, activeTab, onTabChange: next => { onTabChange(next); if (honors) setActiveTab(next); } }, selectedJob);
      }
      const view = render(<Controlled selectedJob={job()} />); await settle();
      expect(reportRead.mock.calls.map(call => call[2])).toEqual(["html"]);
      expect(onTabChange).toHaveBeenCalledWith("original");
      await click("要点", "tab"); expect(requests("json")).toHaveLength(1);
      const nextJob = job({ id: "j2", reportId: "r2", query: "SECOND REPORT" });
      view.rerender(<Controlled selectedJob={nextJob} />); await settle();
      expect(screen.getByRole("tab", { name: "正文" }).getAttribute("aria-selected")).toBe("true");
      expect(screen.getByRole("button", { name: "查看原版" }).getAttribute("aria-pressed")).toBe("true");
      expect(reportRead.mock.calls.filter(call => call[1] === "j2").map(call => call[2])).toEqual(["html"]);
      view.rerender(<Controlled selectedJob={nextJob} />); await settle();
      expect(reportRead.mock.calls.filter(call => call[1] === "j2" && call[2] === "json")).toHaveLength(0);
      if (entry === "outline") await click("要点", "tab"); else await click("阅读与笔记");
      expect(reportRead.mock.calls.filter(call => call[1] === "j2" && call[2] === "json")).toHaveLength(1);
      expect(screen.getAllByText("Track C report").length).toBeGreaterThan(0);
    });
  it("authorizes a controlled non-outline to outline transition on the same mounted report", async () => {
    const view = render(display({ enabled: true, activeTab: "original" })); await settle();
    expect(requests("json")).toHaveLength(0);
    view.rerender(display({ enabled: true, activeTab: "outline" })); await settle();
    expect(requests("json")).toHaveLength(1); expect(screen.getByRole("tab", { name: "要点" }).getAttribute("aria-selected")).toBe("true");
  });
});

describe("verifiers 4 and 5: complete recursive atoms and backend JSON Pointer parity", () => {
  function canonicalDomText(element?: HTMLElement) {
    if (!element) return undefined;
    const copy = element.cloneNode(true) as HTMLElement;
    copy.querySelectorAll("[data-report-canonical-text]").forEach(span => { span.textContent = span.getAttribute("data-report-canonical-text"); });
    return copy.textContent;
  }
  function renderedBlocks(container: HTMLElement) {
    const elements = [...container.querySelectorAll<HTMLElement>("[data-report-pointer]")];
    const indexed = new Map(elements.map(element => [element.getAttribute("data-report-pointer")!, element]));
    expect(indexed.size).toBe(elements.length);
    return indexed;
  }
  it("extracts, projects and renders every one of the real report's 63 subsection paragraphs", () => {
    const report = model(speculativeReport);
    const expected = speculativeReport.sections.flatMap((section, i) => section.subsections.flatMap((subsection, j) =>
      subsection.paragraphs.map((text, k) => ({ pointer: `/sections/${i}/subsections/${j}/paragraphs/${k}`, text, section: `/sections/${i}` }))));
    expect(expected).toHaveLength(63);
    const subsections = report.sections.flatMap(section => section.subsections);
    expect(subsections).toHaveLength(29); expect(subsections.flatMap(section => section.paragraphs)).toHaveLength(63);
    const view = render(<WorkbenchStructuredReport report={report} canWriteNotes={false} />);
    const elements = renderedBlocks(view.container);
    for (const { pointer, text, section } of expected) {
      expect(report.blocksByPointer[pointer], pointer).toMatchObject({ canonicalText: text, sectionPointer: section });
      expect(report.claims.find(claim => claim.pointer === pointer), pointer).toMatchObject({ text, sectionPointer: section });
      expect(canonicalDomText(elements.get(pointer)), pointer).toBe(text);
    }
    for (const section of subsections) expect(view.container.querySelector(`[data-report-section-anchor="${section.pointer}"]`)?.textContent).toContain(section.title);
    for (const [pointer, block] of Object.entries(report.blocksByPointer)) expect(canonicalDomText(elements.get(pointer)), pointer).toBe(block.canonicalText);
    expect(elements.size).toBe(Object.keys(report.blocksByPointer).length);
  });
  it("shows and searches the real subsection titles in the outline while preserving backend L2 entries", async () => {
    const report = model(speculativeReport), onJumpToSection = vi.fn();
    render(<WorkbenchReportOutline report={report} onJumpToSection={onJumpToSection} />);
    const toc = screen.getByRole("region", { name: "目录（TOC）" });
    expect(toc.querySelector("ol")?.children).toHaveLength(report.toc.length);
    for (const section of speculativeReport.sections) for (const sub of section.subsections) {
      expect(within(toc).getByRole("button", { name: sub.title })).toBeTruthy();
    }
    const title = speculativeReport.sections[0].subsections[0].title;
    fireEvent.change(screen.getByLabelText("搜索关键词或来源 ID"), { target: { value: title } });
    expect(toc.querySelector("ol")?.children).toHaveLength(1);
    fireEvent.click(within(toc).getByRole("button", { name: title })); await settle();
    expect(onJumpToSection).toHaveBeenCalledWith("/sections/0/subsections/0");
  });

  it.each([
    { raw: { sections: [{ paragraphs: [{ text: "Body", sourceIds: ["paper:1"] }] }] }, branch: "/sections/0", leaf: "/sections/0/paragraphs/0/text", text: "Body" },
    { raw: { sections: [{ paragraphs: ["Plain"] }] }, branch: "/sections/0", leaf: "/sections/0/paragraphs/0", text: "Plain" },
    { raw: { abstract: { text: "Abs" } }, branch: "/abstract", leaf: "/abstract/text", text: "Abs" },
    { raw: { researchQuestions: [{ question: "RQ1" }] }, branch: "/researchQuestions", leaf: "/researchQuestions/0/question", text: "RQ1" },
    { raw: { hotspots: [{ title: "H", summary: "Body" }] }, branch: "/hotspots/0", leaf: "/hotspots/0/summary", text: "Body" },
    { raw: { abstract: [{ text: " Rich ", bold: true }, { text: "text ", href: "https://example.org" }] }, branch: "/abstract", leaf: "/abstract", text: "Rich text" },
    { raw: { sections: [{ title: "S", problem: "P", solution: "S" }] }, branch: "/sections/0", leaf: "/sections/0", text: "problem: P\nsolution: S" },
  ])("aligns $leaf and its TOC branch $branch", ({ raw, branch, leaf, text }) => {
    const report = model(raw); expect(report.toc.map(entry => entry.sectionId)).toEqual([branch]);
    expect(Object.keys(report.blocksByPointer)).toEqual([leaf]); expect(report.blocksByPointer[leaf].canonicalText).toBe(text);
    expect(report.claims.map(claim => [claim.pointer, claim.text])).toEqual([[leaf, text]]);
    const view = render(<WorkbenchStructuredReport report={report} canWriteNotes={false} />);
    expect(canonicalDomText(renderedBlocks(view.container).get(leaf))).toBe(text);
  });

  it.each(["taxonomy", "gaps", "prProgress", "papers", "pullRequests", "references", "evidenceDetails", "pendingEvidence"])(
    "groups %s items at the backend collection branch, including escaped dictionary keys", field => {
      const report = model({ [field]: { "work/a~b": { title: "T", text: "Body", sourceIds: ["paper:1"] } } });
      const leaf = `/${field}/work~1a~0b`;
      expect(report.toc.map(entry => entry.sectionId)).toEqual([`/${field}`]); expect(Object.keys(report.blocksByPointer)).toEqual([leaf]);
      expect(report.blocksByPointer[leaf].canonicalText).toBe("T\nBody"); expect(report.claims[0].pointer).toBe(leaf);
      const view = render(<WorkbenchStructuredReport report={report} canWriteNotes={false} />);
      expect(renderedBlocks(view.container).get(leaf)?.textContent).toBe("T\nBody");
    });
  it.each(["sections", "chapters", "hotspots", "insights", "featuredPrs", "baselineUpdates", "nextWatchlist", "allTrackedPrs"])(
    "gives each %s item its own branch and preserves its nested leaf pointers", field => {
      const report = model({ [field]: { "work/a~b": { title: "Readable title", summary: "First body" }, second: { headline: "Headline", body: { text: "Second body" } } } });
      expect(report.toc.map(entry => entry.sectionId)).toEqual([`/${field}/work~1a~0b`, `/${field}/second`]);
      expect(report.toc.map(entry => entry.title)).toEqual(["Readable title", "Headline"]);
      expect(Object.keys(report.blocksByPointer)).toEqual([`/${field}/work~1a~0b/summary`, `/${field}/second/body/text`]);
      const view = render(<WorkbenchStructuredReport report={report} canWriteNotes={false} />);
      for (const [pointer, block] of Object.entries(report.blocksByPointer)) expect(canonicalDomText(renderedBlocks(view.container).get(pointer))).toBe(block.canonicalText);
      view.unmount(); render(<WorkbenchReportOutline report={report} />);
      expect(within(screen.getByRole("region", { name: "目录（TOC）" })).getAllByRole("listitem")).toHaveLength(2);
    });
  it("walks all sibling fields, recursively renders subsections, and deduplicates only matching chapter intros", () => {
    const report = model({ sections: [{ title: "Root", sourceIds: ["root-source"], intro: "  Intro  text ", paragraphs: ["Paragraph"], body: { text: "Body" },
      blocks: [{ chapterIntro: true, text: "Intro\ntext" }, { chapterIntro: true, text: "Distinct intro" }, { text: "Other block" }],
      items: [{ question: "Nested question" }], conclusion: "Conclusion",
      subsections: [{ title: "Sub", sourceIds: ["sub-source"], intro: "Sub intro", body: "Sub body", paragraphs: ["Sub paragraph"],
        blocks: [{ text: "Sub block" }], subsections: [{ title: "Deep", paragraphs: ["Deep paragraph"] }] }],
    }], chapters: [{ title: "Also a chapter", paragraphs: ["Chapter paragraph"] }] });
    const paths = ["", "/paragraphs/0", "/body/text", "/blocks/1/text", "/blocks/2/text", "/items/0/question",
      "/subsections/0", "/subsections/0/paragraphs/0", "/subsections/0/blocks/0/text", "/subsections/0/subsections/0/paragraphs/0"].map(path => `/sections/0${path}`);
    expect(Object.keys(report.blocksByPointer).sort()).toEqual([...paths, "/chapters/0/paragraphs/0"].sort());
    expect(report.blocksByPointer["/sections/0/subsections/0"].canonicalText).toBe("intro: Sub intro\nbody: Sub body");
    expect(report.sections[0].subsections[0].subsections[0].title).toBe("Deep");
    expect(report.claims.find(claim => claim.pointer.endsWith("/subsections/0/subsections/0/paragraphs/0"))?.sources.map(source => source.id)).toEqual(["root-source", "sub-source"]);
    const view = render(<WorkbenchStructuredReport report={report} canWriteNotes={false} />), elements = renderedBlocks(view.container);
    for (const [pointer, block] of Object.entries(report.blocksByPointer)) expect(canonicalDomText(elements.get(pointer)), pointer).toBe(block.canonicalText);
    expect(screen.getByRole("heading", { name: "Deep" })).toBeTruthy();
  });
  it("walks every singleton without flattening nested atoms or indexing identity/metadata fields", () => {
    const keys = ["abstract", "researchQuestions", "intro", "summary", "tldr", "scopeSummary", "limitations", "methodology", "coverage_notice", "baselineR3SupplementNote"];
    const report = model(Object.fromEntries(keys.map(key => [key, { title: "T", text: "Body", items: ["Nested"], sourceIds: ["source"],
      status: "private metadata", chapterIntro: true, fingerprint: "metadata", createdAt: "metadata", ignoredBoolean: true, hash: "a".repeat(64) }])));
    expect(report.toc.map(entry => entry.sectionId)).toEqual(keys.map(key => `/${key}`));
    expect(Object.keys(report.blocksByPointer)).toHaveLength(20);
    const view = render(<WorkbenchStructuredReport report={report} canWriteNotes={false} />), elements = renderedBlocks(view.container);
    for (const key of keys) {
      expect(elements.get(`/${key}/text`)?.textContent).toBe("Body"); expect(elements.get(`/${key}/items/0`)?.textContent).toBe("Nested");
      expect(report.claims.filter(claim => claim.sectionPointer === `/${key}`)).toHaveLength(2);
    }
    expect(view.container.textContent).not.toContain("private metadata");
  });
  it("preserves separate atom paths for grouped items spanning different studies", () => {
    const report = model({ papers: [{ title: "Scoped", abstract: "Body", studyId: "s1", triage: { studyId: "s2", relevance: 3, reason: "Useful" } }] });
    expect(Object.keys(report.blocksByPointer)).toEqual(["/papers/0/triage", "/papers/0/abstract"]);
    const view = render(<WorkbenchStructuredReport report={report} canWriteNotes={false} />), elements = renderedBlocks(view.container);
    expect(canonicalDomText(elements.get("/papers/0/triage"))).toBe("relevance: 3; reason: Useful"); expect(elements.get("/papers/0/abstract")?.textContent).toBe("Body");
  });
  it.each([
    { raw: { sections: [{ title: "Root", subsections: [{ title: "Sub", paragraphs: [{ text: TEXT, sourceIds: ["s"] }] }] }] },
      sectionPointer: "/sections/0", blockPointer: "/sections/0/subsections/0/paragraphs/0/text" },
    { raw: { hotspots: [{ title: "Hotspot", summary: TEXT }] }, sectionPointer: "/hotspots/0", blockPointer: "/hotspots/0/summary" },
  ])("selects and resolves Unicode highlights at $blockPointer", ({ raw, sectionPointer, blockPointer }) => {
    const report = model(raw), view = render(<WorkbenchStructuredReport report={report} canWriteNotes />);
    const block = renderedBlocks(view.container).get(blockPointer)!;
    const textNode = document.createTreeWalker(block, NodeFilter.SHOW_TEXT).nextNode()!;
    const range = document.createRange(); range.setStart(textNode, 1); range.setEnd(textNode, 4);
    window.getSelection()!.removeAllRanges(); window.getSelection()!.addRange(range);
    const captured = captureDomSelection(view.container)!;
    expect(captured).toMatchObject({ sectionPointer, blockPointer, exact: selection().exact });
    expect(decodeReportSelectionAnchor(captured.anchor)?.blockPointer).toBe(blockPointer);
    view.rerender(<WorkbenchStructuredReport report={report} canWriteNotes highlights={[{ id: "nested-highlight", color: "yellow", highlightText: captured.exact, anchor: captured.anchor }]} />);
    expect(view.container.querySelector("mark")?.textContent).toBe(captured.exact);
    expect(renderedBlocks(view.container).get(blockPointer)?.textContent).toBe(TEXT);
  });
});

describe("verifier 6: quick highlight retries retain the exact event and idempotency key", () => {
  it("replays a lost PUT response with identical wire body and Idempotency-Key, then rotates after success", async () => {
    const saved = new Map<string, PrivateNoteWriteReceipt>(); let loseResponse = true;
    const fetcher = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method !== "PUT") return Response.json({ items: [], hasMore: false, nextCursor: null });
      const event = JSON.parse(String(init.body)) as PrivateNoteUpsertEvent;
      const key = new Headers(init.headers).get("Idempotency-Key")!;
      if (!saved.has(key)) saved.set(key, { ...receipt(event), noteId: event.externalNoteId });
      if (loseResponse) { loseResponse = false; throw new TypeError("response lost after server commit"); }
      return Response.json(saved.get(key));
    });
    const notesApi = new WorkbenchNotesApi({ getCsrfToken: () => "test-csrf" }, { fetchImpl: fetcher });
    const onNotesChanged = vi.fn(), view = render(display({ enabled: true, notesApi, onNotesChanged }));
    await settle(); await click("阅读与笔记"); selectInReader(view.container); await click("仅高亮");
    expect(screen.getByText("高亮保存失败，请重试。")).toBeTruthy(); expect(onNotesChanged).not.toHaveBeenCalled();
    vi.setSystemTime(NOW + 10_000); await click("仅高亮");
    const writes = () => fetcher.mock.calls.filter(([, init]) => init?.method === "PUT").map(([, init]) => init!);
    expect(writes()).toHaveLength(2); expect(writes()[1].body).toBe(writes()[0].body);
    expect(new Headers(writes()[1].headers).get("Idempotency-Key")).toBe(new Headers(writes()[0].headers).get("Idempotency-Key"));
    expect(saved.size).toBe(1); expect(onNotesChanged).toHaveBeenCalledOnce(); expect(view.container.querySelector("mark")?.textContent).toBe(selection().exact);
    expect(screen.getByRole("tab", { name: /笔记/ }).textContent).toBe("笔记1");
    await click("仅高亮"); expect(writes()).toHaveLength(3);
    expect(JSON.parse(String(writes()[2].body)).externalNoteId).not.toBe(JSON.parse(String(writes()[0].body)).externalNoteId);
    expect(new Headers(writes()[2].headers).get("Idempotency-Key")).not.toBe(new Headers(writes()[0].headers).get("Idempotency-Key"));
  });
  it.each(["selection", "color", "dismiss", "editor"] as const)("rotates the retry identity after %s changes", async change => {
    const notesApi = notesClient(); notesApi.upsertItem.mockRejectedValue(new AgentApiError("uncertain write", "network_error", 0, { dispatched: true, write: true }));
    const view = render(display({ enabled: true, notesApi })); await settle(); await click("阅读与笔记");
    selectInReader(view.container); await click("仅高亮");
    const [first, firstOptions] = notesApi.upsertItem.mock.calls[0];
    if (change === "selection") selectInReader(view.container, 0, 1);
    else if (change === "color") await click("蓝色");
    else if (change === "dismiss") { await click("取消"); selectInReader(view.container); }
    else { await click("记笔记"); await click("正文", "tab"); selectInReader(view.container); }
    await click("仅高亮");
    const [second, secondOptions] = notesApi.upsertItem.mock.calls[1];
    expect(second.externalNoteId).not.toBe(first.externalNoteId); expect(secondOptions.idempotencyKey).not.toBe(firstOptions.idempotencyKey);
    await click("仅高亮");
    expect(notesApi.upsertItem.mock.calls[2][0]).toBe(second); expect(notesApi.upsertItem.mock.calls[2][1].idempotencyKey).toBe(secondOptions.idempotencyKey);
    expect(notesApi.upsertItem.mock.calls[2][0]).toEqual(second);
    if (change === "color") expect(second.color).toBe("blue");
    if (change === "selection") expect(second.highlightText).toBe("甲");
  });
});

describe("verifier 7: real retracted tombstones remain visible and fully redacted", () => {

  it("also redacts inline retracted source references", () => {
    const view = render(<WorkbenchMemoryProposal memoryId="m1" state="retracted" body="PRIVATE TOMBSTONE" sourceRefs={["PRIVATE SOURCE"]} />);
    expect(screen.getByText("已撤销并清除索引")).toBeTruthy(); expect(view.container.textContent).not.toContain("PRIVATE");
  });
});

describe("R2 finding 1: in-place auth rotation evicts private state without a parent render", () => {
  it.each(["save", "refresh", "delete", "highlight", "jump"] as const)("evicts the reader immediately on %s", async action => {
    const notesApi = notesClient([note()]), onAuthLost = vi.fn(), onNotesChanged = vi.fn();
    const view = render(display({ enabled: true, notesApi, onAuthLost, onNotesChanged }));
    await settle(); await click("阅读与笔记");
    expect(view.container.querySelector("mark")).not.toBeNull();
    if (action === "highlight") selectInReader(view.container);
    else {
      await click(/笔记/, "tab"); await click("编辑");
      fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "PRIVATE UNSAVED DRAFT" } });
      if (action === "delete") await click("删除");
    }
    api.cancelAuth(); // Real epoch mutation on the same SDK instance; no rerender.
    fireEvent.click(screen.getByRole("button", { name: { save: "保存笔记", refresh: "刷新最新笔记", delete: "确认删除", highlight: "仅高亮", jump: "跳转原文" }[action] }));
    expect(screen.getByText("登录已过期，请重新登录")).toBeTruthy();
    expect(view.container.querySelector("iframe, mark, textarea")).toBeNull();
    expect(view.container.textContent).not.toContain("我的私有想法");
    expect(view.container.textContent).not.toContain("PRIVATE UNSAVED DRAFT");
    expect(screen.queryByRole("tablist")).toBeNull();
    await settle();
    expect(onAuthLost).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ code: "authz_stale", status: 401 }));
    expect(notesApi.upsertItem).not.toHaveBeenCalled(); expect(notesApi.deleteItem).not.toHaveBeenCalled();
    expect(notesApi.listItems).toHaveBeenCalledOnce(); expect(onNotesChanged).not.toHaveBeenCalled();
  });

  it.each(["epoch", "clear", "adopt"] as const)("%s rotation while HTML text is pending never renders stale HTML", async rotation => {
    api.adoptSession({ csrf_token: "test-one", member: { user_id: "one" } } as Parameters<WorkbenchApi["adoptSession"]>[0]);
    const text = deferred<string>(), readText = vi.fn(() => text.promise), onAuthLost = vi.fn();
    reportRead.mockResolvedValueOnce({ text: readText, type: "text/html" } as unknown as Blob);
    const view = render(display({ enabled: true, onAuthLost })); await settle(); expect(readText).toHaveBeenCalledOnce();
    const signal = requests("html")[0][3]!;
    if (rotation === "epoch") api.cancelAuth();
    else if (rotation === "clear") api.clear();
    else api.adoptSession({ csrf_token: "test-two", member: { user_id: "two" } } as Parameters<WorkbenchApi["adoptSession"]>[0]);
    await act(async () => text.resolve("<h1>STALE PRIVATE HTML</h1>")); await settle();
    expect(signal.aborted).toBe(true); expect(view.container.querySelector("iframe")).toBeNull();
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    expect(screen.getByText("登录已过期，请重新登录")).toBeTruthy();
    expect(onAuthLost).toHaveBeenCalledOnce();
  });

  it("wipes an already displayed iframe when a download's pending HTML decode detects rotation", async () => {
    const onAuthLost = vi.fn(), text = deferred<string>();
    render(display({ enabled: true, onAuthLost })); await settle();
    expect(screen.getByTitle("当前报告预览")).toBeTruthy();
    reportRead.mockResolvedValueOnce({ text: () => text.promise } as Blob);
    await click("下载 HTML"); api.cancelAuth();
    await act(async () => text.resolve("STALE DOWNLOAD")); await settle();
    expect(screen.queryByTitle("当前报告预览")).toBeNull(); expect(URL.createObjectURL).toHaveBeenCalledOnce();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:reader-test"); expect(onAuthLost).toHaveBeenCalledOnce();
  });

  it("a rerender aborts pending HTML decoding before its promise settles", async () => {
    const body = deferred<string>(), text = vi.fn(() => body.promise);
    reportRead.mockResolvedValueOnce({ text } as unknown as Blob);
    const view = render(display({ enabled: true })); await settle();
    const signal = requests("html")[0][3]!;
    api.cancelAuth(); view.rerender(display({ enabled: true }));
    expect(signal.aborted).toBe(true); await settle();
    expect(screen.getByTitle("当前报告预览").getAttribute("src")).toBe("blob:reader-test");
    expect(screen.getByTitle("当前报告预览").hasAttribute("srcdoc")).toBe(false);
    const preview = (URL.createObjectURL as ReturnType<typeof vi.fn>).mock.calls.at(-1)![0] as Blob;
    expect(await preview.text()).toContain("Sandbox report");
    await act(async () => body.resolve("STALE HTML"));
    expect(await preview.text()).not.toContain("STALE HTML");
    expect((URL.createObjectURL as ReturnType<typeof vi.fn>).mock.calls.at(-1)![0]).toBe(preview);
  });

  it.each(["resolve", "reject"] as const)("evicts loaded notes and their editor when a pending save %ss after rotation", async outcome => {
    const notesApi = notesClient([note()]), pending = deferred<PrivateNoteWriteReceipt>(), onAuthLost = vi.fn(), onNotesChanged = vi.fn();
    notesApi.upsertItem.mockReturnValueOnce(pending.promise);
    const view = render(display({ enabled: true, notesApi, onAuthLost, onNotesChanged }));
    await settle(); await click("阅读与笔记"); await click(/笔记/, "tab"); await click("编辑"); await click("保存笔记");
    const [event, options] = notesApi.upsertItem.mock.calls[0]; api.cancelAuth();
    await act(async () => { if (outcome === "resolve") pending.resolve(receipt(event)); else pending.reject(new DOMException("Aborted", "AbortError")); });
    expect(options.signal?.aborted).toBe(true); expect(view.container.querySelector("textarea, iframe, mark")).toBeNull();
    expect(view.container.textContent).not.toContain("我的私有想法"); expect(onAuthLost).toHaveBeenCalledOnce(); expect(onNotesChanged).not.toHaveBeenCalled();
  });

  it.each(["save", "delete"] as const)("the real memory SDK's protected auth provider is checked before %s", async action => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(Response.json({ items: [memory()], limit: 100, offset: 0, hasMore: false }));
    const client = new WorkbenchMemoryApi(api, { fetchImpl: fetcher }), onAuthLost = vi.fn();
    const view = render(memoryDisplay(client, { onAuthLost })); await settle(); await click("编辑正文");
    api.cancelAuth(); fireEvent.click(screen.getByRole("button", { name: action === "save" ? "保存修改" : "删除" }));
    expect(view.container.querySelector("textarea")).toBeNull(); expect(view.container.textContent).not.toContain("记忆正文 ONE");
    expect(screen.getByText("访问已停止，当前记忆列表已清空。")).toBeTruthy(); expect(onAuthLost).toHaveBeenCalledOnce(); expect(fetcher).toHaveBeenCalledOnce();
  });

});

describe("R2 finding 3: same-ID prop refresh cannot swallow permanent unavailability", () => {
  it.each((["confirm", "edit", "reject", "undo"] as const).flatMap(action => ([[410, "source_deleted"], [410, "report_archived"], [404, "not_found"]] as const).map(([status, code]) => ({ action, status, code }))))(
    "$action preserves $status $code across an in-flight body/version update", async ({ action, status, code }) => {
      const pending = deferred<AgentMemoryItem>(), run = vi.fn(() => pending.promise);
      const props = { memoryId: "m1", body: "OLD BODY", version: 1, sourceRefs: ["private-source"], state: action === "undo" ? "committed" as const : "proposed" as const,
        onConfirm: run, onEditAndConfirm: run, onReject: run, onUndo: run };
      const view = render(<WorkbenchMemoryProposal {...props} />);
      if (action === "edit") { await click("修改后确认"); fireEvent.change(screen.getByLabelText("修改记忆正文"), { target: { value: "MY DRAFT" } }); }
      await click({ confirm: "确认", edit: "确认修改", reject: "拒绝", undo: "一键撤销" }[action]);
      view.rerender(<WorkbenchMemoryProposal {...props} body="REFRESHED BODY" version={2} />);
      if (action === "edit") expect((screen.getByLabelText("修改记忆正文") as HTMLTextAreaElement).value).toBe("MY DRAFT");
      await act(async () => pending.reject(new AgentApiError("PRIVATE ERROR", code, status)));
      expect(screen.getByText("此条记忆已不可用")).toBeTruthy();
      for (const value of ["OLD BODY", "REFRESHED BODY", "private-source", "MY DRAFT", "PRIVATE ERROR"]) expect(view.container.textContent).not.toContain(value);
      expect(view.container.querySelector("textarea, button")).toBeNull(); expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("false");
      view.rerender(<WorkbenchMemoryProposal {...props} body="STALE AGAIN" version={3} />); expect(screen.queryByText("STALE AGAIN")).toBeNull();
      view.rerender(<WorkbenchMemoryProposal {...props} memoryId="m2" body="DIFFERENT MEMORY" />); expect(screen.getByText("DIFFERENT MEMORY")).toBeTruthy();
    });

  it.each(["same", "newer", "retracted"] as const)("in-flight state_conflict respects %s props", async transition => {
    const pending = deferred<AgentMemoryItem>();
    const props = { memoryId: "m1", body: "ORIGINAL", sourceRefs: ["private-source"], version: 3, state: "proposed" as const, onConfirm: () => pending.promise };
    const view = render(<WorkbenchMemoryProposal {...props} />); await click("确认");
    view.rerender(<WorkbenchMemoryProposal {...props} body="UPDATED" version={transition === "newer" ? 4 : 3} state={transition === "retracted" ? "retracted" : "proposed"} />);
    await act(async () => pending.reject(new AgentApiError("conflict detail", "state_conflict", 409)));
    expect(screen.queryByText("此条记忆已不可用") !== null).toBe(transition !== "retracted");
    expect(screen.queryByText("UPDATED")).toBeNull();
    expect(screen.queryByText("private-source")).toBeNull();
  });
});

describe("R3 finding 1: memory watermarks and retracted barriers are monotonic", () => {
  it.each([
    { state: "proposed", version: 2 }, { state: "proposed", version: 4 },
    { state: "committed", version: 2 }, { state: "committed", version: 3 },
  ] as const)("committed/v3 conflict suppresses $state/v$version before and after reconciliation", async stale => {
    const item = memory({ state: "committed", status: "confirmed", version: 3 }), client = memoryClient([item]);
    const reconciliation = deferred<Awaited<ReturnType<MemoryClientLike["listMemories"]>>>();
    const view = render(memoryDisplay(client)); await settle(); await click("编辑正文");
    client.editMemory.mockRejectedValueOnce(new AgentApiError("PRIVATE CONFLICT", "state_conflict", 409));
    client.listMemories.mockReturnValueOnce(reconciliation.promise);
    await click("保存修改");
    const expectSuppressed = () => {
      expect(screen.queryByRole("article", { name: "个人私有记忆" })).toBeNull();
      expect(screen.queryByLabelText("记忆正文")).toBeNull();
      for (const value of [item.body, "report:r1", "STALE BODY", "stale-source", "PRIVATE CONFLICT"]) expect(view.container.textContent).not.toContain(value);
    };
    expect(client.listMemories).toHaveBeenCalledTimes(2); expectSuppressed();
    const page = { items: [memory({ ...stale, body: "STALE BODY", sourceRefs: ["stale-source"] })], limit: 100, offset: 0, hasMore: false };
    await act(async () => reconciliation.resolve(page)); expectSuppressed();
    client.listMemories.mockResolvedValue(page); await click("刷新记忆"); expectSuppressed();
    // Strict forward progress clears the fence; later state regressions still cannot pass the watermark.
    client.listMemories.mockResolvedValue({ ...page, items: [memory({ state: "committed", status: "confirmed", version: 4, body: "CURRENT BODY", sourceRefs: ["current-source"] })] });
    await click("刷新记忆"); expect(screen.getByText("CURRENT BODY")).toBeTruthy(); expect(screen.getByText("current-source")).toBeTruthy();
    client.listMemories.mockResolvedValue(page); await click("刷新记忆"); expectSuppressed();
  });

});

describe("R3 findings 2 and 3: proposal unavailability and request ownership are independent", () => {
  it.each(["confirm", "edit", "reject", "undo"] as const)("in-flight $0 at v3 latches a 409 against current v4 and hides every private control", async action => {
    const pending = deferred<AgentMemoryItem>(), run = vi.fn(() => pending.promise);
    const props = { memoryId: "m1", state: action === "undo" ? "committed" as const : "proposed" as const, version: 3,
      body: "ORIGINAL BODY", sourceRefs: ["original-source"], onConfirm: run, onEditAndConfirm: run, onReject: run, onUndo: run };
    const view = render(<WorkbenchMemoryProposal {...props} />);
    if (action === "edit") { await click("修改后确认"); fireEvent.change(screen.getByLabelText("修改记忆正文"), { target: { value: "PRIVATE DRAFT" } }); }
    await click({ confirm: "确认", edit: "确认修改", reject: "拒绝", undo: "一键撤销" }[action]);
    const refreshed = { ...props, version: 4, body: "REFRESHED BODY", sourceRefs: ["refreshed-source"] };
    view.rerender(<WorkbenchMemoryProposal {...refreshed} />);
    expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("true");
    if (action === "edit") expect((screen.getByLabelText("修改记忆正文") as HTMLTextAreaElement).value).toBe("PRIVATE DRAFT");
    await act(async () => pending.reject(new AgentApiError("PRIVATE CONFLICT", "state_conflict", 409)));
    const expectUnavailable = () => {
      expect(screen.getByText("此条记忆已不可用")).toBeTruthy();
      expect(view.container.querySelector("textarea, button")).toBeNull();
      for (const value of [props.body, "original-source", refreshed.body, "refreshed-source", "PRIVATE DRAFT", "PRIVATE CONFLICT"]) expect(view.container.textContent).not.toContain(value);
    };
    expectUnavailable(); expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("false");
    view.rerender(<WorkbenchMemoryProposal {...refreshed} state="proposed" version={5} />); expectUnavailable();
    view.rerender(<WorkbenchMemoryProposal {...refreshed} memoryId="m2" body="OTHER MEMORY" />); expect(screen.getByText("OTHER MEMORY")).toBeTruthy();
    view.rerender(<WorkbenchMemoryProposal {...refreshed} />); expectUnavailable();
    view.rerender(<WorkbenchMemoryProposal {...refreshed} state="committed" />); expectUnavailable();
    view.rerender(<WorkbenchMemoryProposal {...refreshed} state="committed" version={5} />);
    expect(screen.getByText(refreshed.body)).toBeTruthy(); expect(screen.getByText("refreshed-source")).toBeTruthy(); expect(screen.getByRole("button", { name: "一键撤销" })).toBeTruthy();
    view.rerender(<WorkbenchMemoryProposal {...refreshed} />); expectUnavailable();
    view.rerender(<WorkbenchMemoryProposal {...refreshed} state="retracted" />);
    expect(screen.getByText("已撤销并清除索引")).toBeTruthy(); expect(view.container.querySelector("textarea, button")).toBeNull();
    expect(view.container.textContent).not.toContain(refreshed.body); expect(view.container.textContent).not.toContain("refreshed-source");
    expect(run).toHaveBeenCalledOnce();
  });

  it.each((["success", "api-error", "network-error"] as const).flatMap(first => (["success", "failure"] as const).map(second => ({ first, second }))))(
    "A1 $first cannot release or overwrite pending A2 ($second) after A -> B -> A", async ({ first, second }) => {
      const a1 = deferred<AgentMemoryItem>(), a2 = deferred<AgentMemoryItem>();
      const onConfirm = vi.fn().mockReturnValueOnce(a1.promise).mockReturnValueOnce(a2.promise);
      const props = { memoryId: "mA", state: "proposed" as const, version: 3, body: "A BODY", sourceRefs: ["a-source"], onConfirm };
      const view = render(<WorkbenchMemoryProposal {...props} />); await click("确认");
      view.rerender(<WorkbenchMemoryProposal {...props} memoryId="mB" body="B BODY" />);
      expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("false"); expect((screen.getByRole("button", { name: "确认" }) as HTMLButtonElement).disabled).toBe(false);
      view.rerender(<WorkbenchMemoryProposal {...props} />); await click("确认"); expect(onConfirm).toHaveBeenCalledTimes(2);
      await act(async () => {
        if (first === "success") a1.resolve(memory({ memoryId: "mA", state: "committed", version: 4, body: "STALE SUCCESS" }));
        else a1.reject(first === "api-error" ? new AgentApiError("STALE FAILURE", "unavailable", 500) : new TypeError("STALE FAILURE"));
      });
      expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("true");
      const confirm = screen.getByRole("button", { name: "确认" }) as HTMLButtonElement;
      expect(confirm.disabled).toBe(true); fireEvent.click(confirm); await settle(); expect(onConfirm).toHaveBeenCalledTimes(2);
      expect(screen.queryByText("STALE SUCCESS")).toBeNull(); expect(screen.queryByText("STALE FAILURE")).toBeNull(); expect(screen.queryByText("记忆操作失败，请重试。")).toBeNull();
      await act(async () => second === "success"
        ? a2.resolve(memory({ memoryId: "mA", state: "committed", status: "confirmed", version: 4, body: "CURRENT SUCCESS" }))
        : a2.reject(new AgentApiError("CURRENT FAILURE", "unavailable", 500)));
      expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("false");
      if (second === "success") expect(screen.getByText("CURRENT SUCCESS")).toBeTruthy();
      else { expect(screen.getByText("CURRENT FAILURE")).toBeTruthy(); expect((screen.getByRole("button", { name: "确认" }) as HTMLButtonElement).disabled).toBe(false); }
      expect(onConfirm.mock.calls).toEqual([["mA"], ["mA"]]);
    });

  it.each([[410, "source_deleted"], [410, "report_archived"], [404, "not_found"]] as const)("%s %s for A settles while B is busy and remains latched on returning to A", async (status, code) => {
    const a = deferred<AgentMemoryItem>(), b = deferred<AgentMemoryItem>();
    const onConfirm = vi.fn().mockReturnValueOnce(a.promise).mockReturnValueOnce(b.promise);
    const props = { memoryId: "mA", state: "proposed" as const, version: 3, body: "A BODY", sourceRefs: ["a-source"], onConfirm };
    const view = render(<WorkbenchMemoryProposal {...props} />); await click("确认");
    view.rerender(<WorkbenchMemoryProposal {...props} memoryId="mB" body="B BODY" />); await click("确认");
    await act(async () => a.reject(new AgentApiError("PRIVATE ERROR", code, status)));
    expect(screen.getByText("B BODY")).toBeTruthy(); expect(screen.queryByText("此条记忆已不可用")).toBeNull();
    expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("true"); expect((screen.getByRole("button", { name: "确认" }) as HTMLButtonElement).disabled).toBe(true);
    await act(async () => b.resolve(memory({ memoryId: "mB", state: "committed" })));
    for (const state of ["proposed", "committed", "retracted"] as const) {
      view.rerender(<WorkbenchMemoryProposal {...props} state={state} version={99} />);
      expect(screen.getByText("此条记忆已不可用")).toBeTruthy(); expect(view.container.querySelector("button, textarea")).toBeNull();
      expect(view.container.textContent).not.toContain("A BODY"); expect(view.container.textContent).not.toContain("a-source"); expect(view.container.textContent).not.toContain("PRIVATE ERROR");
    }
  });

  it.each([[410, "source_deleted"], [410, "report_archived"], [404, "not_found"]] as const)("a superseded A1 permanent %s %s redacts A without releasing A2 or being undone by its success", async (status, code) => {
    const a1 = deferred<AgentMemoryItem>(), a2 = deferred<AgentMemoryItem>();
    const onConfirm = vi.fn().mockReturnValueOnce(a1.promise).mockReturnValueOnce(a2.promise);
    const props = { memoryId: "mA", state: "proposed" as const, version: 3, body: "A BODY", sourceRefs: ["a-source"], onConfirm, onEditAndConfirm: vi.fn() };
    const view = render(<WorkbenchMemoryProposal {...props} />); await click("确认");
    view.rerender(<WorkbenchMemoryProposal {...props} memoryId="mB" />);
    view.rerender(<WorkbenchMemoryProposal {...props} version={4} />); await click("修改后确认");
    fireEvent.change(screen.getByLabelText("修改记忆正文"), { target: { value: "A2 PRIVATE DRAFT" } }); await click("确认");
    await act(async () => a1.reject(new AgentApiError("PRIVATE ERROR", code, status)));
    expect(screen.getByText("此条记忆已不可用")).toBeTruthy(); expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("true");
    expect(view.container.querySelector("button, textarea")).toBeNull();
    await act(async () => a2.resolve(memory({ memoryId: "mA", state: "committed", version: 5, body: "LATE BODY" })));
    expect(screen.getByText("此条记忆已不可用")).toBeTruthy(); expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("false");
    for (const value of ["A BODY", "a-source", "LATE BODY", "PRIVATE ERROR", "A2 PRIVATE DRAFT"]) expect(view.container.textContent).not.toContain(value);
    expect(view.container.querySelector("button, textarea")).toBeNull(); expect(onConfirm).toHaveBeenCalledTimes(2);
    view.rerender(<WorkbenchMemoryProposal {...props} state="committed" version={99} />);
    expect(screen.getByText("此条记忆已不可用")).toBeTruthy(); expect(screen.queryByLabelText("记忆来源")).toBeNull();
    expect(screen.queryByText(props.body)).toBeNull(); expect(view.container.querySelector("button, textarea")).toBeNull();
  });
});

describe("R4: inline memory lifecycle barriers and conflict scope generations", () => {
  it("a proposed/v3 conflict followed by retracted/v5 permanently redacts stale committed/v4 and proposed/v3 props", async () => {
    const onConfirm = vi.fn().mockRejectedValue(new AgentApiError("PRIVATE CONFLICT", "state_conflict", 409));
    const props = { memoryId: "m1", state: "proposed" as const, version: 3, body: "PRIVATE BODY", sourceRefs: ["private-source"],
      onConfirm, onEditAndConfirm: vi.fn(), onReject: vi.fn(), onUndo: vi.fn() };
    const view = render(<WorkbenchMemoryProposal {...props} />); await click("确认");
    expect(screen.getByText("此条记忆已不可用")).toBeTruthy();
    const expectRetracted = () => {
      expect(screen.getByText("已撤销")).toBeTruthy(); expect(screen.getByText("已撤销并清除索引")).toBeTruthy();
      expect(screen.queryByLabelText("记忆来源")).toBeNull(); expect(view.container.querySelector("textarea, button")).toBeNull();
      for (const value of [props.body, "private-source", "PRIVATE CONFLICT"]) expect(view.container.textContent).not.toContain(value);
      expect(screen.queryByText("已确认")).toBeNull(); expect(screen.queryByText("待确认")).toBeNull();
    };
    view.rerender(<WorkbenchMemoryProposal {...props} state="retracted" version={5} />); expectRetracted();
    for (const snapshot of [{ state: "committed", version: 4 }, { state: "proposed", version: 3 }, { state: "committed", version: 99 }] as const) {
      view.rerender(<WorkbenchMemoryProposal {...props} {...snapshot} />); expectRetracted();
    }
    view.rerender(<WorkbenchMemoryProposal {...props} memoryId="m2" body="OTHER MEMORY" />); expect(screen.getByText("OTHER MEMORY")).toBeTruthy();
    view.rerender(<WorkbenchMemoryProposal {...props} state="committed" version={100} />); expectRetracted();
    expect(onConfirm).toHaveBeenCalledOnce();
  });

  it("A1's 409 after A -> B -> A cannot pollute or release pending A2, which commits cleanly at v5", async () => {
    const a1 = deferred<AgentMemoryItem>(), a2 = deferred<AgentMemoryItem>();
    const onConfirm = vi.fn().mockReturnValueOnce(a1.promise).mockReturnValueOnce(a2.promise);
    const props = { memoryId: "mA", state: "proposed" as const, version: 3, body: "A1 BODY", sourceRefs: ["a1-source"], onConfirm, onUndo: vi.fn() };
    const view = render(<WorkbenchMemoryProposal {...props} />); await click("确认");
    view.rerender(<WorkbenchMemoryProposal {...props} memoryId="mB" body="B BODY" />);
    const current = { ...props, version: 4, body: "A2 BODY", sourceRefs: ["a2-source"] };
    view.rerender(<WorkbenchMemoryProposal {...current} />); await click("确认");
    await act(async () => a1.reject(new AgentApiError("STALE PRIVATE CONFLICT", "state_conflict", 409)));
    expect(screen.getByText(current.body)).toBeTruthy(); expect(screen.getByText("a2-source")).toBeTruthy();
    expect(screen.queryByText("此条记忆已不可用")).toBeNull(); expect(screen.queryByText("STALE PRIVATE CONFLICT")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull(); expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("true");
    const confirm = screen.getByRole("button", { name: "确认" }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true); fireEvent.click(confirm); await settle(); expect(onConfirm).toHaveBeenCalledTimes(2);
    await act(async () => a2.resolve(memory({ memoryId: "mA", state: "committed", status: "confirmed", version: 5, body: "A2 CONFIRMED BODY", sourceRefs: current.sourceRefs })));
    expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("false");
    expect(screen.getByText("已确认")).toBeTruthy(); expect(screen.getByText("A2 CONFIRMED BODY")).toBeTruthy(); expect(screen.getByText("a2-source")).toBeTruthy();
    expect((screen.getByRole("button", { name: "一键撤销" }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByText("此条记忆已不可用")).toBeNull(); expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("button", { name: "确认" })).toBeNull(); expect(onConfirm.mock.calls).toEqual([["mA"], ["mA"]]);
  });

  it("same-scope proposed/v3 -> proposed/v4 still latches 409 at settlement and requires a newer committed version", async () => {
    const pending = deferred<AgentMemoryItem>();
    const props = { memoryId: "m1", state: "proposed" as const, version: 3, body: "V3 BODY", sourceRefs: ["private-source"], onConfirm: () => pending.promise };
    const view = render(<WorkbenchMemoryProposal {...props} />); await click("确认");
    const refreshed = { ...props, version: 4, body: "V4 BODY" };
    view.rerender(<WorkbenchMemoryProposal {...refreshed} />);
    expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("true");
    await act(async () => pending.reject(new AgentApiError("PRIVATE CONFLICT", "state_conflict", 409)));
    const expectUnavailable = () => {
      expect(screen.getByText("此条记忆已不可用")).toBeTruthy(); expect(view.container.querySelector("button, textarea")).toBeNull();
      expect(screen.queryByLabelText("记忆来源")).toBeNull();
      for (const value of [props.body, refreshed.body, "private-source", "PRIVATE CONFLICT"]) expect(view.container.textContent).not.toContain(value);
    };
    expectUnavailable(); expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("false");
    view.rerender(<WorkbenchMemoryProposal {...refreshed} state="committed" />); expectUnavailable();
    view.rerender(<WorkbenchMemoryProposal {...refreshed} state="committed" version={5} />);
    expect(screen.getByText(refreshed.body)).toBeTruthy(); expect(screen.getByText("已确认")).toBeTruthy();
  });

  it("a conflict only unlocks at or above both monotonic version and state watermarks", async () => {
    const props = { memoryId: "m1", state: "proposed" as const, version: 3, body: "PRIVATE BODY", sourceRefs: ["private-source"],
      onConfirm: vi.fn().mockRejectedValue(new AgentApiError("PRIVATE CONFLICT", "state_conflict", 409)) };
    const view = render(<WorkbenchMemoryProposal {...props} />); await click("确认");
    for (const snapshot of [{ state: "proposed", version: 6 }, { state: "proposed", version: 4 }, { state: "committed", version: 5 }] as const) {
      view.rerender(<WorkbenchMemoryProposal {...props} {...snapshot} />);
      expect(screen.getByText("此条记忆已不可用")).toBeTruthy(); expect(screen.queryByText(props.body)).toBeNull();
      expect(screen.queryByLabelText("记忆来源")).toBeNull(); expect(view.container.querySelector("button, textarea")).toBeNull();
    }
    view.rerender(<WorkbenchMemoryProposal {...props} state="committed" version={6} />); expect(screen.getByText(props.body)).toBeTruthy();
    view.rerender(<WorkbenchMemoryProposal {...props} version={7} />); expect(screen.getByText("此条记忆已不可用")).toBeTruthy();
    view.rerender(<WorkbenchMemoryProposal {...props} state="committed" version={6} />); expect(screen.getByText("此条记忆已不可用")).toBeTruthy();
    view.rerender(<WorkbenchMemoryProposal {...props} state="committed" version={7} />); expect(screen.getByText(props.body)).toBeTruthy();
    view.rerender(<WorkbenchMemoryProposal {...props} memoryId="m2" />);
    view.rerender(<WorkbenchMemoryProposal {...props} state="committed" version={6} />); expect(screen.getByText("此条记忆已不可用")).toBeTruthy();
  });

  it.each(["same-scope refresh", "other memory", "return to memory"] as const)("a retracted mutation stays permanent after a %s", async transition => {
    const pending = deferred<AgentMemoryItem>();
    const props = { memoryId: "mA", state: "committed" as const, version: 3, body: "PRIVATE BODY", sourceRefs: ["private-source"], onUndo: () => pending.promise };
    const view = render(<WorkbenchMemoryProposal {...props} />); await click("一键撤销");
    if (transition === "same-scope refresh") view.rerender(<WorkbenchMemoryProposal {...props} version={4} />);
    else view.rerender(<WorkbenchMemoryProposal {...props} memoryId="mB" body="OTHER MEMORY" />);
    if (transition === "return to memory") view.rerender(<WorkbenchMemoryProposal {...props} version={4} />);
    await act(async () => pending.resolve(memory({ memoryId: "mA", state: "retracted", status: "retracted", version: 5, body: "PRIVATE RECEIPT" })));
    if (transition === "other memory") {
      expect(screen.getByText("OTHER MEMORY")).toBeTruthy(); expect(screen.queryByText("已撤销并清除索引")).toBeNull();
      view.rerender(<WorkbenchMemoryProposal {...props} version={4} />);
    }
    expect(screen.getByText("已撤销并清除索引")).toBeTruthy();
    for (const state of ["committed", "proposed"] as const) {
      view.rerender(<WorkbenchMemoryProposal {...props} state={state} version={99} />);
      expect(screen.getByText("已撤销并清除索引")).toBeTruthy(); expect(screen.queryByLabelText("记忆来源")).toBeNull();
      expect(view.container.querySelector("button, textarea")).toBeNull();
      for (const value of [props.body, "private-source", "PRIVATE RECEIPT"]) expect(view.container.textContent).not.toContain(value);
    }
  });
});

describe("inline memory snapshot monotonicity", () => {
  it("preserves committed/v5 through versionless and stale committed props", () => {
    const props = { memoryId: "m1", state: "committed" as const, version: 5, body: "V5 最新正文", sourceRefs: ["report:v5"], onUndo: vi.fn() };
    const view = render(<WorkbenchMemoryProposal {...props} />);
    const expectLatest = () => {
      expect(screen.getByText(props.body)).toBeTruthy(); expect(screen.getByText("report:v5")).toBeTruthy();
      expect(screen.getByRole("button", { name: "一键撤销" })).toBeTruthy();
      for (const value of ["UNVERSIONED BODY", "report:unversioned", "V4 旧正文", "report:v4"]) expect(view.container.textContent).not.toContain(value);
    };
    view.rerender(<WorkbenchMemoryProposal {...props} version={undefined} body="UNVERSIONED BODY" sourceRefs={["report:unversioned"]} />); expectLatest();
    view.rerender(<WorkbenchMemoryProposal {...props} version={4} body="V4 旧正文" sourceRefs={["report:v4"]} />); expectLatest();
  });

  it("latches a pending Undo conflict at committed/v5 despite stale v4 props and only unlocks at v6", async () => {
    const pending = deferred<AgentMemoryItem>(), onUndo = vi.fn(() => pending.promise);
    const props = { memoryId: "m1", state: "committed" as const, version: 5, body: "V5 PRIVATE BODY", sourceRefs: ["report:v5"], onUndo };
    const view = render(<WorkbenchMemoryProposal {...props} />); await click("一键撤销");
    view.rerender(<WorkbenchMemoryProposal {...props} version={4} body="V4 STALE BODY" sourceRefs={["report:v4"]} />);
    expect(screen.getByText(props.body)).toBeTruthy(); expect(screen.getByText("report:v5")).toBeTruthy();
    expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("true");
    await act(async () => pending.reject(new AgentApiError("PRIVATE CONFLICT", "state_conflict", 409)));
    const expectUnavailable = () => {
      expect(screen.getByText("此条记忆已不可用")).toBeTruthy(); expect(screen.queryByLabelText("记忆来源")).toBeNull();
      expect(screen.queryByRole("button", { name: "一键撤销" })).toBeNull();
      for (const value of [props.body, "report:v5", "V4 STALE BODY", "report:v4", "PRIVATE CONFLICT"]) expect(view.container.textContent).not.toContain(value);
    };
    expectUnavailable(); expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("false");
    view.rerender(<WorkbenchMemoryProposal {...props} />); expectUnavailable();
    view.rerender(<WorkbenchMemoryProposal {...props} version={undefined} />); expectUnavailable();
    view.rerender(<WorkbenchMemoryProposal {...props} />); expectUnavailable();
    view.rerender(<WorkbenchMemoryProposal {...props} version={6} body="V6 CURRENT BODY" sourceRefs={["report:v6"]} />);
    expect(screen.queryByText("此条记忆已不可用")).toBeNull(); expect(screen.getByText("V6 CURRENT BODY")).toBeTruthy(); expect(screen.getByText("report:v6")).toBeTruthy();
    expect((screen.getByRole("button", { name: "一键撤销" }) as HTMLButtonElement).disabled).toBe(false);
    expect(onUndo).toHaveBeenCalledExactlyOnceWith("m1");
  });

  it("does not re-latch a recovered versionless proposed conflict after stale proposed/v5 props", async () => {
    const onConfirm = vi.fn().mockRejectedValue(new AgentApiError("PRIVATE CONFLICT", "state_conflict", 409));
    const props = { memoryId: "m1", state: "proposed" as const, version: undefined, body: "UNVERSIONED PROPOSAL",
      sourceRefs: ["report:unversioned"], onConfirm, onUndo: vi.fn() };
    const view = render(<WorkbenchMemoryProposal {...props} />); await click("确认");
    expect(screen.getByText("此条记忆已不可用")).toBeTruthy(); expect(screen.queryByText(props.body)).toBeNull();
    expect(screen.queryByLabelText("记忆来源")).toBeNull(); expect(screen.queryByRole("button", { name: "确认" })).toBeNull();
    const v5 = { ...props, state: "committed" as const, version: 5, body: "V5 已确认正文", sourceRefs: ["report:v5"] };
    const expectRecovered = () => {
      expect(screen.getByText("已确认")).toBeTruthy(); expect(screen.getByText(v5.body)).toBeTruthy(); expect(screen.getByText("report:v5")).toBeTruthy();
      expect(screen.queryByText("此条记忆已不可用")).toBeNull(); expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.getByRole("article").getAttribute("aria-busy")).toBe("false");
      expect((screen.getByRole("button", { name: "一键撤销" }) as HTMLButtonElement).disabled).toBe(false);
      for (const name of ["确认", "修改后确认", "拒绝"]) expect(screen.queryByRole("button", { name })).toBeNull();
      for (const value of [props.body, "report:unversioned", "V5 STALE PROPOSAL", "report:stale", "PRIVATE CONFLICT"]) expect(view.container.textContent).not.toContain(value);
    };
    view.rerender(<WorkbenchMemoryProposal {...v5} />); expectRecovered();
    view.rerender(<WorkbenchMemoryProposal {...v5} state="proposed" body="V5 STALE PROPOSAL" sourceRefs={["report:stale"]} />);
    expect(screen.getByText("已确认")).toBeTruthy(); expect(screen.queryByText("待确认")).toBeNull();
    expect(screen.queryByText("V5 STALE PROPOSAL")).toBeNull(); expect(screen.queryByText("report:stale")).toBeNull();
    for (const name of ["确认", "修改后确认", "拒绝"]) expect(screen.queryByRole("button", { name })).toBeNull();
    view.rerender(<WorkbenchMemoryProposal {...v5} />); expectRecovered();
    expect(onConfirm).toHaveBeenCalledExactlyOnceWith("m1"); expect(props.onUndo).not.toHaveBeenCalled();
  });

  it("upgrades a versionless Undo conflict fence once and only unlocks above the first numeric version", async () => {
    const pending = deferred<AgentMemoryItem>(), onUndo = vi.fn(() => pending.promise);
    const props = { memoryId: "m1", state: "committed" as const, version: undefined, body: "UNVERSIONED BODY",
      sourceRefs: ["report:unversioned"], onUndo };
    const view = render(<WorkbenchMemoryProposal {...props} />); await click("一键撤销");
    await act(async () => pending.reject(new AgentApiError("PRIVATE CONFLICT", "state_conflict", 409)));
    const expectUnavailable = () => {
      expect(screen.getByText("此条记忆已不可用")).toBeTruthy(); expect(screen.queryByLabelText("记忆来源")).toBeNull();
      expect(screen.queryByRole("button", { name: "一键撤销" })).toBeNull();
      for (const value of [props.body, "report:unversioned", "V5 首版", "report:v5", "V4 旧版", "report:v4", "PRIVATE CONFLICT"]) expect(view.container.textContent).not.toContain(value);
    };
    expectUnavailable();
    const v5 = { ...props, version: 5, body: "V5 首版", sourceRefs: ["report:v5"] };
    view.rerender(<WorkbenchMemoryProposal {...v5} />); expectUnavailable();
    view.rerender(<WorkbenchMemoryProposal {...v5} version={4} body="V4 旧版" sourceRefs={["report:v4"]} />); expectUnavailable();
    view.rerender(<WorkbenchMemoryProposal {...v5} />); expectUnavailable();
    const v6 = { ...props, version: 6, body: "V6 新版", sourceRefs: ["report:v6"] };
    view.rerender(<WorkbenchMemoryProposal {...v6} />);
    expect(screen.queryByText("此条记忆已不可用")).toBeNull(); expect(screen.getByText("V6 新版")).toBeTruthy(); expect(screen.getByText("report:v6")).toBeTruthy();
    expect((screen.getByRole("button", { name: "一键撤销" }) as HTMLButtonElement).disabled).toBe(false);
    expect(onUndo).toHaveBeenCalledExactlyOnceWith("m1");
    view.rerender(<WorkbenchMemoryProposal {...v6} state="retracted" version={7} />);
    view.rerender(<WorkbenchMemoryProposal {...v6} version={8} />);
    expect(screen.getByText("已撤销并清除索引")).toBeTruthy(); expect(screen.queryByText("V6 新版")).toBeNull();
    expect(screen.queryByText("report:v6")).toBeNull(); expect(screen.queryByRole("button", { name: "一键撤销" })).toBeNull();
  });

  it("preserves a committed snapshot when stale proposed props arrive without a 409", () => {
    const props = { memoryId: "m1", state: "committed" as const, version: 3, body: "V3 已确认", sourceRefs: ["report:v3"],
      onConfirm: vi.fn(), onEditAndConfirm: vi.fn(), onReject: vi.fn(), onUndo: vi.fn() };
    const view = render(<WorkbenchMemoryProposal {...props} />);
    view.rerender(<WorkbenchMemoryProposal {...props} state="proposed" version={2} body="V2 旧提议" sourceRefs={["report:v2"]} />);
    expect(screen.getByText("V3 已确认")).toBeTruthy(); expect(screen.getByText("report:v3")).toBeTruthy();
    expect(screen.getByRole("button", { name: "一键撤销" })).toBeTruthy();
    expect(screen.queryByText("V2 旧提议")).toBeNull(); expect(screen.queryByText("report:v2")).toBeNull();
    for (const name of ["确认", "修改后确认", "拒绝"]) expect(screen.queryByRole("button", { name })).toBeNull();
  });

  it("discards a stale non-terminal receipt after newer committed props arrive", async () => {
    const pending = deferred<AgentMemoryItem>(), onConfirm = vi.fn(() => pending.promise);
    const props = { memoryId: "m1", state: "proposed" as const, version: 3, body: "V3 待确认", sourceRefs: ["report:v3"], onConfirm, onUndo: vi.fn() };
    const view = render(<WorkbenchMemoryProposal {...props} />); await click("确认");
    view.rerender(<WorkbenchMemoryProposal {...props} state="committed" version={5} body="V5 最新正文" sourceRefs={["report:v5"]} />);
    await act(async () => pending.resolve(memory({ state: "committed", status: "confirmed", version: 4, body: "V4 滞后回执", sourceRefs: ["report:v4"] })));
    expect(screen.getByText("V5 最新正文")).toBeTruthy(); expect(screen.getByText("report:v5")).toBeTruthy();
    expect(screen.queryByText("V4 滞后回执")).toBeNull(); expect(screen.queryByText("report:v4")).toBeNull();
    expect((screen.getByRole("button", { name: "一键撤销" }) as HTMLButtonElement).disabled).toBe(false);
    expect(onConfirm).toHaveBeenCalledExactlyOnceWith("m1");
  });
});

describe("R2 finding 4: initial outline override releases subsequent controlled tabs", () => {
  it("syncs outline to original then validates locations when notes are selected", async () => {
    const notesApi = notesClient([note()]), onTabChange = vi.fn();
    function Controlled() {
      const [activeTab, setActiveTab] = useState<"original" | "outline" | "notes">("outline");
      return <><button onClick={() => setActiveTab("notes")}>Parent selects notes</button>{display({ enabled: true, notesApi, activeTab,
        onTabChange: next => { onTabChange(next); setActiveTab(next); } })}</>;
    }
    render(<Controlled />); await settle(); expect(onTabChange).toHaveBeenCalledWith("original");
    expect(screen.getByRole("tab", { name: "正文" }).getAttribute("aria-selected")).toBe("true");
    await click("Parent selects notes");
    expect(screen.getByRole("tab", { name: /笔记/ }).getAttribute("aria-selected")).toBe("true");
    expect(screen.getByText("我的私有想法")).toBeTruthy(); expect(requests("json")).toHaveLength(1);
  });
});

describe("R2 finding 5: subsection note counts and filters follow anchor scope", () => {
  it("matches exact RFC 6901 ancestors without matching sibling token prefixes", () => {
    const leaf = "/sections/0/subsections/0/paragraphs/2";
    expect(ancestorJsonPointers(leaf)).toEqual([leaf, "/sections/0/subsections/0/paragraphs", "/sections/0/subsections/0", "/sections/0/subsections", "/sections/0"]);
    expect(ancestorJsonPointers("/sections/a~1b~0c/paragraphs/0")).toContain("/sections/a~1b~0c");
    for (const invalid of ["", "plain", "/bad~escape"]) expect(ancestorJsonPointers(invalid)).toEqual([]);
    expect(isJsonPointerWithinScope(undefined, "/sections/0")).toBe(false);
    expect(isJsonPointerWithinScope("/sections/01", "/sections/0")).toBe(false);
    const item = note({ target: { reportId: "r1", sectionId: "/sections/0", anchor: encodeReportSelectionAnchor(leaf, selection().selectors) } });
    expect(noteMatchesSectionScope(item, "/sections/0")).toBe(true);
    expect(noteMatchesSectionScope(item, "/sections/0/subsections/0")).toBe(true);
    expect(noteMatchesSectionScope(item, "/sections/0/subsections/1")).toBe(false);
    expect(noteMatchesSectionScope({ target: { sectionId: "/sections/0", anchor: "wb-sel:invalid" } }, "/sections/0")).toBe(true);
  });

  it("persists L2 sectionId while counting and displaying the saved note in its subsection", async () => {
    const raw = { ...fixture, sections: [{ title: "Parent", subsections: [{ title: "Sub A", paragraphs: ["Subsection selected text"] }, { title: "Sub B", paragraphs: ["Sibling text"] }] }] };
    reportRead.mockImplementation(async (_s, _j, format) => blob(format === "html" ? "HTML" : raw));
    const writes: PrivateNoteUpsertEvent[] = [];
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async (_url, init) => {
      if (init?.method !== "PUT") return Response.json({ items: [], hasMore: false, nextCursor: null });
      const event = JSON.parse(String(init.body)) as PrivateNoteUpsertEvent; writes.push(event); return Response.json(receipt(event));
    });
    const notesApi = new WorkbenchNotesApi({ getCsrfToken: () => "test-csrf" }, { fetchImpl: fetcher });
    const view = render(display({ enabled: true, notesApi })); await settle(); await click("阅读与笔记");
    selectInReader(view.container, 0, 10, "/sections/0/subsections/0/paragraphs/0"); await click("仅高亮");
    expect(writes).toHaveLength(1); expect(writes[0].target.sectionId).toBe("/sections/0");
    expect(decodeReportSelectionAnchor(writes[0].target.anchor!)?.blockPointer).toBe("/sections/0/subsections/0/paragraphs/0");
    const subA = screen.getByRole("region", { name: "Sub A" }), subB = screen.getByRole("region", { name: "Sub B" });
    expect(within(subA).getByRole("button", { name: "关联笔记 (1)" })).toBeTruthy();
    expect(within(subB).getByRole("button", { name: "关联笔记 (0)" })).toBeTruthy();
    expect(screen.getByRole("group", { name: "Parent 操作" }).textContent).toContain("关联笔记 (1)");
    fireEvent.click(within(subA).getByRole("button", { name: "关联笔记 (1)" })); await settle();
    expect(screen.getByText("/sections/0/subsections/0")).toBeTruthy();
    expect(screen.getByRole("article", { name: "私有笔记" }).textContent).toContain("Subsection");
    expect(screen.queryByText("当前章节暂无笔记。")).toBeNull(); expect(screen.getByRole("tab", { name: /笔记/ }).getAttribute("aria-selected")).toBe("true");
  });
});

describe("R2 finding 6: retry identity follows uninterrupted selection and color intent", () => {
  it.each(["color", "selection", "collapse", "dismiss"] as const)("%s round trip invalidates identity but an immediate retry preserves it", async change => {
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async (_url, init) => {
      if (init?.method === "PUT") throw new TypeError("lost response");
      return Response.json({ items: [], hasMore: false, nextCursor: null });
    });
    const notesApi = new WorkbenchNotesApi({ getCsrfToken: () => "test-csrf" }, { fetchImpl: fetcher });
    const view = render(display({ enabled: true, notesApi })); await settle(); await click("阅读与笔记"); selectInReader(view.container);
    const writes = () => fetcher.mock.calls.filter(([, init]) => init?.method === "PUT").map(([, init]) => ({
      body: String(init!.body), id: (JSON.parse(String(init!.body)) as PrivateNoteUpsertEvent).externalNoteId, key: new Headers(init!.headers).get("Idempotency-Key"),
    }));
    await click("仅高亮"); await click("仅高亮"); expect(writes()[1]).toEqual(writes()[0]);
    if (change === "color") { await click("蓝色"); await click("黄色"); }
    else if (change === "selection") { selectInReader(view.container, 0, 1); selectInReader(view.container); }
    else if (change === "collapse") { window.getSelection()!.removeAllRanges(); fireEvent(document, new Event("selectionchange")); expect(screen.queryByRole("toolbar")).toBeNull(); selectInReader(view.container); }
    else { await click("取消"); selectInReader(view.container); }
    await click("仅高亮");
    expect(writes()[2].id).not.toBe(writes()[0].id); expect(writes()[2].key).not.toBe(writes()[0].key);
    const before = JSON.parse(writes()[0].body), after = JSON.parse(writes()[2].body);
    expect(after.target).toEqual(before.target); expect(after.color).toBe(before.color); expect(after.highlightText).toBe(before.highlightText);
    await click("仅高亮"); expect(writes()[3]).toEqual(writes()[2]);
  });
});

describe("R2 finding 7: completed request scopes release controllers and listeners", () => {
  it.each(["resolve", "reject", "abort", "already-aborted"] as const)("raceAbort removes its listener on %s", async outcome => {
    const controller = new AbortController(), pending = deferred<string>();
    const add = vi.spyOn(controller.signal, "addEventListener"), remove = vi.spyOn(controller.signal, "removeEventListener");
    if (outcome === "already-aborted") controller.abort();
    const result = raceAbort(pending.promise, controller.signal).then(value => value, cause => cause);
    if (outcome === "resolve") pending.resolve("done"); else if (outcome === "reject") pending.reject(new Error("failure")); else controller.abort();
    const settled = await result;
    expect(remove).toHaveBeenCalledExactlyOnceWith("abort", add.mock.calls[0][1]);
    if (outcome === "resolve") expect(settled).toBe("done");
    else if (outcome === "reject") expect(settled).toBeInstanceOf(Error);
    else expect(settled).toMatchObject({ name: "AbortError" });
    if (outcome.includes("abort")) { pending.reject(new Error("late failure")); await settle(); expect(remove).toHaveBeenCalledOnce(); }
  });

  it("releases completed read/download and notes controllers before unmount, including failures", async () => {
    const add = vi.spyOn(AbortSignal.prototype, "addEventListener"), remove = vi.spyOn(AbortSignal.prototype, "removeEventListener");
    const notesApi = notesClient();
    const view = render(display({ enabled: true, notesApi })); await settle();
    for (let round = 0; round < 3; round++) for (const format of ["HTML", "PDF", "JSON"]) await click(`下载 ${format}`);
    reportRead.mockRejectedValueOnce(new Error("download failed")); await click("下载 PDF"); await click("重试下载 PDF");
    reportRead.mockResolvedValueOnce({ text: () => Promise.reject(new Error("body failed")) } as Blob);
    await click("下载 HTML"); await click("重试下载 HTML");
    await click("阅读与笔记"); selectInReader(view.container); await click("仅高亮");
    const completedSignals = [...reportRead.mock.calls.map(call => call[3]!), notesApi.listItems.mock.calls[0][1]!, notesApi.upsertItem.mock.calls[0][1].signal!];
    expect(completedSignals.length).toBeGreaterThan(12);
    // Inspect before unmount: cleanup must happen as requests settle.
    const registrations = add.mock.calls.map((args, index) => ({ args, signal: add.mock.contexts[index] })).filter(({ args }) => args[0] === "abort");
    expect(registrations.length).toBeGreaterThan(12);
    for (const { args, signal } of registrations) {
      expect(remove.mock.calls.some((removed, index) => remove.mock.contexts[index] === signal && removed[0] === "abort" && removed[1] === args[1])).toBe(true);
    }
    view.unmount();
    // A retained controller would be aborted by AgentReportReader's teardown.
    for (const signal of completedSignals) expect(signal.aborted).toBe(false);
  });
});

describe("bundled topic report selection normalization", () => {
  it.each(["exact=discard", "pre=%ZZ", "suf=%FF", "%ZZ=discard", "%FF=discard", "exact=a=b", "pre", "%65xact=discard"])("preserves positions while discarding legacy context: %s", context => {
    const anchor = "wb-sel:v1?ptr=%2Fsections%2F0%2Fparagraphs%2F0&s=1&e=3";
    expect(normalizeReportTargetForWrite({ reportId: "r1", sectionId: "/sections/0", anchor: `${anchor}&${context}` })).toEqual({ reportId: "r1", sectionId: "/sections/0", anchor });
  });

  it.each(["ptr=%2Fsections%2F1", "s=1", "e=3", "%70tr=%2Fsections%2F0", "%73=1", "%65=3", "s=%ZZ", "e", "ptr=%FF"])("rejects duplicate or malformed retained positions: %s", extra => {
    const anchor = `wb-sel:v1?ptr=%2Fsections%2F0%2Fparagraphs%2F0&s=1&e=3&${extra}`;
    expect(normalizeReportTargetForWrite({ reportId: "r1", sectionId: "/sections/0", anchor }).anchor).toBe("/sections/0");
  });

  it("decodes retained parameter names independently of the highlight decoder", () => {
    const anchor = "wb-sel:v1?%70tr=%2Fsections%2F0%2Fparagraphs%2F0&%73=1&%65=3&pre=%ZZ";
    expect(decodeReportSelectionAnchor(anchor)).toBeNull();
    expect(normalizeReportTargetForWrite({ reportId: "r1", sectionId: "/sections/0", anchor }).anchor).toBe("wb-sel:v1?ptr=%2Fsections%2F0%2Fparagraphs%2F0&s=1&e=3");
  });

  it("falls back to the verified section when percent encoding exceeds the anchor limit", () => {
    const pointer = "/sections/0" + "/0".repeat(250);
    expect(normalizeReportTargetForWrite({ reportId: "r1", sectionId: "/sections/0", anchor: `wb-sel:v1?ptr=${pointer}&s=1&e=3` }).anchor).toBe("/sections/0");
  });

  it("preserves every selectable corpus pointer and its offsets across writes and restoration", () => {
    const reports = import.meta.glob("../../public/word-reports/topic-reports/**/report.json", { eager: true, import: "default" });
    expect(Object.keys(reports)).toHaveLength(4);
    let count = 0;
    for (const [path, raw] of Object.entries(reports)) {
      const report = model(raw);
      for (const block of Object.values(report.blocksByPointer)) {
        const end = Math.min(3, Array.from(block.canonicalText).length);
        const selectors: HighlightSelector[] = [{ type: "TextPositionSelector", start: 0, end }];
        const target = buildReportTargetPayload({ reportId: "r1", sectionId: block.sectionPointer, blockPointer: block.pointer, selectors });
        const clean = normalizeReportTargetForWrite(target, report);
        expect(clean, `${path}: ${block.pointer}`).toEqual(target);
        const decoded = decodeReportSelectionAnchor(clean.anchor)!;
        expect(decoded.blockPointer).toBe(block.pointer);
        expect(decoded.position).toEqual({ type: "TextPositionSelector", start: 0, end });
        expect(resolveHighlightInBlock({ blockPointer: decoded.blockPointer, blockText: report.blocksByPointer[decoded.blockPointer].canonicalText,
          highlightText: Array.from(block.canonicalText).slice(0, end).join(""), anchor: clean.anchor }).status).toBe("matched");
        count++;
      }
    }
    expect(count).toBe(394);
    for (const key of ["privateReportText", "__proto__", "constructor", "正文", "a~1b", "inclusionCriteriaInjected"]) {
      const pointer = `/methodology/${key}/0`;
      expect(reportLocationForWrite(pointer)).toBeNull();
      const target = buildReportTargetPayload({ reportId: "r1", sectionId: "/methodology", blockPointer: pointer, selectors: [{ type: "TextPositionSelector", start: 0, end: 3 }] });
      expect(normalizeReportTargetForWrite(target).anchor).toBe("/methodology");
    }
  });
});


describe("memory modal isolation ownership", () => {
  it.each(["attribute", "property"])("preserves foreign %s locks and restores only acquired background state", async kind => {
    const background = document.createElement("div"), foreign = document.createElement("div");
    background.setAttribute("aria-hidden", "false"); foreign.setAttribute("aria-hidden", "false");
    if (kind === "attribute") foreign.setAttribute("inert", "existing-owner");
    else foreign.inert = true;
    document.body.append(background, foreign);
    try {
      const view = render(<StrictMode>{memoryDisplay(memoryClient())}</StrictMode>); await settle();
      expect(background.hasAttribute("inert")).toBe(true); expect(background.getAttribute("aria-hidden")).toBe("true");
      expect(foreign.getAttribute("aria-hidden")).toBe("false");
      view.unmount();
      expect(background.hasAttribute("inert")).toBe(false); expect(background.getAttribute("aria-hidden")).toBe("false");
      if (kind === "attribute") expect(foreign.getAttribute("inert")).toBe("existing-owner");
      else expect(foreign.inert).toBe(true);
      expect(foreign.getAttribute("aria-hidden")).toBe("false");
    } finally { background.remove(); foreign.remove(); }
  });
});

describe("silent memory privacy and race boundaries", () => {
  it("does not offer proposal confirmation or a mode switch", async () => {
    const client = memoryClient([memory(), memory({ memoryId: "pending", body: "UNSAVED", state: "proposed", status: "proposed" })]);
    render(memoryDisplay(client)); await settle(); expect(screen.getAllByRole("article")).toHaveLength(1);
    expect(screen.queryByText("UNSAVED")).toBeNull(); expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("button", { name: "确认" })).toBeNull(); expect(client.setSessionMemoryMode).not.toHaveBeenCalled();
  });
  it.each(["list", "edit", "delete"] as const)("client rotation aborts %s and discards its late receipt", async action => {
    const client = memoryClient(), pending = deferred<void>(), onMemoryChanged = vi.fn();
    const view = render(memoryDisplay(client, { onMemoryChanged })); await settle();
    let signal: AbortSignal;
    if (action === "list") { client.listMemories.mockImplementationOnce(async (_filter, s) => { signal = s!; await pending.promise; return { items: [memory({ body: "LATE PRIVATE" })], limit: 100, offset: 0, hasMore: false }; }); await click("刷新记忆"); }
    if (action === "edit") { client.editMemory.mockImplementationOnce(async (_id, _body, s) => { signal = s!; await pending.promise; return memory({ body: "LATE PRIVATE" }); }); await click("编辑正文"); await click("保存修改"); }
    if (action === "delete") { client.deleteMemory.mockImplementationOnce(async (_id, s) => { signal = s!; await pending.promise; return memory({ state: "retracted", status: "retracted" }); }); await click("删除"); }
    const next = memoryClient([memory({ memoryId: "new", body: "NEW OWNER" })]); view.rerender(memoryDisplay(next, { onMemoryChanged }));
    expect(signal!.aborted).toBe(true); await act(async () => pending.resolve()); await settle();
    expect(screen.getByText("NEW OWNER")).toBeTruthy(); expect(screen.queryByText("LATE PRIVATE")).toBeNull(); expect(screen.queryByText("记忆正文 ONE")).toBeNull(); expect(onMemoryChanged).not.toHaveBeenCalled();
  });
  it.each(["save", "edit", "delete", "refresh"] as const)("checks live authorization before %s", async action => {
    let epoch = 0; const client = Object.assign(memoryClient(), { currentAuthEpoch: () => epoch }), onAuthLost = vi.fn();
    const view = render(memoryDisplay(client, { onAuthLost })); await settle(); await click("编辑正文");
    fireEvent.change(screen.getByLabelText("记忆正文"), { target: { value: "PRIVATE DRAFT" } }); epoch++;
    fireEvent.click(screen.getByRole("button", { name: { save: "保存修改", edit: "编辑正文", delete: "删除", refresh: "刷新记忆" }[action] }));
    expect(screen.getByText("访问已停止，当前记忆列表已清空。")).toBeTruthy(); expect(view.container.textContent).not.toContain("PRIVATE DRAFT"); expect(view.container.textContent).not.toContain("report:r1");
    expect(client.editMemory).not.toHaveBeenCalled(); expect(client.deleteMemory).not.toHaveBeenCalled(); expect(onAuthLost).toHaveBeenCalledOnce();
  });
  it.each(["list", "save", "delete"] as const)("evicts private state if auth changes while %s is pending", async action => {
    let epoch = 0; const client = Object.assign(memoryClient(), { currentAuthEpoch: () => epoch }), pending = deferred<void>(), onAuthLost = vi.fn(), onMemoryChanged = vi.fn();
    render(memoryDisplay(client, { onAuthLost, onMemoryChanged })); await settle();
    if (action === "list") { client.listMemories.mockImplementationOnce(async () => { await pending.promise; return { items: [memory()], limit: 100, offset: 0, hasMore: false }; }); await click("刷新记忆"); }
    if (action === "save") { client.editMemory.mockImplementationOnce(async () => { await pending.promise; return memory(); }); await click("编辑正文"); await click("保存修改"); }
    if (action === "delete") { client.deleteMemory.mockImplementationOnce(async () => { await pending.promise; return memory({ state: "retracted", status: "retracted" }); }); await click("删除"); }
    epoch++; await act(async () => pending.resolve()); expect(screen.queryByText("记忆正文 ONE")).toBeNull(); expect(screen.queryByText("report:r1")).toBeNull(); expect(onAuthLost).toHaveBeenCalledOnce(); expect(onMemoryChanged).not.toHaveBeenCalled();
  });
  it.each(["retracted", "deletedAt"] as const)("a %s tombstone stays hidden after higher-version stale lists", async marker => {
    const client = memoryClient(), view = render(memoryDisplay(client)); await settle();
    client.listMemories.mockResolvedValueOnce({ items: [memory(marker === "retracted" ? { state: "retracted", status: "retracted" } : { deletedAt: new Date(NOW).toISOString() })], limit: 100, offset: 0, hasMore: false });
    await click("刷新记忆"); client.listMemories.mockResolvedValue({ items: [memory({ version: 99 })], limit: 100, offset: 0, hasMore: false });
    await click("刷新记忆"); fireEvent.change(screen.getByLabelText("类型"), { target: { value: "conclusion" } }); await settle();
    expect(screen.queryByRole("article")).toBeNull(); expect(view.container.textContent).not.toContain("记忆正文 ONE"); expect(view.container.textContent).not.toContain("report:r1"); expect(screen.queryByLabelText("状态")).toBeNull();
  });
  it.each(["list", "edit"] as const)("preserves committed version watermarks from %s", async origin => {
    const client = memoryClient([memory({ version: origin === "list" ? 5 : 3 })]); render(memoryDisplay(client)); await settle();
    if (origin === "edit") { client.editMemory.mockResolvedValue(memory({ version: 5 })); await click("编辑正文"); await click("保存修改"); }
    for (const item of [memory({ version: 4 }), memory({ version: 6, state: "proposed", status: "proposed" })]) { client.listMemories.mockResolvedValue({ items: [item], limit: 100, offset: 0, hasMore: false }); await click("刷新记忆"); expect(screen.queryByRole("article")).toBeNull(); }
    client.listMemories.mockResolvedValue({ items: [memory({ version: 7, body: "NEWER" })], limit: 100, offset: 0, hasMore: false }); await click("刷新记忆"); expect(screen.getByText("NEWER")).toBeTruthy();
  });
  it.each(["search", "type", "event"] as const)("a %s refresh cancels old list pages", async reason => {
    const client = memoryClient(), pending = deferred<Awaited<ReturnType<MemoryClientLike["listMemories"]>>>(), view = render(memoryDisplay(client)); await settle();
    client.listMemories.mockReturnValueOnce(pending.promise); await click("刷新记忆"); const signal = client.listMemories.mock.calls.at(-1)![1]!;
    if (reason === "search") fireEvent.change(screen.getByLabelText("搜索记忆"), { target: { value: "new" } });
    if (reason === "type") fireEvent.change(screen.getByLabelText("类型"), { target: { value: "preference" } });
    if (reason === "event") view.rerender(memoryDisplay(client, { refreshKey: 1 }));
    await settle(); expect(signal.aborted).toBe(true); await act(async () => pending.resolve({ items: [memory({ body: "STALE PAGE" })], limit: 100, offset: 0, hasMore: false })); expect(screen.queryByText("STALE PAGE")).toBeNull();
  });
});
