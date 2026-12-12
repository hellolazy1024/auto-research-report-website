// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import WorkbenchAgentWorkspace from "./WorkbenchAgentWorkspace";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WorkbenchApi, type Session } from "./workbench-api";
import { WorkbenchAgentApi } from "./workbench-agent-api";
import { WorkbenchAgentStreamClient } from "./workbench-agent-stream";
import { WorkbenchNotesApi } from "./workbench-notes-api";
import { WorkbenchMemoryApi } from "./workbench-memory-api";
import { createAgentAuthProvider, type AgentMemoryItem, type AgentSessionDetail, type AgentSSEEventType,
  type PrivateNoteItem, type PrivateNoteUpsertEvent, type ResearchCard } from "./workbench-agent-contracts";
import { DEFAULT_PROJECT_SETTINGS } from "./workbench-agent-state";
import { buildReportTargetPayload, buildSelectionSelectors, decodeReportSelectionAnchor } from "./WorkbenchReportSelection";
import { agentStyles as agentCss } from "./phase2c-live-server.mjs";
import { browserPrimitives, click, composer, mountWorkbench, NESTED_BLOCK, NESTED_SECTION, NESTED_TEXT,
  readyAgent, REPORT_FIXTURE, selectNestedText, settle } from "./phase2c-test-support";

// Only HTTP is simulated here. Every SDK, context provider and A/B/C component
// is the production implementation, including the untouched HTML reader.
const STAMP = "2026-12-02T00:00:00Z";
const DEADLINE = "2027-01-01T00:00:00Z";
const login = (v4 = true, owner = "owner-a", role: Session["member"]["role"] = "researcher"): Session => ({
  authenticated: true, csrf_token: "phase2c-fixture-csrf", expires_at: "2099-01-01T00:00:00Z",
  member: { user_id: owner, auth_provider: "local", github_id: null, github_login: null, username: owner,
    display_name: owner, is_admin: false, status: "active", daily_generation_limit: 10, active_job_limit: 2,
    ...(v4 ? { role, authz_version: 1 } : {}) },
});
const project = { id: "p1", name: "Phase 2C project", description: "", createdAt: STAMP, updatedAt: STAMP, reportCount: 2, activeJobCount: 0 };
const report = (id: string, number: number) => ({ id, reportId: id, studyId: "p1", number, query: `研究报告 ${number}`, days: 30,
  status: "complete", createdAt: STAMP, finishedAt: STAMP, userReadableUntil: DEADLINE, deleteState: "none",
  report: { html: `/api/research/studies/p1/jobs/${id}/report.html`, json: `/api/research/studies/p1/jobs/${id}/report.json` } });
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const denied = (status: number, code: string) => json({ detail: { code, message: "Access rejected" } }, status);
class Channel {
  seq = 0;
  body = "";
  messageId = "";
  controller!: ReadableStreamDefaultController<Uint8Array>;
  cancelled = vi.fn();
  response = new Response(new ReadableStream<Uint8Array>({ start: controller => { this.controller = controller; }, cancel: this.cancelled }), { headers: { "Content-Type": "text/event-stream" } });
  constructor(readonly turnId: string) {}
  emit(event: AgentSSEEventType, payload: unknown) {
    const seq = ++this.seq;
    // The completed answer is durable server history before the terminal frame.
    if (event === "message.delta") {
      const delta = payload as { messageId: string; text: string };
      this.body += delta.text; this.messageId = delta.messageId;
    }
    if (event === "turn.completed") {
      const detail = details[turnSessions[this.turnId]];
      if (detail && this.body && !detail.messages.some(message => message.turnId === this.turnId && message.role === "assistant")) {
        detail.messages.push({ messageId: this.messageId, turnId: this.turnId, sessionId: detail.sessionId,
          role: "assistant", body: this.body, sourceRefs: [], createdAt: STAMP });
      }
    }
    const bytes = new TextEncoder().encode(`id: ${this.turnId}:${seq}\nevent: ${event}\ndata: ${JSON.stringify({ v: 1, turnId: this.turnId, seq, at: STAMP, payload })}\n\n`);
    // Exercise the real decoder with byte boundaries inside Unicode strings.
    for (let start = 0; start < bytes.length; start += 7) this.controller.enqueue(bytes.slice(start, start + 7));
  }
}
let session: Session | undefined;
let details: Record<string, AgentSessionDetail>, memories: AgentMemoryItem[], notes: PrivateNoteItem[], cards: ResearchCard[];
let turnSessions: Record<string, string>;
let fetcher: ReturnType<typeof vi.fn<typeof fetch>>, channels: Channel[], archived: boolean;
let intercept: ((path: string, init: RequestInit) => Response | Promise<Response> | undefined) | undefined;
const memory = (memoryId = "m1", state: AgentMemoryItem["state"] = "committed"): AgentMemoryItem => ({ memoryId, sessionId: "s1", body: `PRIVATE_MEMORY_${memoryId}`,
  state, status: state === "committed" ? "confirmed" : state, version: 1, memoryType: "conclusion", sourceRefs: ["j1"],
  createdAt: STAMP, updatedAt: STAMP, deletedAt: null, consentVersion: null });
