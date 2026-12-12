// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import golden from "../../docs/contracts/public-content-selection/golden.json";
import { capturePublicSelection, decodePublicAnchor, encodePublicAnchor, parseSourceIdentity, projectDaily, projectTopic, publicSelectionPath, resolvePublicSelection, sourceIdentity, type PublicSource } from "./public-content-source";
import PublicContentSelection, { revealPublicSelection } from "./PublicContentSelection";
import DailyReportReader from "./DailyReportReader";
import TopicResearchReport from "./TopicResearchReport";
import PublicTopicVersion from "./PublicTopicVersion";
import type { Report } from "./report-preview-data";
import type { ResearchReport } from "./topic-report";
import type { Topic } from "./TopicPages";
import * as sessionModule from "./WorkbenchSession";
import { WorkbenchApi } from "./workbench-api";

const daily = golden.daily as Report, topic = golden.topic as ResearchReport;
const sources: Record<string, PublicSource> = {
  daily: { kind: "daily", id: daily.day, version: daily.sha256 },
  topic: { kind: "topic", id: "sample", version: topic.version },
};
const blocks = { daily: projectDaily(daily), topic: projectTopic(topic) };
afterEach(() => { cleanup(); vi.unstubAllEnvs(); vi.unstubAllGlobals(); vi.restoreAllMocks(); window.getSelection()?.removeAllRanges(); });

it("updates native daily/topic publication identity and removes it for the external adapter", () => {
  const projection = new Map([["/body", "原文"]]);
  const externalRoot = document.createElement("main");
  const external = { container: externalRoot, selection: null, message: "", onDismiss: vi.fn(), onMessage: vi.fn() };
  const app = (source: PublicSource, adapted = false) => <MemoryRouter><PublicContentSelection source={source} blocks={projection} external={adapted ? external : undefined}>
    <p data-report-pointer="/body">原文</p>
  </PublicContentSelection></MemoryRouter>;
  const nextDaily: PublicSource = { kind: "daily", id: "2026-12-06", version: "e".repeat(64) };
  const nextTopic: PublicSource = { kind: "topic", id: "other-topic", version: "f".repeat(64) };
  const view = render(app(sources.daily));
  for (const source of [sources.daily, nextDaily, sources.topic, nextTopic]) {
    view.rerender(app(source));
    const roots = view.container.querySelectorAll("[data-public-reader-version]");
    expect(roots).toHaveLength(1);
    expect(roots[0].getAttribute("data-public-reader-kind")).toBe(source.kind);
    expect(roots[0].getAttribute("data-public-reader-id")).toBe(source.id);
    expect(roots[0].getAttribute("data-public-reader-version")).toBe(source.version);
    expect(roots[0].getAttribute("data-feedback-day")).toBe(source.kind === "daily" ? source.id : null);
  }
  view.rerender(app(nextTopic, true));
  expect(view.container.querySelector(".public-content-selection--external")).toBeTruthy();
  for (const name of ["kind", "id", "version"]) expect(view.container.querySelector("[data-public-reader-" + name + "]")).toBeNull();
  view.rerender(app(nextDaily));
  expect(view.container.querySelector("[data-public-reader-version]")?.getAttribute("data-public-reader-version")).toBe(nextDaily.version);
});

