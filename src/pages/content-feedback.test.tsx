// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EvaluationForm, FeedbackSubmission, emptyEvaluation } from "./SelectionFeedback";
import { safeNextPath, siteLoginReturn } from "./workbench-navigation";

import ContentFeedback from "./ContentFeedback";
import ContentFeedbackBatches from "./ContentFeedbackBatches";
import * as sessionModule from "./WorkbenchSession";
import { MemoryRouter } from "react-router-dom";
import { WorkbenchApi } from "./workbench-api";
import type { PublicSelection } from "./public-content-source";

afterEach(() => { cleanup(); sessionStorage.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("feedback evaluation", () => {
  it("submits a positive rating without a reason", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    render(<EvaluationForm initial={emptyEvaluation} label="提交反馈" save={save} />);
    fireEvent.click(screen.getByRole("button", {name: "提交反馈"}));
    await waitFor(() => expect(save).toHaveBeenCalledWith({rating: "helpful", reason: null, note: ""}));
  });
  it("requires a reason for problems and a nonblank explanation for other", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    render(<EvaluationForm initial={emptyEvaluation} label="提交反馈" save={save} />);
    fireEvent.change(screen.getByLabelText("评价"), {target: {value: "problem"}});
    fireEvent.click(screen.getByRole("button", {name: "提交反馈"}));
    expect(save).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("原因"), {target: {value: "other"}});
    fireEvent.change(screen.getByLabelText("补充说明"), {target: {value: "  "}});
    expect((screen.getByRole("button", {name: "提交反馈"}) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("补充说明"), {target: {value: "遗漏引用"}});
    fireEvent.click(screen.getByRole("button", {name: "提交反馈"}));
    await waitFor(() => expect(save).toHaveBeenCalledWith({rating: "problem", reason: "other", note: "遗漏引用"}));
  });
  it("recognizes the same-origin feedback login return", () => {
    expect(siteLoginReturn("/feedback")).toBe("/#/feedback");
    expect(safeNextPath("/feedback")).toBe("/feedback");
  });
});

const selection: PublicSelection = {
  source: {kind: "topic", id: "sample", version: "a".repeat(64)},
  target: {dailyReportId: "topic:sample@" + "a".repeat(64), anchor: "pub-sel:v1?ptr=%2Fabstract&s=0&e=1"},
  highlightText: "甲", blockPointer: "/abstract", start: 0, end: 1,
};
function mountSubmission() {
  const api = new WorkbenchApi();
  const member = {auth_provider: "local" as const, user_id: "one", github_id: null, github_login: null,
    username: "one", display_name: "One", is_admin: false, status: "active", daily_generation_limit: 10, active_job_limit: 2};
  api.adoptSession({authenticated: true, member, csrf_token: "test-csrf", expires_at: "2099-01-01"});
  return render(<MemoryRouter><FeedbackSubmission api={api} owner="one" selection={selection} /></MemoryRouter>);
}
describe("feedback submission recovery", () => {
  it("retains the original key when the first request never reached the service", async () => {
    const fetcher = vi.fn()
      .mockRejectedValueOnce(new TypeError("offline"))
      .mockResolvedValueOnce(Response.json({detail: {code: "receipt_not_found"}}, {status: 404}))
      .mockResolvedValueOnce(Response.json({id: "12345678-1234-1234-1234-123456789012", revision: 1}, {status: 201}));
    vi.stubGlobal("fetch", fetcher);
    const first = mountSubmission();
    fireEvent.click(await screen.findByRole("button", {name: "提交反馈"}));
    await screen.findByRole("button", {name: "核对回执"});
    first.unmount();
    mountSubmission();
    fireEvent.click(await screen.findByRole("button", {name: "继续上次提交"}));
    await screen.findByRole("link", {name: "查看我的反馈"});
    expect(fetcher.mock.calls.map(([path, init]) => [path, init.method])).toEqual([
      ["/api/feedback/v1/items", "POST"], ["/api/feedback/v1/receipt", "GET"], ["/api/feedback/v1/items", "POST"]]);
    const keys = fetcher.mock.calls.map(([, init]) => init.headers["Idempotency-Key"]);
    expect(keys[0]).toBeTruthy();
    expect(new Set(keys).size).toBe(1);
  });
  it("does not post when a durable retry key cannot be saved", async () => {
    const fetcher = vi.fn();
    vi.stubGlobal("fetch", fetcher);
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw Error("storage unavailable"); });
    mountSubmission();
    fireEvent.click(await screen.findByRole("button", {name: "提交反馈"}));
    expect((await screen.findByRole("alert")).textContent).toContain("无法保存重试标识");
    expect(fetcher).not.toHaveBeenCalled();
  });
  it("keeps a deleted submission closed until the user explicitly starts another", async () => {
    const fetcher = vi.fn().mockRejectedValueOnce(Error("offline"))
      .mockResolvedValueOnce(Response.json({detail: {code: "feedback_deleted"}}, {status: 410}));
    vi.stubGlobal("fetch", fetcher);
    const first = mountSubmission();
    fireEvent.click(await screen.findByRole("button", {name: "提交反馈"}));
    await screen.findByRole("button", {name: "核对回执"});
    first.unmount();
    mountSubmission();
    await screen.findByText("上次提交的反馈已删除。");
    expect(screen.queryByRole("button", {name: "提交反馈"})).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
});

