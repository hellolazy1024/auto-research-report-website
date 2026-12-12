// @vitest-environment jsdom
import { Blob as NodeBlob } from "node:buffer";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import WorkbenchWorkspace from "./WorkbenchWorkspace";
import { WorkbenchApi, type Conversation, type Job, type Study } from "./workbench-api";
import { researchPath, safeNextPath } from "./workbench-navigation";
const stamp = "2026-12-01T08:00:00Z", until = "2026-12-31T08:00:00Z";
const project: Study = { id: "p1", name: "显存研究", description: "项目说明", createdAt: stamp, updatedAt: stamp, reportCount: 1, activeJobCount: 0 };
const job = (id: string, number: number, status: Job["status"] = "complete"): Job => ({ id, studyId: "p1", number, status, query: "研究问题 " + number, days: 30, createdAt: stamp, completedAt: stamp, userReadableUntil: until, reportId: id, reviewOutcome: "needs_revision", synthesisOutcome: "insufficient_evidence", report: status === "complete" ? { html: "/api/research/studies/p1/jobs/" + id + "/report.html", json: "/api/research/studies/p1/jobs/" + id + "/report.json" } : undefined });
const conv = (id: string, projectId: string | null = "p1"): Conversation => ({ ...project, id, name: id === "c1" ? "长上下文卸载" : "独立问题", description: "", projectId, storageStudyId: projectId || "internal-root", requestCount: id === "c1" ? 1 : 0, reportCount: id === "c1" ? 1 : 0, legacy: false, latestJob: id === "c1" ? job("j1", 1) : undefined });
let api: WorkbenchApi, items: Conversation[], history: Job[], generated: string[], read: string[], failCreate: boolean;
function Harness() { const location = useLocation(), navigate = useNavigate(); return <WorkbenchWorkspace api={api} ownerId="fixture-owner" available researchSearch={location.search} onNavigate={navigate} onArchives={vi.fn()} deletedReports={new Set()} onReportDeleted={vi.fn()} />; }
const show = (path = "/research?conversation=c1") => render(<MemoryRouter initialEntries={[path]}><Harness /></MemoryRouter>);
beforeEach(() => {
  vi.stubGlobal("Blob", NodeBlob);
  history = [job("j1", 1)]; items = [conv("c1"), conv("c2", null)]; generated = []; read = []; failCreate = false;
  localStorage.clear(); vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} }); vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  Object.defineProperty(URL, "createObjectURL", { configurable: true, value: vi.fn(() => "blob:workspace-fixture") });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn() });
  api = new WorkbenchApi(); vi.spyOn(api, "createStudy"); vi.spyOn(api, "adminReports");
  vi.spyOn(api, "studies").mockImplementation(async () => ({ items: [project], total: 1, offset: 0, limit: 20 }));
  vi.spyOn(api, "conversations").mockImplementation(async (_offset = 0, search = "") => ({ items: items.filter(item => item.name.includes(search)), total: items.length, offset: 0, limit: 20 }));
  vi.spyOn(api, "conversation").mockImplementation(async id => items.find(item => item.id === id)!);
  vi.spyOn(api, "conversationJobs").mockImplementation(async id => ({ items: id === "c1" ? [...history] : [], total: id === "c1" ? history.length : 0, offset: 0, limit: 20 }));
  vi.spyOn(api, "conversationJob").mockImplementation(async (_id, jobId) => history.find(item => item.id === jobId)!);
  vi.spyOn(api, "usage").mockImplementation(async () => ({ charged: 1, accepted: 1, refunded: 0, succeeded: 1, failed: 0, active: 0, dailyGenerationLimit: 10, activeJobLimit: 2 }));
  vi.spyOn(api, "generateInConversation").mockImplementation(async (id, query, days) => { generated.push(id); const next = { ...job("j" + (history.length + 1), history.length + 1, "queued"), query, days }; history.push(next); return next; });
  vi.spyOn(api, "createConversation").mockImplementation(async (name, projectId) => { if (failCreate) { failCreate = false; throw Object.assign(new Error(), { fixture: true }); } const next = { ...conv("new-conversation", projectId), name }; items.push(next); return next; });
  vi.spyOn(api, "report").mockImplementation(async (_study, id, format) => { read.push(id + "." + format); return new Response("<h1>隔离测试报告</h1>", { headers: { "content-type": "text/html" } }).blob(); });
  vi.spyOn(api, "ownerReports").mockImplementation(async () => ({ items: history.filter(item => item.status === "complete").map(item => ({ ...item, projectId: "p1", projectName: project.name, conversationId: "c1", conversationName: conv("c1").name })), nextCursor: undefined }));
  vi.spyOn(api, "ownerReport").mockImplementation(async id => ({ ...history.find(item => item.id === id)!, projectId: "p1", projectName: project.name, conversationId: "c1", conversationName: conv("c1").name }));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("server-owned project / conversation workspace", () => {
  it("starts an unassigned conversation with project selection under the prompt", async () => {
    show("/research"); await screen.findByText("开始一次研究");
    expect(api.createConversation).not.toHaveBeenCalled(); expect(api.generateInConversation).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("报告内容"), { target: { value: "直接生成独立报告" } });
    fireEvent.click(screen.getByRole("button", { name: "选择项目" })); const picker = screen.getByRole("group", { name: "选择对话项目" });
    fireEvent.click(within(picker).getByRole("button", { name: "显存研究" })); expect(screen.getByDisplayValue("直接生成独立报告")).toBeTruthy();
    fireEvent.click(within(screen.getByRole("form", { name: "报告请求" })).getByRole("button", { name: "显存研究" })); fireEvent.click(screen.getByRole("button", { name: "不加入项目" }));
    fireEvent.click(screen.getByRole("button", { name: "生成报告" }));
    await waitFor(() => expect(generated).toEqual(["new-conversation"]));
    expect(api.createConversation).toHaveBeenCalledWith("直接生成独立报告", null, expect.any(String));
    expect(api.createStudy).not.toHaveBeenCalled();
  });
  it("appends to the same conversation and keeps a report open while another request completes", async () => {
    show(); await screen.findByTestId("job-j1"); fireEvent.click(within(screen.getByTestId("job-j1")).getByRole("button", { name: "查看报告" }));
    await screen.findByTitle("当前报告预览"); const frame = screen.getByTitle("当前报告预览");
    fireEvent.change(screen.getByLabelText("报告内容"), { target: { value: "继续比较其他方法" } }); fireEvent.click(screen.getByRole("button", { name: "生成报告" }));
    await screen.findByTestId("job-j2"); expect(generated).toEqual(["c1"]);
    history[1] = { ...history[1], status: "complete", report: job("j2", 2).report };
    fireEvent.click(screen.getByLabelText("刷新状态")); await waitFor(() => expect(screen.getByLabelText("当前对话的报告").querySelectorAll("option")).toHaveLength(2));
    expect(screen.getByTitle("当前报告预览")).toBe(frame); expect((screen.getByLabelText("当前对话的报告") as HTMLSelectElement).value).toBe("j1");
    expect(read).toEqual(["j1.html"]); expect(api.createConversation).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "下载 PDF" })).toBeNull();
  });
  it("reads a report from the owner catalog without entering its conversation", async () => {
    show(); await screen.findByTestId("job-j1"); fireEvent.click(screen.getByRole("button", { name: "报告总览" }));
    const catalog = await screen.findByRole("region", { name: "本人报告总览" }); fireEvent.click(within(catalog).getByRole("button", { name: /研究问题 1/ }));
    await screen.findByTitle("当前报告预览"); expect(screen.queryByRole("region", { name: "当前研究对话" })).toBeNull(); expect(api.ownerReports).toHaveBeenCalled();
    expect(read).toEqual(["j1.html"]); expect(api.adminReports).not.toHaveBeenCalled();
    fireEvent.click(within(screen.getByRole("complementary", { name: "报告阅读" })).getByRole("button", { name: "来源对话" }));
    await screen.findByRole("region", { name: "当前研究对话" });
  });
  it("shows independent real interaction and report states in fixed sidebar slots", async () => {
    items[0] = { ...items[0], activeJobCount: 1, latestJob: job("pending", 2, "running") };
    show("/research"); await screen.findByRole("group", { name: "对话 长上下文卸载" });
    const row = within(screen.getByRole("group", { name: "对话 长上下文卸载" }));
    expect(row.getByRole("img", { name: "交互：报告请求已提交" })).toBeTruthy(); expect(row.getByRole("img", { name: "报告：生成中" })).toBeTruthy();
    const untouched = within(screen.getByRole("group", { name: "对话 独立问题" }));
    expect(untouched.getByRole("img", { name: "交互：尚未提交" })).toBeTruthy(); expect(untouched.getByRole("img", { name: "报告：尚未生成" })).toBeTruthy();
    expect(screen.queryByText("正在回复")).toBeNull();
  });
  it("persists keyboard-adjusted sidebar width and retains the prompt", async () => {
    show("/research"); await screen.findByText("开始一次研究");
    fireEvent.change(screen.getByLabelText("报告内容"), { target: { value: "保留这个问题" } });
    const handle = screen.getByRole("separator", { name: "调整工作区宽度" }); fireEvent.keyDown(handle, { key: "ArrowRight" });
    expect(handle.getAttribute("aria-valuenow")).toBe("247"); expect(localStorage.getItem("sage-research-workspace-width")).toBe("247");
    expect(screen.getByDisplayValue("保留这个问题")).toBeTruthy();
    expect([...Array(localStorage.length)].map((_, index) => localStorage.key(index))).toEqual(["sage-research-workspace-width"]);
  });
  it("preserves only stable conversation/report coordinates through login return", () => {
    expect(researchPath("?conversation=c1&job=j1&secret=x")).toBe("/research?conversation=c1&job=j1");
    expect(safeNextPath("/research?job=j1&view=reports&question=private")).toBe("/research?job=j1&view=reports");
    expect(researchPath("?study=p1&conversation=c1")).toBe("/research");
  });
});
