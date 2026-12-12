// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import ContentFeedbackAI from "./ContentFeedbackAI";
import { WorkbenchApi } from "./workbench-api";

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const id = "38cc8f17-66cc-4aa2-b201-52ea73219ea3";
const otherId = "48cc8f17-66cc-4aa2-b201-52ea73219ea3";
const job = {id, feedbackId: id, cutoff: "2026-12-08T00:00:00Z", revision: 1, decisionVersion: 0, state: "evaluated", code: null};
const advice = {status: "suggested", requiresHumanApproval: true, model: "test-model", items: [{
  feedbackId: id, verdict: "needs_evidence", rationale: "需要外部证据", evidenceQuote: "<img src=x onerror=alert(1)>",
  impact: "unknown", cost: "low", component: "prompt", proposedChange: "补充引用", validationPlan: "独立留出集比较",
}]};
async function open() { fireEvent.click(screen.getByText("周期 AI 预评估")); await screen.findByRole("button", {name: /反馈 38cc8f17/}); }
async function select() { fireEvent.click(screen.getByRole("button", {name: /反馈 38cc8f17/})); }

it("loads only on expansion, renders untrusted advice as text and reuses original review", async () => {
  const fetcher = vi.fn(async (path: string) => {
    if (path.includes("?")) return Response.json({total: 1, items: [job]});
    if (path.endsWith("/evaluation")) return Response.json(advice);
    return Response.json(job);
  });
  vi.stubGlobal("fetch", fetcher);
  const inspect = vi.fn();
  render(<ContentFeedbackAI api={new WorkbenchApi()} inspect={inspect} />);
  expect(fetcher).not.toHaveBeenCalled();
  await open(); await select();
  await screen.findByText("补充引用");
  expect(screen.getByText(advice.items[0].evidenceQuote)).toBeTruthy();
  expect(document.querySelector("img")).toBeNull();
  expect(screen.getByText(/仅建议，需人工审核/)).toBeTruthy();
  expect(screen.queryByRole("button", {name: "恢复已保存结果"})).toBeNull();
  fireEvent.click(screen.getByRole("button", {name: "查看原反馈与固定原文"}));
  expect(inspect).toHaveBeenCalledWith(id);
  expect(screen.queryByText("补充引用")).toBeNull();
});

it("removes stale advice after refresh denial and never preserves a recovery button", async () => {
  let revoked = false;
  vi.stubGlobal("fetch", async (path: string) => {
    if (path.includes("?")) return Response.json({total: 1, items: [job]});
    if (path.endsWith("/evaluation")) return revoked
      ? Response.json({detail: {code: "evaluation_not_found", message: "反馈已撤回"}}, {status: 404}) : Response.json(advice);
    return Response.json({...job, state: "blocked"});
  });
  render(<ContentFeedbackAI api={new WorkbenchApi()} inspect={vi.fn()} />);
  await open(); await select(); await screen.findByText("补充引用");
  revoked = true;
  fireEvent.click(screen.getByRole("button", {name: "重新核对任务"}));
  expect(screen.queryByText("补充引用")).toBeNull();
  await screen.findByRole("alert");
  expect(screen.queryByRole("button", {name: "恢复已保存结果"})).toBeNull();
});

it("ignores a late old response after switching to invalidated material", async () => {
  let finish!: (value: Response) => void;
  const other = {...job, id: otherId, feedbackId: otherId, state: "invalidated"};
  const fetcher = vi.fn(async (path: string) => {
    if (path.includes("?")) return Response.json({total: 2, items: [job, other]});
    if (path.endsWith("/evaluation")) return new Promise<Response>(resolve => {finish = resolve;});
    return Response.json(path.endsWith(otherId) ? other : job);
  });
  vi.stubGlobal("fetch", fetcher);
  render(<ContentFeedbackAI api={new WorkbenchApi()} inspect={vi.fn()} />);
  await open(); await select();
  await waitFor(() => expect(finish).toBeTypeOf("function"));
  fireEvent.click(screen.getByRole("button", {name: /反馈 48cc8f17/}));
  await screen.findByText("原反馈或审核版本已变化，旧建议不可继续使用。");
  await act(async () => {finish(Response.json(advice));});
  expect(screen.queryByText("补充引用")).toBeNull();
});