describe("shared public text contract", () => {
  it("matches the independently specified Golden projections", () => {
    expect(Object.fromEntries(blocks.daily)).toEqual(golden.dailyBlocks);
    expect(Object.fromEntries(blocks.topic)).toEqual(golden.topicBlocks);
  });
  it.each(golden.ranges)("reconstructs the complete $kind range in reading order", row => {
    const kind = row.kind as "daily" | "topic";
    const target = {dailyReportId: sourceIdentity(sources[kind]), anchor: encodePublicAnchor(row.first, row.start, row.end, row.last)};
    expect(resolvePublicSelection(sources[kind], blocks[kind], target, row.exact).endBlockPointer).toBe(row.last);
    expect(publicSelectionPath(target)).not.toContain(row.exact);
  });
  it.each(golden.invalidAnchors)("rejects shared invalid anchor %s", value => {
    expect(decodePublicAnchor(value)).toBeNull();
  });
  it.each(golden.invalidSources)("rejects shared invalid source %s", value => {
    expect(parseSourceIdentity(value)).toBeNull();
  });
  it.each(golden.selections)("round-trips $kind $pointer [$start,$end)", row => {
    const source = sources[row.kind];
    const target = { dailyReportId: sourceIdentity(source), anchor: encodePublicAnchor(row.pointer, row.start, row.end) };
    expect(resolvePublicSelection(source, blocks[row.kind as "daily" | "topic"], target, row.exact).highlightText).toBe(row.exact);
    expect(target.anchor).not.toMatch(/pre=|suf=|exact=/);
    expect(publicSelectionPath(target)).toContain(`version=${source.version}`);
  });
  it.each(["pre=secret", "suf=secret", "exact=secret", "s=2", "unknown=1"])("rejects extra anchor field %s", field => {
    expect(decodePublicAnchor(encodePublicAnchor("/abstract", 0, 1) + "&" + field)).toBeNull();
  });
  it("rejects unpinned sources, invalid days, mismatched excerpts and out-of-bounds positions", () => {
    expect(parseSourceIdentity("daily:2026-12-02")).toBeNull();
    expect(parseSourceIdentity(`daily:2026-02-30@${daily.sha256}`)).toBeNull();
    const target = { dailyReportId: sourceIdentity(sources.daily), anchor: encodePublicAnchor("/intro/0", 0, 2) };
    expect(() => resolvePublicSelection(sources.daily, blocks.daily, target, "伪造")).toThrow();
    expect(() => resolvePublicSelection(sources.topic, blocks.topic, target)).toThrow();
    expect(() => resolvePublicSelection(sources.daily, blocks.daily, { ...target, anchor: encodePublicAnchor("/intro/0", 0, 999) })).toThrow();
  });
});

function select(start: Node, a: number, end: Node, b: number) {
  const range = document.createRange(); range.setStart(start, a); range.setEnd(end, b);
  window.getSelection()!.removeAllRanges(); window.getSelection()!.addRange(range);
}
it("captures nested formatting, ignores controls, replays second occurrence, rejects out-of-order blocks and drift", () => {
  const { container } = render(<div>
    <details><summary>正文</summary><p data-report-pointer="/sections/0/paragraphs/0"><strong>重复</strong><span data-selection-ignore="true">按钮</span>{" "}<a href="#">重复</a></p></details>
    <p data-report-pointer="/abstract">摘要😀</p>
  </div>);
  const link = container.querySelector("a")!;
  select(link.firstChild!, 0, link.firstChild!, 2);
  const result = capturePublicSelection(container, sources.topic, blocks.topic)!;
  expect(result.start).toBe(3);
  expect(result.end).toBe(5);
  expect(revealPublicSelection(container, result)).toBe(true);
  expect(container.querySelector("details")!.open).toBe(true);
  expect(window.getSelection()!.toString()).toBe("重复");
  container.querySelector("strong")!.textContent = "改写";
  expect(revealPublicSelection(container, result, blocks.topic)).toBe(false);
  select(link.firstChild!, 0, container.querySelectorAll("p")[1].firstChild!, 1);
  expect(capturePublicSelection(container, sources.topic, blocks.topic)).toBeNull();
  link.textContent = "伪造";
  select(link.firstChild!, 0, link.firstChild!, 2);
  expect(() => capturePublicSelection(container, sources.topic, blocks.topic)).toThrow(/不一致/);
});

it("captures a backward multi-paragraph drag, replays both boundaries and detects a missing middle paragraph", () => {
  const {container} = render(<div><p data-report-pointer="/abstract">摘要<strong>😀</strong></p>
    <p data-report-pointer="/sections/0/paragraphs/0">重复 重复</p>
    <p data-report-pointer="/sections/0/paragraphs/1"><b data-selection-ignore="true">标签</b>{"第一行\n第二行"}</p></div>);
  const [first, middle, last] = container.querySelectorAll("p");
  const a = first.querySelector("strong")!.firstChild!, b = last.lastChild!;
  window.getSelection()!.setBaseAndExtent(b, 3, a, 0);
  const range = capturePublicSelection(container, sources.topic, blocks.topic)!;
  expect(range.highlightText).toBe(golden.ranges[1].exact);
  window.getSelection()!.removeAllRanges();
  expect(revealPublicSelection(container, range, blocks.topic)).toBe(true);
  expect(capturePublicSelection(container, sources.topic, blocks.topic)?.target).toEqual(range.target);
  middle.remove();
  expect(revealPublicSelection(container, range, blocks.topic)).toBe(false);
  select(a, 0, b, 3);
  expect(() => capturePublicSelection(container, sources.topic, blocks.topic)).toThrow(/隐藏正文/);
});

