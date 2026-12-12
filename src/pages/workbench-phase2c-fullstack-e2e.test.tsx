// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import PublicContentSelection from "./PublicContentSelection";
import { WorkbenchSessionProvider, useWorkbenchSession, type WorkbenchSessionState } from "./WorkbenchSession";
import WorkbenchSelectionAssistant from "../shell/WorkbenchSelectionAssistant";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import golden from "../../docs/contracts/public-content-selection/golden.json";
import { FeedbackSubmission } from "./SelectionFeedback";
import { encodePublicAnchor, sourceIdentity, type PublicSource, type PublicSelection } from "./public-content-source";
import type { FeedbackPage } from "./content-feedback-types";
import { WorkbenchApi } from "./workbench-api";
import { WorkbenchAgentApi } from "./workbench-agent-api";
import { WorkbenchAgentStreamClient } from "./workbench-agent-stream";
import { WorkbenchMemoryApi } from "./workbench-memory-api";
import { WorkbenchNotesApi } from "./workbench-notes-api";
import { createAgentAuthProvider, type AgentSSEEvent, type CreateAgentTurnInput, type PrivateNoteUpsertEvent } from "./workbench-agent-contracts";
import { buildReportTargetPayload, buildSelectionSelectors, decodeReportSelectionAnchor } from "./WorkbenchReportSelection";
import { browserPrimitives, click, composer, mountWorkbench, NESTED_BLOCK, NESTED_SECTION, NESTED_TEXT, readyAgent, selectNestedText } from "./phase2c-test-support";

// Node fetch is captured before any browser adapter is installed. No fetch,
// SDK, ASGI route, middleware, database, or React component is mocked here.
import { startLiveServers, type LiveFixture, type LiveServers } from "./phase2c-live-server.mjs";

const nativeFetch = globalThis.fetch.bind(globalThis);
const PASSWORD = "phase2c-local-fixture-password";
// Real HTTP and recovery reads can outlast Testing Library's 1s DOM-test default.
const LIVE_UI_TIMEOUT = 5000;
interface RequestRecord {
  path: string; method: string; hasCookie: boolean; hasCsrf: boolean; accept: string | null;
  lastEventId: string | null; status?: number; contentType?: string | null; body?: string;
}
class CookieJar {
  private cookies = new Map<string, string>();
  records: RequestRecord[] = [];
  constructor(readonly origin: string) {}
  fetch: typeof fetch = async (input, init = {}) => {
    const url = new URL(String(input), this.origin);
    if (url.origin !== this.origin || url.hostname !== "127.0.0.1") throw new Error("Only the suite's loopback server is allowed");
    const headers = new Headers(init.headers); headers.set("Origin", this.origin);
    if (this.cookies.size) headers.set("Cookie", [...this.cookies].map(([name, value]) => `${name}=${value}`).join("; "));
    const record: RequestRecord = { path: url.pathname + url.search, method: init.method ?? "GET", hasCookie: headers.has("Cookie"), hasCsrf: !!headers.get("X-CSRF-Token"),
      accept: headers.get("Accept"), lastEventId: headers.get("Last-Event-ID"), ...(typeof init.body === "string" ? { body: init.body } : {}) };
    this.records.push(record);
    const response = await nativeFetch(url, { ...init, headers });
    for (const value of response.headers.getSetCookie()) {
      const pair = value.split(";", 1)[0], equal = pair.indexOf("=");
      const name = pair.slice(0, equal), content = pair.slice(equal + 1);
      if (!content || /max-age=0(?:;|$)/i.test(value)) this.cookies.delete(name); else this.cookies.set(name, content);
    }
    record.status = response.status; record.contentType = response.headers.get("Content-Type");
    return response;
  };
  requests(pattern: RegExp, method?: string) { return this.records.filter(row => pattern.test(row.path) && (!method || row.method === method)); }
}
let servers: LiveServers, v3: LiveFixture, v4: LiveFixture, jar: CookieJar, api: WorkbenchApi;
const cleanups: (() => void)[] = [];
async function login(fixture = v4, username = "owner-a") {
  jar = new CookieJar(fixture.origin); vi.stubGlobal("fetch", jar.fetch);
  api = new WorkbenchApi(); const session = await api.localLogin(username, PASSWORD); api.adoptSession(session);
  return session;
}
function clients(source = api) {
  const auth = createAgentAuthProvider(source);
  const agent = new WorkbenchAgentApi(auth), notes = new WorkbenchNotesApi(auth), memory = new WorkbenchMemoryApi(auth), stream = new WorkbenchAgentStreamClient(auth);
  cleanups.push(() => { stream.clear(); agent.clear(); notes.clear(); memory.clear(); source.clear(); });
  return { agent, notes, memory, stream };
}
async function turn(agent: WorkbenchAgentApi, stream: WorkbenchAgentStreamClient, sessionId: string, input: CreateAgentTurnInput) {
  const created = await agent.createTurn(sessionId, input, { idempotencyKey: crypto.randomUUID() });
  const events: AgentSSEEvent[] = [];
  const handle = stream.streamTurn(created.turnId, { eventsUrl: created.eventsUrl, onEvent: event => events.push(event), reconnectWindowMs: 1000 });
  const result = await handle.done;
  expect(result.state).toBe("completed"); expect(events.at(-1)).toMatchObject({ event: "turn.completed", payload: { status: "completed", settlementState: "settled" } });
  return { created, events, lastEventId: result.lastEventId };
}
function noteEvent(externalNoteId = crypto.randomUUID()): PrivateNoteUpsertEvent {
  const now = new Date().toISOString();
  return { externalNoteId, sourceApp: "workbench-web", projectId: v4.studyId, operation: "upsert", visibility: "private", version: 1,
    target: buildReportTargetPayload({ reportId: v4.reports[0], reportVersion: v4.reportVersions[v4.reports[0]], sectionId: NESTED_SECTION,
      blockPointer: NESTED_BLOCK, selectors: buildSelectionSelectors(NESTED_TEXT, 1, 8) }),
    highlightText: "📝乙🚀𠀀", noteMarkdown: "Live private user annotation", tags: [], color: "yellow", createdAt: now, updatedAt: now };
}
beforeAll(async () => { servers = await startLiveServers(nativeFetch); v4 = servers.v4; v3 = servers.v3; }, 60000);
afterAll(async () => { await servers?.close(); }, 20000);
beforeEach(async () => {
  browserPrimitives(); const bufferModule = "node:buffer"; const { Blob: FetchBlob } = await import(/* @vite-ignore */ bufferModule); vi.stubGlobal("Blob", FetchBlob);
  await login();
});
afterEach(() => {
  try {
    expect(Object.keys(localStorage).every(key => ["sage-research-workspace-width", "sage-research-agent-reader-width"].includes(key))).toBe(true);
    for (const value of Object.values(localStorage)) expect(value).toMatch(/^\d+$/);
    expect(sessionStorage.length).toBe(0);
  } finally {
    cleanup(); cleanups.splice(0).forEach(clear => clear()); api?.clear(); window.getSelection()?.removeAllRanges(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); localStorage.clear(); sessionStorage.clear();
  }
});

