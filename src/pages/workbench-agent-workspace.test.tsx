// @vitest-environment jsdom
import { StrictMode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ResearchWorkbench from "./ResearchWorkbench";
import { WorkbenchSessionProvider, useWorkbenchSession, type WorkbenchSessionState } from "./WorkbenchSession";
import WorkbenchAgentWorkspace, { type WorkbenchAgentReportSlotProps, type WorkbenchAgentWorkspaceProps } from "./WorkbenchAgentWorkspace";
import { WorkbenchAgentApi } from "./workbench-agent-api";
import WorkbenchReportPanel from "./WorkbenchReportPanel";
import WorkbenchAgentMessage, { isSafeHttpUrl } from "./WorkbenchAgentMessage";
import WorkbenchAgentUsage, { formatNusd } from "./WorkbenchAgentUsage";
import { AgentFailureCard, AgentMemoryProposalCard, ResearchConfirmCard, ResearchProgressCard, ThinkingPhaseCard } from "./WorkbenchAgentToolCard";
import { WorkbenchApi, WorkbenchError, type Job, type Session, type Study } from "./workbench-api";
import { WorkbenchAgentStreamClient, type AgentStreamOptions } from "./workbench-agent-stream";
import {
  AgentApiError, type AgentMemoryItem, type AgentSession, type AgentSessionDetail, type AgentSSEEvent,
  type AgentSSEEventType, type AgentTurn, type AgentUsageSummary, type ProjectKnowledgeSettings,
  type ResearchCard, type StructuredReferenceChip, type WorkbenchMemoryProposalProps, type WorkbenchMemoryPanelProps,
} from "./workbench-agent-contracts";
import {
  agentFailure, agentWorkspaceReducer, createInitialAgentWorkspaceState, DEFAULT_PROJECT_SETTINGS,
  normalizeResearchQuery, THINKING_PHASE_LABELS, validResearchQuery, type AgentWorkspaceState,
} from "./workbench-agent-state";
import { parseAgentResearchParams, researchPath, safeNextPath, safeResearchContext, siteLoginReturn } from "./workbench-navigation";
import "./workbench-agent.css";

const stamp = "2026-12-01T08:00:00Z", future = "2099-01-01T00:00:00Z";
const project = (id: string, name = id === "p1" ? "Project A" : "Project B"): Study => ({ id, name, description: "", createdAt: stamp, updatedAt: stamp, reportCount: 2, activeJobCount: 0 });
const thread = (sessionId: string, studyId: string | null = "p1", title = sessionId): AgentSession => ({ sessionId, studyId, title, memoryMode: "confirm_first", createdAt: stamp });
const login = (userId = "owner-a", version: number | undefined = 2, role: Session["member"]["role"] = "researcher"): Session => ({
  authenticated: true, csrf_token: "fixture-csrf", expires_at: future,
  member: { user_id: userId, auth_provider: "local", github_id: null, github_login: null, username: userId,
    display_name: userId, is_admin: false, status: "active", daily_generation_limit: 10, active_job_limit: 2,
    ...(version !== undefined ? { authz_version: version, role } : {}) },
});
const report = (id = "j1", studyId = "p1", number = 1): Job => ({ id, studyId, number, status: "complete", query: "同名报告", days: 30,
  createdAt: stamp, completedAt: stamp, userReadableUntil: future, reportId: id,
  report: { html: `/api/research/studies/${studyId}/jobs/${id}/report.html`, json: `/api/research/studies/${studyId}/jobs/${id}/report.json` },
});
const sectionRef: StructuredReferenceChip = { id: "section:j1:version-7:stable-section", kind: "section", label: "同名章节",
  reportId: "j1", reportVersion: "version-7", sectionId: "stable-section", jsonPointer: "/sections/0", studyId: "p1" };
const usage: AgentUsageSummary = {
  track1: { timezone: "Asia/Shanghai", day: "2026-12-01", resetsAt: "2026-12-01T16:00:00Z", dailyGenerationLimit: 10, activeJobLimit: 2, charged: 3, refunded: 0, succeeded: 2, failed: 0, active: 1 },
  track2: { timezone: "UTC", day: "2026-12-01", resetsAt: "2026-12-02T00:00:00Z", currency: "USD", configured: true, state: "ready",
    limits: { turns: 50, tokens: 100000, costNusd: 10_000_000_000, activeExecutions: 2, activeStreams: 2, burst60s: 5 },
    used: { turns: 4, tokens: 1234, costNusd: 1_250_000_000, activeExecutions: 1, activeStreams: 1, burst60s: 1 },
    remaining: { turns: 46, tokens: 98766, costNusd: 8_750_000_000, activeExecutions: 1, activeStreams: 1, burst60s: 4 } },
};
function researchCard(patch: Partial<ResearchCard> = {}): ResearchCard {
  const draft = { projectId: "p1", query: "规范化研究问题", days: 30 as const };
  return { callId: "call1", sessionId: "s1", turnId: "t1", toolName: "research_query", createdAt: 1796112000,
    ...draft, draft, status: "pending_confirmation", draftVersion: 1, authzVersion: 2, argumentsDigest: "digest-1",
    confirmationExpiresAt: 4070908800, confirmationHash: "confirmation-hash", researchIdempotencyKey: "research-key",
    quota: { dailyGenerationLimit: 10, charged: 3, active: 1, activeJobLimit: 2, remainingDaily: 7, remainingActive: 1,
      day: "2026-12-01", resetsAt: "2026-12-01T16:00:00Z", timezone: "Asia/Shanghai" }, ...patch };
}
function memory(memoryId: string, memoryType: AgentMemoryItem["memoryType"] = "hypothesis"): AgentMemoryItem {
  return { memoryId, memoryType, sessionId: "s1", body: `私密记忆 ${memoryId}`, state: "proposed", status: "proposed", version: 7,
    consentVersion: null, sourceRefs: ["private-source"], createdAt: stamp, updatedAt: stamp, deletedAt: null };
}
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done; }); return { promise, resolve }; }

// Real byte streams go through the frozen SDK, including SSE framing and fetch.
class SSEChannel {
  private controller!: ReadableStreamDefaultController<Uint8Array>;
  seq = 0;
  cancel = vi.fn();
  readonly response: Response;
  constructor(readonly turnId: string) {
    this.response = new Response(new ReadableStream<Uint8Array>({ start: controller => { this.controller = controller; }, cancel: this.cancel }), { headers: { "Content-Type": "text/event-stream" } });
  }
  frame(event: AgentSSEEventType, payload: unknown, seq = ++this.seq) {
    this.seq = Math.max(this.seq, seq);
    return `id: ${this.turnId}:${seq}\nevent: ${event}\ndata: ${JSON.stringify({ v: 1, turnId: this.turnId, seq, at: stamp, payload })}\n\n`;
  }
  emit(event: AgentSSEEventType, payload: unknown, seq?: number) { this.push(this.frame(event, payload, seq)); }
  push(frame: string) { this.controller.enqueue(new TextEncoder().encode(frame)); }
  close() { this.controller.close(); }
}

let api: WorkbenchApi, serverSession: Session | undefined, sessions: AgentSession[], details: Record<string, AgentSessionDetail>;
let projects: Study[], jobs: Job[], cards: ResearchCard[], memories: AgentMemoryItem[], settings: Record<string, ProjectKnowledgeSettings>;
let channels: SSEChannel[], turns: Record<string, AgentTurn>, nextTurn: number, nextSession: number;
let fetcher: ReturnType<typeof vi.fn<typeof fetch>>;
let intercept: ((path: string, init: RequestInit) => Response | Promise<Response> | undefined) | undefined;
let sessionState: WorkbenchSessionState | null, reportSlot: WorkbenchAgentReportSlotProps | undefined;

beforeEach(() => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "enabled"); vi.stubEnv("VITE_WORKBENCH_ORIGIN", "");
  vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date(stamp));
  localStorage.clear(); sessionStorage.clear();
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  // jsdom has no pointer capture or PointerEvent; preserve the actual event fields.
  vi.stubGlobal("PointerEvent", class extends MouseEvent { pointerId: number; constructor(type: string, init: PointerEventInit = {}) { super(type, init); this.pointerId = init.pointerId ?? 1; } });
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue({ width: 1000, height: 800, left: 0, right: 1000, top: 0, bottom: 800, x: 0, y: 0, toJSON() {} });
  for (const [name, value] of Object.entries({ setPointerCapture: vi.fn(), hasPointerCapture: vi.fn(() => true), releasePointerCapture: vi.fn() })) {
    Object.defineProperty(Element.prototype, name, { configurable: true, value });
  }
  Object.defineProperty(URL, "createObjectURL", { configurable: true, value: vi.fn(() => "blob:agent-fixture") });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn() });
  vi.stubGlobal("EventSource", vi.fn(() => { throw new Error("EventSource is forbidden"); }));
  serverSession = login(); sessions = [thread("s1", "p1", "A 第一对话"), thread("s2", "p1", "A 第二对话"), thread("s3", "p2", "B 对话"), thread("solo", null, "独立对话")];
  details = Object.fromEntries(sessions.map(item => [item.sessionId, { ...item, messages: [] }]));
  projects = [project("p1"), project("p2")]; jobs = [report(), report("j2", "p1", 2)]; cards = []; memories = [];
  settings = { p1: { ...DEFAULT_PROJECT_SETTINGS }, p2: { ...DEFAULT_PROJECT_SETTINGS } };
  channels = []; turns = {}; nextTurn = 0; nextSession = 0; intercept = undefined; sessionState = null; reportSlot = undefined;
  fetcher = vi.fn(async (input, init = {}) => {
    const path = String(input), url = new URL(path, "https://fixture.test"), method = init.method || "GET";
    const overridden = intercept?.(path, init); if (overridden !== undefined) return overridden;
    const body = init.body ? JSON.parse(String(init.body)) : {};
    if (url.pathname === "/api/session") return serverSession ? json(serverSession) : json({ detail: { code: "authentication_required" } }, 401);
    if (/^\/api\/session\/logout/.test(path)) { serverSession = undefined; return json({ ok: true }); }
    if (url.pathname === "/api/agent/usage") return json(usage);
    if (url.pathname === "/api/agent/sessions") {
      if (method === "POST") { const item = thread(`new${++nextSession}`, body.studyId ?? null, body.title || "新对话"); sessions.push(item); details[item.sessionId] = { ...item, messages: [] }; return json(item); }
      const offset = Number(url.searchParams.get("offset") || 0);
      return json({ sessions: sessions.slice(offset, offset + 100), total: sessions.length, hasMore: false });
    }
    let match = /^\/api\/agent\/projects\/([^/]+)\/settings$/.exec(url.pathname);
    if (match) { if (method === "PATCH") settings[match[1]] = { ...settings[match[1]], ...body }; return json(settings[match[1]]); }
    match = /^\/api\/agent\/sessions\/([^/]+)\/memory-mode$/.exec(url.pathname);
    if (match) {
      const result = { sessionId: match[1], memoryMode: body.memoryMode, consentVersion: body.consentVersion ?? null };
      details[match[1]] = { ...details[match[1]], ...result }; return json(result);
    }
    if (url.pathname === "/api/notes/v1/items/n1" && method === "DELETE") return json({ requestId: "delete-n1", externalNoteId: "n1", sourceApp: "workbench", version: 2, status: "deleted", noteId: "n1", indexState: "deleted" });
    match = /^\/api\/agent\/sessions\/([^/]+)$/.exec(url.pathname);
    if (match) {
      const id = match[1];
      if (method === "DELETE") { sessions = sessions.filter(item => item.sessionId !== id); delete details[id]; return new Response(null, { status: 204 }); }
      if (method === "PATCH") { sessions = sessions.map(item => item.sessionId === id ? { ...item, title: body.title } : item); details[id] = { ...details[id], title: body.title }; return json(sessions.find(item => item.sessionId === id)); }
      return json(details[id]);
    }
    match = /^\/api\/agent\/sessions\/([^/]+)\/turns$/.exec(url.pathname);
    if (match) { const turn: AgentTurn = { turnId: `t${++nextTurn}`, sessionId: match[1], state: "running", eventsUrl: `/api/agent/turns/t${nextTurn}/events` }; turns[turn.turnId] = turn; return json(turn); }
    match = /^\/api\/agent\/turns\/([^/]+)\/events$/.exec(url.pathname);
    if (match) { const channel = new SSEChannel(match[1]); channels.push(channel); return channel.response; }
    match = /^\/api\/agent\/turns\/([^/]+)(\/cancel)?$/.exec(url.pathname);
    if (match) { if (match[2]) turns[match[1]] = { ...turns[match[1]], state: "cancelled", settlementState: "settled" }; return json(turns[match[1]]); }
    match = /^\/api\/agent\/sessions\/([^/]+)\/research-cards$/.exec(url.pathname);
    if (match) return json({ sessionId: match[1], cards: cards.filter(card => card.sessionId === match![1]) });
    match = /^\/api\/agent\/sessions\/([^/]+)\/research-drafts$/.exec(url.pathname);
    if (match) {
      // create_draft is insert-only; reusing a call ID is a real backend 409.
      const callId = body.callId || crypto.randomUUID();
      if (cards.some(card => card.callId === callId)) return json({ detail: { code: "confirmation_mismatch" } }, 409);
      const card = researchCard({ ...body, callId, sessionId: match[1], draft: { projectId: body.projectId, query: body.query, days: body.days },
        draftVersion: 1, confirmationHash: `confirmation-${callId}`, argumentsDigest: `digest-${callId}` });
      cards.push(card); return json(card);
    }
    match = /^\/api\/agent\/tool-calls\/([^/]+)(\/(confirm|reject))?$/.exec(url.pathname);
    if (match) { const card = cards.find(item => item.callId === match![1])!; if (match[3]) {
      if (match[3] === "confirm" && (body.confirmationHash !== card.confirmationHash || body.projectId !== card.projectId || body.query !== card.query || body.days !== card.days)) return json({ detail: { code: "confirmation_mismatch" } }, 409);
      const next = { ...card, status: match[3] === "confirm" ? "confirmed" as const : "rejected" as const }; cards = cards.map(item => item.callId === next.callId ? next : item); return json(next); } return json(card); }
    if (url.pathname === "/api/agent/memories") return json({ items: memories, limit: 100, offset: 0, hasMore: false });
    match = /^\/api\/agent\/memories\/([^/]+)(\/(confirm|reject|undo))?$/.exec(url.pathname);
    if (match) { const item = memories.find(item => item.memoryId === match![1])!;
      const retracted = match[3] === "reject" || match[3] === "undo" || method === "DELETE";
      const next: AgentMemoryItem = { ...item, ...body, version: item.version + 1, body: retracted ? "" : body.body ?? item.body,
        sourceRefs: retracted ? [] : item.sourceRefs, deletedAt: method === "DELETE" ? stamp : item.deletedAt,
        state: retracted ? "retracted" : "committed", status: retracted ? "retracted" : "confirmed" };
      memories = memories.map(item => item.memoryId === next.memoryId ? next : item); return json(next); }
    throw new Error(`Unexpected fixture endpoint: ${method} ${path}`);
  });
  vi.stubGlobal("fetch", fetcher);
  // Track 1 is read-only in these fixtures. Agent API and SSE use real SDKs.
  vi.spyOn(WorkbenchApi.prototype, "studies").mockImplementation(async (offset = 0) => ({ items: projects.slice(offset), offset, total: projects.length, limit: 20 }));
  vi.spyOn(WorkbenchApi.prototype, "jobs").mockImplementation(async id => ({ items: jobs.filter(job => job.studyId === id), offset: 0, total: jobs.filter(job => job.studyId === id).length, limit: 20 }));
  vi.spyOn(WorkbenchApi.prototype, "job").mockImplementation(async (_study, id) => jobs.find(job => job.id === id)!);
  vi.spyOn(WorkbenchApi.prototype, "ownerReport").mockImplementation(async id => jobs.find(job => job.id === id)!);
  vi.spyOn(WorkbenchApi.prototype, "ownerReports").mockImplementation(async () => ({ items: jobs.map(job => ({ ...job, projectId: job.studyId, projectName: project(job.studyId).name, conversationId: "c1", conversationName: "历史研究" })) }));
  vi.spyOn(WorkbenchApi.prototype, "archives").mockResolvedValue({ items: [] });
  vi.spyOn(WorkbenchApi.prototype, "conversations").mockResolvedValue({ items: [], total: 0, offset: 0, limit: 20 });
  vi.spyOn(WorkbenchApi.prototype, "conversation").mockImplementation(async id => ({ ...project("p1"), id, name: "历史对话", projectId: "p1", storageStudyId: "p1", requestCount: 1, legacy: false }));
  vi.spyOn(WorkbenchApi.prototype, "conversationJobs").mockResolvedValue({ items: jobs, total: jobs.length, offset: 0, limit: 20 });
  vi.spyOn(WorkbenchApi.prototype, "usage").mockResolvedValue({ ...usage.track1, accepted: 3 });
  vi.spyOn(WorkbenchApi.prototype, "report").mockImplementation(async () => new Response("<h1>私密报告正文</h1>", { headers: { "Content-Type": "text/html" } }).blob());
  vi.spyOn(WorkbenchApi.prototype, "createStudy").mockImplementation(async name => { const item = project("p3", name); projects.push(item); return item; });
  vi.spyOn(WorkbenchApi.prototype, "renameStudy").mockImplementation(async (id, name) => { const item = project(id, name); projects = projects.map(old => old.id === id ? item : old); return item; });
  vi.spyOn(WorkbenchApi.prototype, "deleteStudy").mockResolvedValue({ studyId: "p1", deleteState: "complete", affectedReportIds: [], failedReportIds: [] } as Awaited<ReturnType<WorkbenchApi["deleteStudy"]>>);
  api = new WorkbenchApi(); api.adoptSession(serverSession);
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); localStorage.clear(); sessionStorage.clear(); });

function calls(path: string | RegExp, method?: string) {
  return fetcher.mock.calls.filter(([input, init]) => {
    const pathname = new URL(String(input), "https://fixture.test").pathname;
    return (typeof path === "string" ? pathname === path : path.test(pathname)) && (!method || (init?.method || "GET") === method);
  });
}
const turnPosts = () => calls(/\/sessions\/[^/]+\/turns$/, "POST");
const confirmations = () => calls(/\/tool-calls\/[^/]+\/confirm$/, "POST");
const composer = () => screen.getByRole("textbox", { name: "Agent 消息" }) as HTMLTextAreaElement;
const currentWorkspace = () => document.querySelector(".wb-agent-workspace") as HTMLElement;
async function flush() { await act(async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); }); }
function Harness({ overrides = {} }: { overrides?: Partial<WorkbenchAgentWorkspaceProps> }) {
  const location = useLocation(), navigate = useNavigate();
  return <><output data-testid="location">{location.pathname + location.search}</output><WorkbenchAgentWorkspace api={api} session={serverSession || login()} available researchSearch={location.search}
    onNavigate={navigate} onArchives={() => navigate("/research/archives")} deletedReports={new Set()} onReportDeleted={vi.fn()} {...overrides} /></>;
}
function show(path = "/research?project=p1&session=s1", overrides: Partial<WorkbenchAgentWorkspaceProps> = {}, strict = false) {
  const content = <MemoryRouter initialEntries={[path]}><Harness overrides={overrides} /></MemoryRouter>;
  return render(strict ? <StrictMode>{content}</StrictMode> : content);
}
async function ready() { await screen.findByRole("button", { name: "A 第一对话" }); await waitFor(() => expect(composer().disabled).toBe(false)); await flush(); }
async function send(text = "私密用户消息") {
  await ready(); fireEvent.change(composer(), { target: { value: text } }); fireEvent.click(screen.getByRole("button", { name: "发送" }));
  await waitFor(() => expect(channels.length).toBeGreaterThan(0)); await flush(); return channels[channels.length - 1];
}
async function emit(channel: SSEChannel, event: AgentSSEEventType, payload: unknown, seq?: number) { await act(async () => { channel.emit(event, payload, seq); }); await flush(); }
function reportRenderer(props: WorkbenchAgentReportSlotProps) {
  reportSlot = props;
  return <div className="wb-report-panel"><div className="wb-report-panel-body" tabIndex={0}>Reader fixture</div></div>;
}
function SessionControls() {
  sessionState = useWorkbenchSession(); const navigate = useNavigate();
  return <><button onClick={() => navigate("/research/archives")}>测试归档</button><button onClick={() => navigate("/research?project=p1&session=s1")}>测试返回</button></>;
}
function showResearch(path = "/research") { return render(<MemoryRouter initialEntries={[path]}><WorkbenchSessionProvider><SessionControls /><ResearchWorkbench /></WorkbenchSessionProvider></MemoryRouter>); }