it("restores a pinned deep link without a manual verification step", async () => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "enabled");
  vi.stubEnv("VITE_PUBLIC_SELECTION_PREVIEW", "true"); // Saving still uses the backend verification boundary.
  const target = { dailyReportId: sourceIdentity(sources.topic), anchor: encodePublicAnchor("/abstract", 2, 3) };
  const payload = { target, highlightText: "😀", projectionVersion: golden.projectionVersion, artifactSha256: "c".repeat(64) };
  // The page also lists notes for in-article markers, so every request needs its own Response body.
  const request = vi.fn().mockImplementation(() => Promise.resolve(new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } })));
  vi.stubGlobal("fetch", request);
  const clearListeners = new Set<() => void>();
  vi.spyOn(sessionModule, "useWorkbenchSession").mockReturnValue({
    api: new WorkbenchApi(), session: {},
    onClearMemory: listener => { clearListeners.add(listener); return () => { clearListeners.delete(listener); }; },
  } as sessionModule.WorkbenchSessionState);
  const changed = vi.fn();
  const { container } = render(<MemoryRouter initialEntries={[publicSelectionPath(target)]}>
    <PublicContentSelection source={sources.topic} blocks={blocks.topic} onSelectionChange={changed}>
      <p data-report-pointer="/abstract">摘要😀</p>
    </PublicContentSelection>
  </MemoryRouter>);
  await screen.findByText("已定位到该版本的原文");
  expect(window.getSelection()!.toString()).toBe("😀");
  fireEvent.click(screen.getByRole("button", { name: "展开选文面板" }));
  expect(screen.queryByRole("button", { name: "核验原文" })).toBeNull();
  expect(screen.getByRole("button", { name: "复制选文链接" })).toBeTruthy();
  expect(request).not.toHaveBeenCalled();
  const text = container.querySelector("p[data-report-pointer]")!.firstChild!;
  select(text, 0, text, 1); fireEvent.pointerUp(text.parentElement!);
  expect(changed.mock.lastCall![0].highlightText).toBe("摘");
  act(() => clearListeners.forEach(clear => clear()));
  expect(screen.queryByRole("complementary")).toBeNull();
  expect(changed.mock.lastCall![0]).toBeNull();
});

it("keeps notes in the unified selection panel alongside existing actions", async () => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "enabled");
  const target = { dailyReportId: sourceIdentity(sources.topic), anchor: encodePublicAnchor("/abstract", 2, 3) };
  const add=vi.fn();
  render(<MemoryRouter initialEntries={[publicSelectionPath(target)]}>
    <PublicContentSelection source={sources.topic} blocks={blocks.topic} onAddNote={add}>
      <p data-report-pointer="/abstract">摘要😀</p>
    </PublicContentSelection>
  </MemoryRouter>);
  await screen.findByText("已定位到该版本的原文");
  fireEvent.click(screen.getByRole("button",{name:"展开选文面板"}));
  const panel=screen.getByRole("complementary",{name:"原文选取"});
  expect(within(panel).getByRole("button",{name:"反馈意见"})).toBeTruthy();
  expect(within(panel).queryByRole("button",{name:"核验原文"})).toBeNull();
  expect(within(panel).getByRole("button",{name:"复制选文链接"})).toBeTruthy();
  fireEvent.click(within(panel).getByRole("button",{name:"添加笔记"}));
  expect(add).toHaveBeenCalledWith(expect.objectContaining({target,highlightText:"😀"}));
  fireEvent.click(screen.getByRole("button",{name:"展开选文面板"}));
  expect(screen.getByLabelText("选取的原文").textContent).toBe("😀");
});

it("keeps compact selections reachable, preserves them on collapse, and clears them on cancel", async () => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "enabled");
  const changed = vi.fn();
  const { container } = render(<MemoryRouter>
    <PublicContentSelection source={sources.topic} blocks={blocks.topic} onSelectionChange={changed}>
      <p data-report-pointer="/abstract">摘要😀</p>
    </PublicContentSelection>
  </MemoryRouter>);
  const text = container.querySelector("p[data-report-pointer]")!.firstChild!;
  select(text, 0, text, 2); fireEvent.pointerUp(text.parentElement!);
  const trigger = screen.getByRole("button", { name: "展开选文面板" });
  expect(trigger.getAttribute("aria-expanded")).toBe("false");
  expect(screen.queryByRole("complementary")).toBeNull();
  fireEvent.click(trigger);
  const excerpt = screen.getByLabelText("选取的原文");
  expect(excerpt.textContent).toBe("摘要");
  expect(document.activeElement).toBe(excerpt);
  fireEvent.keyUp(excerpt, { key: "Escape" });
  expect(screen.queryByRole("complementary")).toBeNull();
  expect(document.activeElement).toBe(trigger);
  expect(changed.mock.lastCall![0].highlightText).toBe("摘要");
  fireEvent.click(trigger);
  expect(screen.getByLabelText("选取的原文").textContent).toBe("摘要");
  fireEvent.click(screen.getByRole("button", { name: "收起并清除选文" }));
  expect(screen.queryByRole("button", { name: "展开选文面板" })).toBeNull();
  expect(changed.mock.lastCall![0]).toBeNull();
});