describe("Phase 2C live create_app HTTP/SSE full stack", () => {
  it.each(["daily", "topic"] as const)("passes %s public selection through the floating assistant and real sealed publication search", async kind => {
    const source: PublicSource = kind === "daily"
      ? { kind, id: golden.daily.day, version: golden.daily.sha256 }
      : { kind, id: "sample", version: golden.topic.version };
    const pointer = kind === "daily" ? "/sections/0/blocks/0/parts" : "/sections/0/paragraphs/0";
    const block = kind === "daily" ? "普通段落" : "重复 重复";
    const anchor = encodePublicAnchor(pointer, 0, 2);
    let sessionState: WorkbenchSessionState | null = null;
    function ObserveSession() { sessionState = useWorkbenchSession(); return null; }
    render(<MemoryRouter initialEntries={[`/reports?selection=${encodeURIComponent(anchor)}`]}><WorkbenchSessionProvider>
      <ObserveSession />
      <WorkbenchSelectionAssistant><PublicContentSelection source={source} blocks={new Map([[pointer, block]])}>
        <p data-report-pointer={pointer}>{block}</p>
      </PublicContentSelection></WorkbenchSelectionAssistant>
    </WorkbenchSessionProvider></MemoryRouter>);
    // Login above sets the cookie; the mounted provider must still confirm its own session.
    // Opening under the anonymous scope is correctly cleared when that identity changes.
    await waitFor(() => expect(sessionState).toMatchObject({
      checking: false, validating: false, checkError: "", session: { authenticated: true },
    }));
    await screen.findByText("已定位到该版本的原文");
    fireEvent.click(screen.getByRole("button", { name: "展开选文面板" }));
    fireEvent.click(screen.getByRole("button", { name: "放入AI助手" }));
    const dialog = await screen.findByRole("dialog", { name: "小马 AI 检索" });
    fireEvent.click(within(dialog).getByRole("button", { name: "查看选文原文" }));
    await within(screen.getByRole("complementary", { name: "小马选文原文" })).findByText(block.slice(0, 2));
    expect(within(dialog).queryByText(block.slice(0, 2))).toBeNull();
    const input = within(dialog).getByRole("textbox", { name: "消息" });
    await waitFor(() => expect((input as HTMLTextAreaElement).disabled).toBe(false));
    const before = jar.requests(/\/turns$/, "POST").length;
    fireEvent.change(input, { target: { value: "@检索公开资料 重复" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "发送" }));
    await within(dialog).findByText(/公开资料的关键词检索结果（未调用回答模型）/, {}, { timeout: 15000 });
    const answer = within(dialog).getByRole("article", { name: "助手消息" });
    expect(answer.textContent).toContain("重复 重复");
    await waitFor(() => expect(within(answer).getAllByRole("link").length).toBeGreaterThanOrEqual(2));
    const sent = jar.requests(/\/turns$/, "POST").slice(before);
    expect(sent).toHaveLength(1);
    expect(sent[0]).toMatchObject({ status: 201, hasCookie: true, hasCsrf: true });
    const reference = JSON.parse(sent[0].body!).references[0];
    expect(reference).toMatchObject({ kind: "public_selection", anchor, dailyReportId: `${kind}:${source.id}@${source.version}` });
    expect(reference).not.toHaveProperty("quote");
    expect(within(dialog).getAllByRole("link").some(link => link.getAttribute("href")?.includes("selection="))).toBe(true);
  });
  it("hands a precise private selection to the floating workspace and completes authenticated HTTP/SSE without sending client quote text", async () => {
    const mounted = mountWorkbench(`/research?project=${v4.studyId}&session=${v4.sessionId}&job=${v4.reports[0]}`, true);
    await readyAgent(); await screen.findByRole("article", { name: "结构化报告" });
    const before = jar.requests(/\/turns$/, "POST").length;
    expect(selectNestedText()).toBe("📝乙🚀𠀀");
    // The reader loads notes independently; selection actions stay disabled until it settles.
    await waitFor(() => expect((screen.getByRole("button", { name: "就这段提问" }) as HTMLButtonElement).disabled).toBe(false));
    await click("就这段提问");
    const dialog = await screen.findByRole("dialog", { name: "小马 AI 检索" });
    fireEvent.click(within(dialog).getByRole("button", { name: "查看选文原文" }));
    await within(screen.getByRole("complementary", { name: "小马选文原文" })).findByText("📝乙🚀𠀀");
    expect(within(dialog).queryByText("📝乙🚀𠀀")).toBeNull();
    expect(jar.requests(/\/turns$/, "POST")).toHaveLength(before);
    const input = within(dialog).getByRole("textbox", { name: "消息" });
    await waitFor(() => expect((input as HTMLTextAreaElement).disabled).toBe(false));
    fireEvent.change(input, { target: { value: "@" } });
    expect(within(dialog).getByRole("listbox")).toBeTruthy();
    fireEvent.keyDown(input, { key: "Escape" });
    expect(screen.getByRole("dialog", { name: "小马 AI 检索" })).toBe(dialog);
    expect(within(dialog).queryByRole("listbox")).toBeNull();
    expect((input as HTMLTextAreaElement).value).toBe("@");
    fireEvent.keyDown(input, { key: "Escape", isComposing: true });
    expect(screen.getByRole("dialog", { name: "小马 AI 检索" })).toBe(dialog);
    fireEvent.change(input, { target: { value: "@检索笔记 中文研究" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "发送" }));
    await within(dialog).findByText(/离线集成回答：嵌套证据已核对。/, {}, { timeout: 15000 });
    const sent = jar.requests(/\/turns$/, "POST").slice(before);
    expect(sent).toHaveLength(1);
    expect(sent[0]).toMatchObject({ status: 201, hasCookie: true, hasCsrf: true });
    const payload = JSON.parse(sent[0].body!);
    expect(payload.references[0]).toMatchObject({ kind: "section", reportId: v4.reports[0], jsonPointer: NESTED_BLOCK });
    expect(payload.references[0].anchor).toMatch(/^wb-sel:v1\?/);
    expect(sent[0].body).not.toContain("📝乙🚀𠀀");
    const cancelMain = vi.spyOn(mounted.state().api, "cancelPending");
    fireEvent.click(within(dialog).getByRole("button", { name: "关闭 AI 检索" }));
    expect(cancelMain).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog", { name: "小马 AI 检索" })).toBeNull();
    expect((await api.session()).member.user_id).toBe(v4.users["owner-a"]);
  // This journey mounts the reader and floating workspace, reads authenticated
  // sources, streams a real turn and rechecks the session. Match the existing
  // 30-second budget for other multi-request HTTP/SSE journeys on shared CI.
  }, 30000);
  it("restores a report-section draft when returning from a standalone conversation over real HTTP (#176)", async () => {
    const { agent } = clients();
    const other = await agent.createSession({ studyId: null, title: "Draft isolation #176" });
    mountWorkbench(`/research?project=${v4.studyId}&session=${v4.sessionId}&job=${v4.reports[0]}`);
    await readyAgent(LIVE_UI_TIMEOUT); await screen.findByRole("article", { name: "结构化报告" });
    const section = document.querySelector<HTMLElement>(`[data-report-section-anchor="${NESTED_SECTION}"]`)!;
    fireEvent.click(within(section).getByRole("button", { name: "就这节提问" }));
    await click("选择技能与引用"); fireEvent.click(screen.getByRole("option", { name: "@检索笔记" }));
    fireEvent.change(composer(), { target: { value: "请核对这个章节的证据" } });
    const reference = () => document.querySelector(".wb-agent-composer [data-ref-id]")?.getAttribute("data-ref-id");
    const id = reference();
    expect(id).toContain(v4.reports[0]);
    await click("Draft isolation #176"); await readyAgent(LIVE_UI_TIMEOUT);
    expect(screen.getByTestId("phase2c-location").textContent).toContain(other.sessionId);
    expect(composer().value).toBe(""); expect(reference()).toBeUndefined();
    expect(screen.queryByRole("button", { name: "移除技能：检索笔记" })).toBeNull();
    await click("Live seeded session"); await readyAgent(LIVE_UI_TIMEOUT);
    expect(composer().value).toBe("请核对这个章节的证据");
    expect(screen.getByRole("button", { name: "移除技能：检索笔记" })).toBeTruthy(); expect(reference()).toBe(id);
    expect(jar.requests(/\/turns$/, "POST")).toHaveLength(0);
    await agent.deleteSession(other.sessionId);
  });
  it("does not reuse an empty conversation that has its own unsent draft", async () => {
    const { agent } = clients();
    const parked = await agent.createSession({ studyId: v4.studyId, title: "新对话" });
    mountWorkbench(`/research?project=${v4.studyId}&session=${parked.sessionId}`);
    await readyAgent(LIVE_UI_TIMEOUT);
    const parkedLink = await screen.findByRole("button", { name: "新对话", current: "page" });
    fireEvent.change(composer(), { target: { value: "留在原对话的草稿" } });
    await click("新建对话");
    await readyAgent(LIVE_UI_TIMEOUT);
    expect(composer().value).toBe("");
    fireEvent.change(composer(), { target: { value: "@检索公开资料 重复" } });
    await click("发送");
    await waitFor(() => expect(jar.requests(/\/turns$/, "POST").at(-1)?.status).toBe(201), { timeout: LIVE_UI_TIMEOUT });
    const sent = jar.requests(/\/turns$/, "POST").at(-1)!;
    expect(sent.path).not.toContain(parked.sessionId);
    await screen.findByText("回答完成", {}, { timeout: 15000 });
    fireEvent.click(parkedLink);
    await readyAgent(LIVE_UI_TIMEOUT);
    expect(screen.getByTestId("phase2c-location").textContent).toContain(parked.sessionId);
    expect(composer().value).toBe("留在原对话的草稿");
    await agent.deleteSession(sent.path.split("/").at(-2)!);
    await agent.deleteSession(parked.sessionId);
  }, 30000);
  it("authenticates a real local v3 user and renders the untouched PR #111 workspace", async () => {
    const session = await login(v3); expect(session.member.authz_version).toBeUndefined();
    mountWorkbench("/research"); await screen.findByRole("form", { name: "报告请求" });
    expect(document.querySelector(".wb-agent-workspace")).toBeNull(); expect(jar.requests(/^\/api\/agent\//)).toHaveLength(0);
    expect(jar.requests(/^\/auth\/local\/login$/, "POST")[0]).toMatchObject({ status: 200 });
  });
  it("authenticates v4 on a real 36-table SQLite >= 3.42.0 database and lazily reads nested JSON through mounted React", async () => {
    const [major, minor] = (v4.sqliteVersion ?? "").split(".").map(Number);
    expect(v4.tableCount).toBe(36); expect(major > 3 || (major === 3 && minor >= 42)).toBe(true); expect((await api.session()).member.authz_version).toBeGreaterThan(0);
    mountWorkbench(`/research?project=${v4.studyId}&session=${v4.sessionId}&job=${v4.reports[0]}`); await readyAgent(LIVE_UI_TIMEOUT);
    await screen.findByRole("article", { name: "结构化报告" }); expect(jar.requests(/\/report\.json$/)).toHaveLength(1);
    await click("查看原版");
    const iframe = await screen.findByTitle("当前报告预览"); expect(iframe.getAttribute("sandbox")).toBe("allow-popups allow-popups-to-escape-sandbox");
    expect(iframe.hasAttribute("srcdoc")).toBe(false); expect(iframe.getAttribute("src")).toMatch(/^blob:/);
    const preview = vi.mocked(URL.createObjectURL).mock.calls.at(-1)![0] as Blob;
    expect(await preview.text()).toContain("qzreportexcerptprivatebytes");
    expect(jar.requests(/\/report\.json$/)).toHaveLength(1); expect(jar.requests(/\/report\.html$/)[0]).toMatchObject({ status: 200, hasCookie: true });
    await click("阅读与笔记"); await screen.findByRole("article", { name: "结构化报告" });
    expect(document.querySelector(`[data-report-pointer="${NESTED_BLOCK}"]`)?.textContent).toContain(NESTED_TEXT); expect(jar.requests(/\/report\.json$/)).toHaveLength(1);
    const selected = selectNestedText(); expect(selected).toBe("📝乙🚀𠀀");
    await waitFor(() => expect((screen.getByRole("button", { name: "记笔记" }) as HTMLButtonElement).disabled).toBe(false));
    await click("记笔记");
    fireEvent.change(await screen.findByRole("textbox", { name: "自写笔记正文" }), { target: { value: "UI over real HTTP private annotation" } }); await click("保存笔记");
    await screen.findByText("UI over real HTTP private annotation");
    await waitFor(() => expect(jar.requests(/\/api\/notes\/v1\/items\//, "PUT").at(-1)?.status).toBe(200));
    const saved = jar.requests(/\/api\/notes\/v1\/items\//, "PUT").at(-1)!; expect(saved).toMatchObject({ status: 200, hasCookie: true, hasCsrf: true });
    const body = JSON.parse(saved.body!) as PrivateNoteUpsertEvent; expect(body.visibility).toBe("private");
    expect(decodeReportSelectionAnchor(body.target.anchor!)?.position).toEqual({ type: "TextPositionSelector", start: 1, end: 5 });
    const anchorParams = new URLSearchParams(body.target.anchor!.split("?")[1]);
    expect(anchorParams.has("pre")).toBe(false); expect(anchorParams.has("suf")).toBe(false);
    expect([...anchorParams.keys()]).toEqual(["ptr", "s", "e"]);
    for (const excerpt of [selected, NESTED_TEXT, ...NESTED_TEXT.split(selected)]) expect(decodeURIComponent(body.target.anchor!)).not.toContain(excerpt);
    await click("正文", "tab"); expect(await screen.findByRole("button", { name: /打开高亮笔记/ })).toBeTruthy();
    const section = document.querySelector<HTMLElement>(`[data-report-section-anchor="${NESTED_SECTION}"]`)!;
    fireEvent.click(within(section).getByRole("button", { name: "就这节提问" }));
    expect(jar.requests(/\/sessions\/[^/]+\/turns$/, "POST")).toHaveLength(0);
    expect(composer().value).toContain("嵌套证据"); await click("发送");
    await waitFor(() => expect(jar.requests(/\/sessions\/[^/]+\/turns$/, "POST")[0]?.status).toBe(201), { timeout: 5000 });
    await screen.findByText("离线集成回答：嵌套证据已核对。", {}, { timeout: 15000 });
    expect(screen.queryByRole("article", { name: "长期记忆提议" })).toBeNull();
    const request = jar.requests(/\/sessions\/[^/]+\/turns$/, "POST")[0];
    expect(JSON.parse(request.body!).references).toEqual([expect.objectContaining({ reportId: v4.reports[0], reportVersion: v4.reportVersions[v4.reports[0]], jsonPointer: NESTED_SECTION })]);
    await click("我的记忆"); const drawer = await screen.findByRole("dialog", { name: "我的记忆" }); expect(await within(drawer).findByText("live pending memory")).toBeTruthy();
    expect(jar.requests(/^\/api\/agent\/memories\?/)[0]).toMatchObject({ status: 200, hasCookie: true });
  // This journey performs report reads, a note write, an SSE turn and a memory
  // read over real HTTP; allow resource-limited runners time for all assertions.
  }, 30000);
  it("recovers a committed feedback response after refresh without posting again", async () => {
    const source: PublicSource = { kind: "daily", id: golden.daily.day, version: golden.daily.sha256 };
    const blockPointer = "/sections/0/blocks/1/paragraphs/0";
    const selection: PublicSelection = { source, blockPointer, start: 1, end: 2, highlightText: "😀",
      target: { dailyReportId: sourceIdentity(source), anchor: encodePublicAnchor(blockPointer, 1, 2) } };
    const mount = () => render(<MemoryRouter><FeedbackSubmission api={api} owner={api.getSessionOwner()} selection={selection} /></MemoryRouter>);
    const ownItems = () => api.feedback<FeedbackPage>("items");
    const before = await ownItems();
    let loseResponse = true;
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      const response = await jar.fetch(input, init);
      if (loseResponse && init?.method === "POST" && String(input).endsWith("/feedback/v1/items")) {
        expect(response.status).toBe(201);
        await response.arrayBuffer();
        loseResponse = false;
        throw new TypeError("test transport dropped the committed response");
      }
      return response;
    });
    const first = mount();
    fireEvent.change(await screen.findByLabelText("补充说明"), {target: {value: "private feedback text"}});
    fireEvent.click(screen.getByRole("button", {name: "提交反馈"}));
    await screen.findByRole("button", {name: "核对回执"});
    first.unmount();
    const keys = Object.keys(sessionStorage);
    expect(keys).toHaveLength(1);
    try {
      expect(JSON.stringify(sessionStorage)).not.toMatch(/private feedback text|😀/);
      const second = mount();
      const link = await screen.findByRole("link", {name: "查看我的反馈"});
      const page = await ownItems();
      expect(page.total).toBe(before.total + 1);
      expect(link.getAttribute("href")).toBe("/feedback?id=" + page.items[0].id);
      expect(jar.requests(/^\/api\/feedback\/v1\/items$/, "POST")).toHaveLength(1);
      expect(jar.requests(/^\/api\/feedback\/v1\/receipt$/, "GET")).toHaveLength(1);
      second.unmount();
      await login(v4, "owner-b");
      const other = mount();
      expect(await screen.findByRole("button", {name: "提交反馈"})).toBeTruthy();
      expect(screen.queryByRole("link", {name: "查看我的反馈"})).toBeNull();
      expect((await ownItems()).items.some(item => item.id === page.items[0].id)).toBe(false);
      other.unmount();
      await login();
      mount();
      fireEvent.click(await screen.findByRole("button", {name: "再次评价这段内容"}));
      fireEvent.click(screen.getByRole("button", {name: "提交反馈"}));
      await screen.findByRole("link", {name: "查看我的反馈"});
      expect((await ownItems()).total).toBe(before.total + 2);
    } finally {
      sessionStorage.removeItem(keys[0]);
    }
  });
  it("queries real owner feedback through the assistant with filters and truthful result links", async () => {
    const source: PublicSource = { kind: "daily", id: golden.daily.day, version: golden.daily.sha256 };
    const target = { dailyReportId: sourceIdentity(source), anchor: encodePublicAnchor("/sections/0/blocks/1/paragraphs/0", 1, 2) };
    const own = await api.feedback<{id: string}>("items", "POST", { target, highlightText: "😀", rating: "problem", reason: "other", note: "反馈联调唯一词" }, crypto.randomUUID());
    const { agent } = clients();
    const session = await agent.createSession({ studyId: v4.studyId, title: "Feedback query session" });
    mountWorkbench(`/research?project=${v4.studyId}&session=${session.sessionId}`);
    await readyAgent(LIVE_UI_TIMEOUT);
    await click("选择技能与引用");
    fireEvent.click(await screen.findByRole("option", { name: "@查询我的反馈" }));
    fireEvent.change(screen.getByLabelText("原文或说明关键词"), { target: { value: "反馈联调唯一词" } });
    fireEvent.change(screen.getByLabelText("评价", { selector: "select" }), { target: { value: "problem" } });
    fireEvent.change(composer(), { target: { value: "这条反馈目前处理到哪里了？" } });
    expect((screen.getByLabelText("原文或说明关键词") as HTMLInputElement).value).toBe("反馈联调唯一词");
    await click("发送");
    const panel = await screen.findByRole("region", { name: "本人反馈查询结果" }, { timeout: 15000 });
    expect(within(panel).getByText("反馈联调唯一词")).toBeTruthy();
    expect(within(panel).getByRole("link", { name: "查看反馈详情" }).getAttribute("href")).toContain(own.id);
    expect(within(panel).getByRole("link", { name: "查看原文" }).getAttribute("href")).toContain("selection=");
    const request = jar.requests(/\/turns$/, "POST").at(-1)!;
    expect(JSON.parse(request.body!)).toMatchObject({ tool: "feedback_lookup", arguments: { query: "反馈联调唯一词", rating: "problem", offset: 0 } });
    expect(request).toMatchObject({ hasCookie: true, hasCsrf: true });
    await screen.findByText("回答完成", {}, { timeout: LIVE_UI_TIMEOUT });
    await agent.deleteSession(session.sessionId);
  }, 30000);
  it("performs real Notes CRUD, code-point selectors, optimistic versions and 409 conflicts", async () => {
    const { notes } = clients(); const event = noteEvent();
    const created = await notes.upsertItem(event, { idempotencyKey: crypto.randomUUID() }); expect(created.status).toBe("applied");
    const listed = await notes.listItems({ projectId: v4.studyId }); expect(listed.items.some(item => item.externalNoteId === event.externalNoteId)).toBe(true);
    const original = await notes.getItem(event.externalNoteId, event.sourceApp); expect(original).toMatchObject({ highlightText: "📝乙🚀𠀀", noteMarkdown: event.noteMarkdown, visibility: "private" });
    const updated = { ...event, version: 2, noteMarkdown: "Newer authored annotation" };
    expect((await notes.upsertItem(updated, { idempotencyKey: crypto.randomUUID() })).status).toBe("applied");
    await expect(notes.upsertItem({ ...event, version: 2, noteMarkdown: "Conflicting old edit" }, { idempotencyKey: crypto.randomUUID() })).rejects.toMatchObject({ status: 409, code: "version_conflict" });
    expect(await notes.getItem(event.externalNoteId, event.sourceApp)).toMatchObject({ version: 2, noteMarkdown: updated.noteMarkdown });
    const deleted = await notes.deleteItem({ externalNoteId: event.externalNoteId, sourceApp: event.sourceApp, version: 3 }, { idempotencyKey: crypto.randomUUID() }); expect(deleted.status).toBe("deleted");
    expect((await notes.listItems({ projectId: v4.studyId })).items.some(item => item.externalNoteId === event.externalNoteId)).toBe(false);
    expect(jar.requests(/projectId=/).length).toBeGreaterThan(0);
  });
  it("creates, renames, filters and deletes Agent sessions while retaining Track 1 studies/jobs, settings and dual usage", async () => {
    const { agent } = clients(); const created = await agent.createSession({ studyId: v4.studyId, title: "Lifecycle session" });
    expect((await agent.renameSession(created.sessionId, "Renamed live session")).title).toBe("Renamed live session");
    const listed = await agent.listSessions({ studyId: v4.studyId }); expect(listed.sessions.map(row => row.sessionId)).toContain(created.sessionId); expect(listed.sessions.every(row => row.studyId === v4.studyId)).toBe(true);
    const settings = await agent.getProjectSettings(v4.studyId); expect(settings.use_reports).toBe(true);
    expect((await agent.updateProjectSettings(v4.studyId, { use_public_daily: false })).use_public_daily).toBe(false);
    const usage = await agent.getUsage(); expect(usage.track1.timezone).toBe("Asia/Shanghai"); expect(usage.track2.timezone).toBe("UTC");
    await agent.deleteSession(created.sessionId); await expect(agent.getSession(created.sessionId)).rejects.toMatchObject({ status: 404 });
    expect((await api.study(v4.studyId)).id).toBe(v4.studyId); expect((await api.job(v4.studyId, v4.reports[0])).status).toBe("complete");
  });
  it("streams real nested-section SSE using Cookie, CSRF, Last-Event-ID and read-only retrieval relevance", async () => {
    const { agent, stream } = clients(); const { events, created } = await turn(agent, stream, v4.sessionId, { message: "中文研究 嵌套证据", references: [{
      id: "section:live-nested", kind: "section", label: "嵌套证据", reportId: v4.reports[0], reportVersion: v4.reportVersions[v4.reports[0]], jsonPointer: NESTED_SECTION, sectionId: NESTED_SECTION,
    }] });
    expect(events.map(event => event.event)).toEqual(expect.arrayContaining(["thinking.delta", "tool.result", "message.delta", "memory.proposed", "turn.completed"]));
    for (const event of events.filter(event => event.event === "thinking.delta")) expect(Object.keys(event.payload).sort()).toEqual(["phase", "status"]);
    const result = events.find(event => event.event === "tool.result")!;
    expect(JSON.stringify(result.payload)).toContain('"scoreKind":"retrieval_relevance"'); expect(JSON.stringify(result.payload)).toContain(NESTED_TEXT);
    const request = jar.requests(new RegExp(`/turns/${created.turnId}/events$`))[0]; expect(request).toMatchObject({ status: 200, hasCookie: true, hasCsrf: true, accept: "text/event-stream", contentType: "text/event-stream; charset=utf-8" });
    const replay: AgentSSEEvent[] = []; const first = events[0].id;
    const eventPath = new RegExp(`/turns/${created.turnId}/events$`);
    // Automatic reconnects advance Last-Event-ID; assert the first explicit replay request.
    const beforeReplay = jar.requests(eventPath).length;
    await stream.streamTurn(created.turnId, { lastEventId: first, onEvent: event => replay.push(event) }).done;
    expect(replay[0].seq).toBeGreaterThan(events[0].seq); expect(jar.requests(eventPath)[beforeReplay]?.lastEventId).toBe(first); expect(globalThis.EventSource).not.toHaveBeenCalled();
  }, 15000);
  it.each(["summary", "compare"] as const)("sends the %s welcome example with the chosen live report versions", async example => {
    const { agent } = clients();
    const session = await agent.createSession({ studyId: v4.studyId, title: "Report example" });
    mountWorkbench(`/research?project=${v4.studyId}&session=${session.sessionId}`);
    await readyAgent(LIVE_UI_TIMEOUT);
    const prompt = example === "summary" ? "总结本项目最新报告的关键结论" : "对比两份报告的主要发现";
    fireEvent.click(await screen.findByRole("button", { name: prompt }, { timeout: LIVE_UI_TIMEOUT }));
    if (example === "compare") {
      const dialog = screen.getByRole("dialog", { name: "选择对比报告" });
      expect(within(dialog).getByText("项目 · Live Phase 2C project")).toBeTruthy();
      fireEvent.click(within(dialog).getByRole("button", { name: "填入草稿" }));
    }
    const selected = example === "compare" ? [...v4.reports].reverse() : [v4.reports[1]];
    expect(jar.requests(/\/turns$/, "POST")).toHaveLength(0);
    expect(composer().value).toBe(prompt); await click("发送");
    const created = () => jar.requests(/\/turns$/, "POST")[0];
    await waitFor(() => expect(created()?.status).toBe(201), { timeout: LIVE_UI_TIMEOUT });
    expect(JSON.parse(created().body!)).toMatchObject({
      tool: example === "summary" ? "decompose_report" : "compare_reports", arguments: {},
      references: selected.map(reportId => ({ reportId, reportVersion: v4.reportVersions[reportId], studyId: v4.studyId })),
    });
    await screen.findByText("离线集成回答：嵌套证据已核对。", {}, { timeout: 15000 });
    expect((await agent.getSession(session.sessionId)).turns?.[0]?.state).toBe("completed");
  }, 30000);
  it.each(["decompose_report", "compare_reports"] as const)("executes the real read-only %s skill over live SSE without Track 1 charges", async skill => {
    const { agent, stream } = clients(); const before = await agent.getUsage();
    const { events } = await turn(agent, stream, v4.sessionId, { message: "拆解并比较研究证据", tool: skill,
      arguments: skill === "decompose_report" ? { reportId: v4.reports[0], jsonPointer: NESTED_SECTION } : { reportIds: v4.reports } });
    const result = events.find(event => event.event === "tool.result")!; expect(JSON.stringify(result.payload)).toContain(skill === "decompose_report" ? "sections" : "reports");
    expect((await agent.getUsage()).track1.charged).toBe(before.track1.charged);
  }, 15000);
  it("returns project_required for a standalone @深度研究 without a draft or Track 1 quota consumption", async () => {
    const { agent, stream } = clients(); const solo = await agent.createSession({ title: "Standalone", studyId: null }); const before = await agent.getUsage();
    // This legacy backend marker stays unchanged; the UI sends the structured tool field.
    const { events } = await turn(agent, stream, solo.sessionId, { message: "@研究查询 验证研究假设" });
    expect(JSON.stringify(events.find(event => event.event === "tool.result")?.payload)).toContain("project_required");
    expect((await agent.listSessionResearchCards(solo.sessionId)).cards).toEqual([]); expect((await agent.getUsage()).track1.charged).toBe(before.track1.charged);
    await agent.deleteSession(solo.sessionId);
  }, 15000);
  it("round-trips a 24,000-byte hypothesis, erases its FTS5 index on undo and deletes only its Agent session", async () => {
    const { agent, stream, memory } = clients();
    const session = await agent.createSession({ studyId: v4.studyId, title: "Memory lifecycle" });
    const { events } = await turn(agent, stream, session.sessionId, { message: "中文研究：提出可验证的假设" });
    const proposal = events.find(event => event.event === "memory.proposed");
    if (!proposal || proposal.event !== "memory.proposed") throw new Error("Real runtime did not propose a memory");
    const memoryId = proposal.payload.proposalId;
    const sentinel = "phase2cmemoryerasuresentinel";
    const body = sentinel + "研究📝".repeat(2397) + "x".repeat(24000 - sentinel.length - 23970);
    expect(new TextEncoder().encode(body).byteLength).toBe(24000);
    const patched = await memory.editMemory(memoryId, { body, memoryType: "hypothesis", version: 1, confirm: true });
    expect(patched).toMatchObject({ body, state: "committed", memoryType: "hypothesis", version: 2 });
    const list = await memory.listMemories(); expect(list.items.find(row => row.memoryId === memoryId)).toMatchObject({ body, memoryType: "hypothesis" });
    const undone = await memory.undoMemory(memoryId); expect(undone).toMatchObject({ body: "", sourceRefs: [], state: "retracted" });
    const tombstones = await memory.listMemories({ status: "retracted" }); expect(tombstones.items.find(row => row.memoryId === memoryId)?.body).toBe("");
    await servers.verifyMemoryErased(v4.users["owner-a"], memoryId, sentinel);
    expect(jar.requests(new RegExp(`/memories/${memoryId}$`), "PATCH")[0].status).toBe(200);
    await agent.deleteSession(session.sessionId); await expect(agent.getSession(session.sessionId)).rejects.toMatchObject({ status: 404 });
    expect((await api.study(v4.studyId)).id).toBe(v4.studyId); expect((await api.job(v4.studyId, v4.reports[0])).status).toBe("complete");
  }, 15000);
  it("enforces real cross-owner 404 isolation for sessions, notes, memories and reports", async () => {
    const owner = clients(); const event = noteEvent(); await owner.notes.upsertItem(event, { idempotencyKey: crypto.randomUUID() });
    const session = await login(v4, "owner-b"); expect(session.member.user_id).toBe(v4.users["owner-b"]); const other = clients();
    await expect(other.agent.getSession(v4.sessionId)).rejects.toMatchObject({ status: 404 });
    await expect(other.memory.undoMemory(v4.memoryId)).rejects.toMatchObject({ status: 404 });
    await expect(other.notes.getItem(event.externalNoteId, event.sourceApp)).rejects.toMatchObject({ status: 404 });
    await expect(api.ownerReport(v4.reports[0])).rejects.toMatchObject({ status: 404 });
    await expect(api.report(v4.studyId, v4.reports[0], "html")).rejects.toMatchObject({ status: 404 });
  });
  it("enforces Viewer RBAC yet allows own note deletion, memory reject/undo/delete and restoring confirm_first", async () => {
    const session = await login(v4, "viewer-v"); expect(session.member.role).toBe("viewer"); const { agent, memory, notes } = clients();
    await expect(agent.updateProjectSettings(v4.viewerStudyId, { use_notes: false })).rejects.toMatchObject({ status: 403 });
    await expect(memory.editMemory(v4.viewerMemories[0], { body: "Forbidden", version: 1 })).rejects.toMatchObject({ status: 403 });
    await expect(memory.setSessionMemoryMode(v4.viewerSession, { memoryMode: "auto_commit_with_undo", consentVersion: "memory-auto-commit-v1" })).rejects.toMatchObject({ status: 403 });
    const own = await notes.getItem("viewer-note", "notes-reader"); expect(own.operation).toBe("upsert");
    expect((await notes.deleteItem({ externalNoteId: "viewer-note", sourceApp: "notes-reader", version: own.version + 1 }, { idempotencyKey: crypto.randomUUID() })).status).toBe("deleted");
    expect((await memory.rejectMemory(v4.viewerMemories[0])).state).toBe("retracted"); expect((await memory.undoMemory(v4.viewerMemories[1])).body).toBe(""); expect((await memory.deleteMemory(v4.viewerMemories[2])).body).toBe("");
    expect((await memory.setSessionMemoryMode(v4.viewerSession, { memoryMode: "confirm_first", consentVersion: null })).memoryMode).toBe("confirm_first");
  });
  it("revokes the actual cookie with /api/session/logout and clears mounted private UI on subsequent SSE/API 401", async () => {
    // Other scenarios append turns to the shared session. Give logout its own conversation.
    const session = await clients().agent.createSession({ studyId: v4.studyId, title: "Logout cleanup" });
    const app = mountWorkbench(`/research?project=${v4.studyId}&session=${session.sessionId}&job=${v4.reports[0]}`);
    await screen.findByRole("article", { name: "结构化报告" }, { timeout: LIVE_UI_TIMEOUT });
    await waitFor(() => expect(composer().disabled).toBe(false), { timeout: LIVE_UI_TIMEOUT });
    fireEvent.change(composer(), { target: { value: "Private unsent live draft" } });
    expect(composer().value).toBe("Private unsent live draft");
    const active = clients(app.state().api);
    const created = await active.agent.createTurn(session.sessionId, { message: "Question after logout" }, { idempotencyKey: crypto.randomUUID() });
    const response = await jar.fetch("/api/session/logout", { method: "POST", headers: { "X-CSRF-Token": app.state().api.getCsrfToken(), "Content-Type": "application/json" }, body: "{}" });
    expect(response.status).toBe(204); await response.arrayBuffer();
    const handle = active.stream.streamTurn(created.turnId);
    await act(async () => { await expect(handle.done).rejects.toMatchObject({ status: 401 }); });
    await waitFor(() => expect(document.querySelector(".wb-agent-workspace")).toBeNull());
    expect(document.body.textContent).not.toContain("Private unsent live draft"); expect(document.querySelector("iframe")).toBeNull();
    const anonymous = await jar.fetch("/api/agent/sessions"); expect(anonymous.status).toBe(401); await anonymous.arrayBuffer(); expect(globalThis.EventSource).not.toHaveBeenCalled();
  }, 15000);
});