describe("v3/v4 routing and private workspace lifetime", () => {
  it("renders the real PR #111 workspace for a v3 session", async () => {
    serverSession = login("legacy"); delete serverSession.member.authz_version; delete serverSession.member.role; showResearch();
    await screen.findByText("开始一次研究"); expect(document.querySelector(".wb-agent-workspace")).toBeNull();
    expect(screen.getByRole("form", { name: "报告请求" })).toBeTruthy(); expect(calls("/api/agent/sessions")).toHaveLength(0);
  });
  it("renders three panes for v4 and keeps their DOM and draft alive through archives", async () => {
    showResearch("/research?project=p1&session=s1&job=j1"); await ready(); await screen.findByTitle("当前报告预览");
    const root = currentWorkspace(), history = root.querySelector(".wb-message-history"), body = root.querySelector(".wb-report-panel-body"), input = composer();
    expect(root.querySelector(".wb-agent-sidebar")).toBeTruthy(); expect(root.querySelector(".wb-agent-main")).toBeTruthy(); expect(root.querySelector(".wb-agent-reader")).toBeTruthy();
    fireEvent.change(input, { target: { value: "私密未发送草稿" } }); fireEvent.click(screen.getByRole("button", { name: "测试归档" }));
    await screen.findByRole("heading", { name: "已归档报告", level: 1 }); expect(root.closest("[data-workbench-view]")?.hasAttribute("hidden")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "测试返回" })); await waitFor(() => expect(root.closest("[data-workbench-view]")?.hasAttribute("hidden")).toBe(false));
    expect(currentWorkspace()).toBe(root); expect(composer()).toBe(input); expect(input.value).toBe("私密未发送草稿");
    expect(root.querySelector(".wb-message-history")).toBe(history); expect(root.querySelector(".wb-report-panel-body")).toBe(body);
  });
  it.each(["account", "authz"])("remounts and aborts an active stream on %s change", async kind => {
    showResearch("/research?project=p1&session=s1"); const channel = await send();
    await emit(channel, "message.delta", { messageId: "assistant-1", text: "旧账号私密回答" }); fireEvent.change(composer(), { target: { value: "旧账号私密草稿" } });
    const oldRoot = currentWorkspace(), oldInput = composer(), signal = calls(/\/events$/)[0][1]?.signal;
    const next = kind === "account" ? login("owner-b") : login("owner-a", 3); serverSession = next;
    act(() => sessionState!.acceptSession(next));
    expect(signal?.aborted).toBe(true); await ready(); expect(currentWorkspace()).not.toBe(oldRoot); expect(composer()).not.toBe(oldInput);
    expect(composer().value).toBe(""); expect(document.body.textContent).not.toContain("旧账号私密回答"); expect(channel.cancel).toHaveBeenCalled();
  });
  it.each(["?study=p1&job=j1", "?conversation=c1&job=j1", "?project=p1&session=s1&job=j1&tab=outline&section=%2Fsections%2F0"])("opens %s using HTML only", async search => {
    show("/research" + search); await screen.findByTitle("当前报告预览");
    expect(api.report).toHaveBeenCalledWith("p1", "j1", "html", expect.any(AbortSignal));
    expect(vi.mocked(api.report).mock.calls.filter(call => call[2] === "json")).toHaveLength(0);
    expect(currentWorkspace().getAttribute("data-reader-open")).toBe("true");
  });
  it.each([
    { entry: "selector", tab: "outline", section: undefined },
    { entry: "history", tab: "notes", section: undefined },
    { entry: "overview", tab: "outline", section: undefined },
    { entry: "citation", tab: "notes", section: undefined },
    { entry: "citation", tab: "outline", section: "/sections/2" },
  ])("resets reader coordinates when $entry opens another report from $tab (section=$section)", async ({ entry, tab, section }) => {
    details.s1.messages = [{ messageId: "citation-message", sessionId: "s1", turnId: "t0", role: "assistant", body: "报告引用", sourceRefs: [], createdAt: stamp,
      citations: [{ citationId: "j2-citation", reportId: "j2", sectionId: section, title: "打开第二份报告" }] }];
    vi.mocked(api.report).mockImplementation(async (_study, _job, format) => new Response(format === "json" ? JSON.stringify({ title: "Report", sections: [{ title: "Section", body: "Evidence" }] }) : "<h1>私密报告正文</h1>").blob());
    const rendered: WorkbenchAgentReportSlotProps[] = [];
    show(`/research?project=p1&session=s1&job=j1&tab=${tab}&section=%2Fsections%2F0${entry === "overview" ? "&view=reports" : ""}`, {
      renderReportPanel: props => { reportSlot = props; rendered.push(props); return <WorkbenchReportPanel {...props} />; },
    });
    if (entry === "overview") { await screen.findByRole("region", { name: "本人报告总览" }); await flush(); }
    else { await ready(); await flush(); }
    if (tab === "outline") {
      await screen.findByTitle("当前报告预览");
      act(() => reportSlot!.agent.onTabChange!("outline")); await flush();
    } else await screen.findByRole("region", { name: "划词笔记" });
    expect(reportSlot!.agent.activeTab).toBe(tab); expect(reportSlot!.agent.activeSectionId).toBe("/sections/0");
    const jsonBeforeSwitch = vi.mocked(api.report).mock.calls.filter(call => call[2] === "json").length;
    if (entry === "selector") fireEvent.change(screen.getByRole("combobox", { name: "当前对话的报告" }), { target: { value: "j2" } });
    else if (entry === "history") fireEvent.click(screen.getByRole("button", { name: "报告 #2 · 同名报告" }));
    else if (entry === "overview") fireEvent.click(await within(screen.getByRole("region", { name: "本人报告总览" })).findByRole("button", { name: /同名报告.*报告 #2/ }));
    else fireEvent.click(await screen.findByRole("button", { name: "打开第二份报告" }));
    await waitFor(() => expect(api.report).toHaveBeenCalledWith("p1", "j2", "html", expect.any(AbortSignal))); await flush();
    const query = new URLSearchParams(screen.getByTestId("location").textContent!.split("?")[1]);
    expect(query.get("job")).toBe("j2"); expect(query.get("tab")).toBe("original");
    if (section) expect(query.get("section")).toBe(section); else expect(query.has("section")).toBe(false);
    const nextReport = rendered.filter(props => props.jobId === "j2"); expect(nextReport.length).toBeGreaterThan(0);
    for (const props of nextReport) { expect(props.agent.activeTab).toBe("original"); expect(props.agent.activeSectionId).toBe(section); }
    expect(vi.mocked(api.report).mock.calls.filter(call => call[2] === "json")).toHaveLength(jsonBeforeSwitch);
    expect(calls(/\/report\.json$/)).toHaveLength(0);
  });
  it("opens owner report overview and its reports, with archive and memory entry points", async () => {
    show("/research?view=reports"); const overview = await screen.findByRole("region", { name: "本人报告总览" });
    expect(api.ownerReports).toHaveBeenCalled(); fireEvent.click((await within(overview).findAllByRole("button", { name: /同名报告/ }))[0]);
    await screen.findByTitle("当前报告预览"); expect(vi.mocked(api.report).mock.calls.every(call => call[2] === "html")).toBe(true);
    expect(screen.getAllByRole("button", { name: "已归档报告" }).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "个人知识库与记忆" })); await screen.findByRole("dialog", { name: "个人知识库与记忆" });
    expect(calls("/api/agent/memories")).toHaveLength(1);
  });
  it("survives StrictMode effect replay without losing first-turn messages", async () => {
    show(undefined, {}, true); const channel = await send(); await emit(channel, "message.delta", { messageId: "a1", text: "严格模式回答" });
    await emit(channel, "turn.completed", { status: "completed", settlementState: "settled" });
    expect(screen.getAllByText("严格模式回答")).toHaveLength(1); expect(screen.getAllByText("私密用户消息")).toHaveLength(1); expect(turnPosts()).toHaveLength(1);
  });
});

describe("navigation allowlist across all entry points", () => {
  it.each(["?study=s1&job=j1", "?conversation=c1&job=j1", "?view=reports", "?project=p1&session=s1&job=j1&tab=outline&section=%2Fsections%2F0"])("preserves %s", search => {
    const path = "/research" + search;
    expect(researchPath(search)).toBe(path); expect(safeNextPath(path)).toBe(path);
    expect(safeResearchContext({ path, scrollY: 123 })).toEqual({ path, scrollY: 123 }); expect(siteLoginReturn("/research", search)).toBe("/#" + path);
    expect(parseAgentResearchParams(search).invalid).toBe(false);
  });
  it.each(["?project=p1&job=j1&tab=invalid", "?study=s1&project=p1", "?conversation=c1&session=s1", "?study=s1&conversation=c1",
    "?project=p1&project=p2", "?session=s1&session=s1", "?job=j1&job=j1&view=reports", "?view=reports&view=reports", "?view=reports&view=private",
    "?project=p1&job=j1&tab=notes&tab=outline", "?project=p1&job=j1&section=x&section=y", "?project=p1&job=j1&section=%2Fsections%2F..%2F0",
    "?project=p1&job=j1&section=%252e%252e", "?project=p1&tab=outline", "?session=s1&section=chapter", "?job=j1", "?project=..", "?session=%2Fprivate"])("rejects invalid or ambiguous coordinates %s", search => {
    expect(researchPath(search)).toBe("/research"); expect(safeNextPath("/research" + search)).toBe("/research");
    expect(siteLoginReturn("/research", search)).toBe("/#/research"); expect(safeResearchContext({ path: "/research" + search, scrollY: 0 })).toBeUndefined();
    expect(parseAgentResearchParams(search).invalid).toBe(true);
  });
  it("strips unknown/private query values and rejects them as restorable state", () => {
    const search = "?project=p1&session=s1&message=PRIVATE&draft=PRIVATE&token=PRIVATE&memory=PRIVATE&notes=PRIVATE";
    expect(researchPath(search)).toBe("/research?project=p1&session=s1"); expect(safeNextPath("/research" + search)).toBe("/research?project=p1&session=s1");
    expect(siteLoginReturn("/research", search)).toBe("/#/research?project=p1&session=s1"); expect(safeResearchContext({ path: "/research" + search, scrollY: 1 })).toBeUndefined();
  });
});

describe("project tree, isolation, settings, usage and viewer permissions", () => {
  it("renders project threads and standalone sessions, and collapses/searches groups", async () => {
    show(); await ready();
    expect(screen.getByRole("button", { name: "A 第一对话" })).toBeTruthy(); expect(screen.getByRole("button", { name: "A 第二对话" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "独立对话" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "折叠项目：Project A" })); expect(screen.queryByRole("button", { name: "A 第一对话" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "展开项目：Project A" }));
    fireEvent.change(screen.getByRole("searchbox", { name: "搜索项目与对话" }), { target: { value: "第二对话" } });
    expect(screen.getByRole("button", { name: "A 第二对话" })).toBeTruthy(); expect(screen.queryByRole("button", { name: "B 对话" })).toBeNull();
  });
  it("creates both project and standalone sessions and renames/deletes with research retention copy", async () => {
    show(); await ready();
    const row = screen.getByRole("button", { name: "Project A" }).closest(".wb-agent-project") as HTMLElement;
    fireEvent.click(within(row).getByRole("button", { name: "在项目中新建对话" }));
    await waitFor(() => expect(calls("/api/agent/sessions", "POST")).toHaveLength(1)); await flush();
    expect(JSON.parse(String(calls("/api/agent/sessions", "POST")[0][1]?.body))).toEqual({ title: "新对话", studyId: "p1", memoryMode: "confirm_first" });
    fireEvent.click(screen.getByRole("button", { name: "重命名对话：新对话" }));
    fireEvent.change(screen.getByRole("textbox", { name: "重命名对话" }), { target: { value: "已改名" } }); fireEvent.click(screen.getByRole("button", { name: "保存名称" }));
    await screen.findByRole("button", { name: "已改名" }); expect(JSON.parse(String(calls("/api/agent/sessions/new1", "PATCH")[0][1]?.body))).toEqual({ title: "已改名" });
    fireEvent.click(screen.getByRole("button", { name: "删除对话：已改名" })); const dialog = screen.getByRole("alertdialog", { name: "确认删除" });
    expect(dialog.textContent).toContain("Track 1 研究任务和报告会保留"); expect(calls("/api/agent/sessions/new1", "DELETE")).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole("button", { name: "取消删除" })); expect(calls("/api/agent/sessions/new1", "DELETE")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "删除对话：已改名" })); fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "确认删除" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "已改名" })).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "新建对话" })); await waitFor(() => expect(calls("/api/agent/sessions", "POST")).toHaveLength(2));
    expect(JSON.parse(String(calls("/api/agent/sessions", "POST")[1][1]?.body)).studyId).toBeNull(); expect(jobs).toHaveLength(2);
  });
  it("clears Project A references/drafts and rejects stale reader callbacks after selecting B", async () => {
    show("/research?project=p1&session=s1&job=j1", { renderReportPanel: reportRenderer }); await ready(); const stale = reportSlot!.agent;
    act(() => stale.onAskAgentAboutSection!({ reference: sectionRef, promptDraft: "A 的私密问题" }));
    act(() => stale.onDeriveSubResearch!({ projectId: "p1", sourceReference: sectionRef, queryDraft: "A 的私密研究草稿" }));
    expect(document.querySelector(`[data-ref-id="${sectionRef.id}"]`)).toBeTruthy(); expect(screen.getByRole("textbox", { name: "研究问题" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Project B" })); await flush();
    expect(composer().value).toBe(""); expect(document.querySelector(".wb-agent-reference-chip")).toBeNull(); expect(screen.queryByRole("region", { name: "研究查询确认" })).toBeNull();
    act(() => {
      stale.onAskAgentAboutSection!({ reference: sectionRef, promptDraft: "迟到的 A 问题" });
      stale.onDeriveSubResearch!({ projectId: "p1", sourceReference: sectionRef, queryDraft: "迟到的 A 研究" }); stale.onSelectSection!(sectionRef);
    });
    expect(composer().value).toBe(""); expect(document.querySelector(".wb-agent-reference-chip")).toBeNull(); expect(document.body.textContent).not.toContain("A 的私密研究草稿");
    expect(turnPosts()).toHaveLength(0); expect(confirmations()).toHaveLength(0); expect(screen.getByTestId("location").textContent).toBe("/research?project=p2");
  });
  it("fences late project reads, including clients that ignore their AbortSignal", async () => {
    const late = deferred<{ items: Job[]; total: number; offset: number; limit: number }>();
    vi.mocked(api.jobs).mockImplementation(id => id === "p1" ? late.promise : Promise.resolve({ items: [report("b-job", "p2")], total: 1, offset: 0, limit: 20 }));
    show(); await ready(); const oldSignal = vi.mocked(api.jobs).mock.calls.find(call => call[0] === "p1")![2];
    fireEvent.click(screen.getByRole("button", { name: "Project B" })); expect(oldSignal?.aborted).toBe(true);
    await act(async () => late.resolve({ items: [report("private-a")], total: 1, offset: 0, limit: 20 })); await flush();
    expect(screen.queryByRole("button", { name: /private-a/ })).toBeNull();
    expect(calls("/api/agent/projects/p2/settings")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "选择技能与引用" }));
    expect(screen.getAllByRole("option").filter(option => option.textContent?.startsWith("@report:"))).toHaveLength(1);
  });
  it("GETs settings and PATCHes exactly one of the four fields per toggle", async () => {
    show(); await ready(); const switches = [
      ["当前项目报告", "use_reports", false], ["划词笔记", "use_notes", false],
      ["个人全局跨项目记忆", "use_global_memory", true], ["公开日报语料", "use_public_daily", false],
    ] as const;
    for (const [label, key, checked] of switches) {
      const control = screen.getByRole("switch", { name: label }); await waitFor(() => expect((control as HTMLButtonElement).disabled).toBe(false));
      expect(control.getAttribute("aria-checked")).toBe(String(!checked)); fireEvent.click(control);
      await waitFor(() => expect(control.getAttribute("aria-checked")).toBe(String(checked)));
      const patches = calls("/api/agent/projects/p1/settings", "PATCH"); expect(JSON.parse(String(patches.at(-1)![1]?.body))).toEqual({ [key]: checked });
    }
    expect(calls("/api/agent/projects/p1/settings", "GET")).toHaveLength(1); expect(calls("/api/agent/projects/p1/settings", "PATCH")).toHaveLength(4);
  });
  it("blocks sending and context adoption from a mismatched project/session URL, including refresh", async () => {
    details.s1.messages = [{ messageId: "private-a", turnId: "old", sessionId: "s1", role: "assistant", body: "PROJECT_A_PRIVATE_HISTORY", sourceRefs: [], createdAt: stamp }];
    show("/research?project=p2&session=s1"); await screen.findByText("会话与项目不匹配。");
    expect(composer().disabled).toBe(true); expect(document.body.textContent).not.toContain("PROJECT_A_PRIVATE_HISTORY"); expect(turnPosts()).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "重新读取对话" })); await flush();
    expect(composer().disabled).toBe(true); expect(document.body.textContent).not.toContain("PROJECT_A_PRIVATE_HISTORY"); expect(turnPosts()).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "B 对话" })); await ready(); expect(composer().value).toBe("");
    await send("Project B 新问题"); expect(new URL(String(turnPosts()[0][0]), "https://fixture.test").pathname).toBe("/api/agent/sessions/s3/turns");
    expect(JSON.parse(String(turnPosts()[0][1]?.body)).references).toEqual([]);
  });
  it("renders both quota tracks with their actual day boundaries and integer nano-USD cost", async () => {
    show(); await ready(); const panel = screen.getByRole("region", { name: "研究和 Agent 用量" });
    for (const text of ["Track 1 Deep Research", "北京时间日界 (Asia/Shanghai)", "Track 2 Agent", "UTC 日界 (UTC)", "每日轮次 4 / 50", "Tokens 1234 / 100000", "费用 $1.25 / $10.00 USD"]) expect(panel.textContent).toContain(text);
    expect(formatNusd(1_250_000_000)).toBe("$1.25"); expect(formatNusd(0)).toBe("$0.00");
  });
  it("blocks all knowledge writes, sending, and research confirmation for viewers", async () => {
    cards = [researchCard()]; show(undefined, { session: login("viewer", 2, "viewer") });
    await screen.findByRole("region", { name: "研究查询确认" }); await waitFor(() => expect(screen.getAllByRole("switch")).toHaveLength(4));
    expect(document.body.textContent).toContain("Viewer 角色为只读权限");
    for (const control of screen.getAllByRole("switch") as HTMLButtonElement[]) { expect(control.disabled).toBe(true); fireEvent.click(control); }
    expect(composer().disabled).toBe(true); expect((screen.getByRole("button", { name: "发送" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "确认并消耗 1 次研究额度" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "确认并消耗 1 次研究额度" }));
    expect(calls(/\/settings$/, "PATCH")).toHaveLength(0); expect(turnPosts()).toHaveLength(0); expect(confirmations()).toHaveLength(0);
  });
  it("makes unconfigured Track 2 quota visible", () => {
    render(<WorkbenchAgentUsage usage={{ ...usage, track2: { ...usage.track2, configured: false, state: "unconfigured" } }} />);
    expect(screen.getByRole("status").textContent).toContain("Agent 额度尚未配置或当前不可用");
  });
});