function calls(path: RegExp | string, method?: string) {
  return fetcher.mock.calls.filter(([input, init]) => {
    const pathname = new URL(String(input), "http://fixture.test").pathname;
    return (typeof path === "string" ? pathname === path : path.test(pathname)) && (!method || (init?.method ?? "GET") === method);
  });
}
const turnPosts = () => calls(/\/sessions\/[^/]+\/turns$/, "POST");
async function emit(channel: Channel, event: AgentSSEEventType, payload: unknown) { await act(async () => channel.emit(event, payload)); await settle(); }
async function structured() { await screen.findByRole("article", { name: "结构化报告" });  await screen.findByRole("article", { name: "结构化报告" }); }
async function send(text = "PRIVATE_AGENT_QUESTION") {
  fireEvent.change(composer(), { target: { value: text } }); await click("发送");
  await waitFor(() => expect(channels.length).toBeGreaterThan(0)); return channels.at(-1)!;
}
function mountAvailabilityWorkbench() {
  const api = new WorkbenchApi(); api.adoptSession(session!);
  let setAvailable!: (value: boolean) => void;
  function AvailabilityHarness() {
    const [available, change] = useState(true); setAvailable = change;
    const location = useLocation(), navigate = useNavigate();
    return <WorkbenchAgentWorkspace api={api} session={session!} available={available} researchSearch={location.search}
      onNavigate={navigate} onArchives={() => {}} deletedReports={new Set()} onReportDeleted={() => {}} />;
  }
  render(<MemoryRouter initialEntries={["/research?project=p1&session=s1&job=j1"]}><AvailabilityHarness /></MemoryRouter>);
  return (available: boolean) => setAvailable(available);
}
beforeEach(async () => {
  const bufferModule = "node:buffer";
  const { Blob: FetchBlob } = await import(/* @vite-ignore */ bufferModule);
  vi.stubGlobal("Blob", FetchBlob);
  browserPrimitives(); vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date(STAMP));
  session = login(); archived = false; channels = []; notes = []; memories = [memory()]; cards = []; turnSessions = {}; intercept = undefined;
  details = Object.fromEntries(["s1", "solo"].map(id => [id, { sessionId: id, studyId: id === "solo" ? null : "p1", title: id === "solo" ? "独立对话" : "集成对话",
    memoryMode: "confirm_first", consentVersion: null, createdAt: STAMP, messages: [] }]));
  fetcher = vi.fn(async (input, init = {}) => {
    const url = new URL(String(input), "http://fixture.test"), path = url.pathname, method = init.method ?? "GET";
    const overridden = intercept?.(path, init); if (overridden !== undefined) return overridden;
    const body = init.body ? JSON.parse(String(init.body)) : {};
    if (path === "/api/session") return session ? json(session) : denied(401, "authentication_required");
    if (path === "/api/session/logout") { session = undefined; return json({ ok: true }); }
    if (path === "/api/research/usage") return json({ accepted: 0, charged: 0, active: 0, dailyGenerationLimit: 10, activeJobLimit: 2 });
    const reports = [report("j1", 1), report("j2", 2)].map(row => archived ? { ...row, reportArchived: true } : row);
    if (path === "/api/research/studies") return json({ studies: [project], offset: 0, limit: 20, total: 1 });
    if (path === "/api/research/studies/p1") return json(project);
    if (path === "/api/research/studies/p1/jobs") return json({ jobs: reports, offset: 0, limit: 20, total: 2 });
    if (path === "/api/research/conversations") return json({ conversations: [], offset: 0, limit: 20, total: 0 });
    if (path === "/api/research/conversations/c1") return json({ ...project, id: "c1", storageStudyId: "p1", projectId: "p1", requestCount: 2, legacy: false });
    if (path === "/api/research/conversations/c1/jobs") return json({ jobs: reports, offset: 0, limit: 20, total: 2 });
    if (path === "/api/research/reports") return json({ reports, next_cursor: null });
    if (path === "/api/research/archives") return json({ reports: [], next_cursor: null });
    if (/\/report\.(html|json)$/.test(path)) return new Response(path.endsWith(".html") ? "<h1>PRIVATE_SANDBOX_HTML</h1>" : JSON.stringify(REPORT_FIXTURE), { headers: { "Content-Type": path.endsWith(".html") ? "text/html" : "application/json" } });
    if (/\/(jobs|reports)\/j[12]$/.test(path)) return json(reports.find(row => path.endsWith(row.id)));
    if (path === "/api/agent/usage") return json({
      track1: { timezone: "Asia/Shanghai", charged: cards.filter(card => card.status === "confirmed").length, active: 0, dailyGenerationLimit: 10, activeJobLimit: 2 },
      track2: { timezone: "UTC", currency: "USD", configured: true, state: "ready", limits: { turns: 50, tokens: 100000, costNusd: 10000000000 }, used: {}, remaining: {} },
    });
    if (path === "/api/agent/projects/p1/settings") return json({ ...DEFAULT_PROJECT_SETTINGS, ...body });
    if (path === "/api/agent/sessions") {
      if (method === "POST") { const item: AgentSessionDetail = { sessionId: "new-session", title: "新对话", studyId: body.studyId ?? null, memoryMode: "confirm_first", createdAt: STAMP, messages: [] }; details[item.sessionId] = item; return json(item, 201); }
      return json({ sessions: Object.values(details).map(({ messages: _messages, ...item }) => item), hasMore: false });
    }
    let match = /^\/api\/agent\/sessions\/([^/]+)\/memory-mode$/.exec(path);
    if (match) { const result = { sessionId: match[1], memoryMode: body.memoryMode, consentVersion: body.consentVersion ?? null }; details[match[1]] = { ...details[match[1]], ...result }; return json(result); }
    match = /^\/api\/agent\/sessions\/([^/]+)\/turns$/.exec(path);
    if (match) {
      const turnId = `t${turnPosts().length}`; turnSessions[turnId] = match[1];
      details[match[1]].messages.push({ messageId: `${turnId}:user`, turnId, sessionId: match[1], role: "user", body: body.message, sourceRefs: [], createdAt: STAMP, references: body.references });
      return json({ turnId, sessionId: match[1], state: "running", eventsUrl: `/api/agent/turns/${turnId}/events` }, 201);
    }
    match = /^\/api\/agent\/turns\/([^/]+)\/events$/.exec(path);
    if (match) { const channel = new Channel(match[1]); channels.push(channel); return channel.response; }
    match = /^\/api\/agent\/sessions\/([^/]+)\/research-cards$/.exec(path);
    if (match) return json({ sessionId: match[1], cards: cards.filter(card => card.sessionId === match![1]) });
    match = /^\/api\/agent\/sessions\/([^/]+)\/research-drafts$/.exec(path);
    if (match) {
      const card: ResearchCard = { callId: "call1", sessionId: match[1], turnId: "t1", toolName: "research_query", createdAt: 1796169600,
        projectId: body.projectId, query: body.query, days: body.days, draft: body, status: "pending_confirmation", draftVersion: 1, authzVersion: 1,
        argumentsDigest: "digest", confirmationExpiresAt: 4070908800, confirmationHash: "confirm", researchIdempotencyKey: "track1-key",
        quota: { dailyGenerationLimit: 10, charged: 0, remainingDaily: 10, active: 0, activeJobLimit: 2, remainingActive: 2, day: "2026-12-02", timezone: "Asia/Shanghai", resetsAt: DEADLINE } };
      cards.push(card); return json(card, 201);
    }
    match = /^\/api\/agent\/tool-calls\/([^/]+)(\/confirm)?$/.exec(path);
    if (match) { const card = cards.find(row => row.callId === match![1])!; if (match[2]) Object.assign(card, { status: "confirmed", jobId: "j2", progressPhase: "searching" }); return json(card); }
    match = /^\/api\/agent\/sessions\/([^/]+)$/.exec(path);
    if (match) return json(details[match[1]]);
    if (path === "/api/agent/memories") return json({ items: memories, limit: 100, offset: 0, hasMore: false });
    match = /^\/api\/agent\/memories\/([^/]+)(\/(confirm|reject|undo))?$/.exec(path);
    if (match) {
      const old = memories.find(item => item.memoryId === match![1])!;
      const retract = method === "DELETE" || ["undo", "reject"].includes(match[3]);
      const state = retract ? "retracted" : method === "PATCH" && !body.confirm ? old.state : "committed";
      const next: AgentMemoryItem = { ...old, ...body, state, status: state === "committed" ? "confirmed" : state, version: old.version + 1,
        body: retract ? "" : body.body ?? old.body, sourceRefs: retract ? [] : old.sourceRefs, deletedAt: retract ? STAMP : null };
      memories = memories.map(item => item.memoryId === next.memoryId ? next : item); return json(next);
    }
    if (path === "/api/notes/v1/items") return json({ items: notes, hasMore: false, nextCursor: null });
    match = /^\/api\/notes\/v1\/items\/([^/]+)$/.exec(path);
    if (match) {
      if (method === "PUT") { const event = body as PrivateNoteUpsertEvent; notes = [{ ...event, noteId: event.externalNoteId, indexState: "indexed" }]; return json({ requestId: "request1", externalNoteId: event.externalNoteId, sourceApp: event.sourceApp, version: event.version, status: "applied", noteId: event.externalNoteId, indexState: "indexed" }); }
      if (method === "DELETE") { notes = []; return json({ requestId: "delete1", externalNoteId: match[1], sourceApp: "workbench-web", version: 2, status: "deleted", indexState: "deleted" }); }
      return json(notes[0]);
    }
    throw new Error(`Unhandled compatibility request: ${method} ${path}`);
  });
  vi.stubGlobal("fetch", fetcher);
});
afterEach(() => {
  try {
    expect(Object.keys(localStorage).every(key => ["sage-research-workspace-width", "sage-research-agent-reader-width"].includes(key))).toBe(true);
    for (const value of Object.values(localStorage)) expect(value).toMatch(/^\d+$/);
    expect(sessionStorage.length).toBe(0);
  } finally {
    cleanup(); window.getSelection()?.removeAllRanges(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); localStorage.clear(); sessionStorage.clear();
  }
});

