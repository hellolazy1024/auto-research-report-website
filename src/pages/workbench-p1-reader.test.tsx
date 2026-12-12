// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useRef, useState } from "react";
import sparse from "./__fixtures__/quality-diag-report.json";
import WorkbenchAgentComposer from "./WorkbenchAgentComposer";
import WorkbenchProjectReports from "./WorkbenchProjectReports";
import WorkbenchReportOutline from "./WorkbenchReportOutline";
import WorkbenchReportOverview from "./WorkbenchReportOverview";
import WorkbenchStructuredReport from "./WorkbenchStructuredReport";
import WorkbenchReportPanel from "./WorkbenchReportPanel";
import { parseJob, WorkbenchApi, type Job } from "./workbench-api";
import { createInitialAgentWorkspaceState, DEFAULT_PROJECT_SETTINGS } from "./workbench-agent-state";
import type { StructuredReferenceChip } from "./workbench-agent-contracts";
import { parseStructuredReport } from "./workbench-report-model";
import { reportDisplayTitle } from "./workbench-report-presentation";
import { reportSourceMaterials } from "./workbench-report-sources";
import { buildSelectionSelectors, captureDomSelection, decodeReportSelectionAnchor, encodeReportSelectionAnchor } from "./WorkbenchReportSelection";

function report(raw: unknown = sparse) {
  const result = parseStructuredReport(raw, { reportId: "r1" });
  if (!result.ok) throw new Error(result.error);
  return result.report;
}
function select(container: HTMLElement, first: Text, start: number, last: Text, end: number) {
  const range = document.createRange(); range.setStart(first, start); range.setEnd(last, end);
  window.getSelection()!.removeAllRanges(); window.getSelection()!.addRange(range);
  return captureDomSelection(container)!;
}
function defaultText(container: HTMLElement) {
  const copy = container.cloneNode(true) as HTMLElement;
  copy.querySelectorAll("details").forEach(element => element.remove());
  return copy.textContent!;
}
let api: WorkbenchApi;
let scrollIntoView: ReturnType<typeof vi.fn>;
beforeEach(async () => {
  const bufferModule = "node:buffer";
  const { Blob: FetchBlob } = await import(/* @vite-ignore */ bufferModule);
  vi.stubGlobal("Blob", FetchBlob);
  api = new WorkbenchApi();
  vi.spyOn(api, "report").mockImplementation(async () => new Response(JSON.stringify(sparse)).blob());
  scrollIntoView = vi.fn(function (this: HTMLElement) { const panel = this.closest<HTMLElement>('[role="tabpanel"]'); if (panel) panel.scrollTop = 888; });
  Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { configurable: true, value: scrollIntoView });
});
afterEach(() => { cleanup(); window.getSelection()?.removeAllRanges(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("P1 reader: synthetic sparse report and retained note coordinates", () => {
  it("uses a public synthetic fixture with consistent source references and sparse boundaries", () => {
    expect(sparse.abstract).toBe(""); expect(sparse.sections).toEqual([]); expect(sparse.papers).toEqual([]);
    expect(sparse.prProgress).toHaveLength(1); expect(sparse.pullRequests).toHaveLength(1); expect(sparse.gaps).toHaveLength(2);
    expect(sparse.pendingPRIds).toEqual([]); expect(sparse.researchQuestions).toEqual([]); expect(sparse.taxonomy).toEqual([]);
    expect(Array.from(sparse.query).length).toBeGreaterThan(36);
    expect(sparse.version).toBe("synthetic-sparse-v1"); expect(sparse.generation.capturedAt).toBe("2000-01-01T00:00:00Z");
    expect(sparse.pullRequests[0].id).toBe("fixture-pr-1");
    expect(sparse.prProgress[0].url).toBe("https://example.org/org/repo/pull/101");
    const sources = sparse.references.map(source => source.id);
    for (const item of [...sparse.prProgress, ...sparse.gaps]) for (const id of item.sourceIds) expect(sources).toContain(id);
    expect(sparse.prProgress[0].relevance).toBe("direct"); expect(sparse.limitations.length).toBeGreaterThan(0);
  });
  it("shows sparse status before PRs/gaps, then methods, limitations and references", () => {
    const { container } = render(<WorkbenchStructuredReport report={report()} canWriteNotes={false} />);
    const pointers = [...container.querySelectorAll("[data-section-pointer]")].map(element => element.getAttribute("data-section-pointer"));
    expect(pointers).toEqual(["/prProgress", "/pullRequests", "/gaps", "/methodology", "/limitations", "/references"]);
    const notice = screen.getByRole("status");
    expect(notice.textContent).toContain("未提供摘要或完整章节");
    expect(notice.compareDocumentPosition(container.querySelector('[data-section-pointer="/prProgress"]')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByRole("heading", { name: "局限与不足" })).toBeTruthy();
    expect(container.querySelector('[data-section-pointer="/limitations"]')?.textContent).toContain(sparse.limitations[0]);
  });
  it("keeps conclusions and chapters ahead of materials and does not flag a complete body", () => {
    const { container } = render(<WorkbenchStructuredReport report={report({ ...sparse, abstract: "完整摘要", summary: "结论", sections: [{ title: "正文", paragraphs: ["正文材料"] }] })} canWriteNotes={false} />);
    const pointers = [...container.querySelectorAll("[data-section-pointer]")].map(element => element.getAttribute("data-section-pointer"));
    expect(pointers.slice(0, 4)).toEqual(["/abstract", "/summary", "/sections/0", "/prProgress"]);
    expect(screen.queryByText(/未提供摘要或完整章节/)).toBeNull();
  });
  it("uses Chinese reading labels while preserving original keys in folded details", () => {
    const { container } = render(<WorkbenchStructuredReport report={report()} canWriteNotes={false} />);
    const visible = defaultText(container);
    for (const key of ["effects_and_limits", "optimization:", "problem:", "evidenceLevel", "relevanceReason", "relevance: direct", "observation:", "question:", "validation:", "scope:", "searchDate", "searchStrategy"]) expect(visible).not.toContain(key);
    for (const label of ["效果与边界", "优化方法", "研究问题", "证据依据", "相关原因", "直接相关", "已有观察", "验证方法", "检索策略"]) expect(visible).toContain(label);
    const details = container.querySelector('[data-section-pointer="/prProgress"] details') as HTMLDetailsElement;
    expect(details.open).toBe(false); expect(details.textContent).toContain("effects_and_limits"); expect(details.textContent).toContain("relevanceReason");
  });
  it("shows a deterministic short title and expands the full untouched query", () => {
    const original = JSON.stringify(sparse), short = reportDisplayTitle(sparse.title, sparse.query);
    const { container } = render(<WorkbenchStructuredReport report={report()} canWriteNotes={false} />);
    expect(Array.from(short).length).toBeLessThanOrEqual(36);
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(short);
    const details = container.querySelector("header details") as HTMLDetailsElement;
    expect(details.open).toBe(false); fireEvent.click(within(details).getByText("报告信息"));
    expect(details.open).toBe(true); expect(details.textContent).toContain(sparse.query);
    expect(JSON.stringify(sparse)).toBe(original);
    expect(reportDisplayTitle("独立研究短标题", sparse.query)).toBe("独立研究短标题");
    expect(reportDisplayTitle("一份有意写得很长且不同于提问的独立研究报告标题，仍然保留完整标题", "另一条问题")).not.toContain("…");
  });
  it("also localizes nested paper screening labels without rewriting their canonical text", () => {
    const parsed = report({ papers: [{ title: "论文", abstract: "论文摘要", triage: { relevance: "direct", reason: "有直接证据" } }] });
    const { container } = render(<WorkbenchStructuredReport report={parsed} canWriteNotes={false} />);
    expect(defaultText(container)).toContain("筛选结果：相关程度：直接相关; 原因：有直接证据");
    expect(defaultText(container)).not.toContain("relevance: direct");
    expect(parsed.blocksByPointer["/papers/0"].canonicalText).toContain("triage: relevance: direct; reason: 有直接证据");
  });
  it("uses the existing selectable title as the card heading when the report text already includes it", () => {
    const title = "现有报告条目";
    const parsed = report({
      prProgress: [{ title, problem: "原文观察", sourceIds: ["pr-1"] }],
      references: [{ id: "pr-1", title, url: "https://example.org/pr-1" }],
    });
    const { container } = render(<WorkbenchStructuredReport report={parsed} canWriteNotes />);
    const card = container.querySelector('[data-section-pointer="/prProgress"] article')!;
    const heading = within(card as HTMLElement).getByRole("heading", { name: title });
    expect(within(card as HTMLElement).getByRole("link", { name: "pr-1" })).toBeTruthy();
    const node = heading.querySelector("span")!.firstChild as Text;
    expect(defaultText(card as HTMLElement).split(title)).toHaveLength(2);
    const selected = select(container, node, 0, node, node.length);
    expect(selected.blockPointer).toBe("/prProgress/0");
    expect(selected.exact).toBe(title);
    expect(selected.startCodePoint).toBe(0);
  });
  it("keeps new structured keys and unknown enum tokens in details while preserving literal code and old selectors", () => {
    const label = "validationProtocol: ";
    const value = "需在相同负载下复测";
    const raw = { sections: [{ title: "测试条件", paragraphs: [
      { text: "已有观察", evidenceLevel: "future_evidence", validationProtocol: value },
      [{ text: "status: open", code: true }],
    ] }] };
    const parsed = report(raw);
    const pointer = "/sections/0/paragraphs/0";
    const text = `text: 已有观察\nevidenceLevel: future_evidence\n${label}${value}`;
    expect(parsed.blocksByPointer[pointer].canonicalText).toBe(text);
    const start = text.indexOf(label);
    const selectors = buildSelectionSelectors(text, start, start + label.length + value.length);
    const { container } = render(<WorkbenchStructuredReport report={parsed} canWriteNotes
      highlights={[{ id: "legacy-field", color: "yellow", highlightText: label + value, anchor: encodeReportSelectionAnchor(pointer, selectors) }]} />);
    const visible = defaultText(container);
    expect(visible).toContain("证据依据：未识别的取值");
    expect(visible).toContain(`补充信息：${value}`);
    expect(visible).not.toMatch(/validationProtocol|future_evidence/);
    expect(container.querySelector("code")?.textContent).toBe("status: open");
    expect([...container.querySelectorAll('mark[data-note-id="legacy-field"]')].map(mark => mark.textContent).join("")).toBe(`补充信息：${value}`);
    const body = container.querySelector(`[data-report-pointer="${pointer}"]`)!;
    const displayLabel = body.querySelector('[data-report-canonical-text="validationProtocol: "]')!;
    const end = displayLabel.parentElement!.nextElementSibling!.firstChild as Text;
    const captured = select(container, displayLabel.firstChild as Text, 0, end, end.length);
    expect([captured.blockPointer, captured.exact]).toEqual([pointer, label + value]);
    fireEvent.click(screen.getByText("结构化字段"));
    expect(screen.getByText(/validationProtocol: 需在相同负载下复测/).textContent).toBe(text);
  });
  it("restores legacy highlights at their original pointer and offsets after localization", () => {
    const parsed = report(), pointer = "/prProgress/0", text = parsed.blocksByPointer[pointer].canonicalText;
    expect(text.startsWith(sparse.prProgress[0].title + "\neffects_and_limits: ")).toBe(true);
    const start = text.indexOf(sparse.prProgress[0].effects_and_limits), exact = "合成测量示例";
    const selectors = buildSelectionSelectors(text, start, start + exact.length), anchor = encodeReportSelectionAnchor(pointer, selectors);
    const { container } = render(<WorkbenchStructuredReport report={parsed} canWriteNotes highlights={[{ id: "old-note", color: "yellow", highlightText: exact, anchor, reportVersion: sparse.version }]} />);
    expect(container.querySelector('[data-report-pointer="/prProgress/0"] mark')?.textContent).toBe(exact);
    const labelStart = text.indexOf("effects_and_limits"), labelSelectors = buildSelectionSelectors(text, labelStart, labelStart + 17);
    cleanup();
    const labelView = render(<WorkbenchStructuredReport report={parsed} canWriteNotes highlights={[{ id: "old-key-note", color: "blue", highlightText: labelSelectors[0].exact, anchor: encodeReportSelectionAnchor(pointer, labelSelectors) }]} />);
    expect(labelView.container.querySelector('mark[data-note-id="old-key-note"]')?.textContent).toContain("效果与边界");
  });
  it("captures selections across translated labels in the unchanged canonical coordinate space", () => {
    const parsed = report(), pointer = "/prProgress/0", canonical = parsed.blocksByPointer[pointer].canonicalText;
    const { container } = render(<WorkbenchStructuredReport report={parsed} canWriteNotes />);
    const block = container.querySelector('[data-report-pointer="/prProgress/0"]')!;
    const label = [...block.querySelectorAll<HTMLElement>("[data-report-canonical-text]")].find(element => element.textContent === "效果与边界：")!;
    const body = label.parentElement!.nextElementSibling!.firstChild as Text;
    const captured = select(container, body, 0, body, 6);
    expect(captured.blockPointer).toBe(pointer); expect(captured.exact).toBe(sparse.prProgress[0].effects_and_limits.slice(0, 6));
    expect(captured.startCodePoint).toBe(Array.from(canonical.slice(0, canonical.indexOf(sparse.prProgress[0].effects_and_limits))).length);
    const spanning = select(container, label.firstChild as Text, 0, body, 6);
    expect(spanning.exact).toBe("effects_and_limits: " + body.data.slice(0, 6));
  });
});

describe("P1 audit regressions: report dictionaries and sparse content", () => {
  it.each(["__proto__", "constructor", "toString", "hasOwnProperty", "unknown_fixture_value"])("renders unknown title and field value %s without dropping text", value => {
    const renderError = vi.spyOn(console, "error");
    const parsed = report({ title: "合成报告", sections: [{ title: value, paragraphs: [value, `problem: ${value}`] }], prProgress: [{ title: "合成条目", problem: value }] });
    const { container } = render(<WorkbenchStructuredReport report={parsed} canWriteNotes={false} />);
    expect(screen.getByRole("heading", { level: 2, name: value }).textContent).toBe(value);
    expect(container.querySelector('[data-report-pointer="/sections/0/paragraphs/0"]')?.textContent).toBe(value);
    expect(container.querySelector('[data-report-pointer="/sections/0/paragraphs/1"]')?.textContent).toBe(`研究问题：${value}`);
    expect(defaultText(container)).toContain(`研究问题：${value}`);
    expect(parsed.blocksByPointer["/sections/0/paragraphs/1"].canonicalText).toBe(`problem: ${value}`);
    expect(renderError).not.toHaveBeenCalled();
  });
  it.each<{ name: string; raw: unknown; materials: string[] }>([
    { name: "empty", raw: {}, materials: [] },
    { name: "summary", raw: { summary: "合成结论" }, materials: ["研究结论"] },
    { name: "papers", raw: { papers: [{ title: "合成论文", abstract: "合成论文摘要" }] }, materials: ["相关论文"] },
    { name: "PRs and gaps", raw: { prProgress: [{ title: "合成 PR", problem: "缓存问题" }], gaps: [{ title: "合成假设", question: "缓存策略是否稳定？" }] }, materials: ["PR 进展", "待验证问题"] },
  ])("describes only the available materials for a sparse $name report", ({ raw, materials }) => {
    render(<WorkbenchStructuredReport report={report(raw)} canWriteNotes={false} />);
    const notice = screen.getByRole("status").textContent!;
    if (!materials.length) expect(notice).toContain("暂无可阅读内容");
    else {
      expect(notice).toContain("未提供摘要或完整章节");
      for (const material of materials) expect(notice).toContain(material);
    }
    for (const absent of ["研究结论", "相关论文", "PR 进展", "待验证问题"].filter(label => !materials.includes(label))) expect(notice).not.toContain(absent);
  });
});

describe("P1 audit regressions: translated selection boundaries", () => {
  const canonical = "prefix\nproblem: body😀alpha", pointer = "/sections/0/paragraphs/0";
  function selectionFixture() {
    const parsed = report({ sections: [{ title: "合成选区", paragraphs: [canonical] }] });
    const { container } = render(<WorkbenchStructuredReport report={parsed} canWriteNotes />);
    const block = container.querySelector(`[data-report-pointer="${pointer}"]`)!;
    const label = block.querySelector<HTMLElement>("[data-report-canonical-text]")!;
    return { container, block, label, prefix: block.firstChild!.firstChild as Text, body: label.parentElement!.nextElementSibling!.firstChild as Text };
  }
  function capture(container: HTMLElement, first: Node, start: number, last: Node, end: number, reverse: boolean) {
    const selection = window.getSelection()!;
    selection.setBaseAndExtent(reverse ? last : first, reverse ? end : start, reverse ? first : last, reverse ? start : end);
    return captureDomSelection(container)!;
  }
  function expectSelection(captured: ReturnType<typeof capture>, exact: string, start: number, end: number) {
    expect(captured).not.toBeNull(); expect(captured.exact).toBe(exact); expect(captured.blockPointer).toBe(pointer);
    expect(captured.startCodePoint).toBe(start); expect(captured.endCodePoint).toBe(end);
    expect(captured.selectors).toEqual(buildSelectionSelectors(canonical, Array.from(canonical).slice(0, start).join("").length, Array.from(canonical).slice(0, end).join("").length));
    expect(captured.anchor.startsWith("wb-sel:v1?")).toBe(true);
    expect(decodeReportSelectionAnchor(captured.anchor)?.blockPointer).toBe(pointer);
  }
  it.each([false, true])("excludes a label when start is exactly at its text end (reverse=%s)", reverse => {
    const { container, label, body } = selectionFixture();
    const captured = capture(container, label.firstChild!, label.textContent!.length, body, 4, reverse);
    expect(window.getSelection()!.toString()).toBe("body");
    expectSelection(captured, "body", 16, 20);
  });
  it.each([false, true])("excludes a label when end is exactly at its text start (reverse=%s)", reverse => {
    const { container, label, prefix } = selectionFixture();
    const captured = capture(container, prefix, 0, label.firstChild!, 0, reverse);
    expect(window.getSelection()!.toString()).toBe("prefix\n");
    expectSelection(captured, "prefix\n", 0, 7);
  });
  it.each([false, true])("retains emoji code point offsets beside a translated label (reverse=%s)", reverse => {
    const { container, body } = selectionFixture();
    expectSelection(capture(container, body, 4, body, 6, reverse), "😀", 20, 21);
  });
  it("expands only a positive overlap with the label to its canonical span", () => {
    const { container, label, body } = selectionFixture();
    expectSelection(capture(container, label.firstChild!, 1, body, 6, false), "problem: body😀", 7, 21);
  });
  it("keeps element child offsets and ignored nodes at translated boundaries", () => {
    const { container, block, label, body } = selectionFixture();
    const ignored = document.createElement("span"); ignored.dataset.selectionIgnore = "true"; ignored.textContent = "忽略控件";
    block.insertBefore(ignored, label.parentElement);
    expectSelection(capture(container, label, label.childNodes.length, body, 4, false), "body", 16, 20);
    expectSelection(capture(container, block, 0, label, 0, false), "prefix\n", 0, 7);
    expectSelection(capture(container, block, 2, body, 4, false), "problem: body", 7, 20);
  });
});

const job = (id = "j1"): Job => ({ id, reportId: id, studyId: "p1", number: 1, query: sparse.query, days: 30, status: "complete", report: { html: "report.html", json: "report.json" }, userReadableUntil: "2099-01-01T00:00:00Z" } as Job);
function panel(selected = job()) { return <WorkbenchReportPanel api={api} available job={selected} jobId={selected.id} jobs={[selected]} onSelect={vi.fn()} context="测试" onClose={vi.fn()} agent={{ enabled: true, defaultStructured: true }} />; }
async function loaded() { await waitFor(() => expect(screen.getByRole("heading", { level: 1 })).toBeTruthy()); }
function scroll(panel: HTMLElement, top: number) { panel.scrollTop = top; fireEvent.scroll(panel); }

describe("report titles across the workspace", () => {
  const query = "在多轮对话、长上下文和混合请求形态的测试中比较不同缓存淘汰策略在可重复运行下的表现，并保留可以直接搜索的尾部关键词原文。";
  const short = reportDisplayTitle(query);

  it("prefers the producer-projected title in the reader header and selector", async () => {
    const selected = { ...job(), query, title: "固定负载下的缓存淘汰对比" };
    const { container } = render(panel(selected));
    await loaded();
    expect(container.querySelector(".wb-report-panel-heading h2")?.textContent).toBe(selected.title);
    expect(screen.getByRole("option").textContent).toBe(`报告 #1 · ${selected.title}`);
  });

  it("preserves the opaque report revision from the job API for references without loading report JSON", () => {
    const wireJob = { id: "r1", studyId: "s1", number: 7, query, createdAt: "2026-12-07T10:00:00Z", days: 30, status: "complete" };
    expect(parseJob({ ...wireJob, reportVersion: "published-revision-2026-12-07" }, "s1").reportVersion)
      .toBe("published-revision-2026-12-07");
    expect(parseJob(wireJob, "s1").reportVersion).toBeUndefined();
    expect(parseJob({ ...wireJob, reportVersion: "invalid\nrevision" }, "s1").reportVersion).toBeUndefined();
  });

  it("uses short titles in both report lists while keeping the full query searchable", async () => {
    const title = "生产端专题标题";
    const selected = { ...job(), query, title, createdAt: "2026-12-07T10:00:00Z", conversationId: "c1" };
    const onOpen = vi.fn();
    const { unmount } = render(<WorkbenchProjectReports api={api} projectId="p1" jobs={[selected]} available onOpen={onOpen} onDeleted={vi.fn()} />);
    fireEvent.change(screen.getByRole("searchbox", { name: "搜索报告名称" }), { target: { value: "尾部关键词" } });
    const row = screen.getByRole("button", { name: `报告 #1 · ${title}` });
    expect(row.getAttribute("title")).toBe(query);
    fireEvent.change(screen.getByRole("searchbox", { name: "搜索报告名称" }), { target: { value: title } });
    expect(screen.getByRole("button", { name: `报告 #1 · ${title}` })).toBe(row);
    fireEvent.click(row);
    expect(onOpen).toHaveBeenCalledWith("j1");
    unmount();

    vi.spyOn(api, "ownerReports").mockResolvedValue({ items: [selected] });
    render(<WorkbenchReportOverview api={api} available revision={0} deletedReports={new Set()} onOpen={onOpen}
      onClose={vi.fn()} onSource={vi.fn()} onArchives={vi.fn()} />);
    const displayed = await screen.findByText(title, { selector: "strong" });
    expect(displayed.closest("button")?.getAttribute("title")).toBe(query);
  });

  it("shows a short reference label while selecting the original report and full query", () => {
    const reference: StructuredReferenceChip = { id: "report:r1", kind: "report", label: query, reportId: "r1", reportVersion: "v1" };
    const another: StructuredReferenceChip = { ...reference, id: "report:r2", reportId: "r2", label: query.replace("尾部关键词原文", "另一份测量结果") };
    const onAddReference = vi.fn();
    function Composer() {
      const [composer, setComposer] = useState(createInitialAgentWorkspaceState().composer);
      return <WorkbenchAgentComposer composer={composer} streaming={false} textareaRef={useRef<HTMLTextAreaElement>(null)}
        reports={[{ reference, number: 1 }, { reference: another, number: 2 }]} sections={[]} settings={DEFAULT_PROJECT_SETTINGS}
        onChange={change => setComposer(current => ({ ...current, ...change }))}
        onSelectSkill={vi.fn()} onAddReference={selected => {
          onAddReference(selected);
          setComposer(current => ({ ...current, references: [selected] }));
        }} onSend={vi.fn()} onCancelTurn={vi.fn()} />;
    }
    render(<Composer />);
    const input = screen.getByRole("textbox", { name: "消息" });
    fireEvent.change(input, { target: { value: "@" } });
    expect(screen.getAllByRole("option", { name: `@报告：${short}` }).map(option => option.getAttribute("aria-description")))
      .toEqual(["报告 #1", "报告 #2"]);
    fireEvent.change(input, { target: { value: "@#2" } });
    expect(screen.getByRole("option", { name: `@报告：${short}` }).getAttribute("title")).toBe(another.label);
    fireEvent.change(input, { target: { value: "@尾部关键词" } });
    const option = screen.getByRole("option", { name: `@报告：${short}` });
    expect(option.getAttribute("title")).toBe(query);
    fireEvent.click(option);
    expect(onAddReference).toHaveBeenCalledWith(reference);
    const chip = screen.getByText(short).closest<HTMLElement>("[data-ref-id]")!;
    expect(chip.getAttribute("title")).toBe(query);
    expect(within(chip).getByText("#1")).toBeTruthy();
  });

  it("keeps the original query available for reports whose JSON only supplied a title", async () => {
    const archiveTitle = "独立归档标题";
    vi.mocked(api.report).mockResolvedValue(new Blob([JSON.stringify({ title: archiveTitle, abstract: "摘要" })]));
    render(panel({ ...job(), query }));
    await loaded();
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(archiveTitle);
    fireEvent.click(screen.getByRole("tab", { name: "要点" }));
    fireEvent.click(screen.getByText("报告信息与统计"));
    const info = screen.getByText("完整原始提问：").parentElement!;
    expect(info.textContent).toContain(query);
    expect(screen.getByText("归档标题：").parentElement?.textContent).toContain(archiveTitle);
  });
});

describe("report overview", () => {
  it("puts existing findings, limitations and source links before navigation, and jumps to the exact excerpt", async () => {
    const tldr = "在固定并发下观察到缓存占用变化，跨设备效果待验证。";
    const limits = "该实验仅覆盖单卡环境。";
    const secondLimit = "性能结论仅适用于固定批大小。";
    vi.mocked(api.report).mockResolvedValue(new Blob([JSON.stringify({
      ...sparse,
      tldr: { text: tldr, sourceIds: ["fixture-pr-1", "unregistered"] },
      summary: "供读者向下查阅的详细总结。",
      limitations: [limits, secondLimit],
    })]));
    const { container } = render(panel());
    await loaded();
    fireEvent.click(screen.getByRole("tab", { name: "要点" }));

    const overview = screen.getByRole("region", { name: "核心发现与证据边界" });
    const reading = within(overview);
    expect(reading.getByRole("heading", { name: "核心发现" })).toBeTruthy();
    expect(reading.getByText(tldr)).toBeTruthy();
    expect(reading.getByText(limits)).toBeTruthy();
    expect(reading.getByText(secondLimit)).toBeTruthy();
    expect(reading.getByText(sparse.gaps[0].question)).toBeTruthy();
    expect(reading.getByText("unregistered · 来源待核对")).toBeTruthy();
    expect(reading.getAllByRole("link", { name: /fixture-pr-1/ })[0].getAttribute("href")).toBe(sparse.prProgress[0].url);
    expect(reading.queryByText("供读者向下查阅的详细总结。")).toBeNull();
    for (const control of [screen.getByRole("search"), screen.getByRole("region", { name: "目录（TOC）" })]) {
      expect(overview.compareDocumentPosition(control) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    expect(screen.getByText("报告信息与统计").closest("details")?.open).toBe(false);
    const finding = reading.getByRole("group", { name: "核心结论 操作" });
    fireEvent.click(within(finding).getByRole("button", { name: "定位原文" }));
    expect(screen.getByRole("tab", { name: "正文" }).getAttribute("aria-selected")).toBe("true");
    expect(scrollIntoView.mock.instances.at(-1)).toBe(container.querySelector('[data-report-pointer="/tldr/text"]'));
    fireEvent.click(screen.getByRole("tab", { name: "要点" }));
    const restoredOverview = within(screen.getByRole("region", { name: "核心发现与证据边界" }));
    const secondBoundary = restoredOverview.getByText(secondLimit).parentElement!;
    fireEvent.click(within(secondBoundary).getByRole("button", { name: "定位原文" }));
    expect(scrollIntoView.mock.instances.at(-1)).toBe(container.querySelector('[data-report-pointer="/limitations/1"]'));
  });

  it("states the gap for a sparse report and keeps its research questions separate from findings", () => {
    render(<WorkbenchReportOutline report={report()} />);
    const overview = within(screen.getByRole("region", { name: "核心发现与证据边界" }));
    expect(overview.getByText(/现有材料不足以概括主要发现/)).toBeTruthy();
    expect(overview.getByRole("heading", { name: "待验证问题" })).toBeTruthy();
    expect(overview.getByText(sparse.gaps[0].question)).toBeTruthy();
    expect(overview.queryByRole("article")).toBeNull();
    expect(screen.getByRole("region", { name: "目录（TOC）" }).textContent).toContain("PR 进展");
  });

  it("labels a body-only report's excerpts and missing source attribution", () => {
    const body = "这是正文里的测量观察。";
    const raw = { sections: [{ title: "测量记录", paragraphs: [body] }] };
    render(<WorkbenchReportOutline report={report(raw)} />);
    const overview = within(screen.getByRole("region", { name: "核心发现与证据边界" }));
    expect(overview.getByRole("heading", { name: "正文摘录" })).toBeTruthy();
    expect(overview.getByText(body)).toBeTruthy();
    expect(overview.getByText("这段原文未标注来源。")).toBeTruthy();
  });

  it("keeps heading-only placeholders in navigation without presenting them as findings", () => {
    const raw = { tldr: { title: "待补充结论" }, sections: [{ title: "待填写的报告章节" }] };
    render(<WorkbenchReportOutline report={report(raw)} />);
    const overview = within(screen.getByRole("region", { name: "核心发现与证据边界" }));
    expect(overview.getByText(/现有材料不足以概括主要发现/)).toBeTruthy();
    expect(overview.queryByRole("article")).toBeNull();
    expect(within(screen.getByRole("region", { name: "目录（TOC）" }))
      .getByRole("heading", { name: "待填写的报告章节" })).toBeTruthy();
  });

  it("keeps long excerpts compact while allowing the full text and evidence boundary to be read", () => {
    const prefix = "合".repeat(119) + "🔎";
    const full = prefix + "仅覆盖固定输入，请核对全文。";
    const reportModel = report({ abstract: full, limitations: ["未覆盖跨设备场景。"] });
    render(<WorkbenchReportOutline report={reportModel} />);
    const overview = within(screen.getByRole("region", { name: "核心发现与证据边界" }));
    expect(overview.getByText(prefix + "…")).toBeTruthy();
    expect(overview.getByText("未覆盖跨设备场景。")).toBeTruthy();
    expect(overview.queryByText(full)).toBeNull();
    const expand = overview.getByRole("button", { name: "展开完整摘录" });
    fireEvent.click(expand);
    expect(expand.getAttribute("aria-expanded")).toBe("true");
    expect(overview.getByText(full)).toBeTruthy();
    fireEvent.click(overview.getByRole("button", { name: "收起摘录" }));
    expect(overview.getByText(prefix + "…")).toBeTruthy();
    expect(reportModel.blocksByPointer["/abstract"].canonicalText).toBe(full);
  });

  it("places keyboard shortcuts to the directory and search in the opening overview", () => {
    render(<WorkbenchReportOutline report={report()} />);
    const overview = within(screen.getByRole("region", { name: "核心发现与证据边界" }));
    const navigation = within(overview.getByRole("navigation", { name: "要点页导航" }));
    fireEvent.click(navigation.getByRole("button", { name: "目录" }));
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "目录（TOC）" }));
    fireEvent.click(navigation.getByRole("button", { name: "筛选" }));
    expect(document.activeElement).toBe(screen.getByRole("searchbox", { name: "搜索关键词或来源 ID" }));
  });

  it("formats only the diagnostic snapshot currently expanded", async () => {
    render(<WorkbenchReportOutline report={report()} />);
    const snapshot = within(screen.getByRole("region", { name: "报告结构化目录快览" }));
    const first = snapshot.getByText(/prProgress \(1\)/);
    expect(first.closest("details")?.querySelector("pre")).toBeNull();
    fireEvent.click(first);
    await waitFor(() => expect(first.closest("details")?.querySelector("pre")?.textContent).toContain(sparse.prProgress[0].title));
    expect(snapshot.getByText(/references \(1\)/).closest("details")?.querySelector("pre")).toBeNull();
    fireEvent.click(first);
    await waitFor(() => expect(first.closest("details")?.querySelector("pre")).toBeNull());
  });
});

describe("report source materials", () => {
  const prUrl = "https://github.com/org/repo/pull/101";
  const alternateUrl = "https://github.com/Org/Repo/pull/101/?utm_source=sample#issuecomment-1";
  const ids = ["legacy-pr-101", "github:org/repo#101"];
  const raw = {
    abstract: { text: "来源归并示例", sourceIds: ids },
    prProgress: [{ title: "示例进展", problem: "原文保留", url: prUrl, sourceIds: ids }],
    references: ids.map((id, index) => ({ id, title: "同一 PR", url: index === 0 ? prUrl : alternateUrl, summary: `原始记录 ${index}` })),
  };

  it("uses one link per material in the card, outline and bibliography, while keeping both anchors", () => {
    const model = report(raw);
    const { container, unmount } = render(<WorkbenchStructuredReport report={model} canWriteNotes={false} />);
    const card = within(container.querySelector<HTMLElement>('[data-section-pointer="/prProgress"] article')!);
    expect(card.getAllByRole("link").map(link => link.getAttribute("href"))).toEqual([prUrl]);
    fireEvent.click(card.getByText("来源标识（2）"));
    expect(card.getByText(ids[1])).toBeTruthy();
    expect(card.getByText(alternateUrl)).toBeTruthy();
    const references = within(container.querySelector<HTMLElement>('[data-section-pointer="/references"]')!);
    expect(references.getAllByRole("article")).toHaveLength(1);
    expect(references.getAllByRole("link").map(link => link.getAttribute("href"))).toEqual([prUrl]);
    for (const [index] of ids.entries()) {
      const pointer = `/references/${index}`;
      expect(container.querySelector(`[data-report-pointer="${pointer}"]`)?.textContent).toBe(model.blocksByPointer[pointer].canonicalText);
    }
    unmount();

    render(<WorkbenchReportOutline report={model} />);
    fireEvent.click(screen.getByText("报告信息与统计"));
    const metrics = within(screen.getByLabelText("报告指标"));
    expect(metrics.getByText("独立材料 1")).toBeTruthy();
    expect(metrics.getByText("来源标识 2")).toBeTruthy();
    const toc = within(screen.getByRole("region", { name: "目录（TOC）" }));
    const progress = within(toc.getAllByRole("listitem").find(item => item.querySelector("code")?.textContent === "/prProgress")!);
    expect(progress.getByText("独立材料 1")).toBeTruthy();
    expect(progress.getByText("来源标识 2")).toBeTruthy();
    expect(progress.getAllByRole("link")).toHaveLength(1);
    expect(within(screen.getByRole("region", { name: "核心发现与证据边界" })).getAllByRole("link")).toHaveLength(1);
  });

  it("keeps distinct PRs and distinct non-GitHub URLs separate, and exposes unresolved identifiers", () => {
    const model = report({ references: [
      ...raw.references,
      { id: "other-repo", url: "https://github.com/org/different/pull/101" },
      { id: "other-pr", url: "https://github.com/org/repo/pull/102" },
      { id: "issue", url: "https://github.com/org/repo/issues/101" },
      { id: "part-1", url: "https://example.org/document?id=1" },
      { id: "part-2", url: "https://example.org/document?id=2" },
      { id: "catalog-only", title: "仅有目录记录", sourceIds: ["catalog-alias"] },
    ] });
    const ids = [...Object.keys(model.knownSources), "not-registered", "not-registered"];
    const result = reportSourceMaterials(model, ids);
    expect(result.materials.map(material => material.records.map(record => record.id))).toEqual([
      ["legacy-pr-101", "github:org/repo#101"], ["other-repo"], ["other-pr"], ["issue"], ["part-1"], ["part-2"], ["catalog-alias", "catalog-only"],
    ]);
    expect(result.unresolvedIds).toEqual(["not-registered"]);
    expect(result.identifierCount).toBe(10);
  });

  it("counts a legacy reference URL even if no source identifier was recorded", () => {
    const model = report({ references: [{ title: "旧材料", url: "https://example.org/old-reference", summary: "原文记录" }] });
    const { container, unmount } = render(<WorkbenchStructuredReport report={model} canWriteNotes={false} />);
    const card = within(container.querySelector<HTMLElement>('[data-section-pointer="/references"] article')!);
    expect(card.getByRole("link", { name: "打开材料" }).getAttribute("href")).toBe("https://example.org/old-reference");
    unmount();
    render(<WorkbenchReportOutline report={model} />);
    const toc = within(screen.getByRole("region", { name: "目录（TOC）" }));
    expect(toc.getByText("独立材料 1")).toBeTruthy();
    expect(toc.getByText("来源标识 0")).toBeTruthy();
  });

  it("groups PR tabs with a declared PR identity while retaining links to distinct commits", () => {
    const prId = "github:Org/Repo#101";
    const filesUrl = prUrl + "/files";
    const commitUrl = prUrl + "/commits/a3d1cf4";
    const model = report({
      prProgress: [{ title: "合成 PR", summary: "展示同一材料的入口", url: prUrl, sourceIds: [prId] }],
      references: [
        { id: prId, kind: "pr", title: "合成 PR" },
        { id: "pr-files", title: "改动文件", url: filesUrl },
        { id: "pr-checks", title: "检查结果", url: prUrl + "/checks" },
        { id: "observed-commit", title: "具体提交", url: commitUrl },
        { id: "github:Org/Repo#101-unknown", title: "不明材料" },
      ],
    });
    const { container } = render(<WorkbenchStructuredReport report={model} canWriteNotes={false} />);
    const progress = within(container.querySelector<HTMLElement>('[data-section-pointer="/prProgress"] article')!);
    expect(progress.getAllByRole("link").map(link => link.getAttribute("href"))).toEqual([prUrl]);
    const references = within(container.querySelector<HTMLElement>('[data-section-pointer="/references"]')!);
    expect(references.getAllByRole("article")).toHaveLength(3);
    expect(references.getAllByRole("link").map(link => link.getAttribute("href"))).toEqual([filesUrl, commitUrl]);
    const materials = reportSourceMaterials(model, Object.keys(model.knownSources), [prUrl]);
    expect(materials.materialCount).toBe(3);
    expect(materials.identifierCount).toBe(5);
    expect(materials.materials[0].records.map(item => item.id)).toEqual([prId, "pr-files", "pr-checks"]);
  });
});

describe("P1 tab scrolling", () => {
  it("uses the same short title in the header, selector and body", async () => {
    const { container } = render(panel()); await loaded();
    const short = reportDisplayTitle(sparse.title, sparse.query);
    expect(container.querySelector(".wb-report-panel-heading h2")?.textContent).toBe(short);
    expect(screen.getByRole("option").textContent).toBe(`报告 #1 · ${short}`);
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(short);
  });
  it("isolates all three scroll positions and starts a different report at the top", async () => {
    const view = render(panel()); await loaded();
    const body = screen.getByRole("tabpanel"); scroll(body, 340);
    expect(body.contains(screen.getByRole("tablist"))).toBe(false);
    fireEvent.click(screen.getByRole("tab", { name: "要点" }));
    const outline = screen.getByRole("tabpanel"); expect(outline.scrollTop).toBe(0); scroll(outline, 220);
    fireEvent.click(screen.getByRole("tab", { name: /笔记/ }));
    const notes = screen.getByRole("tabpanel"); expect(notes.scrollTop).toBe(0); scroll(notes, 120);
    fireEvent.click(screen.getByRole("tab", { name: "正文" })); expect(screen.getByRole("tabpanel").scrollTop).toBe(340);
    fireEvent.click(screen.getByRole("tab", { name: "要点" })); expect(screen.getByRole("tabpanel").scrollTop).toBe(220);
    fireEvent.click(screen.getByRole("tab", { name: /笔记/ })); expect(screen.getByRole("tabpanel").scrollTop).toBe(120);
    view.rerender(panel(job("j2"))); await loaded(); expect(screen.getByRole("tabpanel").scrollTop).toBe(0);
  });
  it("searches localized fields and retains the filter through a round trip to the source, scoped to one report", async () => {
    const withUnresolved = {
      ...sparse,
      prProgress: sparse.prProgress.map(pr => ({ ...pr, sourceIds: ["fixture-pr-1", "not-registered"] })),
    };
    vi.mocked(api.report).mockResolvedValue(new Blob([JSON.stringify(withUnresolved)]));
    const view = render(panel(job("j1")));
    await loaded();
    const tab = () => fireEvent.click(screen.getByRole("tab", { name: "要点" }));
    const search = () => screen.getByRole("searchbox", { name: "搜索关键词或来源 ID" }) as HTMLInputElement;
    const filter = () => screen.getByRole("button", { name: /仅未解析来源/ });
    const toc = () => within(screen.getByRole("region", { name: "目录（TOC）" }));

    tab();
    fireEvent.click(filter());
    fireEvent.change(search(), { target: { value: "效果与边界" } });
    const entries = toc().getAllByRole("listitem");
    expect(entries).toHaveLength(1);
    expect(entries[0].textContent).toContain("PR 进展");
    fireEvent.click(within(entries[0]).getByRole("button", { name: "定位原文" }));
    expect(scrollIntoView.mock.instances.at(-1)).toBe(view.container.querySelector('[data-section-pointer="/prProgress"]'));
    tab();
    expect(search().value).toBe("效果与边界");
    expect(filter().getAttribute("aria-pressed")).toBe("true");
    expect(toc().getAllByRole("listitem")).toHaveLength(1);

    view.rerender(panel(job("j2")));
    await loaded();
    tab();
    expect(search().value).toBe("");
    expect(filter().getAttribute("aria-pressed")).toBe("false");
  });
  it("lets an explicit source jump override saved scroll and does not repeat it on a normal tab revisit", async () => {
    const { container } = render(panel()); await loaded(); scroll(screen.getByRole("tabpanel"), 340);
    fireEvent.click(screen.getByRole("tab", { name: "要点" }));
    const entry = [...within(screen.getByRole("region", { name: "目录（TOC）" })).getAllByRole("listitem")].find(element => element.querySelector("code")?.textContent === "/gaps")!;
    fireEvent.click(within(entry).getByRole("button", { name: "定位原文" }));
    expect(screen.getByRole("tab", { name: "正文" }).getAttribute("aria-selected")).toBe("true");
    expect(scrollIntoView).toHaveBeenLastCalledWith({ block: "start" });
    expect(scrollIntoView.mock.instances.at(-1)).toBe(container.querySelector('[data-section-pointer="/gaps"]'));
    expect(screen.getByRole("tabpanel").scrollTop).toBe(888);
    scrollIntoView.mockClear(); scroll(screen.getByRole("tabpanel"), 950);
    fireEvent.click(screen.getByRole("tab", { name: "要点" })); fireEvent.click(screen.getByRole("tab", { name: "正文" }));
    expect(screen.getByRole("tabpanel").scrollTop).toBe(950); expect(scrollIntoView).not.toHaveBeenCalled();
  });
  it("retains the explicit leaf target when a controlled parent echoes the enclosing section", async () => {
    function Controlled() {
      const [tab, setTab] = useState<"original" | "outline" | "notes">("original");
      const [section, setSection] = useState<string | undefined>(undefined);
      return <WorkbenchReportPanel api={api} available job={job()} context="测试" onClose={vi.fn()} agent={{ enabled: true, defaultStructured: true,
        activeTab: tab, onTabChange: setTab, activeSectionId: section, onSelectSection: reference => setSection(reference.sectionId) }} />;
    }
    const { container } = render(<Controlled />); await loaded();
    fireEvent.click(screen.getByRole("tab", { name: "要点" }));
    const buttons = [...container.querySelectorAll<HTMLElement>('.wb-outline-actions[role="group"]')]
      .filter(group => group.getAttribute("aria-label") === "Research Gaps 操作")
      .flatMap(group => [...group.querySelectorAll<HTMLButtonElement>("button")]).filter(button => button.textContent === "定位原文");
    // The TOC jump targets /gaps; the following derived claim targets /gaps/0.
    expect(buttons.length).toBeGreaterThan(1); fireEvent.click(buttons[1]);
    expect(scrollIntoView.mock.instances.at(-1)).toBe(container.querySelector('[data-report-pointer="/gaps/0"]'));
  });
});