describe("@ composer, structured reference identity and reader callbacks", () => {
  it("supports ArrowDown/ArrowUp/Enter/Tab/Escape without auto-sending", async () => {
    show(); await ready(); const input = composer();
    fireEvent.change(input, { target: { value: "@", selectionStart: 1 } });
    expect(screen.getByRole("listbox", { name: "技能与引用" })).toBeTruthy(); expect(screen.getByRole("option", { name: "@研究查询" }).getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(input, { key: "ArrowDown" }); expect(screen.getByRole("option", { name: "@拆解报告" }).getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(input, { key: "ArrowUp" }); fireEvent.keyDown(input, { key: "ArrowDown" }); fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.queryByRole("listbox")).toBeNull(); expect(document.querySelector('[data-kind="skill"]')?.textContent).toContain("@拆解报告"); expect(input.value).toBe("");
    fireEvent.change(input, { target: { value: "@跨报告", selectionStart: 4 } }); fireEvent.keyDown(input, { key: "Tab" });
    expect(document.querySelector('[data-kind="skill"]')?.textContent).toContain("@跨报告对比");
    fireEvent.change(input, { target: { value: "@", selectionStart: 1 } }); fireEvent.keyDown(input, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull(); expect(input.value).toBe("@"); expect(turnPosts()).toHaveLength(0);
  });
  it.each([["@拆解报告", "decompose_report"], ["@跨报告对比", "compare_reports"], ["@检索笔记", "note_lookup"]] as const)("sends %s with the exact report/section coordinates", async (label, tool) => {
    show("/research?project=p1&session=s1&job=j1", { renderReportPanel: reportRenderer }); await ready();
    act(() => reportSlot!.agent.onSelectSection!(sectionRef)); await flush();
    fireEvent.change(composer(), { target: { value: "@", selectionStart: 1 } }); fireEvent.click(screen.getByRole("option", { name: label }));
    fireEvent.click(screen.getByRole("button", { name: "选择技能与引用" }));
    const reportOptions = screen.getAllByRole("option", { name: "@report:同名报告" }); expect(reportOptions).toHaveLength(2); fireEvent.click(reportOptions[0]);
    fireEvent.click(screen.getByRole("button", { name: "选择技能与引用" })); fireEvent.click(screen.getByRole("option", { name: "@section:同名章节" }));
    expect(document.querySelector(`[data-ref-id="${sectionRef.id}"]`)).toBeTruthy(); await send("按结构化引用分析");
    const input = JSON.parse(String(turnPosts()[0][1]?.body)); expect(input).toEqual({ message: "按结构化引用分析", tool, references: [
      { id: "report:j1:version-7", kind: "report", label: "同名报告", reportId: "j1", reportVersion: "version-7", studyId: "p1" }, sectionRef,
    ] });
    expect(turnPosts()[0][1]?.headers).toMatchObject({ "X-CSRF-Token": "fixture-csrf", "Idempotency-Key": expect.any(String) });
  });
  it("removes chips by stable ID even when report titles are identical", async () => {
    show(); await ready();
    for (let index = 0; index < 2; index++) { fireEvent.click(screen.getByRole("button", { name: "选择技能与引用" })); fireEvent.click(screen.getAllByRole("option", { name: "@report:同名报告" })[index]); }
    expect(document.querySelectorAll('.wb-agent-composer [data-kind="report"]')).toHaveLength(2);
    fireEvent.click(screen.getAllByRole("button", { name: "移除引用：同名报告" })[0]); await send();
    expect(JSON.parse(String(turnPosts()[0][1]?.body)).references.map((ref: StructuredReferenceChip) => ref.reportId)).toEqual(["j2"]);
  });
  it("onAskAgentAboutSection only prefills a draft and chip; derive only prepares a local card", async () => {
    show("/research?project=p1&session=s1&job=j1", { renderReportPanel: reportRenderer }); await ready();
    act(() => reportSlot!.agent.onAskAgentAboutSection!({ reference: sectionRef, promptDraft: "请解释本节", quote: "私密选中文字" }));
    expect(composer().value).toBe("请解释本节"); expect(document.querySelector(`[data-ref-id="${sectionRef.id}"]`)).toBeTruthy(); expect(turnPosts()).toHaveLength(0);
    act(() => reportSlot!.agent.onDeriveSubResearch!({ projectId: "p1", sourceReference: sectionRef, queryDraft: "第一次子研究", days: 90 }));
    expect((screen.getByRole("textbox", { name: "研究问题" }) as HTMLTextAreaElement).value).toBe("第一次子研究");
    act(() => reportSlot!.agent.onDeriveSubResearch!({ projectId: "p1", sourceReference: sectionRef, queryDraft: "第二次子研究", days: 7 }));
    expect((screen.getByRole("textbox", { name: "研究问题" }) as HTMLTextAreaElement).value).toBe("第二次子研究");
    expect((screen.getByRole("combobox", { name: "研究时间范围" }) as HTMLSelectElement).value).toBe("7");
    expect(calls(/\/research-drafts$/, "POST")).toHaveLength(0); expect(confirmations()).toHaveLength(0); expect(turnPosts()).toHaveLength(0);
  });
  it("does not submit during IME composition and sends with Ctrl+Enter only after explicit input", async () => {
    show(); await ready(); fireEvent.change(composer(), { target: { value: "输入法私密草稿" } });
    fireEvent.keyDown(composer(), { key: "Enter", ctrlKey: true, isComposing: true }); expect(turnPosts()).toHaveLength(0);
    fireEvent.keyDown(composer(), { key: "Enter", ctrlKey: true }); await waitFor(() => expect(turnPosts()).toHaveLength(1));
  });
});

describe("explicit Track 1 confirmation and truthful research progress", () => {
  it("selecting @研究查询 creates only a local draft; preparation normalizes before explicit confirmation", async () => {
    show(); await ready(); fireEvent.change(composer(), { target: { value: "  ＡＩ   研究  " } });
    fireEvent.click(screen.getByRole("button", { name: "选择技能与引用" })); fireEvent.click(screen.getByRole("option", { name: "@研究查询" }));
    const local = screen.getByRole("region", { name: "研究查询确认" }); expect(local.textContent).toContain("本地草稿"); expect(local.textContent).toContain("尚无可靠估计");
    expect(confirmations()).toHaveLength(0); expect(turnPosts()).toHaveLength(0); expect(calls(/\/research-drafts$/, "POST")).toHaveLength(0);
    fireEvent.click(within(local).getByRole("button", { name: "准备确认卡" }));
    await screen.findByText("@研究查询 · 等待确认"); expect(JSON.parse(String(calls(/\/research-drafts$/, "POST")[0][1]?.body))).toEqual({ projectId: "p1", query: "AI 研究", days: 30, callId: cards[0].callId });
    expect(confirmations()).toHaveLength(0); fireEvent.click(screen.getByRole("button", { name: "确认并消耗 1 次研究额度" }));
    await waitFor(() => expect(confirmations()).toHaveLength(1)); expect(JSON.parse(String(confirmations()[0][1]?.body))).toEqual({ projectId: "p1", query: "AI 研究", days: 30, confirmationHash: cards[0].confirmationHash, argumentsDigest: cards[0].argumentsDigest });
  });
  it("requires an explicit target project in a standalone session, then confirms exactly once", async () => {
    cards = [researchCard({ sessionId: "solo" })]; show("/research?session=solo"); await ready(); await screen.findByRole("region", { name: "研究查询确认" });
    const confirm = screen.getByRole("button", { name: "确认并消耗 1 次研究额度" }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true); expect((screen.getByRole("combobox", { name: "目标项目" }) as HTMLSelectElement).value).toBe("");
    fireEvent.click(confirm); expect(confirmations()).toHaveLength(0);
    fireEvent.change(screen.getByRole("combobox", { name: "目标项目" }), { target: { value: "p1" } }); expect(confirm.disabled).toBe(false);
    fireEvent.click(confirm); fireEvent.click(confirm); await waitFor(() => expect(confirmations()).toHaveLength(1));
    expect(JSON.parse(String(confirmations()[0][1]?.body))).toMatchObject({ confirmationHash: "confirmation-hash", projectId: "p1", query: "规范化研究问题", days: 30 });
  });
  it("loads a real tool.called pending_confirmation card and never confirms on receipt", async () => {
    show(); const channel = await send(); cards = [researchCard()];
    await emit(channel, "tool.called", { callId: "call1", tool: "research_query", status: "pending_confirmation", confirmationHash: "confirmation-hash", query: "规范化研究问题", days: 30 });
    const card = await screen.findByRole("region", { name: "研究查询确认" });
    expect(card.textContent).toContain("剩余每日额度：7"); expect(card.textContent).toContain("活跃任务 1 / 2"); expect(card.textContent).toContain("尚无可靠估计");
    expect(confirmations()).toHaveLength(0); expect(turnPosts()).toHaveLength(1);
    fireEvent.click(within(card).getByRole("button", { name: "取消" })); await waitFor(() => expect(calls("/api/agent/tool-calls/call1/reject", "POST")).toHaveLength(1)); expect(confirmations()).toHaveLength(0);
  });
  it.each(["query", "project", "days", "cleanup-failure"])("changing signed parameters creates a fresh confirmable call (%s)", async change => {
    cards = [researchCard({ callId: "call-1" })]; show(); await ready(); await screen.findByRole("region", { name: "研究查询确认" });
    if (change === "project") fireEvent.change(screen.getByRole("combobox", { name: "目标项目" }), { target: { value: "p2" } });
    else if (change === "days") fireEvent.change(screen.getByRole("combobox", { name: "研究时间范围" }), { target: { value: "90" } });
    else fireEvent.change(screen.getByRole("textbox", { name: "研究问题" }), { target: { value: "修改过的研究问题" } });
    if (change === "cleanup-failure") intercept = path => path === "/api/agent/tool-calls/call-1/reject" ? json({ detail: { code: "internal_error" } }, 500) : undefined;
    expect((screen.getByRole("button", { name: "确认并消耗 1 次研究额度" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "准备确认卡" })); await waitFor(() => expect(cards).toHaveLength(2)); await flush();
    const next = cards[1], input = JSON.parse(String(calls(/\/research-drafts$/, "POST")[0][1]?.body));
    expect(input.callId).toBeTruthy(); expect(input.callId).not.toBe("call-1"); expect(next.callId).toBe(input.callId);
    expect(next.confirmationHash).not.toBe(cards[0].confirmationHash); expect(next.draftVersion).toBe(1);
    if (change === "cleanup-failure") {
      expect(screen.getAllByRole("region", { name: "研究查询确认" })).toHaveLength(2);
      expect(screen.getByText("新草案已生成，但旧草案作废尚未被服务端确认；为避免重复扣费，请重试作废旧草案或刷新状态。")).toBeTruthy();
      expect((screen.getAllByRole("button", { name: "确认并消耗 1 次研究额度" })[0] as HTMLButtonElement).disabled).toBe(true);
      intercept = undefined; fireEvent.click(screen.getByRole("button", { name: "重试作废旧草案" }));
      await waitFor(() => expect(screen.queryByRole("button", { name: "重试作废旧草案" })).toBeNull());
    }
    expect(screen.getAllByRole("region", { name: "研究查询确认" })).toHaveLength(1);
    expect((screen.getByRole("textbox", { name: "研究问题" }) as HTMLTextAreaElement).value).toBe(next.query);
    expect(calls("/api/agent/tool-calls/call-1/reject", "POST")).toHaveLength(change === "cleanup-failure" ? 2 : 1);
    expect(JSON.parse(String(calls("/api/agent/tool-calls/call-1/reject", "POST")[0][1]?.body))).toEqual({ reason: "superseded" });
    expect(confirmations()).toHaveLength(0); fireEvent.click(screen.getByRole("button", { name: "确认并消耗 1 次研究额度" })); await waitFor(() => expect(confirmations()).toHaveLength(1));
    expect(calls(`/api/agent/tool-calls/${next.callId}/confirm`, "POST")).toHaveLength(1);
    expect(JSON.parse(String(confirmations()[0][1]?.body))).toMatchObject({ confirmationHash: next.confirmationHash, projectId: next.projectId, query: next.query, days: next.days });
    await screen.findByRole("region", { name: "研究进度" });
  });
  it.each(["expired", "daily", "active", "query"])("disables confirmation for invalid %s", reason => {
    const card = researchCard(reason === "expired" ? { confirmationExpiresAt: 1 } : reason === "query" ? { query: "x" } : {});
    if (reason === "daily") card.quota.remainingDaily = 0; if (reason === "active") card.quota.remainingActive = 0;
    const confirm = vi.fn(); render(<ResearchConfirmCard card={card} projects={projects} standalone={false} onConfirm={confirm} onCancel={vi.fn()} />);
    const button = screen.getByRole("button", { name: "确认并消耗 1 次研究额度" }) as HTMLButtonElement; expect(button.disabled).toBe(true); fireEvent.click(button); expect(confirm).not.toHaveBeenCalled();
    expect(screen.getAllByRole("option").filter(option => / 天$/.test(option.textContent || "")).map(option => option.getAttribute("value"))).toEqual(["7", "30", "90", "180", "365"]);
  });
  it.each(["searching", "synthesizing", "reviewing", "rendering", "supplementing", "revising", "supplementing_2", "future_unknown_phase"])("renders server phase %s without invented percentages", async phase => {
    cards = [researchCard({ status: "confirmed", stage: phase, stageHistory: ["searching", "synthesizing"] })]; show(); await ready();
    const card = await screen.findByRole("region", { name: "研究进度" }); expect(within(card).getAllByRole("listitem").map(item => item.textContent)).toEqual(["搜索", "综合", "审阅", "渲染"]);
    expect(card.textContent).not.toMatch(/\d+%/); expect(card.querySelector("progress")).toBeNull();
    if (phase.startsWith("supplementing")) expect(card.textContent).toContain("补充检索");
    if (phase === "revising") expect(card.textContent).toContain("修订");
    if (phase === "future_unknown_phase") expect(card.textContent).toContain("等待服务端更新进度");
    if (["searching", "synthesizing", "reviewing", "rendering"].includes(phase)) expect(card.querySelector('[aria-current="step"]')).toBeTruthy();
  });
  it("opens a completed research card directly in the right reader and fetches HTML only", async () => {
    cards = [researchCard({ status: "confirmed", progressPhase: "ready", jobId: "j1", reportId: "j1", reportReady: true })]; show(); await ready();
    fireEvent.click(await screen.findByRole("button", { name: "打开报告" })); await screen.findByTitle("当前报告预览");
    expect(currentWorkspace().getAttribute("data-reader-open")).toBe("true"); expect(api.report).toHaveBeenCalledTimes(1); expect(vi.mocked(api.report).mock.calls[0][2]).toBe("html");
    expect(screen.getByTestId("location").textContent).toContain("job=j1");
  });
  it("cancels a local draft without any network write", async () => {
    show(); await ready(); fireEvent.click(screen.getByRole("button", { name: "选择技能与引用" })); fireEvent.click(screen.getByRole("option", { name: "@研究查询" }));
    fireEvent.click(within(screen.getByRole("region", { name: "研究查询确认" })).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("region", { name: "研究查询确认" })).toBeNull(); expect(calls(/\/research-drafts$/, "POST")).toHaveLength(0); expect(confirmations()).toHaveLength(0);
  });
  it("normalizes NFKC and counts Unicode code points for research query bounds", () => {
    expect(normalizeResearchQuery("  ＡＩ\t研究  ")).toBe("AI 研究"); expect(validResearchQuery("𠀀𠀁")).toBe(true);
    expect(validResearchQuery("𠀀".repeat(120))).toBe(true); expect(validResearchQuery("𠀀".repeat(121))).toBe(false);
    for (const value of ["", "x", "!!", "研究\u0000问题"]) expect(validResearchQuery(value)).toBe(false);
  });
});

describe("real fetch SSE streaming, cancellation, reconnection and terminal safety", () => {
  it("streams every structured event incrementally and commits one terminal assistant message", async () => {
    memories = [memory("m1", "conclusion")]; show(); const channel = await send();
    const init = calls("/api/agent/turns/t1/events")[0][1]!;
    expect(init).toMatchObject({ method: "GET", credentials: "include", cache: "no-store", redirect: "error", headers: { Accept: "text/event-stream", "X-CSRF-Token": "fixture-csrf" } });
    expect(globalThis.EventSource).not.toHaveBeenCalled();
    await emit(channel, "turn.started", { sessionId: "s1", messageId: "a1", reservationId: "reservation1" });
    await emit(channel, "thinking.delta", { phase: "retrieving", status: "in_progress" });
    expect(screen.getByText("检索知识来源…")).toBeTruthy(); expect(document.querySelector(".wb-agent-thinking-card")?.textContent).toBe("检索知识来源…");
    await emit(channel, "tool.called", { callId: "retrieval1", tool: "kb_decision_search", status: "started" });
    await emit(channel, "tool.result", { callId: "retrieval1", status: "completed", sourceArchived: true, result: { summary: "检索完成", hits: [{
      resourceId: "resource1", text: "私密检索摘录", sourceId: "source1", sourceArchived: true, score: 0.8123, scoreKind: "retrieval_relevance", modelId: "embedding-fixture-v1",
      sourcePath: "reports/j1/sections/0", title: "来源章节", level: 2, reportId: "j1", sectionId: "stable-section",
    }] } });
    const retrieval = screen.getByRole("region", { name: "检索来源" });
    expect(retrieval.textContent).toContain("reports/j1/sections/0"); expect(retrieval.textContent).toContain("embedding-fixture-v1");
    expect(retrieval.textContent).toContain("检索相关性：0.812"); expect(retrieval.textContent).toContain("不代表事实准确性"); expect(retrieval.textContent).toContain("原文已归档");
    await emit(channel, "message.delta", { messageId: "a1", text: "私密增量" }); expect(screen.getByText("私密增量")).toBeTruthy();
    await emit(channel, "message.delta", { messageId: "a1", text: "回答<script>alert(1)</script>" });
    expect(screen.getByText("私密增量回答<script>alert(1)</script>")).toBeTruthy(); expect(document.querySelector(".wb-agent-message script")).toBeNull();
    for (const [citationId, url, title] of [["unsafe", "javascript:alert(1)", "危险引用"], ["https", "https://example.org/paper", "安全引用"]]) {
      await emit(channel, "citation.attached", { citationId, url, title });
    }
    await emit(channel, "citation.attached", { citationId: "internal", reportId: "j1", sectionId: "stable-section", title: "内部报告引用" });
    expect(screen.queryByRole("link", { name: "危险引用" })).toBeNull(); expect(screen.getByRole("link", { name: "安全引用" }).getAttribute("href")).toBe("https://example.org/paper");
    expect(screen.getByRole("button", { name: "内部报告引用" })).toBeTruthy();
    await emit(channel, "memory.proposed", { proposalId: "m1", body: "私密记忆 m1", memoryType: "conclusion", sourceRefs: ["private-source"] });
    const proposal = screen.getByRole("article", { name: "长期记忆提议" }); expect(proposal.textContent).toContain("结论");
    fireEvent.click(within(proposal).getByRole("button", { name: "确认" })); await waitFor(() => expect(proposal.textContent).toContain("已确认"));
    await emit(channel, "usage.recorded", { usageId: "u1", inputTokens: 60, outputTokens: 40, cachedTokens: 10, tokens: 100, costNusd: 250_000_000, currency: "USD", priceVersion: "prices-v1", state: "settled" });
    expect(screen.getByText("本轮已结算：100 tokens · $0.25 USD")).toBeTruthy();
    const terminalSeq = channel.seq + 1;
    await act(async () => channel.push(channel.frame("turn.completed", { status: "completed", settlementState: "settled" })
      + channel.frame("turn.completed", { status: "completed", settlementState: "settled" }, terminalSeq)
      + channel.frame("message.delta", { messageId: "a1", text: "终态后不应出现" })));
    await screen.findByText("执行完成 · 已结算"); expect(screen.getAllByText("私密增量回答<script>alert(1)</script>")).toHaveLength(1);
    expect(document.body.textContent).not.toContain("终态后不应出现"); expect(channel.cancel).toHaveBeenCalled(); expect(turnPosts()).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "内部报告引用" })); await screen.findByTitle("当前报告预览");
    expect(vi.mocked(api.report).mock.calls.every(call => call[2] === "html")).toBe(true);
  });
  it.each(Object.entries(THINKING_PHASE_LABELS))("renders only the fixed phase copy for %s", (phase, label) => {
    render(<ThinkingPhaseCard phase={phase as keyof typeof THINKING_PHASE_LABELS} status="in_progress" />); expect(screen.getByRole("status").textContent).toBe(label + "…");
  });
  it("never renders untrusted thinking strings or raw reasoning fields", async () => {
    show(); const channel = await send();
    await emit(channel, "thinking.delta", { phase: "planning", status: "in_progress", reasoning: "RAW_PRIVATE_CHAIN_OF_THOUGHT<script>" });
    await screen.findByRole("heading", { name: "状态未知" }); expect(document.body.textContent).not.toContain("RAW_PRIVATE_CHAIN_OF_THOUGHT");
    expect(document.querySelector(".wb-agent-thinking-card")).toBeNull(); expect(turnPosts()).toHaveLength(1);
  });
  it("calls POST /turns/{id}/cancel exactly once and immediately stops the stream", async () => {
    show(); const channel = await send(); const signal = calls("/api/agent/turns/t1/events")[0][1]?.signal;
    await emit(channel, "message.delta", { messageId: "a1", text: "取消前的回答" });
    fireEvent.click(screen.getAllByRole("button", { name: "取消当前执行" })[0]); await waitFor(() => expect(calls("/api/agent/turns/t1/cancel", "POST")).toHaveLength(1));
    expect(signal?.aborted).toBe(true); await screen.findByText("执行已取消 · 已结算"); expect(channel.cancel).toHaveBeenCalled();
    expect(turnPosts()).toHaveLength(1); expect(screen.queryByRole("button", { name: "取消当前执行" })).toBeNull();
  });
  it("reconnects with Last-Event-ID, ignores replayed deltas, and completes the original turn", async () => {
    const retry = deferred<void>(), sleep = vi.fn(() => retry.promise);
    const client = new WorkbenchAgentStreamClient(api, { fetchImpl: fetcher, sleep }); show(undefined, { streamClient: client }); const first = await send();
    await emit(first, "message.delta", { messageId: "a1", text: "原始增量" }); await act(async () => first.close());
    await screen.findByText(/连接中断，正在按已接收事件恢复当前执行/); expect(sleep).toHaveBeenCalledWith(250, expect.any(AbortSignal));
    await act(async () => retry.resolve()); await waitFor(() => expect(channels).toHaveLength(2));
    expect(calls("/api/agent/turns/t1/events")[1][1]?.headers).toMatchObject({ "Last-Event-ID": "t1:1" });
    const second = channels[1]; await emit(second, "message.delta", { messageId: "a1", text: "不应重复" }, 1);
    await emit(second, "message.delta", { messageId: "a1", text: "恢复增量" }, 2); await emit(second, "turn.completed", { status: "completed", settlementState: "settled" }, 3);
    expect(screen.getByText("原始增量恢复增量")).toBeTruthy(); expect(document.body.textContent).not.toContain("不应重复"); expect(turnPosts()).toHaveLength(1);
  });
  it("409 stream_resume_unavailable warns 状态未知 and never sends/rebills a new turn", async () => {
    const retry = deferred<void>(), client = new WorkbenchAgentStreamClient(api, { fetchImpl: fetcher, sleep: () => retry.promise });
    show(undefined, { streamClient: client }); const first = await send(); await emit(first, "message.delta", { messageId: "a1", text: "已接收的回答" });
    intercept = path => path.endsWith("/events") ? json({ detail: { code: "stream_resume_unavailable", message: "已有执行无法续接" } }, 409) : undefined;
    await act(async () => first.close()); await screen.findByText(/连接中断，正在按已接收事件恢复当前执行/); await act(async () => retry.resolve());
    await screen.findByRole("heading", { name: "状态未知" }); expect(screen.getByText(/stream_resume_unavailable：事件已无法续接/)).toBeTruthy();
    expect(calls("/api/agent/turns/t1/events")).toHaveLength(2); expect(calls("/api/agent/turns/t1/events")[1][1]?.headers).toMatchObject({ "Last-Event-ID": "t1:1" });
    expect(screen.queryByRole("button", { name: "重新发送" })).toBeNull(); expect(screen.queryByRole("button", { name: "明确重试" })).toBeNull(); expect(composer().disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush(); expect(turnPosts()).toHaveLength(1); expect(confirmations()).toHaveLength(0);
  });
  it("exhausts the bounded 15-second reconnect window without a new POST", async () => {
    let now = 0; const delays: number[] = [];
    const client = new WorkbenchAgentStreamClient(api, { fetchImpl: fetcher, now: () => now, sleep: async milliseconds => { delays.push(milliseconds); now += milliseconds; } });
    show(undefined, { streamClient: client }); const first = await send();
    intercept = path => path.endsWith("/events") ? Promise.reject(new TypeError("offline")) : undefined;
    await act(async () => first.close()); await screen.findByRole("heading", { name: "状态未知" });
    expect(delays.reduce((total, delay) => total + delay, 0)).toBe(15000); expect(turnPosts()).toHaveLength(1); expect(composer().disabled).toBe(true);
  });
  it.each([
    ["not_sent", "未发送", 400, "validation_failed", "重新发送"], ["status_unknown", "状态未知", 0, "network_error", null],
    ["execution_failed", "执行失败", 500, "tool_failed", null], ["quota_exceeded", "额度不足", 429, "quota_exceeded", null],
  ] as const)("distinguishes %s and offers only safe actions", (category, title, status, code, action) => {
    const resend = vi.fn(), refresh = vi.fn();
    render(<AgentFailureCard failure={agentFailure(new AgentApiError("可读错误", code, status, { write: true }))} onResend={resend} onRefresh={refresh} />);
    expect(screen.getByRole("heading", { name: title })).toBeTruthy(); expect(screen.getByRole("alert").getAttribute("data-category")).toBe(category);
    if (action) { fireEvent.click(screen.getByRole("button", { name: action })); expect(resend).toHaveBeenCalledTimes(1); }
    else { expect(screen.queryByRole("button", { name: "重新发送" })).toBeNull(); expect(screen.queryByRole("button", { name: "明确重试" })).toBeNull(); }
    fireEvent.click(screen.getByRole("button", { name: category === "status_unknown" ? "刷新状态" : "刷新查看状态" })); expect(refresh).toHaveBeenCalledTimes(1);
  });
  it("retains a not-sent draft and only resends on the explicit action", async () => {
    let first = true; intercept = (path, init) => path.endsWith("/turns") && init.method === "POST" && first
      ? (first = false, json({ detail: { code: "validation_failed", message: "发送前校验失败" } }, 400)) : undefined;
    show(); await ready(); fireEvent.change(composer(), { target: { value: "保留私密失败草稿" } }); fireEvent.click(screen.getByRole("button", { name: "发送" }));
    await screen.findByRole("heading", { name: "未发送" }); expect(composer().value).toBe("保留私密失败草稿"); expect(turnPosts()).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "重新发送" })); await waitFor(() => expect(channels).toHaveLength(1)); expect(turnPosts()).toHaveLength(2);
  });
  it("a dispatched POST network failure is status_unknown, preserves draft, and offers no resend", async () => {
    intercept = (path, init) => path.endsWith("/turns") && init.method === "POST" ? Promise.reject(new TypeError("connection lost")) : undefined;
    show(); await ready(); fireEvent.change(composer(), { target: { value: "状态未知的私密草稿" } }); fireEvent.click(screen.getByRole("button", { name: "发送" }));
    await screen.findByRole("heading", { name: "状态未知" }); expect(composer().value).toBe("状态未知的私密草稿");
    expect(screen.queryByRole("button", { name: "重新发送" })).toBeNull(); expect(composer().disabled).toBe(true); expect(turnPosts()).toHaveLength(1);
  });
});