it.each([true, false])("keeps the last clipboard result when a previous attempt finishes late (%s)", async latestSucceeds => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "enabled");
  let completeFirst!: () => void;
  const first = new Promise<void>((resolve, reject) => {
    completeFirst = latestSucceeds ? () => reject(new Error("delayed clipboard failure")) : () => resolve();
  });
  const writeText = vi.fn().mockReturnValueOnce(first).mockImplementationOnce(async () => {
    if (!latestSucceeds) throw new Error("latest clipboard failure");
  });
  const original = Object.getOwnPropertyDescriptor(navigator, "clipboard");
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  try {
    const { container } = render(<MemoryRouter>
      <PublicContentSelection source={sources.topic} blocks={blocks.topic}>
        <p data-report-pointer="/abstract">摘要😀</p>
      </PublicContentSelection>
    </MemoryRouter>);
    const text = container.querySelector("p[data-report-pointer]")!.firstChild!;
    select(text, 0, text, 2); fireEvent.pointerUp(text.parentElement!);
    fireEvent.click(screen.getByRole("button", { name: "展开选文面板" }));
    const copy = screen.getByRole("button", { name: "复制选文链接" });
    fireEvent.click(copy); fireEvent.click(copy);
    const expected = latestSucceeds ? "选文链接已复制" : "复制失败，请允许剪贴板访问后重试";
    await screen.findByText(expected);
    await act(async () => completeFirst());
    expect(screen.getByText(expected)).toBeTruthy();
  } finally {
    if (original) Object.defineProperty(navigator, "clipboard", original);
    else Reflect.deleteProperty(navigator, "clipboard");
  }
});

it("keeps feedback independent of the toolbar and pinned to its original selection", async () => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "enabled");
  vi.spyOn(sessionModule, "useWorkbenchSession").mockReturnValue({
    api: new WorkbenchApi(), session: {member: {user_id:"reader",role:"researcher"}},
  } as sessionModule.WorkbenchSessionState);
  const {container} = render(<MemoryRouter><PublicContentSelection source={sources.topic} blocks={blocks.topic}>
    <p data-report-pointer="/abstract">摘要😀</p></PublicContentSelection></MemoryRouter>);
  const paragraph = container.querySelector("[data-report-pointer]")!;
  const highlight = () => { select(paragraph.firstChild!, 0, paragraph.firstChild!, 2); fireEvent.pointerUp(paragraph); };
  const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
  highlight(); click("展开选文面板"); click("反馈意见");
  const note = await screen.findByLabelText("补充说明");
  fireEvent.change(note, {target:{value:"还有一个问题"}});
  fireEvent.keyUp(note, {key:"ArrowLeft", shiftKey:true});
  expect(note.closest(".public-selection-tools")).toBeNull();
  expect(screen.getByLabelText("反馈对应的原文").textContent).toBe("摘要");
  click("关闭反馈面板"); click("继续编辑反馈");
  expect((screen.getByLabelText("补充说明") as HTMLTextAreaElement).value).toBe("还有一个问题");
  click("关闭反馈面板"); click("展开选文面板"); click("收起并清除选文"); click("继续编辑反馈");
  expect((screen.getByLabelText("补充说明") as HTMLTextAreaElement).value).toBe("还有一个问题");
  // Choosing a different quote explicitly starts a different editor.
  click("关闭反馈面板");
  select(paragraph.firstChild!, 2, paragraph.firstChild!, 4); fireEvent.pointerUp(paragraph);
  click("展开选文面板"); click("反馈意见");
  expect(screen.getByLabelText("反馈对应的原文").textContent).toBe("😀");
  expect(((await screen.findByLabelText("补充说明")) as HTMLTextAreaElement).value).toBe("");
});
it("daily rendering preserves original paragraph indexes after moving source rows", () => {
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  const version = { sha256: daily.sha256, path: `${daily.day}/${daily.sha256}/report.json`, counts: daily.counts };
  const { container } = render(<MemoryRouter><DailyReportReader catalog={{ schemaVersion: 1, days: { [daily.day]: { current: daily.sha256, versions: [version] } } }} days={[daily.day]} day={daily.day} version={version} result={{ data: daily }} /></MemoryRouter>);
  for (const node of container.querySelectorAll<HTMLElement>("[data-report-pointer]")) {
    const clone = node.cloneNode(true) as HTMLElement;
    clone.querySelectorAll('[data-selection-ignore="true"]').forEach(n => n.remove());
    expect(clone.textContent).toBe(blocks.daily.get(node.dataset.reportPointer!));
  }
  const source = container.querySelector('footer [data-report-pointer]')!;
  expect(source.getAttribute("data-report-pointer")).toBe("/sections/0/blocks/1/paragraphs/1");
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "vllm" } });
  expect(container.querySelector('[data-report-pointer="/sections/0/blocks/1/paragraphs/2"]')).not.toBeNull();
});