describe("Phase 2C real A/B/C compatibility", () => {
  it("keeps the v3 PR #111 workspace and switches to real v4 panes on login rotation", async () => {
    session = login(false); const app = mountWorkbench("/research");
    await screen.findByRole("form", { name: "报告请求" }); expect(document.querySelector(".wb-agent-workspace")).toBeNull(); expect(calls("/api/agent/sessions")).toHaveLength(0);
    session = login(); act(() => app.state().acceptSession(session!)); await readyAgent();
    for (const cls of [".wb-agent-sidebar", ".wb-agent-main", ".wb-agent-reader"]) expect(document.querySelector(cls)).toBeTruthy();
    await click("我的记忆"); const drawer = await screen.findByRole("dialog", { name: "我的记忆" });
    expect(await within(drawer).findByRole("article", { name: "个人私有记忆" })).toBeTruthy();
  });
  it.each(["?study=p1&job=j1", "?conversation=c1&job=j1", "?project=p1&session=s1&job=j1&tab=outline&section=%2Fsections%2F0%2Fsubsections%2F0"])("opens %s with sandboxed HTML and zero JSON", async query => {
    mountWorkbench("/research" + query); const iframe = await screen.findByRole("article", { name: "结构化报告" }); await settle();
    expect(iframe.tagName).toBe("ARTICLE"); expect(iframe.querySelector("[data-report-pointer]")).not.toBeNull();
    expect(calls(/\/report\.json$/)).toHaveLength(1); expect(calls(/\/report\.html$/)).toHaveLength(0);
    // This specifically verifies the Blob-instance compatibility fix, with jsdom Blob unchanged.
    expect(typeof Blob.prototype.text).toBe("function");
  });
  it("opens overview deep links and switches away from a loaded outline without fetching the next JSON", async () => {
    mountWorkbench("/research?view=reports"); const overview = await screen.findByRole("region", { name: "本人报告总览" });
    fireEvent.click((await within(overview).findAllByRole("button", { name: /研究报告 1/ }))[0]); await structured();
    await click("要点", "tab"); expect(await screen.findAllByText("嵌套证据")).toBeTruthy();
    const before = calls(/\/report\.json$/).length;
    fireEvent.click(within(overview).getByRole("button", { name: /研究报告 2/ }));
    await screen.findByRole("article", { name: "结构化报告" }); await settle();
    expect(calls(/\/j2\/report\.html$/)).toHaveLength(0); expect(calls(/\/report\.json$/)).toHaveLength(before + 1);
    expect(calls(/\/j2\/report\.json$/)).toHaveLength(1);
  });
  it("joins DOM selection, private notes, nested references, SSE, proposals and the real memory drawer", async () => {
    mountWorkbench("/research?project=p1&session=s1&job=j1"); await readyAgent(); await structured();
    expect(calls(/\/report\.json$/)).toHaveLength(1);
    const exact = selectNestedText(); expect(exact).toBe("📝乙🚀𠀀"); await click("记笔记");
    fireEvent.change(await screen.findByRole("textbox", { name: "自写笔记正文" }), { target: { value: "PRIVATE_AUTHORED_NOTE" } }); await click("保存笔记");
    await screen.findByText("PRIVATE_AUTHORED_NOTE"); const put = calls(/\/api\/notes\/v1\/items\//, "PUT")[0];
    const event = JSON.parse(String(put[1]?.body)) as PrivateNoteUpsertEvent;
    expect(event).toMatchObject({ visibility: "private", highlightText: exact, noteMarkdown: "PRIVATE_AUTHORED_NOTE", target: { reportId: "j1", reportVersion: "1", sectionId: "/sections/0" } });
    expect(decodeReportSelectionAnchor(event.target.anchor!)?.blockPointer).toBe(NESTED_BLOCK);
    expect(decodeReportSelectionAnchor(event.target.anchor!)?.position).toEqual({ type: "TextPositionSelector", start: 1, end: 5 });
    const anchorParams = new URLSearchParams(event.target.anchor!.split("?")[1]);
    expect(anchorParams.has("pre")).toBe(false); expect(anchorParams.has("suf")).toBe(false);
    expect([...anchorParams.keys()]).toEqual(["ptr", "s", "e"]);
    for (const excerpt of [exact, NESTED_TEXT, ...NESTED_TEXT.split(exact)]) expect(decodeURIComponent(event.target.anchor!)).not.toContain(excerpt);
    expect(new Headers(put[1]?.headers).get("Idempotency-Key")).toMatch(/^[\w-]+$/);
    await click("正文", "tab");
    expect(await screen.findByRole("button", { name: /打开高亮笔记/ })).toBeTruthy(); expect(calls(/\/report\.json$/)).toHaveLength(1);
    const section = document.querySelector<HTMLElement>(`[data-report-section-anchor="${NESTED_SECTION}"]`)!;
    fireEvent.click(within(section).getByRole("button", { name: "就这节提问" })); await settle();
    expect(turnPosts()).toHaveLength(0); expect(composer().value).toContain("嵌套证据"); expect(document.querySelector('[data-kind="section"]')).toBeTruthy();
    await click("发送"); await waitFor(() => expect(channels).toHaveLength(1));
    const sent = JSON.parse(String(turnPosts()[0][1]?.body));
    expect(sent.references).toEqual([expect.objectContaining({ kind: "section", reportId: "j1", reportVersion: "1", jsonPointer: NESTED_SECTION })]);
    const channel = channels[0];
    await emit(channel, "thinking.delta", { phase: "retrieving", status: "in_progress" }); expect(screen.getByText("检索知识来源…")).toBeTruthy();
    await emit(channel, "tool.called", { callId: "retrieve1", tool: "kb_decision_search", status: "started" });
    await emit(channel, "tool.result", { callId: "retrieve1", status: "completed", result: { hits: [{ resourceId: "node1", sourcePath: NESTED_SECTION, text: NESTED_TEXT, title: "嵌套证据", score: 0.9, scoreKind: "retrieval_relevance", modelId: "offline", level: 2 }] } });
    expect(screen.getByText("检索相关性：0.900")).toBeTruthy();
    await emit(channel, "message.delta", { messageId: "assistant1", text: "PRIVATE_ASSISTANT_ANSWER📝" });
    await emit(channel, "memory.proposed", { proposalId: "m1", body: memories[0].body, memoryType: "conclusion", sourceRefs: ["j1"] });
    await emit(channel, "turn.completed", { status: "completed", settlementState: "settled" });
    expect(screen.getByText("PRIVATE_ASSISTANT_ANSWER📝")).toBeTruthy();
    expect(calls("/api/agent/sessions/s1").length).toBeGreaterThanOrEqual(2);
    expect(details.s1.messages.find(message => message.role === "assistant")?.body).toBe("PRIVATE_ASSISTANT_ANSWER📝");
    expect(screen.queryByRole("article", { name: "长期记忆提议" })).toBeNull();
    await click("我的记忆");
    const drawer = await screen.findByRole("dialog", { name: "我的记忆" }); await within(drawer).findByText("PRIVATE_MEMORY_m1");
    fireEvent.click(within(drawer).getByRole("button", { name: "编辑正文" }));
    fireEvent.change(within(drawer).getByRole("textbox", { name: "记忆正文" }), { target: { value: "PRIVATE_HYPOTHESIS" } });
    fireEvent.click(within(drawer).getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(calls("/api/agent/memories/m1", "PATCH")).toHaveLength(1));
    expect(JSON.parse(String(calls("/api/agent/memories/m1", "PATCH")[0][1]?.body))).toEqual({ body: "PRIVATE_HYPOTHESIS", version: 1 });
    await within(drawer).findByText("PRIVATE_HYPOTHESIS");
    expect(within(drawer).queryByRole("region", { name: "会话记忆写入模式" })).toBeNull(); expect(calls(/\/memory-mode$/, "PATCH")).toHaveLength(0);
    fireEvent.click(within(drawer).getByRole("button", { name: "删除" })); fireEvent.click(within(drawer).getByRole("button", { name: "确认删除" }));
    await waitFor(() => expect(within(drawer).queryByText("PRIVATE_HYPOTHESIS")).toBeNull());
    expect(calls("/api/agent/memories/m1", "DELETE")).toHaveLength(1); expect(globalThis.EventSource).not.toHaveBeenCalled();
  });
  it("reviews standalone deep research once before creating a report", async () => {
    mountWorkbench("/research?session=solo"); await readyAgent();
    fireEvent.change(composer(), { target: { value: "验证嵌套研究假设" } });
    await click("选择技能与引用"); fireEvent.click(screen.getByRole("option", { name: "@深度研究" })); await click("发送");
    const confirmation = screen.getByRole("region", { name: "深度研究确认" });
    expect((within(confirmation).getByRole("button", { name: "开始研究" }) as HTMLButtonElement).disabled).toBe(true);
    expect(turnPosts()).toHaveLength(0); expect(calls(/\/research-drafts$/, "POST")).toHaveLength(0);
    fireEvent.change(within(confirmation).getByRole("combobox", { name: "目标项目" }), { target: { value: "p1" } });
    await click("开始研究");
    const progress = await screen.findByRole("region", { name: "研究进度" }); expect(within(progress).getByRole("status").textContent).toBe("搜索");
    expect(calls(/\/research-drafts$/, "POST")).toHaveLength(1); expect(calls(/\/tool-calls\/call1\/confirm$/, "POST")).toHaveLength(1);
    Object.assign(cards[0], { progressPhase: "ready", reportReady: true }); fireEvent.click(within(progress).getByRole("button", { name: "刷新研究状态" })); await settle();
    fireEvent.click(within(progress).getByRole("button", { name: "打开报告" })); await structured(); expect(calls(/\/j2\/report\.json$/)).toHaveLength(1);
  });
  it("explains unsupported nested section research without creating an unbound confirmation", async () => {
    mountWorkbench("/research?project=p1&session=s1&job=j1"); await readyAgent(); await structured();
    const section = document.querySelector<HTMLElement>(`[data-report-section-anchor="${NESTED_SECTION}"]`)!;
    fireEvent.click(within(section).getByRole("button", { name: "基于此节再做深度研究" })); await settle();
    expect((within(section).getByRole("button", { name: "基于此节再做深度研究" }) as HTMLButtonElement).disabled).toBe(true);
    expect(within(section).getByText(/暂不支持携带报告章节来源/)).toBeTruthy();
    expect(screen.queryByRole("region", { name: "深度研究确认" })).toBeNull();
    expect(turnPosts()).toHaveLength(0); expect(calls(/\/research-drafts$/, "POST")).toHaveLength(0); expect(calls(/\/confirm$/, "POST")).toHaveLength(0);
  });
  it("retains authored notes after 30-day archival and preserves Viewer-only cleanup actions", async () => {
    const event: PrivateNoteUpsertEvent = { externalNoteId: "n1", sourceApp: "workbench-web", version: 1, operation: "upsert", visibility: "private",
      target: buildReportTargetPayload({ reportId: "j1", reportVersion: "1", sectionId: NESTED_SECTION, blockPointer: NESTED_BLOCK, selectors: buildSelectionSelectors(NESTED_TEXT, 1, 8) }), highlightText: "PRIVATE_EXPIRED_EXCERPT", noteMarkdown: "PRIVATE_AUTHORED_NOTE", color: "yellow", tags: [], createdAt: STAMP, updatedAt: STAMP };
    notes = [{ ...event, noteId: "n1", indexState: "indexed" }]; archived = true; session = login(true, "viewer-v", "viewer");
    memories = [memory("pending"), memory("undo", "committed"), memory("delete", "committed")]; details.s1.memoryMode = "auto_commit_with_undo";
    mountWorkbench("/research?project=p1&session=s1&job=j1&tab=notes"); await screen.findByText("PRIVATE_AUTHORED_NOTE");
    expect(document.body.textContent).not.toContain("PRIVATE_EXPIRED_EXCERPT"); expect(screen.queryByRole("button", { name: "新建笔记" })).toBeNull();
    const note = screen.getByRole("article", { name: "私有笔记" }); expect(within(note).queryByRole("button", { name: "编辑" })).toBeNull();
    fireEvent.click(within(note).getByRole("button", { name: "删除" })); fireEvent.click(within(note).getByRole("button", { name: "确认删除" })); await settle(); expect(calls(/\/items\/n1$/, "DELETE")).toHaveLength(1);
    await click("我的记忆"); const drawer = await screen.findByRole("dialog", { name: "我的记忆" }); await within(drawer).findByText("PRIVATE_MEMORY_pending");
    expect(within(drawer).queryByRole("button", { name: "确认" })).toBeNull(); expect(within(drawer).queryByRole("button", { name: "编辑正文" })).toBeNull();
    for (const id of ["pending", "undo", "delete"]) {
      const row = within(drawer).getByText(`PRIVATE_MEMORY_${id}`).closest("article")!;
      fireEvent.click(within(row).getByRole("button", { name: "删除" })); fireEvent.click(within(drawer).getByRole("button", { name: "确认删除" })); await settle();
    }
    expect(calls(/\/memories\/pending$/, "DELETE")).toHaveLength(1); expect(calls(/\/memories\/undo$/, "DELETE")).toHaveLength(1); expect(calls(/\/memories\/delete$/, "DELETE")).toHaveLength(1);
    expect(within(drawer).queryByRole("button", { name: /切换为自动写入/ })).toBeNull();
  });
  it.each([760, 761, 1150, 1151])("keeps mounted panes and CSS breakpoint rules at %ipx, with independent keyboard resizing and numeric-only storage", async width => {
    vi.stubGlobal("innerWidth", width); mountWorkbench("/research?project=p1&session=s1&job=j1"); await readyAgent(); await screen.findByRole("article", { name: "结构化报告" });
    expect(agentCss).toContain("@media (max-width: 760px)"); expect(agentCss).toContain("@media (min-width: 761px) and (max-width: 1150px)"); expect(agentCss).toContain("@media (max-width: 1150px)");
    const style = document.createElement("style"); style.textContent = agentCss; document.head.append(style);
    const media = [...(style.sheet?.cssRules ?? [])].filter((rule): rule is CSSMediaRule => "media" in rule);
    const matches = (rule: CSSMediaRule) => [...rule.conditionText.matchAll(/(min|max)-width:\s*(\d+)px/g)].every(([, bound, pixels]) => bound === "min" ? width >= Number(pixels) : width <= Number(pixels));
    const active = media.filter(rule => /(?:760|761|1150)px/.test(rule.conditionText) && matches(rule));
    expect(active.length).toBe(width === 1151 ? 0 : 2);
    if (width <= 760) expect(active.some(rule => rule.cssText.includes('[data-mobile-pane="reader"]'))).toBe(true);
    if (width >= 761 && width <= 1150) expect(active.some(rule => rule.conditionText.includes("min-width: 761px"))).toBe(true);
    style.remove();
    expect(document.querySelectorAll(".wb-agent-sidebar, .wb-agent-main, .wb-agent-reader")).toHaveLength(3);
    const left = screen.getByRole("separator", { name: "调整左侧栏宽度" }), right = screen.getByRole("separator", { name: "调整右侧报告栏宽度" });
    fireEvent.keyDown(left, { key: "ArrowRight" }); expect(left.getAttribute("aria-valuenow")).toBe("268"); expect(right.getAttribute("aria-valuenow")).toBe("42");
    fireEvent.keyDown(left, { key: "ArrowLeft", shiftKey: true }); expect(left.getAttribute("aria-valuenow")).toBe("244");
    fireEvent.keyDown(right, { key: "ArrowLeft" }); expect(right.getAttribute("aria-valuenow")).toBe("44");
    fireEvent.keyDown(right, { key: "ArrowRight", shiftKey: true }); expect(right.getAttribute("aria-valuenow")).toBe("39");
    for (const [key, leftValue, rightValue] of [["Home", "184", "30"], ["End", "360", "62"]]) { fireEvent.keyDown(left, { key }); fireEvent.keyDown(right, { key }); expect(left.getAttribute("aria-valuenow")).toBe(leftValue); expect(right.getAttribute("aria-valuenow")).toBe(rightValue); }
    fireEvent.change(composer(), { target: { value: "PRIVATE_DRAFT_NEVER_STORE" } });
    expect(Object.keys(localStorage).sort()).toEqual(["sage-research-agent-reader-width", "sage-research-workspace-width"]);
    for (const value of Object.values(localStorage)) expect(value).toMatch(/^\d+$/); expect(sessionStorage.length).toBe(0);
  });
  it.each(["logout", "user-switch", "401-authz-stale", "403"])("synchronously revokes SSE, in-flight reads, drafts and all panes on %s", async cause => {
    const selected = buildSelectionSelectors(NESTED_TEXT, 1, 8);
    notes = [{ externalNoteId: "auth-note", noteId: "auth-note", sourceApp: "workbench-web", operation: "upsert", visibility: "private", version: 1,
      target: buildReportTargetPayload({ reportId: "j1", reportVersion: "1", sectionId: "/sections/0", blockPointer: NESTED_BLOCK, selectors: selected }),
      highlightText: "📝乙🚀𠀀", noteMarkdown: "PRIVATE_AUTH_NOTE", color: "yellow", tags: [], createdAt: STAMP, updatedAt: STAMP, indexState: "indexed" }];
    const app = mountWorkbench("/research?project=p1&session=s1&job=j1"); await readyAgent(); await structured();
    expect(await screen.findByRole("button", { name: /打开高亮笔记/ })).toBeTruthy();
    const channel = await send(); await emit(channel, "message.delta", { messageId: "a1", text: "PRIVATE_LIVE_ANSWER" }); await emit(channel, "memory.proposed", { proposalId: "m1", body: "PRIVATE_MEMORY_m1" });
    fireEvent.change(composer(), { target: { value: "PRIVATE_UNSENT_DRAFT" } });
    let pendingSignal: AbortSignal | null | undefined;
    intercept = (path, init) => path === "/api/agent/memories" ? new Promise<Response>((_resolve, reject) => { pendingSignal = init.signal; init.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true }); }) : undefined;
    await click("我的记忆"); await waitFor(() => expect(pendingSignal).toBeTruthy());
    const signal = calls(/\/events$/)[0][1]?.signal;
    if (cause === "logout") { let done!: Promise<void>; act(() => { done = app.state().logout(false); }); expect(signal?.aborted).toBe(true); expect(pendingSignal?.aborted).toBe(true); await act(async () => done); }
    else if (cause === "user-switch") { intercept = path => /^\/api\/(research|agent)\//.test(path) ? denied(404, "not_found") : undefined; session = login(true, "owner-b"); act(() => app.state().acceptSession(session!)); expect(signal?.aborted).toBe(true); expect(pendingSignal?.aborted).toBe(true); }
    else {
      const status = cause === "403" ? 403 : 401;
      intercept = path => path === "/api/agent/usage" ? denied(status, status === 401 ? "authz_stale" : "forbidden") : undefined;
      // Settlement still refreshes usage while its display is hidden.
      await emit(channel, "turn.completed", { status: "completed", settlementState: "settled" });
      await waitFor(() => expect(signal?.aborted).toBe(true)); expect(pendingSignal?.aborted).toBe(true);
    }
    await settle(); expect(channel.cancelled).toHaveBeenCalled();
    for (const value of ["PRIVATE_LIVE_ANSWER", "PRIVATE_UNSENT_DRAFT", "PRIVATE_MEMORY_m1", "PRIVATE_AUTH_NOTE", NESTED_TEXT]) expect(document.body.textContent).not.toContain(value);
    expect(document.querySelector(".wb-memory-panel")).toBeNull(); expect(document.querySelector(".wb-structured-report")).toBeNull();
  });
  it("aborts a pending real memory mutation when unavailable and restores usable controls on reconnect", async () => {
    const setAvailable = mountAvailabilityWorkbench();
    await readyAgent(); await click("我的记忆");
    const drawer = await screen.findByRole("dialog", { name: "我的记忆" }); await within(drawer).findByText("PRIVATE_MEMORY_m1");
    let signal: AbortSignal | null | undefined;
    intercept = (path, init) => path === "/api/agent/memories/m1" && init.method === "PATCH" ? new Promise<Response>((_resolve, reject) => {
      signal = init.signal; signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
    }) : undefined;
    fireEvent.click(within(drawer).getByRole("button", { name: "编辑正文" })); fireEvent.click(within(drawer).getByRole("button", { name: "保存修改" })); await waitFor(() => expect(signal).toBeTruthy());
    act(() => setAvailable(false)); expect(signal?.aborted).toBe(true);
    expect((within(drawer).getByRole("button", { name: "刷新记忆" }) as HTMLButtonElement).disabled).toBe(true);
    const before = calls("/api/agent/memories").length; await settle(); expect(calls("/api/agent/memories")).toHaveLength(before);
    intercept = undefined; act(() => setAvailable(true)); await within(drawer).findByText("PRIVATE_MEMORY_m1");
    const confirm = within(drawer).getByRole("button", { name: "编辑正文" }) as HTMLButtonElement; expect(confirm.disabled).toBe(false);
    fireEvent.click(confirm); fireEvent.click(within(drawer).getByRole("button", { name: "保存修改" })); await within(drawer).findByRole("button", { name: "删除" });
    expect(calls("/api/agent/memories/m1", "PATCH")).toHaveLength(2);
  });
  it.each([
    { reason: "404 not_found", action: "保存修改", status: 404, code: "not_found", committed: true },
    { reason: "409 state_conflict", action: "保存修改", status: 409, code: "state_conflict", committed: true },
    { reason: "410 report_archived", action: "保存修改", status: 410, code: "report_archived", committed: true },
    { reason: "410 source_deleted", action: "保存修改", status: 410, code: "source_deleted", committed: true },
    { reason: "rejection tombstone", action: "拒绝", status: 200, code: "", committed: true },
    { reason: "undo tombstone", action: "一键撤销", status: 200, code: "", committed: true },
    { reason: "deletion tombstone", action: "删除", status: 200, code: "", committed: true },
    { reason: "version watermark", action: "刷新记忆", status: 200, code: "", committed: true },
  ])("preserves $reason across availability toggles and a delayed stale list", async ({ action, status, code, committed }) => {
    const stale: AgentMemoryItem = { ...memory("quarantined", committed ? "committed" : "proposed"), version: 7, sourceRefs: ["PRIVATE_QUARANTINED_SOURCE"] };
    const healthy = memory("healthy");
    memories = [{ ...stale, version: action === "刷新记忆" ? 8 : stale.version }, healthy];
    const setAvailable = mountAvailabilityWorkbench();
    await readyAgent(); await click("我的记忆");
    const drawer = await screen.findByRole("dialog", { name: "我的记忆" }); await within(drawer).findByText(stale.body);
    intercept = (path, init) => path === "/api/agent/memories" ? json({ items: [stale, healthy], limit: 100, offset: 0, hasMore: false })
      : path.startsWith("/api/agent/memories/quarantined") && init.method !== "GET" && status !== 200 ? denied(status, code) : undefined;
    const target = action === "刷新记忆" ? drawer : within(drawer).getByText(stale.body).closest("article")!;
    if (action === "保存修改") fireEvent.click(within(target).getByRole("button", { name: "编辑正文" }));
    fireEvent.click(within(target).getByRole("button", { name: ["拒绝", "一键撤销"].includes(action) ? "删除" : action })); if (["拒绝", "一键撤销", "删除"].includes(action)) fireEvent.click(within(drawer).getByRole("button", { name: "确认删除" }));
    await waitFor(() => {
      expect(within(drawer).queryByText(stale.body)).toBeNull();
      expect((within(drawer).getByRole("button", { name: "刷新记忆" }) as HTMLButtonElement).disabled).toBe(false);
    });
    expect(within(drawer).getAllByRole("article", { name: "个人私有记忆" })).toHaveLength(1);
    let resolveStaleList!: (response: Response) => void;
    const staleList = new Promise<Response>(resolve => { resolveStaleList = resolve; });
    intercept = path => path === "/api/agent/memories" ? staleList : undefined;
    const before = calls("/api/agent/memories", "GET").length;
    act(() => setAvailable(false)); await settle();
    expect((within(drawer).getByRole("button", { name: "刷新记忆" }) as HTMLButtonElement).disabled).toBe(true);
    expect(calls("/api/agent/memories", "GET")).toHaveLength(before);
    act(() => setAvailable(true));
    await waitFor(() => expect(calls("/api/agent/memories", "GET")).toHaveLength(before + 1));
    expect(drawer.textContent).not.toContain(stale.body);
    await act(async () => resolveStaleList(json({ items: [stale, healthy], limit: 100, offset: 0, hasMore: false })));
    await within(drawer).findByText(healthy.body);
    expect(drawer.textContent).not.toContain(stale.body); expect(drawer.textContent).not.toContain("PRIVATE_QUARANTINED_SOURCE");
    const rows = within(drawer).getAllByRole("article", { name: "个人私有记忆" });
    expect(rows).toHaveLength(1); expect(rows[0].textContent).toContain(healthy.body);
    expect(within(drawer).getAllByRole("button", { name: "编辑正文" })).toHaveLength(1);
    expect((within(drawer).getByRole("button", { name: "编辑正文" }) as HTMLButtonElement).disabled).toBe(false);
  });
  it("uses independent real Notes/Memory/Agent SDKs and abortable stream clients with the same auth provider", async () => {
    const api = new WorkbenchApi(); api.adoptSession(session!); const auth = createAgentAuthProvider(api);
    const agent = new WorkbenchAgentApi(auth), notesApi = new WorkbenchNotesApi(auth), memoryApi = new WorkbenchMemoryApi(auth), stream = new WorkbenchAgentStreamClient(auth);
    expect((await agent.getSession("s1")).sessionId).toBe("s1"); expect((await notesApi.listItems({ projectId: "p1" })).items).toEqual([]);
    expect((await memoryApi.listMemories()).items[0].memoryId).toBe("m1");
    const turn = await agent.createTurn("s1", { message: "Explicit SDK turn" }, { idempotencyKey: "compat-sdk-key" });
    const handle = stream.streamTurn(turn.turnId); await waitFor(() => expect(channels).toHaveLength(1));
    await emit(channels[0], "turn.completed", { status: "completed", settlementState: "settled" }); expect((await handle.done).state).toBe("completed");
    stream.clear(); agent.clear(); notesApi.clear(); memoryApi.clear(); api.clear();
  });
});