describe("memory proposal lifecycle through the frozen panel contract", () => {
  it.each([
    { status: 409, code: "state_conflict" }, { status: 410, code: "report_archived" }, { status: 410, code: "source_deleted" },
  ].flatMap(failure => ["confirm", "edit", "edit-confirm", "reject", "undo", "delete"].map(action => ({ ...failure, action }))))(
    "clears stale drawer content and refreshes after $action returns $status $code", async ({ action, status, code }) => {
      const committed = ["edit", "undo", "delete"].includes(action);
      const stale: AgentMemoryItem = { ...memory("m1"), ...(committed ? { state: "committed", status: "confirmed" } as const : {}) };
      const healthy = { ...memory("m2"), body: "另一条有效记忆" }, draft = "STALE_MEMORY_EDIT_DRAFT";
      memories = [stale, healthy]; show(); await ready();
      fireEvent.click(screen.getByRole("button", { name: "个人知识库与记忆" }));
      const drawer = screen.getByRole("dialog", { name: "个人知识库与记忆" }); await within(drawer).findByText(stale.body);
      const row = within(drawer).getByText(stale.body).closest("article")!;
      fireEvent.click(within(row).getByRole("button", { name: committed ? "编辑正文" : "修改正文后确认" }));
      fireEvent.change(within(row).getByRole("textbox", { name: "记忆正文" }), { target: { value: draft } });
      const refresh = deferred<Response>();
      intercept = (path, init) => path.startsWith("/api/agent/memories?") ? refresh.promise
        : path.startsWith("/api/agent/memories/m1") && init.method !== "GET" ? json({ detail: { code } }, status) : undefined;
      const button = { confirm: "确认", edit: "保存修改", "edit-confirm": "保存修改并确认", reject: "拒绝", undo: "一键撤销", delete: "删除" }[action]!;
      fireEvent.click(within(row).getByRole("button", { name: button }));
      await waitFor(() => expect(calls("/api/agent/memories", "GET")).toHaveLength(2));
      expect(within(drawer).queryByText(stale.body)).toBeNull(); expect(within(drawer).queryByDisplayValue(draft)).toBeNull();
      expect(within(drawer).queryByRole("textbox")).toBeNull(); expect(within(drawer).queryByRole("alertdialog")).toBeNull();
      expect(within(drawer).getByText(healthy.body)).toBeTruthy();
      const authoritative: AgentMemoryItem = { ...stale, version: stale.version + 1,
        body: status === 409 ? "权威刷新后的记忆" : "EXPIRED_MEMORY_BODY", sourceRefs: [status === 409 ? "AUTHORITATIVE_SOURCE_REF" : "EXPIRED_SOURCE_REF"],
        state: status === 409 ? "committed" : "retracted", status: status === 409 ? "confirmed" : "retracted" };
      await act(async () => refresh.resolve(json({ items: [authoritative, healthy], limit: 50, offset: 0, hasMore: false }))); await flush();
      if (status === 409) { expect(within(drawer).getByText(authoritative.body)).toBeTruthy(); expect(within(drawer).getByText("AUTHORITATIVE_SOURCE_REF")).toBeTruthy(); }
      expect(drawer.textContent).not.toContain("EXPIRED_MEMORY_BODY"); expect(drawer.textContent).not.toContain("EXPIRED_SOURCE_REF");
      expect(within(drawer).queryByDisplayValue(draft)).toBeNull(); expect(calls("/api/agent/memories", "GET")).toHaveLength(2);
      expect(calls(/^\/api\/agent\/memories\/m1(?:\/|$)/)).toHaveLength(1);
    });
  it("hides deleted and retracted memory bodies, sources and edit actions in the drawer", async () => {
    memories = [
      { ...memory("deleted"), body: "DELETED_MEMORY_BODY", sourceRefs: ["DELETED_SOURCE_REF"], deletedAt: stamp, state: "committed", status: "confirmed" },
      { ...memory("retracted"), body: "RETRACTED_MEMORY_BODY", sourceRefs: ["RETRACTED_SOURCE_REF"], state: "retracted", status: "retracted" },
    ];
    show(); await ready(); fireEvent.click(screen.getByRole("button", { name: "个人知识库与记忆" }));
    const drawer = screen.getByRole("dialog", { name: "个人知识库与记忆" }); await flush();
    expect(drawer.textContent).not.toMatch(/(?:DELETED|RETRACTED)_(?:MEMORY_BODY|SOURCE_REF)/);
    expect(within(drawer).queryByRole("article", { name: "个人私有记忆" })).toBeNull();
    expect(within(drawer).queryByRole("button", { name: /^(编辑正文|修改正文后确认)$/ })).toBeNull();
    expect(within(drawer).getByText("没有符合筛选条件的长期记忆。")).toBeTruthy();
  });
  it("hydrates server versions and supports confirm, edit+confirm, reject, and undo", async () => {
    memories = [memory("m1", "conclusion"), memory("m2", "preference"), memory("m3", "hypothesis")];
    show(); const channel = await send();
    for (const item of memories) await emit(channel, "memory.proposed", { proposalId: item.memoryId, body: item.body, memoryType: item.memoryType, sourceRefs: item.sourceRefs });
    const proposals = screen.getAllByRole("article", { name: "长期记忆提议" }); expect(proposals.map(item => item.querySelector(".wb-source-chip")?.textContent)).toEqual(["结论", "偏好", "待验证假设"]);
    expect(proposals[2].textContent).toContain("待验证假设");
    fireEvent.click(within(proposals[0]).getByRole("button", { name: "确认" })); await waitFor(() => expect(proposals[0].textContent).toContain("已确认"));
    fireEvent.click(within(proposals[0]).getByRole("button", { name: "一键撤销" })); await waitFor(() => expect(proposals[0].textContent).toContain("已撤销并清除索引"));
    const edit = within(proposals[1]).getByRole("button", { name: "修改后确认" }) as HTMLButtonElement; expect(edit.disabled).toBe(false); fireEvent.click(edit);
    fireEvent.change(within(proposals[1]).getByRole("textbox", { name: "修改记忆正文" }), { target: { value: "私密修订后的偏好" } });
    fireEvent.click(within(proposals[1]).getByRole("button", { name: "确认修改" })); await waitFor(() => expect(proposals[1].textContent).toContain("已确认"));
    expect(JSON.parse(String(calls("/api/agent/memories/m2", "PATCH")[0][1]?.body))).toEqual({ body: "私密修订后的偏好", version: 7, confirm: true });
    fireEvent.click(within(proposals[2]).getByRole("button", { name: "拒绝" })); await waitFor(() => expect(proposals[2].textContent).toContain("已撤销并清除索引"));
    expect(calls("/api/agent/memories/m1/confirm", "POST")).toHaveLength(1); expect(calls("/api/agent/memories/m1/undo", "POST")).toHaveLength(1); expect(calls("/api/agent/memories/m3/reject", "POST")).toHaveLength(1);
  });
  it("passes authoritative proposal state, types, source refs and actions to an injected slot", async () => {
    memories = [memory("m1", "preference")]; let slot: WorkbenchMemoryProposalProps | undefined;
    show(undefined, { renderMemoryProposal: props => { slot = props; return <AgentMemoryProposalCard {...props} />; } }); const channel = await send();
    await emit(channel, "memory.proposed", { proposalId: "m1", body: "私密记忆 m1", memoryType: "preference", sourceRefs: ["private-source"] });
    expect(slot).toMatchObject({ memoryId: "m1", version: 7, state: "proposed", memoryType: "preference", sourceRefs: ["private-source"] });
    await act(async () => { await slot!.onConfirm!("m1"); }); expect(slot!.state).toBe("committed");
    await act(async () => { await slot!.onUndo!("m1"); }); expect(slot!.state).toBe("retracted");
  });
  it("does not guess an edit version when the authoritative read is unavailable", async () => {
    intercept = path => path.startsWith("/api/agent/memories?") ? json({ detail: { code: "provider_unavailable" } }, 503) : undefined;
    show(); const channel = await send(); await emit(channel, "memory.proposed", { proposalId: "m1", body: "未读取版本的提案", memoryType: "hypothesis" });
    expect((screen.getByRole("button", { name: "修改后确认" }) as HTMLButtonElement).disabled).toBe(true); expect(screen.getByText("编辑前请打开知识库读取最新版本。")).toBeTruthy();
  });
});

describe("dual resizers, mounted responsive panes and storage privacy", () => {
  it("supports every left/right keyboard resize action and persists only integer preferences", async () => {
    show("/research?project=p1&session=s1&job=j1"); await ready();
    const left = screen.getByRole("separator", { name: "调整左侧栏宽度" }), right = screen.getByRole("separator", { name: "调整右侧报告栏宽度" });
    expect(left.getAttribute("aria-valuenow")).toBe("260"); expect(right.getAttribute("aria-valuenow")).toBe("42"); expect(localStorage.length).toBe(0);
    const check = (element: HTMLElement, key: string, value: number, shiftKey = false) => {
      fireEvent.keyDown(element, { key, shiftKey }); expect(element.getAttribute("aria-valuenow")).toBe(String(value));
    };
    check(left, "ArrowLeft", 252); check(left, "ArrowRight", 260); check(left, "ArrowRight", 284, true); check(left, "ArrowLeft", 260, true); check(left, "Home", 184); check(left, "ArrowLeft", 184); check(left, "End", 360); check(left, "ArrowRight", 360);
    check(right, "ArrowLeft", 44); check(right, "ArrowRight", 42); check(right, "ArrowLeft", 47, true); check(right, "ArrowRight", 42, true); check(right, "Home", 30); check(right, "ArrowRight", 30); check(right, "End", 62); check(right, "ArrowLeft", 62);
    expect(left.getAttribute("aria-valuemin")).toBe("184"); expect(left.getAttribute("aria-valuemax")).toBe("360"); expect(right.getAttribute("aria-valuemin")).toBe("30"); expect(right.getAttribute("aria-valuemax")).toBe("62");
    expect(localStorage.getItem("sage-research-workspace-width")).toBe("360"); expect(localStorage.getItem("sage-research-agent-reader-width")).toBe("62");
    expect(localStorage.length).toBe(2); expect(sessionStorage.length).toBe(0);
  });
  it("supports pointer drag in both panes, clamps bounds and ignores other pointers/cancelled drags", async () => {
    show("/research?project=p1&session=s1&job=j1"); await ready();
    const left = screen.getByRole("separator", { name: "调整左侧栏宽度" }), right = screen.getByRole("separator", { name: "调整右侧报告栏宽度" });
    fireEvent.pointerDown(left, { pointerId: 1, button: 0, clientX: 100 });
    fireEvent.pointerMove(left, { pointerId: 2, clientX: 250 }); expect(left.getAttribute("aria-valuenow")).toBe("260");
    fireEvent.pointerMove(left, { pointerId: 1, clientX: 150 }); expect(left.getAttribute("aria-valuenow")).toBe("310");
    fireEvent.pointerMove(left, { pointerId: 1, clientX: 500 }); expect(left.getAttribute("aria-valuenow")).toBe("360");
    fireEvent.pointerMove(left, { pointerId: 1, clientX: -500 }); expect(left.getAttribute("aria-valuenow")).toBe("184");
    fireEvent.pointerUp(left, { pointerId: 1 }); fireEvent.pointerMove(left, { pointerId: 1, clientX: 150 }); expect(left.getAttribute("aria-valuenow")).toBe("184");
    fireEvent.pointerDown(right, { pointerId: 3, button: 0, clientX: 500 }); fireEvent.pointerMove(right, { pointerId: 3, clientX: 400 }); expect(right.getAttribute("aria-valuenow")).toBe("52");
    fireEvent.pointerMove(right, { pointerId: 3, clientX: 100 }); expect(right.getAttribute("aria-valuenow")).toBe("62");
    fireEvent.pointerMove(right, { pointerId: 3, clientX: 900 }); expect(right.getAttribute("aria-valuenow")).toBe("30");
    fireEvent.pointerCancel(right, { pointerId: 3 }); fireEvent.pointerMove(right, { pointerId: 3, clientX: 400 }); expect(right.getAttribute("aria-valuenow")).toBe("30");
    fireEvent.pointerDown(right, { pointerId: 4, button: 2, clientX: 400 }); fireEvent.pointerMove(right, { pointerId: 4, clientX: 100 }); expect(right.getAttribute("aria-valuenow")).toBe("30");
    for (let i = 0; i < localStorage.length; i++) expect(localStorage.getItem(localStorage.key(i)!)).toMatch(/^\d+$/);
  });
  it("restores just the two width preferences on a fresh mount", async () => {
    localStorage.setItem("sage-research-workspace-width", "280"); localStorage.setItem("sage-research-agent-reader-width", "44");
    show("/research?project=p1&session=s1&job=j1"); await ready();
    expect(screen.getByRole("separator", { name: "调整左侧栏宽度" }).getAttribute("aria-valuenow")).toBe("280"); expect(screen.getByRole("separator", { name: "调整右侧报告栏宽度" }).getAttribute("aria-valuenow")).toBe("44");
    expect(currentWorkspace().style.getPropertyValue("--wb-sidebar-width")).toBe("280px"); expect(currentWorkspace().style.getPropertyValue("--wb-reader-width")).toBe("44%");
  });
  it("retains composer, scroll containers, preview and focus through fullscreen/drawer/mobile switches", async () => {
    show("/research?project=p1&session=s1&job=j1"); await ready(); await screen.findByTitle("当前报告预览");
    const input = composer(), root = currentWorkspace(), history = root.querySelector(".wb-message-history") as HTMLElement, body = root.querySelector(".wb-report-panel-body") as HTMLElement, frame = screen.getByTitle("当前报告预览");
    fireEvent.change(input, { target: { value: "私密未发送草稿不会丢失" } }); input.focus(); history.scrollTop = 123; body.scrollTop = 456;
    fireEvent.click(screen.getByRole("button", { name: "全屏阅读" })); expect(root.getAttribute("data-reader-fullscreen")).toBe("true");
    expect(root.querySelector(".wb-message-history")).toBe(history); expect(root.querySelector(".wb-report-panel-body")).toBe(body); expect(input.isConnected).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "退出全屏" })); expect(root.getAttribute("data-reader-fullscreen")).toBe("false");
    input.focus(); fireEvent.click(within(root.querySelector(".wb-agent-heading") as HTMLElement).getByRole("button", { name: "项目与对话" }));
    expect(root.classList.contains("wb-agent-drawer-open")).toBe(true); expect(root.querySelector(".wb-agent-split")?.hasAttribute("inert")).toBe(true);
    const drawer = screen.getByRole("dialog", { name: "项目与对话" }); fireEvent.keyDown(drawer, { key: "Escape" });
    expect(root.classList.contains("wb-agent-drawer-open")).toBe(false); expect(document.activeElement).toBe(input);
    const tabs = root.querySelector(".wb-agent-mobile-tabs") as HTMLElement;
    fireEvent.click(within(tabs).getByRole("button", { name: "阅读", hidden: true })); expect(root.getAttribute("data-mobile-pane")).toBe("reader");
    fireEvent.click(within(tabs).getByRole("button", { name: "对话", hidden: true })); expect(root.getAttribute("data-mobile-pane")).toBe("chat");
    expect(composer()).toBe(input); expect(input.value).toBe("私密未发送草稿不会丢失"); expect(history.scrollTop).toBe(123); expect(body.scrollTop).toBe(456); expect(screen.getByTitle("当前报告预览")).toBe(frame);
    fireEvent.click(screen.getByRole("button", { name: "收起报告" })); await flush(); expect(root.querySelector(".wb-report-panel-body")).toBe(body); expect(frame.isConnected).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "打开报告栏" })); await flush(); expect(screen.getByTitle("当前报告预览")).toBe(frame); expect(composer()).toBe(input);
  });
  it("traps and restores focus in the memory drawer without discarding the composer", async () => {
    show(); await ready(); const input = composer(); input.focus(); fireEvent.change(input, { target: { value: "记忆抽屉外的草稿" } });
    fireEvent.click(screen.getByRole("button", { name: "个人知识库与记忆" })); const dialog = screen.getByRole("dialog", { name: "个人知识库与记忆" }); await flush();
    const first = within(dialog).getByRole("button", { name: "关闭长期记忆管理" }), last = within(dialog).getByRole("button", { name: "刷新记忆" });
    first.focus(); fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true }); expect(document.activeElement).toBe(last);
    fireEvent.keyDown(dialog, { key: "Tab" }); expect(document.activeElement).toBe(first); fireEvent.keyDown(dialog, { key: "Escape" });
    expect(document.activeElement).toBe(input); expect(input.value).toBe("记忆抽屉外的草稿");
  });
  it("fences old HTML and reloads the retained reader after a same-project thread switch", async () => {
    const pending = deferred<Blob>(); vi.mocked(api.report).mockReturnValueOnce(pending.promise);
    show("/research?project=p1&session=s1&job=j1"); await ready(); expect(api.report).toHaveBeenCalledTimes(1);
    const signal = vi.mocked(api.report).mock.calls[0][3];
    fireEvent.click(screen.getByRole("button", { name: "A 第二对话" })); await flush(); expect(signal?.aborted).toBe(true);
    await act(async () => pending.resolve(await new Response("<h1>保留的报告</h1>").blob()));
    fireEvent.click(screen.getByRole("button", { name: "打开报告栏" })); const frame = await screen.findByTitle("当前报告预览"); expect(api.report).toHaveBeenCalledTimes(2);
    expect(frame.getAttribute("srcdoc")).not.toContain("保留的报告");
  });
  it("stores no messages/drafts/references/memories/citations/report JSON after all private interactions", async () => {
    memories = [memory("privacy-memory", "preference")]; show(); await ready();
    fireEvent.click(screen.getByRole("button", { name: "选择技能与引用" })); fireEvent.click(screen.getAllByRole("option", { name: "@report:同名报告" })[0]);
    const channel = await send("PRIVATE_MESSAGE_DO_NOT_PERSIST");
    await emit(channel, "message.delta", { messageId: "privacy-a", text: "PRIVATE_ASSISTANT_DO_NOT_PERSIST" });
    await emit(channel, "citation.attached", { citationId: "private-citation", reportId: "j1", title: "PRIVATE_CITATION_DO_NOT_PERSIST" });
    await emit(channel, "memory.proposed", { proposalId: "privacy-memory", body: "PRIVATE_MEMORY_DO_NOT_PERSIST", memoryType: "preference" });
    await emit(channel, "turn.completed", { status: "completed", settlementState: "settled" });
    fireEvent.click(screen.getByRole("button", { name: "PRIVATE_CITATION_DO_NOT_PERSIST" })); await screen.findByTitle("当前报告预览");
    fireEvent.change(composer(), { target: { value: "PRIVATE_DRAFT_DO_NOT_PERSIST" } });
    fireEvent.click(screen.getByRole("button", { name: "选择技能与引用" })); fireEvent.click(screen.getByRole("option", { name: "@研究查询" }));
    fireEvent.change(screen.getByRole("textbox", { name: "研究问题" }), { target: { value: "PRIVATE_RESEARCH_DO_NOT_PERSIST" } });
    fireEvent.keyDown(screen.getByRole("separator", { name: "调整左侧栏宽度" }), { key: "ArrowRight" });
    fireEvent.keyDown(screen.getByRole("separator", { name: "调整右侧报告栏宽度" }), { key: "ArrowLeft" });
    const allowed = ["sage-research-workspace-width", "sage-research-agent-reader-width"];
    const keys = Array.from({ length: localStorage.length }, (_, index) => localStorage.key(index)!);
    expect(keys.every(key => allowed.includes(key))).toBe(true); expect(keys).toHaveLength(2); expect(sessionStorage.length).toBe(0);
    const serialized = JSON.stringify(keys.map(key => [key, localStorage.getItem(key)])) + JSON.stringify(sessionStorage);
    for (const secret of ["PRIVATE_MESSAGE", "PRIVATE_ASSISTANT", "PRIVATE_CITATION", "PRIVATE_MEMORY", "PRIVATE_DRAFT", "PRIVATE_RESEARCH", "privat", "私密报告正文", "report.json"]) expect(serialized).not.toContain(secret);
    for (const key of keys) expect(localStorage.getItem(key)).toMatch(/^\d+$/); expect(vi.mocked(api.report).mock.calls.every(call => call[2] === "html")).toBe(true);
  });
});

describe("auth loss, revocation and complete in-memory cleanup", () => {
  it.each([[401, "authz_stale"], [403, "forbidden"]] as const)("aborts an active SSE and wipes private state on an SSE %s %s event", async (_status, code) => {
    cards = [researchCard()]; memories = [memory("m1")]; const notify = vi.fn();
    show("/research?project=p1&session=s1&job=j1", { renderReportPanel: reportRenderer, notifyAuthRejected: notify });
    const channel = await send("AUTH_PRIVATE_MESSAGE"); await emit(channel, "message.delta", { messageId: "a1", text: "AUTH_PRIVATE_ASSISTANT" });
    await emit(channel, "memory.proposed", { proposalId: "m1", body: "AUTH_PRIVATE_MEMORY", memoryType: "hypothesis" });
    act(() => reportSlot!.agent.onAskAgentAboutSection!({ reference: sectionRef, promptDraft: "AUTH_PRIVATE_DRAFT" }));
    act(() => reportSlot!.agent.onDeriveSubResearch!({ projectId: "p1", sourceReference: sectionRef, queryDraft: "AUTH_PRIVATE_RESEARCH" }));
    const signal = calls("/api/agent/turns/t1/events")[0][1]?.signal;
    await emit(channel, "error", { code, message: "权限已失效", retryable: false, traceId: "auth-trace" });
    expect(signal?.aborted).toBe(true); expect(channel.cancel).toHaveBeenCalled(); expect(notify).toHaveBeenCalledTimes(1);
    expect(within(currentWorkspace()).getByRole("status").textContent).toContain("私人工作区已清空"); expect(document.querySelector(".wb-message-history")).toBeNull(); expect(document.querySelector(".wb-agent-composer")).toBeNull();
    expect(document.body.textContent).not.toContain("AUTH_PRIVATE"); expect(document.querySelector("[data-ref-id]")).toBeNull(); expect(document.querySelector(".wb-agent-research-confirmation")).toBeNull();
  });
  it.each([[401, "authz_stale"], [403, "arbitrary_denial"]] as const)("aborts existing streams when a concurrent API call returns %s %s", async (status, code) => {
    const late = deferred<Response>(); const notify = vi.fn();
    show(undefined, { notifyAuthRejected: notify }); const channel = await send(); await emit(channel, "message.delta", { messageId: "a1", text: "API_LOSS_PRIVATE_MESSAGE" });
    intercept = (path, init) => path.endsWith("/settings") && init.method === "PATCH" ? json({ detail: { code, message: "访问被拒绝" } }, status)
      : path.startsWith("/api/agent/memories?") ? late.promise : undefined;
    await emit(channel, "memory.proposed", { proposalId: "late-memory", body: "API_LOSS_PRIVATE_MEMORY" });
    fireEvent.change(composer(), { target: { value: "API_LOSS_PRIVATE_DRAFT" } });
    fireEvent.click(screen.getByRole("switch", { name: "当前项目报告" })); await screen.findByText("私人工作区已清空，请重新确认登录状态。");
    expect(calls("/api/agent/turns/t1/events")[0][1]?.signal?.aborted).toBe(true); expect(notify).toHaveBeenCalledTimes(1);
    const pendingSignal = calls("/api/agent/memories").at(-1)![1]?.signal; expect(pendingSignal?.aborted).toBe(true);
    await act(async () => late.resolve(json({ items: [memory("late-memory")], limit: 100, offset: 0, hasMore: false })));
    expect(document.body.textContent).not.toContain("API_LOSS_PRIVATE"); expect(document.querySelector(".wb-agent-composer")).toBeNull();
  });
  it.each([401, 403])("clears a running workspace on HTTP %s during SSE reconnection", async status => {
    const retry = deferred<void>(), notify = vi.fn(), client = new WorkbenchAgentStreamClient(api, { fetchImpl: fetcher, sleep: () => retry.promise });
    show(undefined, { streamClient: client, notifyAuthRejected: notify }); const channel = await send(); const signal = calls("/api/agent/turns/t1/events")[0][1]?.signal;
    intercept = path => path.endsWith("/events") ? json({ detail: { code: status === 401 ? "authz_stale" : "forbidden" } }, status) : undefined;
    await act(async () => channel.close()); await screen.findByText(/连接中断，正在按已接收事件恢复当前执行/); await act(async () => retry.resolve());
    await screen.findByText("私人工作区已清空，请重新确认登录状态。"); expect(signal?.aborted).toBe(true); expect(calls("/api/agent/turns/t1/events")[1][1]?.signal?.aborted).toBe(true);
    expect(notify).toHaveBeenCalledTimes(1); expect(turnPosts()).toHaveLength(1);
  });
  it.each([401, 403])("reader HTTP %s aborts the active SSE and clears private state", async status => {
    show(); const channel = await send(); await emit(channel, "message.delta", { messageId: "a1", text: "READER_PRIVATE_ANSWER" });
    await emit(channel, "citation.attached", { citationId: "reader", reportId: "j1", title: "读取被撤权报告" });
    vi.mocked(api.report).mockRejectedValueOnce(new WorkbenchError("读取权限已更新", status === 401 ? "authz_stale" : "custom_reader_denial", status));
    fireEvent.click(screen.getByRole("button", { name: "读取被撤权报告" })); await screen.findByText("私人工作区已清空，请重新确认登录状态。");
    expect(calls("/api/agent/turns/t1/events")[0][1]?.signal?.aborted).toBe(true); expect(document.body.textContent).not.toContain("READER_PRIVATE");
  });
  it("onClearMemory synchronously aborts, clears local research/references and fences all late work", async () => {
    let clear!: () => void; const unsubscribe = vi.fn();
    const view = show("/research?project=p1&session=s1&job=j1", { renderReportPanel: reportRenderer, onClearMemory: listener => { clear = listener; return unsubscribe; } });
    const channel = await send("LOGOUT_PRIVATE_MESSAGE"); await emit(channel, "message.delta", { messageId: "a1", text: "LOGOUT_PRIVATE_ASSISTANT" });
    const oldCallbacks = reportSlot!.agent; act(() => oldCallbacks.onDeriveSubResearch!({ projectId: "p1", sourceReference: sectionRef, queryDraft: "LOGOUT_PRIVATE_RESEARCH" }));
    fireEvent.change(composer(), { target: { value: "LOGOUT_PRIVATE_DRAFT" } });
    const signal = calls("/api/agent/turns/t1/events")[0][1]?.signal;
    act(() => { clear(); expect(signal?.aborted).toBe(true); }); expect(document.body.textContent).not.toContain("LOGOUT_PRIVATE");
    act(() => oldCallbacks.onAskAgentAboutSection!({ reference: sectionRef, promptDraft: "LOGOUT_PRIVATE_LATE" }));
    expect(document.body.textContent).not.toContain("LOGOUT_PRIVATE"); expect(document.querySelector("[data-ref-id]")).toBeNull(); view.unmount(); expect(unsubscribe).toHaveBeenCalledTimes(1);
  });
  it("logout in the real provider aborts before awaiting the revocation response", async () => {
    showResearch("/research?project=p1&session=s1"); const channel = await send("PROVIDER_PRIVATE_MESSAGE"); await emit(channel, "message.delta", { messageId: "a1", text: "PROVIDER_PRIVATE_ANSWER" });
    const signal = calls("/api/agent/turns/t1/events")[0][1]?.signal, receipt = deferred<Response>();
    intercept = path => path === "/api/session/logout" ? receipt.promise : undefined;
    let logout!: Promise<void>;
    act(() => { logout = sessionState!.logout(false); expect(signal?.aborted).toBe(true); });
    expect(document.body.textContent).not.toContain("PROVIDER_PRIVATE"); expect(document.querySelector(".wb-agent-workspace")).toBeNull();
    await act(async () => { receipt.resolve(json({ ok: true })); await logout; }); expect(channel.cancel).toHaveBeenCalled(); expect(screen.getByText("已退出当前设备。")).toBeTruthy();
  });
  it("the provider rejects any forwarded 403 and wipes consumers even for an unfamiliar denial code", async () => {
    showResearch("/research?project=p1&session=s1"); await send(); const signal = calls("/api/agent/turns/t1/events")[0][1]?.signal;
    act(() => sessionState!.notifyAuthRejected!(new WorkbenchError("denied", "custom_permission_denial", 403)));
    expect(signal?.aborted).toBe(true); expect(sessionState!.session).toBeUndefined(); expect(document.querySelector(".wb-agent-workspace")).toBeNull();
  });
  it("unmount aborts the stream and unregisters private consumers", async () => {
    const view = show(); const channel = await send(); const signal = calls("/api/agent/turns/t1/events")[0][1]?.signal;
    view.unmount(); expect(signal?.aborted).toBe(true); expect(channel.cancel).toHaveBeenCalled();
  });
});

