// @vitest-environment jsdom
// Node Web Crypto supplies jsdom's missing browser primitive.
import { webcrypto } from "node:crypto";
import { act, cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import viteConfig from "../../vite.config.ts?raw";
import DocxPreview from "./DocxPreview";
import { WorkbenchSessionProvider, useWorkbenchSession, type WorkbenchSessionState } from "./WorkbenchSession";
import type { Session } from "./workbench-api";
import type { AgentMemoryItem, AgentSessionDetail, PrivateNoteItem, PrivateNoteUpsertEvent } from "./workbench-agent-contracts";
import { DEFAULT_PROJECT_SETTINGS } from "./workbench-agent-state";
import type { TopicIndex } from "./TopicPages";
import type { Catalog, Report } from "./report-preview-data";
import type { GroupIndex } from "../features/group-mods/types";
import { decodeBundle, validateIndex } from "../features/group-mods/data";

configure({ asyncUtilTimeout: 3000 });

// Public HTTP responses come exclusively from the repository. No deployed files,
// React components, hooks, SDKs, validators or session providers are mocked.
const publicFiles = import.meta.glob<string>("../../public/**/*.{json,svg}", { eager: true, query: "?raw", import: "default" });
function publicText(path: string) {
  const text = publicFiles[`../../public/${path}`];
  if (text === undefined) throw new Error(`Missing repo-local public fixture: ${path}`);
  return text;
}
const scrollIntoViewDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "scrollIntoView");
const topics = JSON.parse(publicText("word-reports/topics.json")) as TopicIndex;
const catalog = JSON.parse(publicText("word-reports/catalog.json")) as Catalog;
const latestDay = Object.keys(catalog.days).sort().reverse()[0];
const latestVersion = catalog.days[latestDay].versions.find(row => row.sha256 === catalog.days[latestDay].current)!;
const dailyReport = JSON.parse(publicText(`word-reports/${latestVersion.path}`)) as Report;
const groupIndex = JSON.parse(publicText("group-research/index.json")) as GroupIndex;
const figures = ["online-diagnosis.svg", "timing-boundaries.svg", "workload-baseline.svg", "workload-optimization.svg"];
const topicHeadings = {
  "inference-diagnosis": "推理优化定位",
  aclgraph: "ACL Graph",
  "speculative-decoding": "Speculative Decoding",
  "distributed-inference-control-plane": "分布式推理控制面",
  "operator-optimization": "算子优化",
};
const topicIds = Object.keys(topicHeadings);
const diagnosis = "/topics/inference-diagnosis";
const research = "/research?project=p1&session=s1&job=j1";
const stamp = "2026-12-02T00:00:00Z";
const csrf = "phase2d-csrf";
const reportText = "甲📝乙🚀𠀀中文研究终点";
const structuredReport = { version: "1", title: "Private compatibility report", abstract: "报告摘要",
  sections: [{ title: "推理时间线证据", body: reportText }] };
const project = { id: "p1", name: "Phase 2D project", description: "", createdAt: stamp, updatedAt: stamp, reportCount: 1, activeJobCount: 0 };
const job = { id: "j1", reportId: "j1", studyId: "p1", number: 1, query: "TraceLoom 私有研究", days: 30,
  status: "complete", createdAt: stamp, finishedAt: stamp, userReadableUntil: "2027-01-01T00:00:00Z", deleteState: "none",
  report: { html: "/api/research/studies/p1/jobs/j1/report.html", json: "/api/research/studies/p1/jobs/j1/report.json" } };
