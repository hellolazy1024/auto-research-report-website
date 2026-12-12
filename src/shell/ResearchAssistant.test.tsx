// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { Link, MemoryRouter } from "react-router-dom";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import ResearchAssistant from "./ResearchAssistant";
import SiteLayout from "./SiteLayout";

const { ask } = vi.hoisted(() => ({ ask: vi.fn() }));
vi.mock("./chat-stream", () => ({ askAssistant: ask, maxQuestionLength: 8000 }));
vi.mock("./WorkbenchAccount", () => ({ default: () => null, WorkbenchSessionNotice: () => null }));
let signal: AbortSignal;
let emit: (text: string) => void;
let finish: (result: { truncated: boolean }) => void;
beforeAll(async () => { await import("./ResearchAssistantMarkdown"); });
beforeEach(() => {
  vi.stubGlobal("ResizeObserver", undefined);
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  ask.mockReset().mockImplementation((_url, _question, _history, abortSignal, onText) => {
    signal = abortSignal;
    emit = onText;
    return new Promise(resolve => { finish = resolve; });
  });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); });
const avatar = () => screen.getByRole("button", { name: "向 AI 提问" });
async function openPanel() {
  fireEvent.click(avatar());
  await screen.findByRole("dialog", { name: "研报助手" });
}
function send(question: string) {
  fireEvent.change(screen.getByRole("textbox", { name: "输入你的问题" }), { target: { value: question } });
  fireEvent.click(screen.getByRole("button", { name: "发送问题" }));
}

describe("research assistant minimize and restore", () => {
  it("opens the deferred panel and provides a clearly named minimize button with focus return", async () => {
    render(<ResearchAssistant />, { wrapper: MemoryRouter });
    expect(screen.getAllByRole("button")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: /隐藏浮动/ })).toBeNull();
    await openPanel();
    expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "输入你的问题" }));
    const minimize = screen.getByRole("button", { name: "最小化提问窗口" });
    expect(minimize.getAttribute("title")).toBe("最小化");
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "保留未发出的草稿" } });
    fireEvent.click(minimize);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(avatar());
    fireEvent.click(avatar());
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("保留未发出的草稿");
  });

  it.each(["button", "Escape", "avatar"])("minimizing with %s preserves turns and lets an active stream finish in place", async (method) => {
    render(<ResearchAssistant />, { wrapper: MemoryRouter });
    await openPanel();
    send("如何优化缓存？");
    act(() => emit("第一段回答。"));
    expect(screen.getByText("如何优化缓存？")).toBeTruthy();
    if (method === "button") fireEvent.click(screen.getByRole("button", { name: "最小化提问窗口" }));
    else if (method === "Escape") fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    else fireEvent.click(screen.getByRole("button", { name: "收起 AI 提问" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(signal.aborted).toBe(false);
    expect(document.activeElement).toBe(avatar());
    await act(async () => { emit("第二段回答。"); finish({ truncated: false }); });
    expect(document.activeElement).toBe(avatar());
    expect(ask).toHaveBeenCalledTimes(1);
    fireEvent.click(avatar());
    const conversation = within(screen.getByLabelText("对话记录"));
    expect(conversation.getByText("如何优化缓存？")).toBeTruthy();
    expect(conversation.getByText("第一段回答。第二段回答。")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "停止生成" })).toBeNull();
    send("继续解释");
    expect(ask.mock.calls[1][2]).toMatchObject([{ question: "如何优化缓存？", answer: "第一段回答。第二段回答。", status: "done" }]);
    await act(async () => finish({ truncated: false }));
  });

  it("restores an active conversation and still offers an explicit stop action", async () => {
    render(<ResearchAssistant />, { wrapper: MemoryRouter });
    await openPanel();
    send("持续生成");
    fireEvent.click(screen.getByRole("button", { name: "最小化提问窗口" }));
    fireEvent.click(avatar());
    expect(screen.getByRole("button", { name: "停止生成" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "停止生成" }));
    expect(signal.aborted).toBe(true);
    expect(screen.getByText("已停止生成。")).toBeTruthy();
    await act(async () => finish({ truncated: false }));
  });

  it("hidden mode keeps conversation state and streaming without stealing focus", async () => {
    const tree = (hidden: boolean) => <><button type="button">工作台输入</button><ResearchAssistant hidden={hidden} /></>;
    const view = render(tree(false), { wrapper: MemoryRouter });
    await openPanel();
    send("保留工作台上下文");
    view.rerender(tree(true));
    screen.getByRole("button", { name: "工作台输入" }).focus();
    const focused = document.activeElement;
    await act(async () => { emit("隐藏时继续生成"); finish({ truncated: false }); });
    expect(screen.queryByLabelText("AI 提问")).toBeNull();
    expect(document.activeElement).toBe(focused);
    expect(signal.aborted).toBe(false);
    view.rerender(tree(false));
    expect(screen.getByText("保留工作台上下文")).toBeTruthy();
    expect(screen.getByText("隐藏时继续生成")).toBeTruthy();
  });

  it("keeps the PR #88 private /research guard and the footer visibility toggle", async () => {
    vi.stubEnv("VITE_WORKBENCH_MODE", "enabled");
    vi.stubEnv("VITE_CHAT_API_URL", "/api/chat");
    render(<MemoryRouter><SiteLayout days={[]}>
      <Link to="/research">进入私有工作台</Link><Link to="/reports">返回公开日报</Link>
    </SiteLayout></MemoryRouter>);
    await openPanel();
    fireEvent.click(screen.getByRole("button", { name: "最小化提问窗口" }));
    fireEvent.click(screen.getByRole("button", { name: "打开小马 AI 检索" }));
    expect(screen.getByRole("dialog", { name: "小马 AI 检索" })).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "进入私有工作台" }));
    expect(screen.queryByLabelText("AI 提问")).toBeNull();
    expect(screen.queryByRole("dialog", { name: "小马 AI 检索" })).toBeNull();
    expect(document.activeElement?.id).toBe("main-content");
    fireEvent.click(screen.getByRole("link", { name: "返回公开日报" }));
    expect(screen.queryByRole("dialog", { name: "研报助手" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "隐藏浮动提问入口" }));
    expect(screen.queryByLabelText("AI 提问")).toBeNull();
    expect(screen.queryByRole("button", { name: "打开小马 AI 检索" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "显示浮动提问入口" }));
    expect(screen.getByRole("button", { name: "打开小马 AI 检索" })).toBeTruthy();
  });
});