it("recovers only a saved result using CSRF and the expected state", async () => {
  let recovered = false;
  const fetcher = vi.fn(async (path: string, init: RequestInit) => {
    const current = {...job, state: recovered ? "evaluated" : "blocked"};
    if (init.method === "POST") { recovered = true; return Response.json({...job, state: "evaluated"}); }
    if (path.includes("?")) return Response.json({total: 1, items: [current]});
    if (path.endsWith("/evaluation")) return Response.json(advice);
    return Response.json(current);
  });
  vi.stubGlobal("fetch", fetcher);
  const api = new WorkbenchApi();
  api.adoptSession({authenticated: true, csrf_token: "csrf-test", expires_at: "2099-01-01", member: {
    auth_provider: "local", user_id: "one", github_id: null, github_login: null, username: "one", display_name: "One",
    is_admin: true, status: "active", daily_generation_limit: 10, active_job_limit: 2,
  }});
  render(<ContentFeedbackAI api={api} inspect={vi.fn()} />);
  await open(); await select();
  fireEvent.click(await screen.findByRole("button", {name: "恢复已保存结果"}));
  await waitFor(() => expect(screen.queryByRole("button", {name: "恢复已保存结果"})).toBeNull());
  await screen.findByText("补充引用");
  const writes = fetcher.mock.calls.filter(([, init]) => init.method === "POST");
  expect(writes).toHaveLength(1);
  expect(writes[0][0]).toBe(`/api/feedback/v1/review/ai-jobs/${id}/reconcile`);
  expect(JSON.parse(writes[0][1].body as string)).toEqual({expectedState: "blocked"});
  expect(new Headers(writes[0][1].headers).get("X-CSRF-Token")).toBe("csrf-test");
});

it("filters and paginates server jobs, resets selection, and clears on collapse", async () => {
  const queries: URLSearchParams[] = [];
  vi.stubGlobal("fetch", async (path: string) => {
    const query = new URL(path, "https://local.test").searchParams;
    queries.push(query);
    return Response.json({total: 11, items: [job]});
  });
  render(<ContentFeedbackAI api={new WorkbenchApi()} inspect={vi.fn()} />);
  await open();
  fireEvent.click(screen.getByRole("button", {name: "下一页任务"}));
  await screen.findByRole("button", {name: "上一页任务"});
  fireEvent.change(screen.getByLabelText("任务状态"), {target: {value: "blocked"}});
  await waitFor(() => expect(queries.at(-1)?.get("state")).toBe("blocked"));
  expect(queries.at(-1)?.get("offset")).toBe("0");
  fireEvent.click(screen.getByText("周期 AI 预评估"));
  await waitFor(() => expect(screen.queryByLabelText("任务状态")).toBeNull());
});

it("rejects mismatched advice without presenting a recovery action", async () => {
  vi.stubGlobal("fetch", async (path: string) => {
    if (path.includes("?")) return Response.json({total: 1, items: [job]});
    if (path.endsWith("/evaluation")) return Response.json({...advice, items: [{...advice.items[0], feedbackId: otherId}]});
    return Response.json({...job, state: "blocked"});
  });
  render(<ContentFeedbackAI api={new WorkbenchApi()} inspect={vi.fn()} />);
  await open(); await select();
  await screen.findByText("模型建议与当前任务不匹配，请重新核对。");
  expect(screen.queryByText("补充引用")).toBeNull();
  expect(screen.queryByRole("button", {name: "恢复已保存结果"})).toBeNull();
});


it("removes saved advice when recovery is rejected by an active lease", async () => {
  const api = new WorkbenchApi();
  const call = vi.spyOn(api, "feedback").mockImplementation(async (route, method) => {
    if (method === "POST") throw Error("任务仍在运行，请稍后核对");
    if (route === "review/ai-jobs") return {total: 1, items: [{...job, state: "running"}]};
    if (route.endsWith("/evaluation")) return advice;
    return {...job, state: "running"};
  });
  render(<ContentFeedbackAI api={api} inspect={vi.fn()} />);
  await open(); await select();
  fireEvent.click(await screen.findByRole("button", {name: "恢复已保存结果"}));
  await screen.findByText("任务仍在运行，请稍后核对");
  expect(screen.queryByText("补充引用")).toBeNull();
  expect(screen.queryByRole("button", {name: "恢复已保存结果"})).toBeNull();
  expect(call.mock.calls.filter(([, method]) => method === "POST")).toHaveLength(1);
  expect((screen.getByRole("button", {name: "重新核对任务"}) as HTMLButtonElement).disabled).toBe(false);
});