function login(admin = false): Session {
  return { authenticated: true, csrf_token: csrf, expires_at: "2099-01-01T00:00:00Z",
    member: { user_id: "owner-a", auth_provider: "local", github_id: null, github_login: null, username: "researcher",
      display_name: "Phase 2D researcher", is_admin: admin, role: admin ? "admin" : "researcher", authz_version: 1,
      status: "active", daily_generation_limit: 10, active_job_limit: 2 } };
}
function initialNote(): PrivateNoteItem {
  return { externalNoteId: "existing-note", noteId: "existing-note", sourceApp: "workbench-web", operation: "upsert",
    version: 1, visibility: "private", projectId: "p1", target: { reportId: "j1", reportVersion: "1", sectionId: "/sections/0", anchor: "/sections/0/body" },
    highlightText: "", noteMarkdown: "PRIVATE_EXISTING_NOTE", tags: [], color: "yellow", createdAt: stamp, updatedAt: stamp, indexState: "indexed" };
}
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const denied = (code: string) => json({ detail: { code, message: "Session rejected" } }, 401);
let session: Session | undefined;
let notes: PrivateNoteItem[], memories: AgentMemoryItem[], details: AgentSessionDetail[];
let fetcher: ReturnType<typeof vi.fn<typeof fetch>>;
let rejectNotes = false;
let unexpected: string[], browserErrors: unknown[];
let consoleError: ReturnType<typeof vi.spyOn>;
const observeRejection = (event: PromiseRejectionEvent) => { browserErrors.push(event.reason); };
const observeError = (event: ErrorEvent) => { browserErrors.push(event.error ?? event.message); };