describe("state-machine isolation, idempotence and XSS safety", () => {
  function runningState() {
    let state = createInitialAgentWorkspaceState(); state = agentWorkspaceReducer(state, { type: "SELECT_SESSION", sessionId: "s1", projectId: "p1" });
    state = agentWorkspaceReducer(state, { type: "PATCH", patch: { projects, sessions, usage, sessionDetail: { ...thread("s1"), messages: [] } } });
    return agentWorkspaceReducer(state, { type: "TURN_START", turn: { turnId: "t1", sessionId: "s1", state: "running" } });
  }
  const event = (type: AgentSSEEventType, payload: unknown, seq = 1): AgentSSEEvent => ({ id: `t1:${seq}`, v: 1, turnId: "t1", seq, at: stamp, event: type, payload }) as AgentSSEEvent;
  it("RESET_ALL removes every private field from workbench-agent-state", () => {
    let state = runningState(); state = agentWorkspaceReducer(state, { type: "SSE_EVENT", event: event("message.delta", { messageId: "a1", text: "RESET_PRIVATE_ANSWER" }) });
    state = agentWorkspaceReducer(state, { type: "COMPOSER", patch: { text: "RESET_PRIVATE_DRAFT", references: [sectionRef], selectedSkill: "research_query" } });
    state = agentWorkspaceReducer(state, { type: "UPSERT_RESEARCH_CARD", card: researchCard() });
    state = agentWorkspaceReducer(state, { type: "PATCH", patch: { localDraftResearchCard: { projectId: "p1", query: "RESET_PRIVATE_RESEARCH", days: 30 }, projectSettingsById: settings, memoryDrawerOpen: true, searchQuery: "RESET_PRIVATE_SEARCH" } });
    state = agentWorkspaceReducer(state, { type: "READER", patch: { job: report(), knownSections: [sectionRef], projectJobs: jobs, open: true, jobId: "j1" } });
    state = agentWorkspaceReducer(state, { type: "SSE_EVENT", event: event("memory.proposed", { proposalId: "m1", body: "RESET_PRIVATE_MEMORY" }, 2) });
    const reset = agentWorkspaceReducer(state, { type: "RESET_ALL" }); expect(reset).toEqual(createInitialAgentWorkspaceState()); expect(JSON.stringify(reset)).not.toContain("RESET_PRIVATE");
  });
  it.each(["SELECT_PROJECT", "SELECT_SESSION", "START_NEW_SESSION"] as const)("%s clears project references, messages, research cards, draft and reader context", type => {
    const state: AgentWorkspaceState = { ...runningState(), composer: { text: "private A", references: [sectionRef], selectedSkill: "research_query" }, researchCards: [researchCard()],
      localDraftResearchCard: { projectId: "p1", query: "private A research", days: 30 }, reader: { ...createInitialAgentWorkspaceState().reader, knownSections: [sectionRef], projectJobs: jobs, job: report(), open: true } };
    const next = agentWorkspaceReducer(state, type === "SELECT_SESSION" ? { type, projectId: "p2", sessionId: "s3" } : { type, projectId: "p2" });
    expect(next.composer).toEqual({ text: "", references: [], selectedSkill: null }); expect(next.localDraftResearchCard).toBeNull(); expect(next.researchCards).toEqual([]); expect(next.activeTurn).toBeNull(); expect(next.sessionDetail).toBeNull(); expect(next.reader).toEqual(createInitialAgentWorkspaceState().reader);
    expect(agentWorkspaceReducer(next, { type: "ADD_REFERENCE", reference: sectionRef })).toBe(next);
  });
  it("ignores duplicate/out-of-order/cross-turn events and commits one terminal message", () => {
    let state = runningState(); state = agentWorkspaceReducer(state, { type: "SSE_EVENT", event: event("message.delta", { messageId: "a1", text: "single answer" }) });
    expect(agentWorkspaceReducer(state, { type: "SSE_EVENT", event: event("message.delta", { messageId: "a1", text: "duplicate" }) })).toBe(state);
    expect(agentWorkspaceReducer(state, { type: "SSE_EVENT", event: { ...event("message.delta", { messageId: "a1", text: "wrong" }, 2), turnId: "other" } })).toBe(state);
    state = agentWorkspaceReducer(state, { type: "SSE_EVENT", event: event("turn.completed", { status: "completed", settlementState: "settled" }, 2) });
    expect(state.sessionDetail!.messages.map(message => message.body)).toEqual(["single answer"]);
    expect(agentWorkspaceReducer(state, { type: "SSE_EVENT", event: event("turn.completed", { status: "completed", settlementState: "settled" }, 3) })).toBe(state);
  });
  it.each(["javascript:alert(1)", "data:text/html,<script>alert(1)</script>", "vbscript:alert(1)", "//example.org", " https://example.org", "https://example.org\n/x", "https://example.org\\x"])("blocks unsafe citation URL %s", url => {
    expect(isSafeHttpUrl(url)).toBe(false);
    render(<WorkbenchAgentMessage message={{ messageId: "xss", turnId: "t1", sessionId: "s1", role: "assistant", body: "<script>alert(1)</script>", sourceRefs: [], createdAt: stamp,
      citations: [{ citationId: "bad", url, title: "<script>malicious citation</script>" }] }} />);
    expect(screen.getByText("<script>alert(1)</script>")).toBeTruthy(); expect(document.querySelector("script")).toBeNull(); expect(document.querySelector("a")).toBeNull();
  });
  it.each(["https://example.org/paper?q=1#section", "http://example.org/paper"])("allows a validated HTTP citation %s", url => {
    expect(isSafeHttpUrl(url)).toBe(true); render(<WorkbenchAgentMessage message={{ messageId: "safe", turnId: "t1", sessionId: "s1", role: "assistant", body: "safe", sourceRefs: [], createdAt: stamp, citations: [{ url, title: "可信链接" }] }} />);
    const link = screen.getByRole("link", { name: "可信链接" }); expect(link.getAttribute("href")).toBe(url); expect(link.getAttribute("rel")).toBe("noopener noreferrer");
  });
  it("does not expose redacted message bodies, citations or references", () => {
    render(<WorkbenchAgentMessage message={{ messageId: "redacted", turnId: "t1", sessionId: "s1", role: "assistant", body: "REDACTED_PRIVATE_BODY", sourceRefs: [], createdAt: stamp, sourceRedacted: true, citations: [{ url: "https://example.org", title: "REDACTED_PRIVATE_CITATION" }], references: [sectionRef] }} />);
    expect(screen.getByText("该消息引用的原始来源已过期或删除，正文已隐藏。")).toBeTruthy(); expect(document.body.textContent).not.toContain("REDACTED_PRIVATE"); expect(document.querySelector("[data-ref-id]")).toBeNull();
  });
});