const sampleTopic: Topic = { id: "sample", title: "样例", description: "样例专题", entries: [], labels: {}, coverage: { firstDay: "2026-12-02", lastDay: "2026-12-02", days: 1, prs: 0 }, counts: { total: 0, byRepository: {} } };
it("topic body DOM matches every marked block, excluding the conclusion label", () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 404 }));
  const { container } = render(<MemoryRouter><TopicResearchReport topic={sampleTopic} report={topic} /></MemoryRouter>);
  for (const node of container.querySelectorAll<HTMLElement>("[data-report-pointer]")) {
    const clone = node.cloneNode(true) as HTMLElement;
    clone.querySelectorAll('[data-selection-ignore="true"]').forEach(n => n.remove());
    expect(clone.textContent).toBe(blocks.topic.get(node.dataset.reportPointer!));
  }
  expect(container.querySelectorAll("[data-report-pointer]").length).toBe(blocks.topic.size);
});
it.each([undefined, "false", "enabled"])("static mirror with preview=%s remains disabled without API calls", preview => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "public");
  vi.stubEnv("VITE_PUBLIC_SELECTION_PREVIEW", preview);
  vi.stubEnv("VITE_WORKBENCH_ORIGIN", "https://workbench.sage.org.ai");
  const request = vi.fn(); vi.stubGlobal("fetch", request);
  render(<MemoryRouter initialEntries={["/?token=secret&selection=malformed"]}><PublicContentSelection source={sources.topic} blocks={blocks.topic}><p>正文</p></PublicContentSelection></MemoryRouter>);
  const href = screen.getByRole("link").getAttribute("href")!;
  expect(href).toContain(topic.version); expect(href).not.toMatch(/secret|selection|token/);
  expect(screen.queryByLabelText("原文选取")).toBeNull();
  expect(request).not.toHaveBeenCalled();
});
it("public preview captures and replays pinned selections without sessions or verification requests", async () => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "public");
  vi.stubEnv("VITE_PUBLIC_SELECTION_PREVIEW", "true");
  const request = vi.fn(); vi.stubGlobal("fetch", request);
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  const changed = vi.fn();
  const preview = (path: string) => render(<MemoryRouter initialEntries={[path]}>
    <sessionModule.WorkbenchSessionProvider>
      <PublicContentSelection source={sources.topic} blocks={blocks.topic} onSelectionChange={changed}>
        <p data-report-pointer="/abstract">摘要😀</p>
      </PublicContentSelection>
    </sessionModule.WorkbenchSessionProvider>
  </MemoryRouter>);
  const first = preview("/?token=discard");
  const text = first.container.querySelector("p[data-report-pointer]")!.firstChild!;
  select(text, 2, text, 4); fireEvent.pointerUp(text.parentElement!);
  fireEvent.click(screen.getByRole("button", { name: "展开选文面板" }));
  expect(screen.getByLabelText("选取的原文").textContent).toBe("😀");
  expect(screen.getByText(/选文预览：/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "核验原文" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "复制选文链接" }));
  await screen.findByText("选文链接已复制");
  const url = new URL(writeText.mock.calls[0][0]);
  expect(url.hash).toContain(topic.version);
  expect(url.search).toBe("");
  first.unmount();
  preview(url.hash.slice(1));
  await screen.findByText("已定位到该版本的原文");
  expect(window.getSelection()!.toString()).toBe("😀");
  expect(changed.mock.lastCall![0].highlightText).toBe("😀");
  expect(request).not.toHaveBeenCalled();
});
it("a missing topic revision fails closed instead of showing the current report", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 404 }));
  render(<MemoryRouter><PublicTopicVersion topic={{ ...sampleTopic, report: topic }} version={"c".repeat(64)} /></MemoryRouter>);
  expect((await screen.findByRole("alert")).textContent).toContain("未切换到其他版本");
  expect(screen.queryByText(topic.abstract)).toBeNull();
});