function calls(path: string | RegExp, method = "GET") {
  return fetcher.mock.calls.filter(([input, init]) => {
    const pathname = new URL(String(input), "http://fixture.test").pathname;
    return (typeof path === "string" ? pathname === path : path.test(pathname)) && (init?.method ?? "GET") === method;
  });
}
async function settle() { await act(async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); }); }
async function click(name: string | RegExp, role: "button" | "tab" = "button") {
  fireEvent.click(await screen.findByRole(role, { name })); await settle();
}
function mount(path: string) {
  let navigate!: ReturnType<typeof useNavigate>;
  let state: WorkbenchSessionState | null = null;
  function Observe() {
    navigate = useNavigate(); state = useWorkbenchSession();
    const location = useLocation();
    return <output data-testid="phase2d-location">{location.pathname + location.search}</output>;
  }
  const view = render(<MemoryRouter initialEntries={[path]}><WorkbenchSessionProvider><Observe /><DocxPreview /></WorkbenchSessionProvider></MemoryRouter>);
  return { ...view, state: () => state!, go: async (to: string) => { await act(async () => { void navigate(to); }); await settle(); } };
}
const mainNav = () => within(screen.getByRole("navigation", { name: "主导航" }));
async function followNav(name: string) { fireEvent.click(mainNav().getByRole("link", { name })); await settle(); }
function accountMenu() {
  const menus = screen.getAllByLabelText("账号菜单 researcher").filter(element => !element.closest("[hidden]"));
  return menus.find(element => element.closest(".wb-agent-sidebar-footer")) || menus[0];
}
async function readyWorkbench(withReport = true) {
  await screen.findByRole("region", { name: "个人 Agent 研究工作区" });
  await screen.findAllByText("TraceLoom 研究对话");
  await waitFor(() => expect((screen.getByRole("textbox", { name: "消息" }) as HTMLTextAreaElement).disabled).toBe(false));
  for (const pane of [".wb-agent-sidebar", ".wb-agent-main", ".wb-agent-reader"]) expect(document.querySelector(pane)).toBeTruthy();
  if (withReport) {
    const frame = await screen.findByRole("article", { name: "结构化报告" });
    expect(frame.tagName).toBe("ARTICLE");
    expect(frame.querySelector("[data-report-pointer]")).not.toBeNull();
  }
  await settle();
}
async function structured() {

  await screen.findByRole("article", { name: "结构化报告" });
}
async function openNotes() { await click(/笔记/, "tab"); await screen.findByText("PRIVATE_EXISTING_NOTE"); }
async function openMemory() {
  await click("我的记忆");
  const drawer = await screen.findByRole("dialog", { name: "我的记忆" });
  await within(drawer).findByText("PRIVATE_PROPOSED_MEMORY"); return drawer;
}
function assertWrite(path: string | RegExp, method: string, idempotent = false) {
  const requests = calls(path, method); expect(requests.length).toBeGreaterThan(0);
  for (const [input, init] of requests) {
    const pathname = new URL(String(input), "http://fixture.test").pathname;
    expect(init?.credentials).toBe(/^\/api\/(agent|notes)\//.test(pathname) ? "include" : "same-origin");
    expect(new Headers(init?.headers).get("X-CSRF-Token")).toBe(csrf);
    if (idempotent) expect(new Headers(init?.headers).get("Idempotency-Key")).toMatch(/^[\w-]+$/);
  }
  return requests;
}

beforeEach(async () => {
  const bufferModule = "node:buffer";
  const { Blob: FetchBlob } = await import(/* @vite-ignore */ bufferModule);
  vi.stubGlobal("Blob", FetchBlob);
  vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date(stamp));
  vi.stubEnv("VITE_WORKBENCH_MODE", "enabled"); vi.stubEnv("VITE_WORKBENCH_ORIGIN", "");
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("IntersectionObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("crypto", webcrypto);
  vi.stubGlobal("EventSource", vi.fn(() => { throw new Error("Unexpected native EventSource"); }));
  Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { configurable: true, value: vi.fn() });
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL = vi.fn(() => "blob:phase2d");
    static revokeObjectURL = vi.fn();
  });
  localStorage.clear(); sessionStorage.clear();
  consoleError = vi.spyOn(console, "error");
  unexpected = []; browserErrors = []; rejectNotes = false; session = login(); notes = [initialNote()];
  memories = [{ memoryId: "m1", sessionId: "s1", body: "PRIVATE_PROPOSED_MEMORY", state: "committed", status: "confirmed", version: 1,
    memoryType: "conclusion", sourceRefs: ["j1"], createdAt: stamp, updatedAt: stamp, deletedAt: null, consentVersion: null }];
  details = [{ sessionId: "s1", studyId: "p1", title: "TraceLoom 研究对话", memoryMode: "confirm_first", createdAt: stamp,
    messages: [{ messageId: "msg1", turnId: "t0", sessionId: "s1", role: "assistant", body: "PRIVATE_SESSION_MESSAGE", sourceRefs: [], createdAt: stamp }] }];
  window.addEventListener("unhandledrejection", observeRejection); window.addEventListener("error", observeError);
  fetcher = vi.fn(async (input, init = {}) => {
    const url = new URL(String(input), "http://fixture.test"), path = url.pathname, method = init.method ?? "GET";
    const body = init.body ? JSON.parse(String(init.body)) : {};
    // Serve only the actual published index and content-addressed documents.
    // Other feedback endpoints still reach the unexpected-request assertion.
    if (method === "GET" && /^\/feedback-pages\/(?:index\.json|documents\/[a-f0-9]{64}\.json)$/.test(path)) {
      const bytes = publicText(path.slice(1));
      const response = new Response(bytes, { headers: { "Content-Type": "application/json" } });
      // Native Blob buffers share Node WebCrypto's realm; keep real SHA-256 verification.
      response.arrayBuffer = () => new FetchBlob([bytes]).arrayBuffer();
      return response;
    }
    if (/^\/(word-reports|group-research|topic-assets|data|evidence)\//.test(path)) {
      return new Response(publicText(path.slice(1)), { headers: { "Content-Type": path.endsWith(".json") ? "application/json" : "text/plain" } });
    }
    if (path === "/api/agent/local-files") return json({ files: [], total: 0, limit: 100, offset: 0 });
    if (path === "/api/agent/local-files/limits") return json({ limits: { singleFileBytes: { pdf: 20971520, txt: 2097152, md: 2097152, html: 2097152 }, accountBytes: 209715200, accountFiles: 100 }, usage: { bytes: 0, files: 0 }, remaining: { bytes: 209715200, files: 100 } });
    if (path === "/api/session") return session ? json(session) : denied("authentication_required");
    if (path === "/api/session/logout") { session = undefined; return json({ ok: true }); }
    if (path === "/auth/local/login") { session = login(); return json(session); }
    if (path === "/api/research/usage") return json({ accepted: 0, charged: 0, active: 0, dailyGenerationLimit: 10, activeJobLimit: 2 });
    if (path === "/api/research/studies") return json({ studies: [project], offset: 0, limit: 20, total: 1 });
    if (path === "/api/research/studies/p1") return json(project);
    if (path === "/api/research/studies/p1/jobs") return json({ jobs: [job], offset: 0, limit: 20, total: 1 });
    if (path === "/api/research/reports") return json({ reports: [job], next_cursor: null });
    if (path === "/api/research/reports/j1" || path === "/api/research/studies/p1/jobs/j1") return json(job);
    if (path === "/api/research/conversations") return json({ conversations: [], offset: 0, limit: 20, total: 0 });
    if (path === "/api/research/archives") return json({ reports: [{ reportId: "old-report", studyId: "p1", studyName: "Archived Phase 2D project",
      number: 2, userReadableUntil: "2026-11-01T00:00:00Z", archivedAt: "2026-11-01T00:00:00Z", deleteState: "none" }], next_cursor: null });
    if (path === job.report.html) return new Response("<h1>PRIVATE_REPORT_HTML</h1>", { headers: { "Content-Type": "text/html" } });
    if (path === job.report.json) return json(structuredReport);
    if (path === "/api/agent/usage") return json({
      track1: { timezone: "Asia/Shanghai", day: "2026-12-02", resetsAt: "2026-12-02T16:00:00Z", charged: 0, active: 0,
        dailyGenerationLimit: 10, activeJobLimit: 2, remainingDaily: 10, remainingActive: 2 },
      track2: { timezone: "UTC", day: "2026-12-02", resetsAt: "2026-12-03T00:00:00Z", currency: "USD", configured: true, state: "ready",
        limits: { turns: 50, tokens: 100000, costNusd: 10000000000, activeExecutions: 1, activeStreams: 1, burst60s: 10 },
        used: { turns: 0, tokens: 0, costNusd: 0, activeExecutions: 0, activeStreams: 0, burst60s: 0 },
        remaining: { turns: 50, tokens: 100000, costNusd: 10000000000, activeExecutions: 1, activeStreams: 1, burst60s: 10 } },
    });
    if (path === "/api/agent/projects/p1/settings") return json(DEFAULT_PROJECT_SETTINGS);
    if (path === "/api/agent/sessions") return json({ sessions: details.map(({ messages: _messages, ...row }) => row), hasMore: false });
    if (path === "/api/agent/sessions/s1") return json(details[0]);
    if (path === "/api/agent/sessions/s1/research-cards") return json({ sessionId: "s1", cards: [] });
    if (path === "/api/agent/memories") return json({ items: memories, limit: 100, offset: 0, hasMore: false });
    if (path === "/api/agent/memories/m1" && method === "PATCH") {
      memories = memories.map(row => ({ ...row, body: body.body, version: row.version + 1 })); return json(memories[0]);
    }
    if (path === "/api/agent/memories/m1/confirm" || path === "/api/agent/memories/m1/undo" || (path === "/api/agent/memories/m1" && method === "DELETE")) {
      const undo = path.endsWith("/undo") || method === "DELETE";
      memories = memories.map(row => ({ ...row, version: row.version + 1, state: undo ? "retracted" : "committed", status: undo ? "retracted" : "confirmed",
        body: undo ? "" : row.body, sourceRefs: undo ? [] : row.sourceRefs, deletedAt: undo ? stamp : null }));
      return json(memories[0]);
    }
    if (path === "/api/notes/v1/items") {
      if (rejectNotes) { session = undefined; return denied("authz_stale"); }
      return json({ items: notes, hasMore: false, nextCursor: null });
    }
    const noteMatch = /^\/api\/notes\/v1\/items\/([^/]+)$/.exec(path);
    if (noteMatch) {
      const externalNoteId = decodeURIComponent(noteMatch[1]);
      if (method === "PUT") {
        const event = body as PrivateNoteUpsertEvent;
        notes = [...notes.filter(row => row.externalNoteId !== externalNoteId), { ...event, noteId: externalNoteId, indexState: "indexed" }];
        return json({ requestId: "upsert-receipt", externalNoteId, sourceApp: event.sourceApp, version: event.version, status: "applied", noteId: externalNoteId, indexState: "indexed" });
      }
      if (method === "DELETE") {
        notes = notes.filter(row => row.externalNoteId !== externalNoteId);
        return json({ requestId: "delete-receipt", externalNoteId, sourceApp: "workbench-web", version: Number(new Headers(init.headers).get("X-Note-Version")),
          status: "deleted", noteId: externalNoteId, indexState: "deleted" });
      }
      return json(notes.find(row => row.externalNoteId === externalNoteId));
    }
    if (path === "/api/admin/local-files/limits") return json({ limits: { accountBytes: 209715200, accountFiles: 100, singleFileBytes: { pdf: 20971520, txt: 10485760, md: 10485760, html: 10485760 } } });
    if (path === "/api/admin/members") return json({ members: [session!.member], next_offset: null });
    unexpected.push(`${method} ${path}`); throw new Error(`Unhandled Phase 2D HTTP request: ${method} ${path}`);
  });
  vi.stubGlobal("fetch", fetcher);
});
afterEach(async () => {
  try {
    cleanup(); await settle();
    expect(unexpected).toEqual([]); expect(browserErrors).toEqual([]); expect(consoleError).not.toHaveBeenCalled();
    expect(sessionStorage.length).toBe(0);
    for (const key of Object.keys(localStorage)) expect(["sage-research-workspace-width", "sage-research-agent-reader-width"]).toContain(key);
  } finally {
    window.removeEventListener("unhandledrejection", observeRejection); window.removeEventListener("error", observeError);
    window.getSelection()?.removeAllRanges(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.unstubAllEnvs();
    if (scrollIntoViewDescriptor) Object.defineProperty(HTMLElement.prototype, "scrollIntoView", scrollIntoViewDescriptor);
    else Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
    localStorage.clear(); sessionStorage.clear();
  }
});

describe("Phase 2D repo-local TraceLoom parity", () => {
  it("keeps the published topics and valid nonempty SVG figures", () => {
    expect(topics.topics.map(row => row.id)).toEqual(expect.arrayContaining(topicIds));
    for (const name of figures) {
      const svg = publicText(`topic-assets/inference-diagnosis/${name}`);
      const parsed = new DOMParser().parseFromString(svg, "image/svg+xml");
      expect(svg.trim().length).toBeGreaterThan(100); expect(parsed.querySelector("parsererror")).toBeNull();
      expect(parsed.documentElement.localName).toBe("svg"); expect(parsed.documentElement.namespaceURI).toBe("http://www.w3.org/2000/svg");
    }
  });
  it("resolves and validates the indexed TraceLoom bundle using its real hashes and schema", async () => {
    validateIndex(groupIndex);
    const row = groupIndex.snapshots.find(item => item.snapshotId === groupIndex.currentSnapshotId)!;
    const bundle = await decodeBundle(publicText(`group-research/${row.bundlePath}`), groupIndex, row.snapshotId);
    expect(bundle.payload.mods.find(item => item.id === "mod:vllm-hust:traceloom"))
      .toMatchObject({ displayName: "TraceLoom 推理时间线分析", componentId: "traceloom" });
  });
  it("shares all private API proxies between dev and preview", () => {
    const prefixes = JSON.parse(viteConfig.match(/Object\.fromEntries\((\[[^\]]+\])/s)![1]);
    expect(prefixes).toEqual(["/api/research", "/api/agent", "/api/feedback", "/api/notes", "/api/admin", "/auth", "/api/session"]);
    expect(viteConfig).toMatch(/\.map\(prefix => \[prefix, \{ target: env\.RESEARCH_API_PROXY, changeOrigin: false \}\]\)/);
    for (const server of ["server", "preview"]) expect(viteConfig).toMatch(new RegExp(`${server}: \\{[^}]*proxy: researchProxy`));
  });
});

describe("Phase 2D real DocxPreview public deep links", () => {
  it("opens the topic directory and waits for each destination to render", async () => {
    const app = mount("/topics");
    await screen.findByRole("heading", { name: "推理优化定位" }, { timeout: 5000 });
    for (const id of topicIds) {
      expect(document.querySelector(`.topic-directory a[href='/topics/${id}']`)).toBeTruthy();
    }
    for (const [id, title] of Object.entries(topicHeadings)) {
      await app.go(`/topics/${id}`);
      // Suspense can keep the previous page's heading mounted while the detail bundle loads.
      await waitFor(() => expect(document.querySelector(".topic-page h1")?.textContent?.trim()).toBe(title), { timeout: 5000 });
      expect(document.body.textContent).not.toMatch(/没有找到该专题|格式不受支持/);
    }
  }, 15000);
  it("renders guide, optimization demo, explorer and all four figures across guide and analysis", async () => {
    mount(diagnosis);
    await screen.findByRole("heading", { name: "推理优化定位", level: 1 });
    expect(screen.getByRole("slider", { name: "待优化阶段占比" })).toBeTruthy();
    expect(screen.getByRole("combobox", { name: "选择推理场景" })).toBeTruthy();
    const sources = () => [...document.querySelectorAll<HTMLImageElement>("img[src*='topic-assets/inference-diagnosis/']")].map(img => img.getAttribute("src"));
    const found = sources();
    fireEvent.change(screen.getByRole("slider", { name: "待优化阶段占比" }), { target: { value: "80" } });
    expect(screen.getByText("整体加速 1.67 倍，耗时减少 40.0%")).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "专题剖析" })); await settle();
    await screen.findByRole("heading", { name: "从负载与环境出发，用证据定位瓶颈并验证优化" });
    found.push(...sources());
    for (const figure of figures) expect(found).toContain(`/topic-assets/inference-diagnosis/${figure}`);
    expect(screen.getByTestId("phase2d-location").textContent).toBe(`${diagnosis}?view=analysis`);
  });
  it("opens analysis directly and retains working evidence detail links", async () => {
    mount(`${diagnosis}?view=analysis`);
    await screen.findByRole("heading", { name: "从负载与环境出发，用证据定位瓶颈并验证优化" });
    fireEvent.click(document.querySelector<HTMLAnchorElement>("a[href*='card=paper-striatrace']")!);
    expect(await screen.findByRole("dialog")).toBeTruthy();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });
  it.each(["/group-mods", "/group-mods/traceloom"])("opens TraceLoom MOD details from %s", async path => {
    mount(path);
    if (path === "/group-mods") {
      fireEvent.click(await screen.findByRole("link", { name: /TraceLoom 推理时间线分析/ }));
    }
    await screen.findByRole("heading", { name: "TraceLoom 推理时间线分析", level: 1 });
    expect(screen.getByTestId("phase2d-location").textContent).toContain("/group-mods/traceloom");
    expect(screen.queryByRole("alert")).toBeNull();
  });
  it.each(["/reports", "/reports/latest", `/reports/${latestDay}`])("opens daily archive/reader at %s", async path => {
    mount(path);
    if (path === "/reports") {
      await screen.findByRole("heading", { name: "日报档案", level: 1 });
      expect(document.querySelector(`a[href='/reports/${latestDay}']`)).toBeTruthy();
      fireEvent.click(mainNav().getByRole("link", { name: "研报阅读" }));
    }
    await screen.findByRole("heading", { name: dailyReport.title, level: 1 });
    expect(calls(`/word-reports/${latestVersion.path}`).length).toBeGreaterThan(0);
    expect(screen.queryByRole("alert")).toBeNull();
  });
  it.each([["/", "推理性能研报"], ["/contributors", "贡献者"], ["/login", "登录"], ["/register", "创建账号"]])("opens %s through the production shell", async (path, heading) => {
    session = undefined; mount(path);
    await screen.findByRole("heading", { name: heading, level: 1 });
    expect(mainNav().getByRole("link", { name: "研报阅读" }).getAttribute("href")).toBe("/reports/latest");
  });
});