describe("independent adversarial audit regressions", () => {
  it("revokes hidden running chat on a generic legacy archive 403", async () => {
    showResearch("/research?project=p1&session=s1"); const channel = await send("ARCHIVE_PRIVATE");
    vi.mocked(WorkbenchApi.prototype.archives).mockRejectedValueOnce(new WorkbenchError("denied", "forbidden", 403));
    fireEvent.click(screen.getByRole("button", { name: "测试归档" })); await flush();
    expect(sessionState!.session).toBeUndefined(); expect(channel.cancel).toHaveBeenCalled();
    expect(calls(/\/events$/)[0][1]?.signal?.aborted).toBe(true); expect(document.body.textContent).not.toContain("ARCHIVE_PRIVATE");
  });
  it("revokes on authz_stale from a session check even when HTTP status is 409", async () => {
    showResearch("/research?project=p1&session=s1"); await send();
    const cleared = vi.fn(); sessionState!.onClearMemory!(cleared);
    intercept = path => path === "/api/session" ? json({ detail: { code: "authz_stale" } }, 409) : undefined;
    await act(async () => sessionState!.checkSession());
    expect(cleared).toHaveBeenCalledTimes(1); expect(sessionState!.session).toBeUndefined(); expect(calls(/\/events$/)[0][1]?.signal?.aborted).toBe(true);
  });
  it("invalidates a pending local login when the legacy rejection callback revokes access", async () => {
    showResearch(); await ready(); const pending = deferred<Session>();
    vi.spyOn(sessionState!.api, "localLogin").mockReturnValueOnce(pending.promise);
    let result!: Promise<unknown>;
    act(() => { result = sessionState!.loginLocal("other", "test-password").catch(error => error); });
    act(() => sessionState!.api.notifySessionRejected(new WorkbenchError("revoked", "member_disabled", 403)));
    await act(async () => pending.resolve(login("other")));
    expect(await result).toMatchObject({ name: "AbortError" }); expect(sessionState!.session).toBeUndefined();
  });
  it.each(["notes", "memory"])("a generic non-authLost 403 from the %s client aborts every stream", async source => {
    let panel!: WorkbenchMemoryPanelProps;
    const notify = vi.fn(); show("/research?project=p1&session=s1&job=j1", { renderReportPanel: reportRenderer, notifyAuthRejected: notify,
      renderMemoryPanel: props => { panel = props; return <p>Memory slot</p>; } });
    const channel = await send(); fireEvent.click(screen.getByRole("button", { name: "个人知识库与记忆" }));
    intercept = path => path.startsWith(source === "notes" ? "/api/notes" : "/api/agent/memories") ? json({ detail: { code: "forbidden" } }, 403) : undefined;
    expect(new AgentApiError("denied", "forbidden", 403).authLost).toBe(false);
    await act(async () => { await (source === "notes" ? reportSlot!.agent.notesApi!.listItems() : panel.memoryApi.listMemories()).catch(() => undefined); });
    expect(channel.cancel).toHaveBeenCalled(); expect(notify).toHaveBeenCalledTimes(1); expect(document.querySelector(".wb-agent-composer")).toBeNull();
  });
  it("a late generic 403 from the previous session stream revokes the current stream", async () => {
    const client = new WorkbenchAgentStreamClient(api, { fetchImpl: fetcher });
    const stream = client.streamTurn.bind(client); let firstOptions: Omit<AgentStreamOptions, "turnId"> | undefined;
    vi.spyOn(client, "streamTurn").mockImplementation((id, options) => { firstOptions ??= options; return stream(id, options); });
    show(undefined, { streamClient: client }); await send();
    fireEvent.click(screen.getByRole("button", { name: "A 第二对话" })); const second = await send("SECOND_PRIVATE");
    act(() => firstOptions!.onError!(new AgentApiError("denied", "forbidden", 403)));
    expect(second.cancel).toHaveBeenCalled(); expect(document.body.textContent).not.toContain("SECOND_PRIVATE");
    expect(document.querySelector(".wb-agent-composer")).toBeNull();
  });
  it("allows Viewer self-privacy cleanup through Track C clients while blocking content writes", async () => {
    let panel!: WorkbenchMemoryPanelProps;
    memories = [memory("reject"), { ...memory("undo"), state: "committed", status: "confirmed" }, { ...memory("delete"), state: "committed", status: "confirmed" }];
    details.s1.memoryMode = "auto_commit_with_undo";
    show("/research?project=p1&session=s1&job=j1", { session: login("viewer", 2, "viewer"), renderReportPanel: reportRenderer,
      renderMemoryPanel: props => { panel = props; return <p>Viewer memory slot</p>; } });
    await screen.findByRole("button", { name: "A 第一对话" }); await flush();
    fireEvent.click(screen.getByRole("button", { name: "个人知识库与记忆" }));
    const client = panel.memoryApi;
    const writes = [() => client.confirmMemory("m1"), () => client.editMemory("m1", { body: "changed", version: 1 }),
      () => client.setSessionMemoryMode("s1", { memoryMode: "auto_commit_with_undo", consentVersion: "v1" }),
      () => reportSlot!.agent.notesApi!.upsertItem({ externalNoteId: "n1", sourceApp: "workbench", version: 1, operation: "upsert", visibility: "private",
        createdAt: stamp, updatedAt: stamp, target: { reportId: "j1", sectionId: "s", anchor: "s" }, highlightText: "", noteMarkdown: "blocked", tags: [], color: "none" }, { idempotencyKey: "upsert-note" })];
    for (const write of writes) await expect(write()).rejects.toMatchObject({ code: "readonly" });
    expect(fetcher.mock.calls.filter(([, init]) => init?.method && init.method !== "GET")).toHaveLength(0);
    await expect(client.rejectMemory("reject")).resolves.toMatchObject({ state: "retracted", body: "" });
    await expect(client.undoMemory("undo")).resolves.toMatchObject({ state: "retracted", body: "" });
    await expect(client.deleteMemory("delete")).resolves.toMatchObject({ state: "retracted", body: "", deletedAt: stamp });
    await expect(client.setSessionMemoryMode("s1", { memoryMode: "confirm_first" })).resolves.toMatchObject({ memoryMode: "confirm_first" });
    await expect(reportSlot!.agent.notesApi!.deleteItem({ externalNoteId: "n1", sourceApp: "workbench", version: 2 }, { idempotencyKey: "delete-note" })).resolves.toMatchObject({ status: "deleted" });
    for (const [path, method] of [["/api/agent/memories/reject/reject", "POST"], ["/api/agent/memories/undo/undo", "POST"], ["/api/agent/memories/delete", "DELETE"],
      ["/api/agent/sessions/s1/memory-mode", "PATCH"], ["/api/notes/v1/items/n1", "DELETE"]]) expect(calls(path, method)).toHaveLength(1);
    expect(JSON.parse(String(calls("/api/agent/sessions/s1/memory-mode", "PATCH")[0][1]?.body))).toEqual({ memoryMode: "confirm_first" });
    expect(currentWorkspace()).toBeTruthy();
  });
  it("fences retained Track C clients, proposal actions, and mode callbacks across a round trip", async () => {
    memories = [memory("m1")]; let panel!: WorkbenchMemoryPanelProps, proposal!: WorkbenchMemoryProposalProps;
    show("/research?project=p1&session=s1&job=j1", { renderReportPanel: reportRenderer,
      renderMemoryPanel: props => { panel = props; return <p>{props.memoryMode}</p>; },
      renderMemoryProposal: props => { proposal = props; return <AgentMemoryProposalCard {...props} />; } });
    const channel = await send(); await emit(channel, "memory.proposed", { proposalId: "m1", body: "private", memoryType: "hypothesis" });
    fireEvent.click(screen.getByRole("button", { name: "个人知识库与记忆" }));
    const stalePanel = panel, staleProposal = proposal, staleReport = reportSlot!;
    act(() => panel.onClose()); fireEvent.click(screen.getByRole("button", { name: "B 对话" })); await ready();
    await expect(stalePanel.memoryApi.listMemories()).rejects.toMatchObject({ name: "AbortError" });
    await expect(stalePanel.memoryApi.confirmMemory("m1")).rejects.toMatchObject({ name: "AbortError" });
    await expect(staleReport.agent.notesApi!.listItems()).rejects.toMatchObject({ name: "AbortError" });
    await expect(staleReport.api.report("p1", "j1", "html")).rejects.toMatchObject({ name: "AbortError" });
    fireEvent.click(screen.getByRole("button", { name: "A 第一对话" })); await ready();
    await act(async () => {
      await staleProposal.onConfirm!("m1"); staleProposal.onOpenMemoryPanel!();
      stalePanel.onMemoryModeChanged!({ sessionId: "s1", memoryMode: "auto_commit_with_undo", consentVersion: "stale" });
    });
    expect(calls("/api/agent/memories/m1/confirm", "POST")).toHaveLength(0);
    expect(currentWorkspace().getAttribute("data-memory-open")).toBe("false");
    fireEvent.click(screen.getByRole("button", { name: "个人知识库与记忆" })); expect(panel.memoryMode).toBe("confirm_first");
  });
  it("ignores callbacks from a previous report in the same session", async () => {
    show("/research?project=p1&session=s1&job=j1", { renderReportPanel: reportRenderer }); await ready();
    const previousSlot = reportSlot!, previous = previousSlot.agent; fireEvent.click(screen.getByRole("button", { name: "报告 #2 · 同名报告" })); await flush();
    act(() => {
      previous.onAskAgentAboutSection!({ reference: sectionRef, promptDraft: "OLD_REPORT_DRAFT" });
      previous.onDeriveSubResearch!({ projectId: "p1", queryDraft: "OLD_REPORT_RESEARCH" }); previous.onSelectSection!(sectionRef);
      previousSlot.onClose(); previousSlot.onSelect!("j1"); previousSlot.onRetry!();
    });
    expect(composer().value).toBe(""); expect(screen.queryByRole("region", { name: "研究查询确认" })).toBeNull();
    expect(screen.getByTestId("location").textContent).not.toContain("section=");
    expect(screen.getByTestId("location").textContent).toContain("job=j2"); expect(currentWorkspace().getAttribute("data-reader-open")).toBe("true");
  });
  it("restarts pending settings and project report reads after a same-project session switch", async () => {
    const pendingSettings = deferred<Response>(), pendingJobs = deferred<Awaited<ReturnType<WorkbenchApi["jobs"]>>>();
    let settingsReads = 0;
    intercept = path => path === "/api/agent/projects/p1/settings" && ++settingsReads === 1 ? pendingSettings.promise : undefined;
    vi.mocked(api.jobs).mockReturnValueOnce(pendingJobs.promise);
    show(); await ready(); fireEvent.click(screen.getByRole("button", { name: "A 第二对话" })); await ready();
    await waitFor(() => expect((screen.getByRole("switch", { name: "当前项目报告" }) as HTMLButtonElement).disabled).toBe(false));
    expect(screen.getByRole("button", { name: "报告 #1 · 同名报告" })).toBeTruthy(); expect(settingsReads).toBe(2);
    await act(async () => { pendingSettings.resolve(json({ ...DEFAULT_PROJECT_SETTINGS, use_reports: false })); pendingJobs.resolve({ items: [], total: 0, offset: 0, limit: 20 }); });
    expect(screen.getByRole("switch", { name: "当前项目报告" }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByRole("button", { name: "报告 #1 · 同名报告" })).toBeTruthy();
  });
  it("keeps the newest usage receipt when an older request finishes last", async () => {
    const old = deferred<Response>(); let count = 0;
    const newer = { ...usage, track2: { ...usage.track2, used: { ...usage.track2.used, turns: 11 } } };
    intercept = path => path === "/api/agent/usage" ? ++count === 1 ? old.promise : json(newer) : undefined;
    show(); await ready(); fireEvent.click(screen.getByRole("button", { name: "刷新用量" })); await screen.findByText("每日轮次 11 / 50");
    await act(async () => old.resolve(json(usage))); expect(screen.getByText("每日轮次 11 / 50")).toBeTruthy();
  });
  it("does not resurrect an old session title from an index read started before rename", async () => {
    show(); const channel = await send(); const old = deferred<Response>();
    const oldSessions = structuredClone(sessions); let hold = true;
    intercept = (path, init) => path.startsWith("/api/agent/sessions?") && (!init.method || init.method === "GET") && hold ? old.promise : undefined;
    await emit(channel, "turn.completed", { status: "completed", settlementState: "settled" });
    fireEvent.click(screen.getByRole("button", { name: "重命名对话：A 第一对话" }));
    fireEvent.change(screen.getByRole("textbox", { name: "重命名对话" }), { target: { value: "NEW_TITLE" } }); hold = false;
    fireEvent.click(screen.getByRole("button", { name: "保存名称" })); await screen.findByRole("button", { name: "NEW_TITLE" }); await flush();
    await act(async () => old.resolve(json({ sessions: oldSessions, total: oldSessions.length, hasMore: false })));
    expect(screen.getByRole("button", { name: "NEW_TITLE" })).toBeTruthy(); expect(screen.queryByRole("button", { name: "A 第一对话" })).toBeNull();
  });
  it("does not let a refresh snapshot erase messages committed by terminal SSE", async () => {
    show(); const channel = await send(); const snapshot = deferred<Response>();
    intercept = path => path === "/api/agent/sessions/s1" ? snapshot.promise : undefined;
    await emit(channel, "error", { code: "provider_unavailable", message: "refresh offered", retryable: true });
    fireEvent.click(screen.getByRole("button", { name: "刷新查看状态" })); await flush();
    await emit(channel, "message.delta", { messageId: "a1", text: "TERMINAL_MESSAGE_MUST_SURVIVE" });
    await emit(channel, "turn.completed", { status: "completed", settlementState: "settled" });
    await act(async () => snapshot.resolve(json(details.s1)));
    expect(screen.getByText("TERMINAL_MESSAGE_MUST_SURVIVE")).toBeTruthy(); expect(screen.getByText("私密用户消息")).toBeTruthy();
  });
  it("does not replace a confirmed research card with a stale pre-confirmation refresh", async () => {
    cards = [researchCard()]; show(); const channel = await send(); const old = deferred<Response>(), oldCard = structuredClone(cards[0]);
    intercept = path => path === "/api/agent/tool-calls/call1" ? old.promise : undefined;
    await emit(channel, "tool.called", { callId: "call1", tool: "research_query", status: "pending_confirmation" });
    fireEvent.click(screen.getByRole("button", { name: "确认并消耗 1 次研究额度" })); await screen.findByRole("region", { name: "研究进度" });
    await act(async () => old.resolve(json(oldCard)));
    expect(screen.queryByRole("button", { name: "确认并消耗 1 次研究额度" })).toBeNull(); expect(confirmations()).toHaveLength(1);
  });
  it("keeps the report URL coordinate when switching projects with the same job parameter", async () => {
    let navigate!: ReturnType<typeof useNavigate>;
    function RouteControl() { navigate = useNavigate(); return <Harness overrides={{ renderReportPanel: reportRenderer }} />; }
    render(<MemoryRouter initialEntries={["/research?project=p1&session=s1&job=j1"]}><RouteControl /></MemoryRouter>); await ready();
    act(() => navigate("/research?project=p2&session=s3&job=j1&tab=outline")); await ready();
    expect(reportSlot!.jobId).toBe("j1"); expect(reportSlot!.agent.activeTab).toBe("outline"); expect(currentWorkspace().getAttribute("data-reader-open")).toBe("true");
  });
  it("locks turn submission synchronously and supplies one stable idempotency key", async () => {
    const receipt = deferred<Response>(); intercept = (path, init) => path.endsWith("/turns") && init.method === "POST" ? receipt.promise : undefined;
    show(); await ready(); fireEvent.change(composer(), { target: { value: "DOUBLE_CLICK" } });
    const form = composer().closest("form")!; act(() => { fireEvent.submit(form); fireEvent.submit(form); fireEvent.keyDown(composer(), { key: "Enter", ctrlKey: true }); }); await flush();
    expect(turnPosts()).toHaveLength(1); const key = (turnPosts()[0][1]!.headers as Record<string, string>)["Idempotency-Key"];
    expect(key).toMatch(/^[0-9a-f-]{36}$/); await act(async () => receipt.resolve(json({ turnId: "t1", sessionId: "s1", state: "running" })));
    expect(turnPosts()).toHaveLength(1); expect((turnPosts()[0][1]!.headers as Record<string, string>)["Idempotency-Key"]).toBe(key);
  });
});

describe("additional contract edge cases", () => {
  it.each(["constructor", "toString", "__proto__"])("handles unknown prototype-name progress phase %s safely", phase => {
    render(<ResearchProgressCard card={researchCard({ status: "confirmed", stage: phase })} onOpenReport={vi.fn()} />);
    expect(screen.getByRole("status").textContent).toBe("等待服务端更新进度"); expect(screen.getByRole("region").textContent).not.toMatch(/\d+%/);
  });
  it.each(["https://example.org/\u0085private", "https://example.org/\u009fprivate"])("rejects C1 control characters in a citation URL", url => {
    expect(isSafeHttpUrl(url)).toBe(false);
    render(<WorkbenchAgentMessage message={{ messageId: "c1", sessionId: "s1", turnId: "t1", role: "assistant", body: "text", sourceRefs: [], createdAt: stamp, citations: [{ url, title: "bad" }] }} />);
    expect(screen.queryByRole("link")).toBeNull();
  });
  it("restarts cancelled report metadata reads on a same-project session switch", async () => {
    const pending = deferred<Awaited<ReturnType<WorkbenchApi["ownerReport"]>>>(); vi.mocked(api.ownerReport).mockReturnValueOnce(pending.promise);
    show("/research?project=p1&session=s1&job=j1"); await ready();
    fireEvent.click(screen.getByRole("button", { name: "A 第二对话" })); await ready();
    fireEvent.click(screen.getByRole("button", { name: "打开报告栏" })); await screen.findByTitle("当前报告预览");
    expect(vi.mocked(api.ownerReport).mock.calls.length).toBeGreaterThan(1);
    await act(async () => pending.resolve({ ...report("stale"), conversationId: "c1" }));
    expect(vi.mocked(api.report).mock.calls.every(call => call[1] === "j1")).toBe(true);
  });
  it.each(["account", "authz"])("session polling clears consumers synchronously on %s change", async kind => {
    showResearch("/research?project=p1&session=s1"); await send(); const signal = calls(/\/events$/)[0][1]?.signal;
    const cleared = vi.fn(() => expect(signal?.aborted).toBe(true)); sessionState!.onClearMemory!(cleared);
    serverSession = kind === "account" ? login("other") : login("owner-a", 3);
    await act(async () => sessionState!.checkSession()); expect(cleared).toHaveBeenCalledTimes(1); expect(sessionState!.session).toMatchObject(serverSession!);
  });
});

describe("report isolation and responsive sizing regressions", () => {
  it("rejects a late Notes read and retained client after a report round trip", async () => {
    const pending = deferred<Awaited<ReturnType<NonNullable<WorkbenchAgentReportSlotProps["agent"]["notesApi"]>["listItems"]>>>();
    const notesApi = { listItems: vi.fn(() => pending.promise), getItem: vi.fn(), upsertItem: vi.fn(), deleteItem: vi.fn() };
    show("/research?project=p1&session=s1&job=j1", { renderReportPanel: reportRenderer, notesApi }); await ready();
    const stale = reportSlot!, result = stale.agent.notesApi!.listItems().catch(error => error);
    fireEvent.click(screen.getByRole("button", { name: "报告 #2 · 同名报告" })); await flush();
    fireEvent.click(screen.getByRole("button", { name: "报告 #1 · 同名报告" })); await flush();
    await act(async () => pending.resolve({ items: [], nextCursor: null, hasMore: false })); expect(await result).toMatchObject({ name: "AbortError" });
    await expect(stale.agent.notesApi!.listItems()).rejects.toMatchObject({ name: "AbortError" });
    await expect(stale.api.report("p1", "j1", "html")).rejects.toMatchObject({ name: "AbortError" });
    expect(notesApi.listItems).toHaveBeenCalledTimes(1);
  });
  it("fits the full 30–62% reader range in desktop and medium split containers", async () => {
    // The browser tsconfig intentionally has no Node ambient types. This read
    // runs only in Vitest and bypasses its default empty CSS import transform.
    const moduleName = "node:fs";
    const { readFileSync } = await import(/* @vite-ignore */ moduleName) as { readFileSync(path: string, encoding: "utf8"): string };
    const style = document.createElement("style"); style.textContent = readFileSync("src/pages/workbench-agent.css", "utf8"); document.head.append(style);
    try {
      const layouts: { columns: string; width: number }[] = [];
      const inspect = (rules: CSSRuleList, medium = false) => {
        for (const rule of Array.from(rules)) {
          if (rule.type === CSSRule.MEDIA_RULE) { const media = rule as CSSMediaRule; inspect(media.cssRules, media.conditionText.includes("min-width: 761px")); }
          if (rule.type === CSSRule.STYLE_RULE && (rule as CSSStyleRule).selectorText.includes(".wb-agent-split")) {
            const columns = (rule as CSSStyleRule).style.getPropertyValue("grid-template-columns");
            if (columns.includes("--wb-reader-width")) layouts.push({ columns, width: medium ? 600 : 800 });
          }
        }
      };
      inspect(style.sheet!.cssRules); expect(layouts.length).toBeGreaterThanOrEqual(2);
      const root = Array.from(style.sheet!.cssRules).find(rule => rule.type === CSSRule.STYLE_RULE && (rule as CSSStyleRule).selectorText === ".wb-agent-workspace") as CSSStyleRule;
      for (const sidebar of [184, 260, 360]) {
        const track = root.style.getPropertyValue("grid-template-columns").split(" 6px")[0].replace(/var\(--wb-sidebar-width,\s*\d+px\)/, `${sidebar}px`);
        const limits = [...track.matchAll(/(\d+(?:\.\d+)?)(px|%)/g)].map(match => Number(match[1]) * (match[2] === "%" ? 1100 / 100 : 1));
        expect(track.startsWith("min(") ? Math.min(...limits) : limits[0]).toBe(sidebar);
      }
      for (const { columns, width } of layouts) {
        const minimums = [...columns.matchAll(/minmax\((\d+(?:\.\d+)?)(rem|px)?,/g)].map(match => Number(match[1]) * (match[2] === "rem" ? 16 : 1));
        expect(minimums).toHaveLength(2);
        for (const percentage of [30, 42, 62]) {
          const right = Math.max(minimums[1], width * percentage / 100), left = Math.max(minimums[0], width - right - 6);
          expect(left + right + 6).toBeLessThanOrEqual(width);
          expect(right / width * 100).toBeCloseTo(percentage);
        }
      }
    } finally { style.remove(); }
  });
});

describe("R1 cross-stack billing and privacy regressions", () => {
  it.each([500, 502, 503, 408])("keeps dispatched HTTP %s turn writes unknown through refresh without a second charge", async status => {
    intercept = (path, init) => path.endsWith("/turns") && init.method === "POST" ? json({ detail: { code: "internal_error", message: "persistence failed after reservation" } }, status) : undefined;
    show(); await ready(); fireEvent.change(composer(), { target: { value: "仅提交一次的研究问题" } }); fireEvent.click(screen.getByRole("button", { name: "发送" }));
    await screen.findByRole("heading", { name: "状态未知" });
    expect(screen.queryByRole("heading", { name: "执行失败" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^(重新发送|明确重试)$/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    expect(composer().disabled).toBe(true); expect(turnPosts()).toHaveLength(1);
    const originalKey = new Headers(turnPosts()[0][1]?.headers).get("Idempotency-Key"); expect(originalKey).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(screen.getByRole("heading", { name: "状态未知" })).toBeTruthy(); expect(turnPosts()).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    // Even matching persisted content cannot identify which request owns the key.
    details.s1.messages.push({ messageId: "persisted-user", turnId: "reserved-turn", sessionId: "s1", role: "user", body: "仅提交一次的研究问题", sourceRefs: [], createdAt: stamp });
    turns["reserved-turn"] = { turnId: "reserved-turn", sessionId: "s1", state: "completed" };
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(screen.getByRole("heading", { name: "状态未知" })).toBeTruthy(); expect(composer().disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    expect(composer().disabled).toBe(true); expect(composer().value).toBe("仅提交一次的研究问题"); expect(screen.getAllByText("仅提交一次的研究问题").length).toBeGreaterThan(0);
    expect(turnPosts()).toHaveLength(1); expect(new Headers(turnPosts()[0][1]?.headers).get("Idempotency-Key")).toBe(originalKey);
    expect(calls("/api/agent/sessions/s1").length).toBeGreaterThanOrEqual(3);
    expect(calls("/api/agent/sessions/s1/research-cards").length).toBeGreaterThanOrEqual(3);
    expect(calls("/api/agent/usage").length).toBeGreaterThanOrEqual(3);
  });
  it("retains an uncertain turn across navigation until authoritative recovery with the original key", async () => {
    intercept = (path, init) => path.endsWith("/turns") && init.method === "POST" ? Promise.reject(new TypeError("lost response")) : undefined;
    show(); await ready(); fireEvent.change(composer(), { target: { value: "uncertain draft" } }); fireEvent.click(screen.getByRole("button", { name: "发送" }));
    await screen.findByRole("heading", { name: "状态未知" });
    const originalKey = new Headers(turnPosts()[0][1]?.headers).get("Idempotency-Key");
    fireEvent.click(screen.getByRole("button", { name: "A 第二对话" })); await ready();
    fireEvent.click(screen.getByRole("button", { name: "A 第一对话" })); await screen.findByRole("heading", { name: "状态未知" }); await flush();
    expect(composer().disabled).toBe(true);
    details.s1.messages.push({ messageId: "recovered", turnId: "recovered", sessionId: "s1", role: "user", body: "uncertain draft", sourceRefs: [], createdAt: stamp });
    turns.recovered = { turnId: "recovered", sessionId: "s1", state: "completed" };
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull(); expect(composer().disabled).toBe(true);
    intercept = path => path.endsWith("/turns") ? json(turns.recovered) : undefined;
    fireEvent.click(screen.getByRole("button", { name: "用原幂等键重试原请求" })); await waitFor(() => expect(channels).toHaveLength(1));
    expect(channels[0].turnId).toBe("recovered");
    await emit(channels[0], "turn.completed", { status: "completed", settlementState: "settled" });
    expect(screen.queryByRole("heading", { name: "状态未知" })).toBeNull(); expect(composer().disabled).toBe(false); expect(turnPosts()).toHaveLength(2);
    expect(turnPosts()[1][1]?.body).toBe(turnPosts()[0][1]?.body);
    expect(new Headers(turnPosts()[1][1]?.headers).get("Idempotency-Key")).toBe(originalKey);
  });
  it("keeps explicit SSE internal_error failures terminal rather than uncertain HTTP writes", async () => {
    show(); const channel = await send();
    await emit(channel, "error", { code: "internal_error", message: "server reported execution failed", retryable: true });
    await emit(channel, "turn.completed", { status: "failed", settlementState: "settled" });
    expect(screen.getByRole("heading", { name: "执行失败" })).toBeTruthy(); expect(screen.queryByRole("heading", { name: "状态未知" })).toBeNull();
    expect(screen.queryByRole("button", { name: "明确重试" })).toBeNull();
  });
  it.each(["confirmed", "rejected", "expired", "deleted", "pending_confirmation", "confirming", "exact-tool-call"] as const)("reconciles a lost research confirmation response: %s", async status => {
    cards = [researchCard()]; show(); await ready(); await screen.findByRole("region", { name: "研究查询确认" });
    intercept = (path, init) => path.endsWith("/confirm") && init.method === "POST" ? Promise.reject(new TypeError("response lost after confirm")) : undefined;
    fireEvent.click(screen.getByRole("button", { name: "确认并消耗 1 次研究额度" })); await screen.findByRole("heading", { name: "状态未知" });
    expect((screen.getByRole("button", { name: "确认并消耗 1 次研究额度" }) as HTMLButtonElement).disabled).toBe(true);
    expect(composer().disabled).toBe(false); expect(screen.queryByRole("button", { name: /^(重新发送|明确重试)$/ })).toBeNull();
    const confirmed = researchCard({ status: "confirmed", jobId: "j-confirmed" });
    cards = status === "exact-tool-call" ? [] : [status === "confirmed" ? confirmed : researchCard({ status, ...(status === "confirming" ? { confirmStartedAt: 1796112000 } : {}) })];
    if (status === "exact-tool-call") intercept = path => path === "/api/agent/tool-calls/call1" ? json(confirmed) : undefined;
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    if (status === "confirming") {
      expect(screen.getByRole("heading", { name: "状态未知" })).toBeTruthy();
      expect(screen.getByText("正在确认研究状态")).toBeTruthy();
    } else {
      expect(screen.queryByRole("heading", { name: "状态未知" })).toBeNull(); expect(composer().disabled).toBe(false);
      if (status === "pending_confirmation") expect((screen.getByRole("button", { name: "确认并消耗 1 次研究额度" }) as HTMLButtonElement).disabled).toBe(false);
      else expect(screen.getByRole("region", { name: "研究进度" })).toBeTruthy();
      if (status === "confirmed" || status === "exact-tool-call") expect(screen.getByText("已确认，等待调度")).toBeTruthy();
    }
    expect(confirmations()).toHaveLength(1); expect(turnPosts()).toHaveLength(0);
    expect(calls("/api/agent/sessions/s1/research-cards").length).toBeGreaterThanOrEqual(2);
    expect(calls("/api/agent/usage").length).toBeGreaterThanOrEqual(2);
    if (status === "exact-tool-call") expect(calls("/api/agent/tool-calls/call1")).toHaveLength(1);
  });
  it("enables Viewer cleanup and disabling auto-commit in the Track C memory drawer", async () => {
    memories = [memory("pending"), { ...memory("undo"), state: "committed", status: "confirmed" }, { ...memory("delete"), state: "committed", status: "confirmed" }];
    details.s1.memoryMode = "auto_commit_with_undo";
    show(undefined, { session: login("viewer", 2, "viewer") }); await screen.findByRole("button", { name: "A 第一对话" }); await flush();
    fireEvent.click(screen.getByRole("button", { name: "个人知识库与记忆" })); const drawer = screen.getByRole("dialog", { name: "个人知识库与记忆" });
    await within(drawer).findByText("私密记忆 pending");
    expect(within(drawer).queryByRole("button", { name: /^(确认|编辑正文|修改正文后确认)$/ })).toBeNull();
    fireEvent.click(within(drawer).getByRole("button", { name: "拒绝" })); await waitFor(() => expect(within(drawer).queryByText("私密记忆 pending")).toBeNull());
    fireEvent.click(within(drawer).getAllByRole("button", { name: "一键撤销" })[0]); await waitFor(() => expect(within(drawer).queryByText("私密记忆 undo")).toBeNull());
    fireEvent.click(within(drawer).getByRole("button", { name: "删除" }));
    await waitFor(() => expect(within(drawer).queryByText("私密记忆 delete")).toBeNull());
    fireEvent.click(within(drawer).getByRole("button", { name: "切回确认后写入（撤回自动写入同意）" }));
    await waitFor(() => expect(within(drawer).queryByRole("button", { name: "切换为自动写入（可一键撤销）" })).toBeNull());
    expect(within(drawer).getByText("当前模式：确认后写入（默认）")).toBeTruthy();
    expect(calls("/api/agent/memories/pending/reject", "POST")).toHaveLength(1); expect(calls("/api/agent/memories/undo/undo", "POST")).toHaveLength(1);
    expect(calls("/api/agent/memories/delete", "DELETE")).toHaveLength(1);
    expect(JSON.parse(String(calls("/api/agent/sessions/s1/memory-mode", "PATCH")[0][1]?.body))).toMatchObject({ memoryMode: "confirm_first" });
  });
  it("keeps only the uncertain research call locked while unrelated confirmations and turns remain usable", async () => {
    cards = [researchCard(), researchCard({ callId: "other-call", query: "另一个研究问题" })];
    show(); await ready(); await screen.findAllByRole("region", { name: "研究查询确认" });
    intercept = path => path === "/api/agent/tool-calls/call1/confirm" ? Promise.reject(new TypeError("lost")) : undefined;
    fireEvent.click(screen.getAllByRole("button", { name: "确认并消耗 1 次研究额度" })[0]); await screen.findByRole("heading", { name: "状态未知" });
    const buttons = screen.getAllByRole("button", { name: "确认并消耗 1 次研究额度" }) as HTMLButtonElement[];
    expect(buttons.map(button => button.disabled)).toEqual([true, false]); fireEvent.click(buttons[1]); await screen.findByRole("region", { name: "研究进度" });
    expect(screen.getByRole("heading", { name: "状态未知" })).toBeTruthy(); expect(composer().disabled).toBe(false);
    const channel = await send("继续其他问题"); await emit(channel, "turn.completed", { status: "completed", settlementState: "settled" });
    expect(screen.getByRole("heading", { name: "状态未知" })).toBeTruthy();
    cards = cards.map(card => card.callId === "call1" ? { ...card, status: "confirmed", jobId: "j-confirmed" } : card);
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await waitFor(() => expect(screen.queryByRole("heading", { name: "状态未知" })).toBeNull());
    expect(composer().disabled).toBe(false); expect(confirmations()).toHaveLength(2); expect(turnPosts()).toHaveLength(1);
  });
  it("keeps a turn unknown when authoritative reconciliation fails", async () => {
    intercept = path => path.endsWith("/turns") ? json({ detail: { code: "internal_error" } }, 500) : undefined;
    show(); await ready(); fireEvent.change(composer(), { target: { value: "unknown write" } }); fireEvent.click(screen.getByRole("button", { name: "发送" }));
    await screen.findByRole("heading", { name: "状态未知" });
    intercept = path => path === "/api/agent/sessions/s1/research-cards" ? json({ detail: { code: "internal_error" } }, 500) : undefined;
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(screen.getByRole("heading", { name: "状态未知" })).toBeTruthy(); expect(composer().disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull(); expect(turnPosts()).toHaveLength(1);
  });
  it.each(["confirmed", "updated"] as const)("hydrates an empty memory card for memory.updated operation %s", async operation => {
    memories = [{ ...memory("updated-only"), version: 2, state: "committed", status: "confirmed" }];
    show(); const channel = await send(); await emit(channel, "memory.updated", { memoryId: "updated-only", version: 2, operation });
    await screen.findByText("私密记忆 updated-only"); expect(screen.getByText("已确认")).toBeTruthy();
    expect(screen.queryByText("已自动写入（可一键撤销）")).toBeNull();
  });
  it("retains an unseen retraction tombstone against subsequent created events", async () => {
    memories = [{ ...memory("retracted-first"), version: 2, state: "committed", status: "confirmed" }];
    show(); const channel = await send();
    await emit(channel, "memory.updated", { memoryId: "retracted-first", version: 1, operation: "retracted" });
    expect(screen.getByText("已撤销并清除索引")).toBeTruthy(); expect(calls("/api/agent/memories")).toHaveLength(0);
    await emit(channel, "memory.updated", { memoryId: "retracted-first", version: 2, operation: "created" });
    expect(screen.queryByText("私密记忆 retracted-first")).toBeNull(); expect(screen.queryByRole("button", { name: "一键撤销" })).toBeNull();
  });
  it("hydrates a created-only auto-committed memory and provides immediate one-click undo", async () => {
    memories = [{ ...memory("m-auto-1", "preference"), version: 1, state: "committed", status: "confirmed", consentVersion: "v1" }];
    details.s1.memoryMode = "auto_commit_with_undo"; let proposal!: WorkbenchMemoryProposalProps;
    show(undefined, { renderMemoryProposal: props => { proposal = props; return <AgentMemoryProposalCard {...props} />; } }); const channel = await send();
    await emit(channel, "memory.updated", { memoryId: "m-auto-1", version: 1, operation: "created" });
    const card = await screen.findByRole("article", { name: "长期记忆提议" }); await within(card).findByText("私密记忆 m-auto-1");
    expect(proposal).toMatchObject({ memoryId: "m-auto-1", body: "私密记忆 m-auto-1", version: 1, memoryType: "preference", sourceRefs: ["private-source"], state: "committed", autoCommitted: true });
    expect(within(card).getByText("已自动写入（可一键撤销）")).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "一键撤销" })); await within(card).findByText("已撤销并清除索引");
    expect(calls("/api/agent/memories/m-auto-1/undo", "POST")).toHaveLength(1);
    expect(proposal.body).toBe(""); expect(proposal.sourceRefs).toEqual([]); expect(within(card).queryByText("私密记忆 m-auto-1")).toBeNull();
  });
  it.each(["older-version", "retracted", "other-session"])("ignores unsafe auto-memory hydration: %s", async reason => {
    let proposal: WorkbenchMemoryProposalProps | undefined; const hydration = deferred<Response>();
    show(undefined, { renderMemoryProposal: props => { proposal = props; return <AgentMemoryProposalCard {...props} />; } }); const channel = await send();
    intercept = path => path.startsWith("/api/agent/memories?") ? hydration.promise : undefined;
    await emit(channel, "memory.updated", { memoryId: "auto", version: 3, operation: "created" });
    if (reason === "retracted") await emit(channel, "memory.updated", { memoryId: "auto", version: 3, operation: "retracted" });
    if (reason === "other-session") { fireEvent.click(screen.getByRole("button", { name: "A 第二对话" })); await ready(); }
    await act(async () => hydration.resolve(json({ items: [{ ...memory("auto"), version: reason === "older-version" ? 2 : 3, state: "committed", status: "confirmed" }], hasMore: false, limit: 100, offset: 0 })));
    expect(document.body.textContent).not.toContain("私密记忆 auto");
    if (reason === "retracted") expect(proposal).toMatchObject({ body: "", sourceRefs: [], state: "retracted" });
    if (reason === "other-session") expect(screen.queryByRole("article", { name: "长期记忆提议" })).toBeNull();
  });
  it.each([undefined, "controlled-report-revision-7"])("uses only an authoritative report version (%s), with zero JSON reads", async version => {
    show("/research?project=p1&session=s1&job=j1", { renderReportPanel: reportRenderer }); await ready();
    if (version) { act(() => reportSlot!.agent.onSelectSection!({ ...sectionRef, reportVersion: version })); await flush(); }
    fireEvent.click(screen.getByRole("button", { name: "选择技能与引用" })); fireEvent.click(screen.getAllByRole("option", { name: "@report:同名报告" })[0]);
    await send("分析此报告"); const reference = JSON.parse(String(turnPosts()[0][1]?.body)).references[0];
    expect(reference.reportVersion).toBe(version); expect(reference.reportVersion).not.toBe(String(jobs[0].number));
    expect(calls(/\/report\.json$/)).toHaveLength(0); expect(vi.mocked(api.report).mock.calls.filter(call => call[2] === "json")).toHaveLength(0);
  });
  it.each(["ask", "derive"])("exits report overview for %s without sending or confirming", async action => {
    show("/research?view=reports&job=j1&tab=outline&section=stable-section", { renderReportPanel: reportRenderer });
    await screen.findByRole("region", { name: "本人报告总览" }); await waitFor(() => expect(reportSlot?.job?.id).toBe("j1"));
    await screen.findByRole("button", { name: "A 第一对话" }); await flush();
    act(() => action === "ask" ? reportSlot!.agent.onAskAgentAboutSection!({ reference: sectionRef, promptDraft: "解释这一节的证据" })
      : reportSlot!.agent.onDeriveSubResearch!({ projectId: "p1", sourceReference: sectionRef, queryDraft: "这一节的衍生研究", days: 90 }));
    await ready(); await waitFor(() => expect(document.activeElement).toBe(composer()));
    const query = new URLSearchParams(screen.getByTestId("location").textContent!.split("?")[1]);
    expect(query.has("view")).toBe(false); expect(query.get("project")).toBe("p1"); expect(query.get("job")).toBe("j1");
    expect(query.get("tab")).toBe("outline"); expect(query.get("section")).toBe("stable-section");
    expect(screen.queryByRole("region", { name: "本人报告总览" })).toBeNull(); expect(screen.getByLabelText("对话记录").hidden).toBe(false);
    expect(document.querySelector(`[data-ref-id="${sectionRef.id}"]`)).toBeTruthy(); expect(currentWorkspace().getAttribute("data-reader-open")).toBe("true");
    if (action === "ask") expect(composer().value).toBe("解释这一节的证据");
    else {
      expect(screen.getByRole("region", { name: "研究查询确认" }).textContent).toContain("本地草稿");
      expect((screen.getByRole("textbox", { name: "研究问题" }) as HTMLTextAreaElement).value).toBe("这一节的衍生研究");
      expect((screen.getByRole("combobox", { name: "目标项目" }) as HTMLSelectElement).value).toBe("p1");
      expect((screen.getByRole("combobox", { name: "研究时间范围" }) as HTMLSelectElement).value).toBe("90");
    }
    expect(turnPosts()).toHaveLength(0); expect(confirmations()).toHaveLength(0); expect(calls(/\/research-drafts$/, "POST")).toHaveLength(0);
  });
  it.each(["report-project", "standalone"])("validates overview project candidates before prefilling (%s)", async context => {
    if (context === "standalone") jobs = [report("j1", "not-my-project")];
    show("/research?view=reports&job=j1", { renderReportPanel: reportRenderer });
    await screen.findByRole("button", { name: "A 第一对话" }); await waitFor(() => expect(reportSlot?.job?.id).toBe("j1")); await flush();
    act(() => reportSlot!.agent.onDeriveSubResearch!({ projectId: "not-my-project", sourceReference: { ...sectionRef, studyId: "not-my-project" }, queryDraft: "需要验证项目的研究" }));
    await ready(); await waitFor(() => expect(document.activeElement).toBe(composer()));
    const query = new URLSearchParams(screen.getByTestId("location").textContent!.split("?")[1]);
    expect(query.has("view")).toBe(context === "standalone"); expect(calls("/api/agent/sessions", "POST")).toHaveLength(0); expect(query.get("project")).toBe(context === "standalone" ? null : "p1"); expect(query.get("job")).toBe("j1");
    expect((screen.getByRole("combobox", { name: "目标项目" }) as HTMLSelectElement).value).toBe(context === "standalone" ? "" : "p1");
    if (context === "standalone") expect(screen.getByText("独立会话须先显式选择目标项目，绝不静默归属")).toBeTruthy();
    expect(turnPosts()).toHaveLength(0); expect(confirmations()).toHaveLength(0);
  });
});

describe("R2 independent concurrency and reconciliation regressions", () => {
  async function uncertainTurn() {
    intercept = path => path.endsWith("/turns") ? json({ detail: { code: "internal_error" } }, 500) : undefined;
    show(); await ready(); fireEvent.change(composer(), { target: { value: "保留我的未确认草稿" } });
    fireEvent.click(screen.getByRole("button", { name: "发送" })); await screen.findByRole("heading", { name: "状态未知" });
  }
  function confirmButton(query: string) {
    const region = screen.getAllByRole("region", { name: "研究查询确认" }).find(card =>
      (within(card).getByRole("textbox", { name: "研究问题" }) as HTMLTextAreaElement).value === query)!;
    return within(region).getByRole("button", { name: "确认并消耗 1 次研究额度" }) as HTMLButtonElement;
  }
  it.each(["completed", "running", "prepared", "reserved", "unavailable"] as const)("inspects newly observed turns without using message count: %s", async status => {
    await uncertainTurn();
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    details.s1.messages.push({ messageId: "other-tab", turnId: "other-turn", sessionId: "s1", role: "user", body: "另一个标签页的消息", sourceRefs: [], createdAt: stamp });
    turns["other-turn"] = { turnId: "other-turn", sessionId: "s1", state: status === "unavailable" ? "completed" : status };
    if (status === "unavailable") intercept = path => path === "/api/agent/turns/other-turn" ? json({ detail: { code: "internal_error" } }, 503) : undefined;
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(screen.getByRole("heading", { name: "状态未知" })).toBeTruthy(); expect(composer().disabled).toBe(true);
    expect(composer().value).toBe("保留我的未确认草稿"); expect(calls("/api/agent/turns/other-turn")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    if (status !== "completed" && status !== "unavailable") { expect(channels.at(-1)?.turnId).toBe("other-turn"); expect(screen.getAllByRole("button", { name: "取消当前执行" }).length).toBeGreaterThan(0); }
    expect(turnPosts()).toHaveLength(1);
  });
  it.each(["turn", "research"])("publishes recovery UI for an unexpected transport AbortError on %s", async kind => {
    cards = kind === "research" ? [researchCard()] : [];
    show(); await ready();
    intercept = path => path.endsWith(kind === "turn" ? "/turns" : "/confirm") ? Promise.reject(new DOMException("transport aborted", "AbortError")) : undefined;
    if (kind === "turn") { fireEvent.change(composer(), { target: { value: "中断的请求" } }); fireEvent.click(screen.getByRole("button", { name: "发送" })); }
    else { await screen.findByRole("region", { name: "研究查询确认" }); fireEvent.click(confirmButton(cards[0].query)); }
    await screen.findByRole("heading", { name: "状态未知" }); expect(screen.getByRole("button", { name: "刷新状态" })).toBeTruthy();
    expect(screen.getByText("请求在传输过程中意外中断，状态未知，请刷新会话状态确认。")).toBeTruthy();
    expect(kind === "turn" ? composer().disabled : confirmButton(cards[0].query).disabled).toBe(true);
  });
  it("bounds candidate reads and never unlocks from inspection alone", async () => {
    details.s1.messages = [];
    await uncertainTurn();
    details.s1.messages = Array.from({ length: 8 }, (_, index) => {
      const turnId = `candidate-${index}`; turns[turnId] = { turnId, sessionId: "s1", state: "completed" };
      return { messageId: `message-${index}`, turnId, sessionId: "s1", role: "user", body: index === 7 ? "保留我的未确认草稿" : "另一个消息", sourceRefs: [], createdAt: stamp };
    });
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(calls(/\/turns\/candidate-/)).toHaveLength(5); expect(composer().disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    expect(screen.getByText(/请继续刷新状态核对其余执行/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(calls(/\/turns\/candidate-/)).toHaveLength(8);
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull(); expect(composer().disabled).toBe(true);
  });
  it("keeps the original request locked after a newly observed running turn finishes", async () => {
    await uncertainTurn();
    details.s1.messages.push({ messageId: "recovered", turnId: "running", sessionId: "s1", role: "user", body: "保留我的未确认草稿", sourceRefs: [], createdAt: stamp });
    turns.running = { turnId: "running", sessionId: "s1", state: "running" };
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    const channel = channels.at(-1)!; expect(channel.turnId).toBe("running");
    turns.running = { ...turns.running, state: "completed" }; await emit(channel, "turn.completed", { status: "completed", settlementState: "settled" });
    expect(composer().disabled).toBe(true); expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    expect(composer().disabled).toBe(true); expect(composer().value).toBe("保留我的未确认草稿"); expect(turnPosts()).toHaveLength(1);
  });
  it.each([422, 500])("preserves card A's uncertain lock when card B fails with %s, including navigation", async status => {
    cards = [researchCard({ query: "问题甲" }), researchCard({ callId: "call2", query: "问题乙" })];
    show(); await ready(); await screen.findAllByRole("region", { name: "研究查询确认" });
    intercept = path => path.endsWith("/confirm") ? json({ detail: { code: path.includes("call2") && status === 422 ? "invalid_request" : "internal_error" } }, path.includes("call2") ? status : 500) : undefined;
    fireEvent.click(confirmButton("问题甲")); await screen.findByRole("heading", { name: "状态未知" });
    fireEvent.click(confirmButton("问题乙")); await flush();
    expect(screen.getAllByRole("heading", { name: "状态未知" })).toHaveLength(status === 500 ? 2 : 1);
    expect(confirmButton("问题甲").disabled).toBe(true); expect(confirmButton("问题乙").disabled).toBe(status === 500);
    if (status === 422) expect(screen.getByRole("heading", { name: "未发送" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "A 第二对话" })); await ready();
    fireEvent.click(screen.getByRole("button", { name: "A 第一对话" })); await ready(); await screen.findAllByRole("region", { name: "研究查询确认" });
    expect(screen.getAllByRole("heading", { name: "状态未知" })).toHaveLength(status === 500 ? 2 : 1);
    expect(confirmButton("问题甲").disabled).toBe(true);
    fireEvent.click(screen.getAllByRole("button", { name: "刷新状态" })[0]); await flush();
    expect(confirmButton("问题甲").disabled).toBe(false); expect(confirmButton("问题乙").disabled).toBe(status === 500);
    expect(screen.queryAllByRole("heading", { name: "状态未知" })).toHaveLength(status === 500 ? 1 : 0);
    expect(confirmations()).toHaveLength(2);
  });
  it("recognizes authoritative rollback with historical confirmStartedAt and allows explicit confirmation of the same call", async () => {
    cards = [researchCard()]; show(); await ready(); await screen.findByRole("region", { name: "研究查询确认" });
    intercept = path => path.endsWith("/confirm") ? json({ detail: { code: "internal_error" } }, 500) : undefined;
    fireEvent.click(confirmButton(cards[0].query)); await screen.findByRole("heading", { name: "状态未知" });
    cards = [researchCard({ confirmStartedAt: 1700000000, lastErrorCode: "active_job_limit" })]; intercept = undefined;
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(screen.queryByRole("heading", { name: "状态未知" })).toBeNull(); expect(confirmButton(cards[0].query).disabled).toBe(false);
    expect(screen.getByText(/上次确认已回退：active_job_limit/)).toBeTruthy();
    fireEvent.click(confirmButton(cards[0].query)); await screen.findByRole("region", { name: "研究进度" });
    expect(confirmations()).toHaveLength(2);
    for (const [, init] of confirmations()) expect(JSON.parse(String(init?.body)).confirmationHash).toBe("confirmation-hash");
    expect(calls("/api/agent/tool-calls/call1/confirm", "POST")).toHaveLength(2);
  });
  it.each([404, 410, 500])("requires manual dismissal only after authoritative missing-card status %s", async status => {
    cards = [researchCard()]; show(); await ready(); await screen.findByRole("region", { name: "研究查询确认" });
    intercept = path => path.endsWith("/confirm") ? json({ detail: { code: "internal_error" } }, 500) : undefined;
    fireEvent.click(confirmButton(cards[0].query)); await screen.findByRole("heading", { name: "状态未知" });
    cards = []; intercept = path => path === "/api/agent/tool-calls/call1" ? json({ detail: { code: status === 404 ? "not_found" : status === 410 ? "content_gone" : "internal_error" } }, status) : undefined;
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(screen.getByRole("heading", { name: "状态未知" })).toBeTruthy();
    if (status !== 500) {
      expect(screen.getByText(/这不代表未扣费/)).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: "我已核对并关闭提示" }));
      expect(screen.queryByRole("heading", { name: "状态未知" })).toBeNull();
    } else expect(screen.queryByRole("button", { name: "我已核对并关闭提示" })).toBeNull();
    expect(confirmations()).toHaveLength(1); expect(turnPosts()).toHaveLength(0);
  });
  it.each(["ask", "derive"])("prefills standalone overview synchronously with zero writes and keeps subsequent report navigation (%s)", async kind => {
    jobs = [report("j1", "unassigned"), report("j2", "unassigned")];
    show("/research?view=reports&job=j1&tab=outline&section=stable-section", { renderReportPanel: reportRenderer });
    await screen.findByRole("region", { name: "本人报告总览" }); await screen.findByRole("button", { name: "A 第一对话" });
    await waitFor(() => expect(reportSlot?.job?.id).toBe("j1")); await flush();
    const reference = { ...sectionRef, studyId: "unassigned" };
    act(() => kind === "ask" ? reportSlot!.agent.onAskAgentAboutSection!({ reference, promptDraft: "独立报告的问题" })
      : reportSlot!.agent.onDeriveSubResearch!({ projectId: "unassigned", sourceReference: reference, queryDraft: "独立报告的新研究" }));
    expect(screen.queryByRole("region", { name: "本人报告总览" })).toBeNull(); expect(screen.getByLabelText("对话记录").hidden).toBe(false);
    expect(document.querySelector(`[data-ref-id="${reference.id}"]`)).toBeTruthy();
    await waitFor(() => expect(document.activeElement).toBe(composer()));
    if (kind === "ask") expect(composer().value).toBe("独立报告的问题");
    else { expect(screen.getByText("独立会话须先显式选择目标项目，绝不静默归属")).toBeTruthy(); expect((screen.getByRole("combobox", { name: "目标项目" }) as HTMLSelectElement).value).toBe(""); }
    act(() => reportSlot!.onSelect!("j2")); await waitFor(() => expect(reportSlot?.job?.id).toBe("j2")); await flush();
    expect(screen.getByTestId("location").textContent).toContain("job=j2"); expect(screen.getByLabelText("对话记录").hidden).toBe(false);
    expect(calls("/api/agent/sessions", "POST")).toHaveLength(0); expect(turnPosts()).toHaveLength(0); expect(confirmations()).toHaveLength(0);
    if (kind === "ask") {
      fireEvent.click(screen.getByRole("button", { name: "发送" })); await waitFor(() => expect(turnPosts()).toHaveLength(1)); await flush();
      expect(calls("/api/agent/sessions", "POST")).toHaveLength(1);
      const query = new URLSearchParams(screen.getByTestId("location").textContent!.split("?")[1]);
      expect(query.get("job")).toBe("j2"); expect(query.get("session")).toBe("new1"); expect(query.has("view")).toBe(false);
    } else {
      fireEvent.click(screen.getByRole("button", { name: "报告总览" })); await screen.findByRole("region", { name: "本人报告总览" });
    }
  });
  it.each([404, 410])("tombstones created-only memory after undo %s before late hydration returns", async status => {
    const hydration = deferred<Response>(); let proposal!: WorkbenchMemoryProposalProps;
    show(undefined, { renderMemoryProposal: props => { proposal = props; return <><AgentMemoryProposalCard {...props} /><span>{props.sourceRefs?.join(",")}</span></>; } });
    const channel = await send();
    intercept = path => path.startsWith("/api/agent/memories?") ? hydration.promise : path.endsWith("/auto/undo") ? json({ detail: { code: status === 410 ? "report_archived" : "not_found" } }, status) : undefined;
    await emit(channel, "memory.updated", { memoryId: "auto", version: 1, operation: "created" });
    fireEvent.click(screen.getByRole("button", { name: "一键撤销" })); await screen.findByText("已撤销并清除索引");
    await act(async () => hydration.resolve(json({ items: [{ ...memory("auto"), state: "committed", status: "confirmed" }], limit: 100, offset: 0, hasMore: false })));
    expect(proposal).toMatchObject({ body: "", sourceRefs: [], state: "retracted" });
    expect(screen.queryByText("私密记忆 auto")).toBeNull(); expect(screen.queryByText("private-source")).toBeNull();
    await emit(channel, "turn.completed", { status: "completed", settlementState: "settled" });
    intercept = undefined; memories = [memory("auto")];
    const next = await send("后续请求"); await emit(next, "memory.proposed", { proposalId: "auto", body: "不能复活的正文", memoryType: "hypothesis", sourceRefs: ["private-source"] });
    expect(proposal).toMatchObject({ body: "", sourceRefs: [], state: "retracted" }); expect(screen.queryByText("不能复活的正文")).toBeNull();
  });
  it("invalidates even higher-version in-flight hydration after a memory state conflict", async () => {
    const hydration = deferred<Response>(); let proposal!: WorkbenchMemoryProposalProps;
    show(undefined, { renderMemoryProposal: props => { proposal = props; return <AgentMemoryProposalCard {...props} />; } });
    const channel = await send();
    intercept = path => path.startsWith("/api/agent/memories?") ? hydration.promise : path.endsWith("/auto/undo") ? json({ detail: { code: "state_conflict" } }, 409) : undefined;
    await emit(channel, "memory.updated", { memoryId: "auto", version: 1, operation: "created" });
    fireEvent.click(screen.getByRole("button", { name: "一键撤销" })); await screen.findByText("记忆来源已过期或删除，或记忆状态已变化；已清除旧内容，请查看最新列表。");
    await act(async () => hydration.resolve(json({ items: [{ ...memory("auto"), version: 9, state: "committed", status: "confirmed" }], limit: 100, offset: 0, hasMore: false })));
    expect(proposal).toMatchObject({ body: "", sourceRefs: [], disabled: true }); expect(screen.queryByText("私密记忆 auto")).toBeNull();
    expect(screen.queryByRole("button", { name: "一键撤销" })).toBeNull();
  });
  it.each([404, 410, 409].flatMap(status => ["confirm", "edit", "reject", "undo"].flatMap(operation => [false, true].map(injected => ({ status, operation, injected })))))
    ("scrubs hydrated memory and fences retained callbacks: $operation / $status / injected=$injected", async ({ status, operation, injected }) => {
      let proposal: WorkbenchMemoryProposalProps | undefined;
      memories = [{ ...memory("inline"), ...(operation === "undo" ? { state: "committed" as const, status: "confirmed" as const } : {}) }];
      show(undefined, injected ? { renderMemoryProposal: props => { proposal = props; return <><AgentMemoryProposalCard {...props} /><span>{props.sourceRefs?.join(",")}</span></>; } } : {});
      const channel = await send(); await emit(channel, "memory.proposed", { proposalId: "inline", body: memories[0].body, memoryType: "hypothesis", sourceRefs: ["private-source"] });
      await screen.findByText("私密记忆 inline"); await flush(); const retained = proposal;
      intercept = (path, init) => path.startsWith("/api/agent/memories/inline") && init.method !== "GET" ? json({ detail: { code: status === 409 ? "state_conflict" : status === 404 ? "not_found" : "report_archived" } }, status) : undefined;
      if (operation === "edit") { fireEvent.click(screen.getByRole("button", { name: "修改后确认" })); fireEvent.change(screen.getByRole("textbox", { name: "修改记忆正文" }), { target: { value: "尚未保存的正文" } }); }
      fireEvent.click(screen.getByRole("button", { name: operation === "confirm" ? "确认" : operation === "edit" ? "确认修改" : operation === "reject" ? "拒绝" : "一键撤销" }));
      await screen.findByText("记忆来源已过期或删除，或记忆状态已变化；已清除旧内容，请查看最新列表。");
      expect(screen.queryByText("私密记忆 inline")).toBeNull(); expect(screen.queryByText("private-source")).toBeNull(); expect(screen.queryByDisplayValue("尚未保存的正文")).toBeNull();
      expect(screen.queryByRole("button", { name: /^(确认|确认修改|修改后确认|拒绝|一键撤销)$/ })).toBeNull();
      if (injected) {
        expect(proposal).toMatchObject({ body: "", sourceRefs: [], disabled: true });
        const before = calls(/\/memories\/inline/).length;
        await act(async () => { await retained!.onConfirm!("inline"); await retained!.onEditAndConfirm!("inline", "stale", 7); await retained!.onReject!("inline"); await retained!.onUndo!("inline"); });
        expect(calls(/\/memories\/inline/)).toHaveLength(before);
      }
      // Equal-version events and hydration cannot undo a conflict scrub; tombstones reject even newer events.
      await emit(channel, "memory.updated", { memoryId: "inline", version: status === 409 ? 7 : 8, operation: "confirmed" });
      expect(screen.queryByText("私密记忆 inline")).toBeNull(); expect(screen.queryByText("private-source")).toBeNull();
      if (status === 409) {
        memories = [{ ...memory("inline"), version: 8, state: "committed", status: "confirmed" }];
        await emit(channel, "memory.updated", { memoryId: "inline", version: 8, operation: "confirmed" });
        await screen.findByText("私密记忆 inline"); expect(screen.getByRole("button", { name: "一键撤销" })).toBeTruthy();
      }
    });
});

describe("R3 reservation, supersede and cross-turn privacy regressions", () => {
  async function uncertainRequest(withReference = false, withSkill = false) {
    const create = vi.spyOn(WorkbenchAgentApi.prototype, "createTurn");
    intercept = path => path.endsWith("/turns") ? json({ detail: { code: "internal_error" } }, 500) : undefined;
    show(undefined, { renderReportPanel: reportRenderer }); await ready();
    if (withReference) {
      fireEvent.click(screen.getByRole("button", { name: "打开报告栏" }));
      await waitFor(() => expect(reportSlot).toBeDefined());
      act(() => reportSlot!.agent.onAskAgentAboutSection!({ reference: sectionRef, promptDraft: "原始请求" }));
    } else fireEvent.change(composer(), { target: { value: "原始请求" } });
    if (withSkill) {
      fireEvent.click(screen.getByRole("button", { name: "选择技能与引用" })); fireEvent.click(screen.getByRole("option", { name: "@检索笔记" }));
    }
    fireEvent.click(screen.getByRole("button", { name: "发送" })); await screen.findByRole("heading", { name: "状态未知" });
    return create;
  }
  function persisted(turnId: string, body = "原始请求", references: StructuredReferenceChip[] = []) {
    return { messageId: `${turnId}:user`, turnId, sessionId: "s1", role: "user" as const, body, references, sourceRefs: [], createdAt: stamp };
  }
  it.each(["invisible", "unrelated"])("retains the exact payload and key after %s reservation inspection and recovers explicitly", async kind => {
    const create = await uncertainRequest(true, true), original = create.mock.calls[0];
    expect(original[1].references).toEqual([sectionRef]);
    expect(original[1].tool).toBe("note_lookup");
    if (kind === "unrelated") {
      details.s1.messages.push(persisted("tab2", "另一个标签页的消息"));
      turns.tab2 = { turnId: "tab2", sessionId: "s1", state: "completed" };
    }
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    expect(composer().disabled).toBe(true); expect(create).toHaveBeenCalledTimes(1);
    intercept = undefined;
    const retry = screen.getByRole("button", { name: "用原幂等键重试原请求" });
    fireEvent.click(retry); fireEvent.click(retry);
    await waitFor(() => expect(channels).toHaveLength(1)); await flush();
    expect(create).toHaveBeenCalledTimes(2); expect(create.mock.calls[1][1]).toBe(original[1]);
    expect(create.mock.calls[1][2]?.idempotencyKey).toBe(original[2]?.idempotencyKey);
    expect(turnPosts()[1][1]?.body).toBe(turnPosts()[0][1]?.body);
    expect(new Headers(turnPosts()[1][1]?.headers).get("Idempotency-Key")).toBe(new Headers(turnPosts()[0][1]?.headers).get("Idempotency-Key"));
    expect(screen.queryByRole("heading", { name: "状态未知" })).toBeNull(); expect(composer().value).toBe("");
    expect(channels[0].turnId).toBe("t1"); expect(screen.getAllByRole("button", { name: "取消当前执行" }).length).toBeGreaterThan(0);
  });
  it("retains the original key and input when another tab completes an identical request", async () => {
    const uuid = vi.spyOn(crypto, "randomUUID"), create = await uncertainRequest(true), original = create.mock.calls[0];
    const originalKey = original[2]?.idempotencyKey, uuidCalls = uuid.mock.calls.length;
    expect(originalKey).toBeTruthy(); expect(original[1].references).toEqual([sectionRef]);
    details.s1.messages.push(persisted("identical-tab2", original[1].message, original[1].references));
    turns["identical-tab2"] = { turnId: "identical-tab2", sessionId: "s1", state: "completed" };
    const usageReads = calls("/api/agent/usage").length, detailReads = calls("/api/agent/sessions/s1").length,
      cardReads = calls("/api/agent/sessions/s1/research-cards").length;
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(calls("/api/agent/turns/identical-tab2")).toHaveLength(1);
    expect(calls("/api/agent/usage").length).toBeGreaterThan(usageReads);
    expect(calls("/api/agent/sessions/s1").length).toBeGreaterThan(detailReads);
    expect(calls("/api/agent/sessions/s1/research-cards").length).toBeGreaterThan(cardReads);
    expect(screen.getByRole("heading", { name: "状态未知" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    expect(composer().disabled).toBe(true); expect(create).toHaveBeenCalledTimes(1);
    intercept = undefined; fireEvent.click(screen.getByRole("button", { name: "用原幂等键重试原请求" }));
    await waitFor(() => expect(channels).toHaveLength(1)); await flush();
    expect(create).toHaveBeenCalledTimes(2); expect(create.mock.calls[1][1]).toBe(original[1]);
    expect(create.mock.calls[1][2]?.idempotencyKey).toBe(originalKey);
    expect(turnPosts()[1][1]?.body).toBe(turnPosts()[0][1]?.body);
    expect(new Headers(turnPosts()[1][1]?.headers).get("Idempotency-Key")).toBe(originalKey);
    expect(uuid).toHaveBeenCalledTimes(uuidCalls);
    expect(screen.queryByRole("heading", { name: "状态未知" })).toBeNull();
    expect(screen.queryByRole("button", { name: "用原幂等键重试原请求" })).toBeNull();
    await emit(channels[0], "turn.completed", { status: "completed", settlementState: "settled" });
    expect(composer().disabled).toBe(false);
  });
  it.each([
    { status: 409, code: "idempotency_conflict" }, { status: 409, code: "stream_conflict" },
    { status: 409, code: "state_conflict" }, { status: 422, code: "idempotency_conflict" },
    { status: 422, code: "stream_conflict" }, { status: 422, code: "stream_resume_unavailable" },
    { status: 425, code: "not_ready" },
  ])("keeps conflicted and non-terminal replays locked until a 201 recovery: $status $code", async ({ status, code }) => {
    const uuid = vi.spyOn(crypto, "randomUUID"), create = await uncertainRequest(true, true), original = create.mock.calls[0];
    const originalKey = original[2]?.idempotencyKey, originalPost = turnPosts()[0][1], uuidCalls = uuid.mock.calls.length;
    expect(originalKey).toBeTruthy(); expect(original[1].references).toEqual([sectionRef]); expect(original[1].tool).toBe("note_lookup");
    expect(new Headers(originalPost?.headers).get("Idempotency-Key")).toBe(originalKey);
    expect(composer().disabled).toBe(true);
    intercept = path => path.endsWith("/turns") ? json({ detail: { code } }, status) : undefined;
    fireEvent.click(screen.getByRole("button", { name: "用原幂等键重试原请求" })); await flush();
    expect(create).toHaveBeenCalledTimes(2); expect(turnPosts()).toHaveLength(2); expect(channels).toHaveLength(0);
    expect(screen.getByRole("heading", { name: "状态未知" })).toBeTruthy();
    expect(screen.getByRole("alert").getAttribute("data-category")).toBe("status_unknown");
    if (status === 409 || ["idempotency_conflict", "stream_conflict"].includes(code))
      expect(screen.getByText(`服务端原请求仍在对账或执行中（${status}），已保留原幂等键与锁定状态；请刷新状态或继续用原幂等键重试，切勿重复提交。`)).toBeTruthy();
    expect(composer().disabled).toBe(true); expect(composer().value).toBe("原始请求");
    expect((screen.getByRole("button", { name: "发送" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "用原幂等键重试原请求" }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByRole("button", { name: "重新发送" })).toBeNull();
    expect(screen.queryByRole("button", { name: "明确重试" })).toBeNull();
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(composer().disabled).toBe(true); expect(create).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("heading", { name: "状态未知" })).toBeTruthy();
    const turn: AgentTurn = { turnId: "t1", sessionId: "s1", state: "running", eventsUrl: "/api/agent/turns/t1/events" };
    turns.t1 = turn;
    intercept = path => path.endsWith("/turns") ? json(turn, 201) : undefined;
    fireEvent.click(screen.getByRole("button", { name: "用原幂等键重试原请求" }));
    await waitFor(() => expect(channels).toHaveLength(1)); await flush();
    expect(create).toHaveBeenCalledTimes(3); expect(turnPosts()).toHaveLength(3);
    for (const call of create.mock.calls) { expect(call[1]).toBe(original[1]); expect(call[2]?.idempotencyKey).toBe(originalKey); }
    for (const [, init] of turnPosts()) {
      expect(init?.body).toBe(originalPost?.body); expect(new Headers(init?.headers).get("Idempotency-Key")).toBe(originalKey);
    }
    expect(uuid).toHaveBeenCalledTimes(uuidCalls);
    expect(screen.queryByRole("heading", { name: "状态未知" })).toBeNull();
    expect(screen.queryByRole("button", { name: "用原幂等键重试原请求" })).toBeNull();
    expect(composer().value).toBe(""); expect(channels[0].turnId).toBe("t1");
    expect(calls("/api/agent/turns/t1/events")).toHaveLength(1);
    await emit(channels[0], "message.delta", { messageId: "recovered-message", text: "原请求已恢复执行" });
    expect(screen.getByText("原请求已恢复执行")).toBeTruthy();
    await emit(channels[0], "turn.completed", { status: "completed", settlementState: "settled" });
    expect(composer().disabled).toBe(false); expect(turnPosts()).toHaveLength(3);
  });
  it.each(["server", "network", "abort"])("keeps the original key after another uncertain retry: %s", async kind => {
    const create = await uncertainRequest(), original = create.mock.calls[0];
    intercept = path => path.endsWith("/turns") ? kind === "server" ? json({ detail: { code: "internal_error" } }, 500)
      : Promise.reject(kind === "abort" ? new DOMException("transport aborted", "AbortError") : new TypeError("network lost")) : undefined;
    fireEvent.click(screen.getByRole("button", { name: "用原幂等键重试原请求" })); await flush();
    expect(create).toHaveBeenCalledTimes(2); expect(composer().disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    intercept = undefined; fireEvent.click(screen.getByRole("button", { name: "用原幂等键重试原请求" }));
    await waitFor(() => expect(channels).toHaveLength(1));
    expect(create).toHaveBeenCalledTimes(3);
    for (const call of create.mock.calls) { expect(call[1]).toBe(original[1]); expect(call[2]?.idempotencyKey).toBe(original[2]?.idempotencyKey); }
  });
  it.each([400, 404, 422, 429])("clears the uncertain operation after an authoritative retry rejection %s", async status => {
    const create = await uncertainRequest();
    intercept = path => path.endsWith("/turns") ? json({ detail: { code: status === 429 ? "quota_exceeded" : "invalid_request" } }, status) : undefined;
    fireEvent.click(screen.getByRole("button", { name: "用原幂等键重试原请求" })); await flush();
    expect(screen.queryByRole("heading", { name: "状态未知" })).toBeNull();
    expect(screen.queryByRole("button", { name: "用原幂等键重试原请求" })).toBeNull();
    expect(screen.getByRole("heading", { name: status === 429 ? "额度不足" : "未发送" })).toBeTruthy();
    expect(composer().disabled).toBe(false); expect(create).toHaveBeenCalledTimes(2);
    expect(create.mock.calls[1][1]).toBe(create.mock.calls[0][1]);
    expect(create.mock.calls[1][2]?.idempotencyKey).toBe(create.mock.calls[0][2]?.idempotencyKey);
    expect(screen.getByRole("alert").getAttribute("data-category")).toBe(status === 429 ? "quota_exceeded" : "not_sent");
    expect(composer().value).toBe("原始请求"); expect(channels).toHaveLength(0);
    intercept = undefined; fireEvent.click(screen.getByRole("button", { name: "发送" }));
    await waitFor(() => expect(channels).toHaveLength(1));
    expect(create).toHaveBeenCalledTimes(3); expect(create.mock.calls[2][1]).toEqual(create.mock.calls[0][1]);
    expect(create.mock.calls[2][2]?.idempotencyKey).not.toBe(create.mock.calls[0][2]?.idempotencyKey);
    expect(new Headers(turnPosts()[2][1]?.headers).get("Idempotency-Key")).toBe(create.mock.calls[2][2]?.idempotencyKey);
  });
  it.each(["completed", "failed", "cancelled"] as const)("keeps an uncertain request locked after a terminal turn with matching content: %s", async state => {
    await uncertainRequest(); details.s1.messages.push(persisted("matched"));
    turns.matched = { turnId: "matched", sessionId: "s1", state };
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(composer().disabled).toBe(true);
    expect(within(screen.getByLabelText("对话记录")).getByText("原始请求")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    expect(composer().disabled).toBe(true); expect(composer().value).toBe("原始请求"); expect(turnPosts()).toHaveLength(1);
  });
  it("does not treat a terminal message with different references as the original request", async () => {
    await uncertainRequest(true); details.s1.messages.push(persisted("wrong-reference"));
    turns["wrong-reference"] = { turnId: "wrong-reference", sessionId: "s1", state: "completed" };
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull(); expect(composer().disabled).toBe(true);
  });
  it.each([undefined, "compare_reports", "note_lookup"])("never unlocks based on message tool metadata: %s", async tool => {
    await uncertainRequest(false, true);
    const message = { ...persisted("with-tool"), tool };
    // Exercise detail receipts with omitted, different, and matching tool metadata.
    vi.spyOn(WorkbenchAgentApi.prototype, "getSession").mockResolvedValue({ ...details.s1, messages: [message] });
    turns["with-tool"] = { turnId: "with-tool", sessionId: "s1", state: "completed" };
    fireEvent.click(screen.getByRole("button", { name: "刷新状态" })); await flush();
    expect(screen.queryByRole("button", { name: "我已核对会话记录，解除锁定" })).toBeNull();
    expect(composer().disabled).toBe(true); expect(turnPosts()).toHaveLength(1);
  });
  it.each(["confirmed", "confirming", "rejected", "pending_confirmation", "unavailable"] as const)("reconciles a supersede 409 against authoritative state: %s", async status => {
    const old = researchCard({ callId: "old-call" }); cards = [old]; show(); await ready();
    await screen.findByRole("region", { name: "研究查询确认" });
    const authoritative = { ...old, status: status === "unavailable" ? "pending_confirmation" as const : status,
      ...(["confirmed", "confirming"].includes(status) ? { jobId: "j-tab2", progressPhase: "searching" } : {}) };
    intercept = path => path === "/api/agent/tool-calls/old-call/reject" ? json({ detail: { code: status === "confirmed" ? "already_confirmed" : "state_conflict" } }, 409)
      : path === "/api/agent/tool-calls/old-call" ? status === "unavailable" ? json({ detail: { code: "internal_error" } }, 500) : json(authoritative) : undefined;
    fireEvent.change(screen.getByRole("textbox", { name: "研究问题" }), { target: { value: "替代草案的新问题" } });
    fireEvent.click(screen.getByRole("button", { name: "准备确认卡" })); await flush();
    expect(calls("/api/agent/tool-calls/old-call")).toHaveLength(1); expect(confirmations()).toHaveLength(0);
    if (status === "confirmed" || status === "confirming") {
      const progress = screen.getByRole("region", { name: "研究进度" });
      expect(within(progress).getByRole("heading", { name: old.query })).toBeTruthy();
      expect(within(progress).getByRole("status").textContent).toBe("搜索");
      expect(screen.getByRole("alert").textContent).toContain("原研究草案已确认执行，已保留原任务进度卡；请勿重复确认新草案以免二次扣费。");
      expect(screen.getByRole("alert").textContent).toContain("old-call");
      expect(screen.queryByRole("button", { name: "重试作废旧草案" })).toBeNull();
      // Refresh the retained old card to completion; its report link must use the original job.
      intercept = path => path === "/api/agent/tool-calls/old-call" ? json({ ...authoritative, status: "confirmed", progressPhase: "ready", reportReady: true }) : undefined;
      fireEvent.click(within(progress).getByRole("button", { name: "刷新研究状态" }));
      fireEvent.click(await screen.findByRole("button", { name: "打开报告" }));
      expect(screen.getByTestId("location").textContent).toContain("job=j-tab2");
    } else if (status === "rejected") {
      expect(screen.queryByRole("region", { name: "研究进度" })).toBeNull(); expect(screen.queryByRole("button", { name: "重试作废旧草案" })).toBeNull();
      expect(screen.getAllByRole("region", { name: "研究查询确认" })).toHaveLength(1);
    } else {
      expect(screen.getByRole("button", { name: "重试作废旧草案" })).toBeTruthy();
      expect(screen.getAllByRole("region", { name: "研究查询确认" })).toHaveLength(2);
    }
  });
  it("preserves Turn 2 hydrated v8 memory when Turn 1 pending v7 edit returns state_conflict", async () => {
    const edit = deferred<Response>(); let proposal!: WorkbenchMemoryProposalProps;
    memories = [memory("m1")];
    show(undefined, { renderMemoryProposal: props => { proposal = props; return <><AgentMemoryProposalCard {...props} /><span data-testid="live-memory-sources">{props.sourceRefs?.join(",")}</span></>; } });
    const first = await send();
    await emit(first, "memory.proposed", { proposalId: "m1", body: memories[0].body, memoryType: "hypothesis", sourceRefs: memories[0].sourceRefs });
    await waitFor(() => expect(proposal.version).toBe(7));
    intercept = (path, init) => path === "/api/agent/memories/m1" && init.method === "PATCH" ? edit.promise : undefined;
    fireEvent.click(screen.getByRole("button", { name: "修改后确认" }));
    fireEvent.change(screen.getByRole("textbox", { name: "修改记忆正文" }), { target: { value: "TURN_1_PENDING_EDIT" } });
    fireEvent.click(screen.getByRole("button", { name: "确认修改" })); await flush();
    expect(calls("/api/agent/memories/m1", "PATCH")).toHaveLength(1);
    expect(JSON.parse(String(calls("/api/agent/memories/m1", "PATCH")[0][1]?.body))).toEqual({ body: "TURN_1_PENDING_EDIT", version: 7, confirm: true });
    await emit(first, "turn.completed", { status: "completed", settlementState: "settled" });
    const live: AgentMemoryItem = { ...memory("m1"), version: 8, body: "TURN_2_COMMITTED_V8", sourceRefs: ["TURN_2_SOURCE_V8"], state: "committed", status: "confirmed" };
    memories = [live]; const second = await send("第二轮"); expect(second.turnId).not.toBe(first.turnId);
    await emit(second, "memory.updated", { memoryId: "m1", version: 8, operation: "confirmed" });
    await waitFor(() => expect(proposal).toMatchObject({ memoryId: "m1", version: 8, body: live.body, sourceRefs: live.sourceRefs, state: "committed", disabled: false }));
    const body = screen.getByText(live.body), sources = screen.getByTestId("live-memory-sources"), sourceRefs = proposal.sourceRefs,
      undo = screen.getByRole("button", { name: "一键撤销" });
    await act(async () => edit.resolve(json({ detail: { code: "state_conflict" } }, 409))); await flush();
    expect(proposal).toMatchObject({ memoryId: "m1", version: 8, body: live.body, sourceRefs: live.sourceRefs, state: "committed", disabled: false });
    expect(proposal.sourceRefs).toBe(sourceRefs); expect(proposal.onUndo).toBeDefined();
    expect(screen.getByText(live.body)).toBe(body); expect(screen.getByTestId("live-memory-sources")).toBe(sources);
    expect(sources.textContent).toBe("TURN_2_SOURCE_V8");
    expect(screen.getByRole("button", { name: "一键撤销" })).toBe(undo); expect((undo as HTMLButtonElement).disabled).toBe(false);
  });
  it.each([404, 410].flatMap(status => ["memory.proposed", "memory.updated"].map(event => ({ status, event }))))
    ("scrubs Turn 2 after Turn 1 undo returns $status, including pending $event hydration", async ({ status, event }) => {
      const undo = deferred<Response>(), hydration = deferred<Response>(); let proposal!: WorkbenchMemoryProposalProps;
      const stale = { ...memory("m-cross-turn"), state: "committed" as const, status: "confirmed" as const };
      memories = [stale]; details.s1.memoryMode = "auto_commit_with_undo";
      show(undefined, { renderMemoryProposal: props => { proposal = props; return <><AgentMemoryProposalCard {...props} /><span>{props.sourceRefs?.join(",")}</span></>; } });
      const first = await send(); await emit(first, "memory.updated", { memoryId: stale.memoryId, version: 7, operation: "created" });
      await screen.findByText(stale.body);
      intercept = path => path.endsWith("/m-cross-turn/undo") ? undo.promise : undefined;
      fireEvent.click(screen.getByRole("button", { name: "一键撤销" })); await flush();
      expect(calls("/api/agent/memories/m-cross-turn/undo", "POST")).toHaveLength(1);
      await emit(first, "turn.completed", { status: "completed", settlementState: "settled" });
      const second = await send("第二轮"); expect(second.turnId).not.toBe(first.turnId);
      intercept = path => path.startsWith("/api/agent/memories?") ? hydration.promise : undefined;
      const reads = calls("/api/agent/memories").length;
      if (event === "memory.proposed") await emit(second, "memory.proposed", { proposalId: stale.memoryId, body: stale.body, sourceRefs: stale.sourceRefs });
      else await emit(second, "memory.updated", { memoryId: stale.memoryId, version: 7, operation: "created" });
      expect(calls("/api/agent/memories")).toHaveLength(reads + 1);
      await act(async () => undo.resolve(json({ detail: { code: status === 410 ? "report_archived" : "not_found" } }, status))); await flush();
      expect(proposal).toMatchObject({ memoryId: stale.memoryId, body: "", sourceRefs: [], state: "retracted", disabled: true });
      await act(async () => hydration.resolve(json({ items: [{ ...stale, version: 99 }], limit: 100, offset: 0, hasMore: false }))); await flush();
      expect(proposal).toMatchObject({ body: "", sourceRefs: [], state: "retracted" });
      expect(screen.queryByText(stale.body)).toBeNull(); expect(screen.queryByText("private-source")).toBeNull();
      await emit(second, "memory.proposed", { proposalId: stale.memoryId, body: stale.body, sourceRefs: stale.sourceRefs });
      await emit(second, "memory.updated", { memoryId: stale.memoryId, version: 100, operation: "created" });
      expect(proposal).toMatchObject({ body: "", sourceRefs: [], state: "retracted" });
      expect(calls("/api/agent/memories")).toHaveLength(reads + 1);
    });
});

describe("independent card and memory response ordering", () => {
  it("keeps two concurrent research card reads instead of discarding a different call's response", async () => {
    show(); const channel = await send(); const first = deferred<Response>(), second = deferred<Response>();
    intercept = path => path === "/api/agent/tool-calls/call1" ? first.promise : path === "/api/agent/tool-calls/call2" ? second.promise : undefined;
    await emit(channel, "tool.called", { callId: "call1", tool: "research_query", status: "pending_confirmation" });
    await emit(channel, "tool.called", { callId: "call2", tool: "research_query", status: "pending_confirmation" });
    await act(async () => second.resolve(json(researchCard({ callId: "call2" }))));
    await act(async () => first.resolve(json(researchCard())));
    expect(screen.getAllByRole("region", { name: "研究查询确认" })).toHaveLength(2); expect(confirmations()).toHaveLength(0);
  });
  it("does not restore a retracted memory from a late older hydration result", async () => {
    memories = [memory("m1")]; show(); const channel = await send(); const hydration = deferred<Response>(), old = structuredClone(memories[0]);
    intercept = path => path.startsWith("/api/agent/memories?") ? hydration.promise : undefined;
    await emit(channel, "memory.proposed", { proposalId: "m1", body: old.body, memoryType: "hypothesis", sourceRefs: ["private-source"] });
    fireEvent.click(screen.getByRole("button", { name: "确认" })); await screen.findByText("已确认");
    fireEvent.click(screen.getByRole("button", { name: "一键撤销" })); await screen.findByText("已撤销并清除索引");
    await act(async () => hydration.resolve(json({ items: [old], limit: 100, offset: 0, hasMore: false })));
    expect(screen.getByText("已撤销并清除索引")).toBeTruthy(); expect(screen.queryByText(old.body)).toBeNull(); expect(screen.queryByRole("button", { name: "确认" })).toBeNull();
  });
});