it("renders filtered reviewer counts and rows from one response", async () => {
  const api = new WorkbenchApi();
  vi.spyOn(sessionModule, "useWorkbenchSession").mockReturnValue({
    api, session: {member: {user_id: "reviewer", role: "researcher"}, csrf_token: "csrf"},
  } as sessionModule.WorkbenchSessionState);
  const counts = [{value: "helpful", count: 1}];
  const row = {id: "one", source: "daily:2026-12-01@" + "a".repeat(64), updated: "2026-12-01", revision: 1, state: "active",
    rating: "helpful", reason: null, assessment: "pending"};
  const fetcher = vi.fn(async (path: string) => {
    if (path.endsWith("/access")) return Response.json({canReview: true});
    if (path.includes("/review/items?")) {
      const problem = path.includes("rating=problem");
      const groups = {source: [{value: row.source, count: 1}], rating: counts, reason: [{value: null, count: 1}], status: [{value: "pending", count: 1}]};
      return Response.json(problem ? {items: [], total: 0, groups: {source: [], rating: [], reason: [], status: []}} : {items: [row], total: 1, groups});
    }
    throw Error("Unexpected endpoint " + path);
  });
  vi.stubGlobal("fetch", fetcher);
  render(<MemoryRouter initialEntries={["/feedback?view=review"]}><ContentFeedback /></MemoryRouter>);
  expect(await screen.findByText("共 1 条")).toBeTruthy();
  expect(screen.getByText("1 条记录")).toBeTruthy();
  const countsPanel = document.querySelector(".feedback-counts");
  expect(countsPanel?.textContent).toBe("有帮助1存在问题0");
  expect(screen.getByText("日报 · 2026-12-01 · aaaaaaaa", {selector:"small"}).getAttribute("title")).toBe(row.source);
  fireEvent.change(screen.getByLabelText("评价筛选"), {target: {value: "problem"}});
  expect(await screen.findByText("共 0 条")).toBeTruthy();
  expect(screen.getByText("0 条记录")).toBeTruthy();
  expect(screen.getByText("当前条件下暂无反馈。")).toBeTruthy();
  expect(fetcher.mock.calls.filter(([path]) => path.includes("/review/"))).toHaveLength(2);
});

it("shows the owner's server counts across pages and sends the lifecycle filter", async () => {
  const api = new WorkbenchApi();
  vi.spyOn(sessionModule, "useWorkbenchSession").mockReturnValue({
    api, session: {member: {user_id: "reader", role: "researcher"}, csrf_token: "csrf"},
  } as sessionModule.WorkbenchSessionState);
  const requested: URL[] = [];
  vi.stubGlobal("fetch", async (path: string) => {
    const url = new URL(path, "http://localhost");
    if (url.pathname.endsWith("/access")) return Response.json({canReview: false});
    expect(url.pathname).toBe("/api/feedback/v1/items");
    requested.push(url);
    const withdrawn = url.searchParams.get("state") === "withdrawn";
    const total = withdrawn ? 2 : 30;
    const offset = Number(url.searchParams.get("offset"));
    const items = Array.from({length: Math.min(25, total - offset)}, (_, index) => ({
      id: String(index + offset), revision: 1, rating: "helpful", reason: null, assessment: "pending",
      updated: "2026-12-04", source: selection.target.dailyReportId,
      state: withdrawn || index + offset >= 28 ? "withdrawn" : "active",
    }));
    return Response.json({total, countsByState: {active: withdrawn ? 0 : 28, withdrawn: 2}, items});
  });
  render(<MemoryRouter initialEntries={["/feedback"]}><ContentFeedback /></MemoryRouter>);
  await screen.findByText("有效 28 条 · 已撤回 2 条");
  fireEvent.click(screen.getByRole("button", {name: "下一页"}));
  await screen.findByRole("button", {name: "上一页"});
  expect(screen.getByText("有效 28 条 · 已撤回 2 条")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("提交状态"), {target: {value: "withdrawn"}});
  await screen.findByText("有效 0 条 · 已撤回 2 条");
  expect(requested.map(url => [url.searchParams.get("state"), url.searchParams.get("offset")]))
    .toEqual([[null, "0"], [null, "25"], ["withdrawn", "0"]]);
});

it("retries freezing with the same batch ID and shows only currently usable references", async () => {
  const api = new WorkbenchApi(), writes: string[] = [];
  const id = "38cc8f17-66cc-4aa2-b201-52ea73219ea3";
  const inspect = vi.fn();
  vi.spyOn(api, "feedback").mockImplementation(async (route, method) => {
    if (method === "PUT") {
      writes.push(route);
      if (writes.length === 1) throw Error("回执中断");
      return {id};
    }
    if (route === "review/batches") return {total: 0, items: []};
    if (route.endsWith(id)) return {id, created: "2026-12-04", originalCount: 2, validCount: 1,
      groups: [{target: selection.target, category: "quality_example", rating: "helpful", reason: null,
        items: [{id: "surviving", revision: 1}]}]};
    throw Error("unexpected route: " + route);
  });
  render(<ContentFeedbackBatches api={api} inspect={inspect} />);
  fireEvent.click(screen.getByText("正文改进批次"));
  await screen.findByText("暂无批次。");
  fireEvent.click(screen.getByRole("button", {name:"冻结待处理材料"}));
  await screen.findByText("回执中断");
  fireEvent.click(screen.getByRole("button", {name:"冻结待处理材料"}));
  await screen.findByText("冻结 2 条 · 当前有效 1 条 · 相同引文及原因 1 组");
  expect(writes[0]).toBe(writes[1]);
  fireEvent.click(screen.getByText(/正向观察案例 ·/));
  fireEvent.click(screen.getByRole("button", {name:/查看反馈 survivin/}));
  expect(inspect).toHaveBeenCalledWith("surviving");
});