describe("Phase 2D authenticated three-column Personal Agent compatibility", () => {
  it("preserves the private deep link in login/register and signs in through AuthLoginPage", async () => {
    session = undefined; mount(research);
    const link = await screen.findByRole("link", { name: "前往登录" });
    expect(link.getAttribute("href")).toBe(`/login?next=${encodeURIComponent(research)}`);
    expect(screen.getByRole("link", { name: "注册新账号" }).getAttribute("href")).toBe(`/register?next=${encodeURIComponent(research)}`);
    fireEvent.click(link);
    const form = await screen.findByRole("form", { name: "用户名密码登录" });
    fireEvent.change(within(form).getByLabelText("用户名"), { target: { value: "researcher" } });
    fireEvent.change(within(form).getByLabelText("密码"), { target: { value: "password-fixture" } });
    fireEvent.submit(form); await readyWorkbench();
    expect(screen.getByTestId("phase2d-location").textContent).toBe(research);
    expect(calls("/auth/local/login", "POST")).toHaveLength(1);
  });
  it("reads, creates, edits and deletes private notes and confirms/undoes proposed memory over real SDK HTTP", async () => {
    mount(research); await readyWorkbench();
    expect(screen.getByText("PRIVATE_SESSION_MESSAGE")).toBeTruthy();
    expect(calls(job.report.json)).toHaveLength(1);
    await structured(); expect(calls(job.report.json)).toHaveLength(1); await openNotes();
    await click("正文", "tab");
    const block = document.querySelector('[data-report-pointer="/sections/0/body"]')!;
    const text = document.createTreeWalker(block, NodeFilter.SHOW_TEXT).nextNode()!;
    const range = document.createRange(); range.setStart(text, 1); range.setEnd(text, 8);
    const selection = window.getSelection()!; selection.removeAllRanges(); selection.addRange(range); fireEvent.mouseUp(block);
    await click("记笔记");
    fireEvent.change(await screen.findByLabelText("自写笔记正文"), { target: { value: "PRIVATE_CREATED_NOTE" } }); await click("保存笔记");
    await screen.findByText("PRIVATE_CREATED_NOTE");
    const put = assertWrite(/^\/api\/notes\/v1\/items\//, "PUT", true)[0];
    const event = JSON.parse(String(put[1]?.body)) as PrivateNoteUpsertEvent;
    expect(event).toMatchObject({ operation: "upsert", visibility: "private", highlightText: "📝乙🚀𠀀", noteMarkdown: "PRIVATE_CREATED_NOTE",
      target: { reportId: "j1", reportVersion: "1", sectionId: "/sections/0" } });
    const noteCard = screen.getAllByRole("article", { name: "私有笔记" }).find(card => card.textContent?.includes("PRIVATE_CREATED_NOTE"))!;
    fireEvent.click(within(noteCard).getByRole("button", { name: "编辑" }));
    fireEvent.change(screen.getByLabelText("自写笔记正文"), { target: { value: "PRIVATE_EDITED_NOTE" } }); await click("保存笔记");
    await screen.findByText("PRIVATE_EDITED_NOTE");
    const updated = assertWrite(/^\/api\/notes\/v1\/items\//, "PUT", true);
    expect(JSON.parse(String(updated[1][1]?.body))).toMatchObject({ externalNoteId: event.externalNoteId, version: 2, noteMarkdown: "PRIVATE_EDITED_NOTE" });
    fireEvent.click(within(noteCard).getByRole("button", { name: "删除" })); await click("确认删除");
    await waitFor(() => expect(screen.queryByText("PRIVATE_EDITED_NOTE")).toBeNull());
    const deletion = assertWrite(/^\/api\/notes\/v1\/items\//, "DELETE", true)[0];
    expect(new Headers(deletion[1]?.headers).get("X-Note-Version")).toBe("3");
    const drawer = await openMemory();
    fireEvent.click(within(drawer).getByRole("button", { name: "编辑正文" }));
    fireEvent.click(within(drawer).getByRole("button", { name: "保存修改" }));
    await within(drawer).findByText("已保存"); assertWrite("/api/agent/memories/m1", "PATCH");
    fireEvent.click(within(drawer).getByRole("button", { name: "删除" })); fireEvent.click(within(drawer).getByRole("button", { name: "确认删除" }));
    await waitFor(() => expect(within(drawer).queryByText("PRIVATE_PROPOSED_MEMORY")).toBeNull());
    assertWrite("/api/agent/memories/m1", "DELETE");
    expect(within(drawer).queryByRole("article", { name: "个人私有记忆" })).toBeNull();
    expect(memories[0]).toMatchObject({ state: "retracted", body: "", sourceRefs: [], version: 3 });
  });
  it.each(["/research/archives", research])("opens archives from %s and returns to the research context", async path => {
    mount(path);
    if (path === research) { await readyWorkbench(); fireEvent.click(accountMenu()); fireEvent.click(within(document.querySelector(".wb-agent-sidebar-footer") as HTMLElement).getByRole("link", { name: "已归档报告" })); }
    await screen.findByRole("heading", { name: "已归档报告", level: 1 });
    await screen.findByText("Archived Phase 2D project");
    fireEvent.click(screen.getByRole("link", { name: "返回我的研究" })); await readyWorkbench(path === research);
    expect(screen.getByTestId("phase2d-location").textContent).toBe(path === research ? research : "/research");
  });
  it.each([false, true])("safely gates the admin route for an admin=%s v4 session", async admin => {
    session = login(admin); mount("/research/admin");
    await screen.findByRole("heading", { name: "管理后台", level: 1 });
    if (admin) {
      await screen.findByRole("table", { name: "成员与额度" });
      expect(screen.getByRole("button", { name: "成员与额度" })).toBeTruthy(); expect(calls("/api/admin/members")).toHaveLength(1);
    } else {
      expect(await screen.findByText(/当前账号没有管理权限/)).toBeTruthy(); expect(calls(/^\/api\/admin\//)).toHaveLength(0);
    }
  });
});

describe("Phase 2D public/private route round trips and session revocation", () => {
  it("round-trips analysis → private notes/memory → MODs → reports → guide → functional workbench", async () => {
    const app = mount(`${diagnosis}?view=analysis`);
    await screen.findByRole("heading", { name: "推理优化定位", level: 1 });
    await app.go(research); await readyWorkbench(); await structured(); await openNotes();
    const drawer = await openMemory(); fireEvent.click(within(drawer).getByRole("button", { name: "关闭我的记忆" })); await settle();
    await followNav("组内 MOD"); await screen.findByRole("link", { name: /TraceLoom 推理时间线分析/ });
    await followNav("日报档案"); await screen.findByRole("heading", { name: "日报档案", level: 1 });
    await app.go(diagnosis); await screen.findByRole("combobox", { name: "选择推理场景" });
    await followNav("研究查询"); await readyWorkbench(false);
    fireEvent.click(document.querySelector<HTMLButtonElement>(".wb-agent-session-link")!); await settle();
    await app.go(research); await readyWorkbench(); await structured(); await openNotes(); await openMemory();
    expect(notes).toHaveLength(1); expect(memories[0].state).toBe("committed");
  });
  it.each(["logout", "authz_stale"])("clears private state on %s while subsequent TraceLoom navigation remains usable", async mode => {
    const app = mount(research); await readyWorkbench(); await structured(); await openNotes();
    if (mode === "logout") {
      await openMemory(); await click("关闭我的记忆");
      fireEvent.click(accountMenu());
      fireEvent.click(within(accountMenu().parentElement as HTMLElement).getByRole("button", { name: "退出当前设备" })); await settle(); assertWrite("/api/session/logout", "POST");
    } else {
      rejectNotes = true; await click("刷新最新笔记");
      expect(calls("/api/notes/v1/items").length).toBeGreaterThan(1);
    }
    await screen.findByRole("link", { name: "前往登录" });
    expect(app.state().session).toBeUndefined(); expect(app.state().api.getCsrfToken()).toBe("");
    expect(document.querySelector(".wb-agent-workspace")).toBeNull(); expect(screen.queryByRole("dialog")).toBeNull();
    for (const privateText of ["PRIVATE_EXISTING_NOTE", "PRIVATE_SESSION_MESSAGE", "PRIVATE_PROPOSED_MEMORY", "PRIVATE_REPORT_HTML"])
      expect(document.body.innerHTML).not.toContain(privateText);
    await app.go(diagnosis); await screen.findByRole("combobox", { name: "选择推理场景" });
    await followNav("日报档案"); await screen.findByRole("heading", { name: "日报档案", level: 1 });
    await app.go(`${diagnosis}?view=analysis`);
    await screen.findByRole("heading", { name: "从负载与环境出发，用证据定位瓶颈并验证优化" });
    await followNav("研究查询"); await screen.findByRole("link", { name: "前往登录" });
    expect(screen.queryByRole("region", { name: "个人 Agent 研究工作区" })).toBeNull();
  });
});
