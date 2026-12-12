// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { StrictMode } from "react";
import { HashRouter, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AuthLoginPage from "./AuthLoginPage";
import AuthRegisterPage from "./AuthRegisterPage";
import DocxPreview from "./DocxPreview";
import App from "../App";
import SiteLayout from "../shell/SiteLayout";
import { WorkbenchSessionProvider, useWorkbenchSession, type WorkbenchSessionState } from "./WorkbenchSession";
import WorkbenchAdmin from "./WorkbenchAdmin";
import { QueueTable, UsageTable, AuditTable } from "./WorkbenchAdminTables";
import { AllGenerationTable, ReportArchiveTable } from "./WorkbenchResearchTables";
import { usernameError, passwordError, displayNameError } from "./auth-validation";
import type { Member, Session } from "./workbench-api";

const local: Member = { user_id: "local-user-123456789", auth_provider: "local", github_id: null, github_login: null, username: "Alice.dev_1", display_name: "Alice", is_admin: false, status: "active", daily_generation_limit: 5, active_job_limit: 1 };
const github: Member = { ...local, user_id: "github-user", auth_provider: "github", github_id: 123, github_login: "octocat", username: "octocat", display_name: "octocat" };
const sessionFor = (member = local): Session => ({ authenticated: true, member, csrf_token: "a".repeat(64), expires_at: "2099-01-01T00:00:00Z" });
const json = (value: unknown, status = 200, headers = {}) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json", ...headers } });
const anonymous = () => json({ detail: { code: "authentication_required" } }, 401);
let fetcher: ReturnType<typeof vi.fn>, sessionReply: () => Response | Promise<Response>;
let authReply: (path: string, options: RequestInit) => Response | Promise<Response>;
let otherReply: ((path: string, options: RequestInit) => Response | Promise<Response>) | undefined;
let latestState: WorkbenchSessionState | null;
function Probe() {
  const location = useLocation(); latestState = useWorkbenchSession();
  return <><output data-testid="location">{location.pathname + location.search}</output><output data-testid="identity">{latestState?.session?.member.username ?? "anonymous"}</output></>;
}
function Admin() { const state = useWorkbenchSession(); return state?.session ? <WorkbenchAdmin api={state.api} available readOnly={state.session.member.read_only} /> : null; }
function TestApp() {
  return <WorkbenchSessionProvider><SiteLayout days={[]}><Probe /><Routes>
    <Route path="/login" element={<AuthLoginPage />} /><Route path="/register" element={<AuthRegisterPage />} />
    <Route path="/research/admin" element={<Admin />} /><Route path="*" element={<p>目标页面</p>} />
  </Routes></SiteLayout></WorkbenchSessionProvider>;
}
function show(path = "/login") { return render(<MemoryRouter initialEntries={[path]}><TestApp /></MemoryRouter>); }
const header = () => within(screen.getByRole("banner"));
const input = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label, { selector: "input" }), { target: { value } });
async function ready(register = false) {
  const button = await screen.findByRole("button", { name: register ? "注册并登录" : "登录" });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false)); return button;
}
function fillLogin() { input("用户名", "Alice.dev_1"); input("密码", "  password  "); }
function fillRegister(displayName = " Alice ") { fillLogin(); input("显示名称（选填）", displayName); input("确认密码", "  password  "); }
beforeEach(() => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "enabled"); vi.stubEnv("VITE_WORKBENCH_ORIGIN", "");
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  sessionReply = anonymous; otherReply = undefined; latestState = null;
  authReply = path => { const session = sessionFor(); sessionReply = () => json(session); return json(session, path.endsWith("register") ? 201 : 200); };
  fetcher = vi.fn((path: string, options: RequestInit = {}) => {
    if (path === "/api/session") return Promise.resolve(sessionReply());
    if (path.startsWith("/auth/local/")) return Promise.resolve(authReply(path, options));
    return Promise.resolve(otherReply ? otherReply(path, options) : json({}, 404));
  });
  vi.stubGlobal("fetch", fetcher);
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllEnvs(); vi.unstubAllGlobals(); vi.restoreAllMocks(); window.history.replaceState({}, "", "/"); });

describe("unified account header", () => {
  it("links to the hash login page with sanitized research context", async () => {
    window.location.hash = "#/research?study=s1&job=j1&token=discard"; render(<HashRouter><TestApp /></HashRouter>);
    const link = await header().findByRole("link", { name: "登录" });
    expect(link.getAttribute("href")).toBe("#/login?next=%2Fresearch%3Fstudy%3Ds1%26job%3Dj1");
    expect(link.querySelector(".lucide-log-in")).toBeTruthy(); expect(link.querySelector(".lucide-github")).toBeNull();
  });
  it.each([github, local, { ...local, display_name: local.username }, { ...github, github_login: "" }])("shows source and initial without any avatar image for $auth_provider/$display_name", async member => {
    sessionReply = () => json(sessionFor(member)); show("/research");
    const isGithub = member.auth_provider === "github", name = isGithub ? `@${member.github_login || member.username}` : member.display_name;
    const summary = await header().findByLabelText(`账号菜单 ${isGithub ? name : member.username}`);
    expect(summary.textContent).toContain(name); expect(summary.querySelector(".wb-avatar-initial")?.textContent).toBe(isGithub ? "O" : "A");
    fireEvent.click(summary); expect(header().getByText(isGithub ? "GitHub" : "本地账号")).toBeTruthy();
    if (!isGithub && member.display_name !== member.username) expect(header().getByText(`@${member.username}`)).toBeTruthy();
    expect(header().queryByRole("img")).toBeNull(); expect(summary.querySelector("img")).toBeNull(); expect(summary.querySelector(".lucide-github")).toBeNull(); expect(header().getByRole("navigation", { name: "账号操作" }).textContent).not.toContain("null");
  });
  it.each(["https://workbench.example.org", "", "http://unsafe.example.org"])("uses only the fixed public login entry or unavailable fallback (%s)", configured => {
    vi.stubEnv("VITE_WORKBENCH_MODE", ""); vi.stubEnv("VITE_WORKBENCH_ORIGIN", configured); show("/reports");
    if (configured.startsWith("https:")) expect(header().getByRole("link", { name: "登录" }).getAttribute("href")).toBe("https://workbench.example.org/#/login");
    else { expect(header().queryByRole("link", { name: "登录" })).toBeNull(); expect(header().getByLabelText("登录").tagName).toBe("SUMMARY"); expect(header().getByText("登录暂不可用，请联系管理员。")).toBeTruthy(); }
    expect(fetcher).not.toHaveBeenCalled();
  });
});

describe("local login", () => {
  it.each([false, true])("keeps Bob's UI and CSRF after abandoning Alice's slow hash-route login (StrictMode=%s)", async strict => {
    let resolveAlice!: (response: Response) => void;
    const bob = { ...local, user_id: "bob", username: "Bob", display_name: "Bob" };
    const bobSession = { ...sessionFor(bob), csrf_token: "bob-csrf" };
    authReply = path => path.endsWith("login") ? new Promise(done => { resolveAlice = done; }) : json(bobSession, 201);
    otherReply = () => json({ id: "s1", name: "测试研究", description: "", createdAt: "2026-12-01T00:00:00Z", updatedAt: "2026-12-01T00:00:00Z", reportCount: 0, activeJobCount: 0 });
    window.location.hash = "#/login";
    render(<HashRouter>{strict ? <StrictMode><TestApp /></StrictMode> : <TestApp />}</HashRouter>);
    const button = await ready(); fillLogin(); fireEvent.click(button);
    const aliceSignal = fetcher.mock.calls.find(([path]) => path === "/auth/local/login")![1].signal as AbortSignal;
    fireEvent.click(screen.getByRole("link", { name: "立即注册" }));
    const register = await ready(true); expect(aliceSignal.aborted).toBe(true);
    fillRegister("Bob"); input("用户名", "Bob"); sessionReply = () => json(bobSession); fireEvent.click(register);
    await waitFor(() => expect(screen.getByTestId("identity").textContent).toBe("Bob"));
    await header().findByLabelText("账号菜单 Bob");
    await act(async () => { resolveAlice(json(sessionFor())); });
    expect(screen.getByTestId("identity").textContent).toBe("Bob"); expect(screen.getByTestId("location").textContent).toBe("/research");
    await latestState!.api.createStudy("测试研究", "", "operation");
    expect(fetcher.mock.calls.find(([path]) => path === "/api/research/studies")![1].headers["X-CSRF-Token"]).toBe("bob-csrf");
  });
  it.each(["cancel", "logout", "logout-all"])("does not restore UI or credentials when slow login resolves after %s", async action => {
    let resolveAlice!: (response: Response) => void;
    authReply = () => new Promise(done => { resolveAlice = done; });
    show(); const button = await ready(); fillLogin(); fireEvent.click(button);
    const api = latestState!.api;
    await act(async () => { if (action === "cancel") latestState!.cancelLocalAuth(); else await latestState!.logout(action === "logout-all"); });
    expect(fetcher.mock.calls.find(([path]) => path === "/auth/local/login")![1].signal.aborted).toBe(true);
    await act(async () => { resolveAlice(json(sessionFor())); });
    expect(screen.getByTestId("identity").textContent).toBe("anonymous"); expect(latestState!.session).toBeUndefined();
    expect(screen.getByTestId("location").textContent).toBe("/login"); expect(header().queryByLabelText(/账号菜单/)).toBeNull();
    const count = fetcher.mock.calls.length;
    await expect(api.createStudy("测试研究", "", "operation")).rejects.toMatchObject({ code: "authentication_required" });
    expect(fetcher).toHaveBeenCalledTimes(count);
  });
  it("cancels pending local authentication when the provider unmounts", async () => {
    let resolveAlice!: (response: Response) => void;
    authReply = () => new Promise(done => { resolveAlice = done; });
    const view = show(); await ready();
    const api = latestState!.api;
    let rejected!: Promise<void>;
    await act(async () => { rejected = expect(latestState!.loginLocal("Alice", "password")).rejects.toMatchObject({ name: "AbortError" }); });
    view.unmount();
    await act(async () => { await rejected; resolveAlice(json(sessionFor())); });
    expect(fetcher.mock.calls.find(([path]) => path === "/auth/local/login")![1].signal.aborted).toBe(true);
    await expect(api.logout()).rejects.toMatchObject({ code: "authentication_required" });
  });
  it("coordinates single-flight auth centrally and does not cancel it when an idle auth page unmounts", async () => {
    const resolves: ((response: Response) => void)[] = [];
    authReply = () => new Promise(done => resolves.push(done));
    show(); await ready();
    let alice!: Promise<void>, bob!: Promise<Session>;
    await act(async () => {
      alice = expect(latestState!.loginLocal("Alice", "password")).rejects.toMatchObject({ name: "AbortError" });
      bob = latestState!.registerLocal("Bob", "password");
      await alice;
    });
    fireEvent.click(screen.getByRole("link", { name: "立即注册" })); await ready(true);
    const bobSignal = fetcher.mock.calls.find(([path]) => path === "/auth/local/register")![1].signal as AbortSignal;
    expect(bobSignal.aborted).toBe(false);
    const bobSession = { ...sessionFor({ ...local, user_id: "bob", username: "Bob", display_name: "Bob" }), csrf_token: "bob-csrf" };
    await act(async () => { resolves[1](json(bobSession)); await bob; resolves[0](json(sessionFor())); });
    expect(screen.getByTestId("identity").textContent).toBe("Bob");
  });
  it.each(["", "?next=%2Freports%3Fversion%3Dabc"])("adopts the session and replaces the route on success (%s)", async search => {
    show("/login" + search); const button = await ready(); fillLogin(); fireEvent.click(button);
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe(search ? "/reports?version=abc" : "/research"));
    expect(screen.getByTestId("identity").textContent).toBe(local.username); await header().findByLabelText(`账号菜单 ${local.username}`);
    const request = fetcher.mock.calls.find(([path]) => path === "/auth/local/login")!;
    expect(JSON.parse(request[1].body)).toEqual({ username: "Alice.dev_1", password: "  password  " });
    expect(request[1].headers).toEqual({ "Content-Type": "application/json" }); expect(latestState?.message).toBe(""); expect(latestState?.checkError).toBe("");
  });
  it("preserves safe next in GitHub and registration links", async () => {
    show("/login?next=%2Fresearch%3Fstudy%3Ds1%26job%3Dj1"); await ready();
    const href = screen.getByRole("link", { name: "使用 GitHub 账号登录" }).getAttribute("href")!;
    expect(new URL(href, "https://workbench.example.org").searchParams.get("return_to")).toBe("/#/research?study=s1&job=j1");
    expect(screen.getByRole("link", { name: "立即注册" }).getAttribute("href")).toBe("/register?next=%2Fresearch%3Fstudy%3Ds1%26job%3Dj1");
    expect(header().getByRole("link", { name: "登录" }).getAttribute("href")).toBe("/login?next=%2Fresearch%3Fstudy%3Ds1%26job%3Dj1");
  });
  it("supports accessible show/hide and prevents empty submission", async () => {
    show(); fireEvent.click(await ready()); expect(screen.getByRole("alert").textContent).toBe("请输入用户名和密码。");
    expect(fetcher.mock.calls.some(([path]) => path.startsWith("/auth/local"))).toBe(false);
    const toggle = screen.getByRole("button", { name: "显示密码" }); expect(toggle.getAttribute("type")).toBe("button");
    fireEvent.click(toggle); expect(screen.getByLabelText("密码").getAttribute("type")).toBe("text"); expect(screen.getByRole("button", { name: "隐藏密码" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(toggle); expect(screen.getByLabelText("密码").getAttribute("type")).toBe("password");
  });
  it("disables submission while checking and while a request is in flight", async () => {
    let resolveCheck!: (response: Response) => void, resolveLogin!: (response: Response) => void;
    sessionReply = () => new Promise(done => { resolveCheck = done; }); authReply = () => new Promise(done => { resolveLogin = done; });
    show(); expect((screen.getByRole("button", { name: "登录" }) as HTMLButtonElement).disabled).toBe(true);
    await waitFor(() => expect(resolveCheck).toBeTypeOf("function"));
    await act(async () => { resolveCheck(anonymous()); }); const button = await ready(); fillLogin();
    fireEvent.click(button); fireEvent.submit(screen.getByRole("form", { name: "用户名密码登录" })); fireEvent.click(button);
    expect((screen.getByRole("button", { name: "正在登录…" }) as HTMLButtonElement).disabled).toBe(true);
    expect(fetcher.mock.calls.filter(([path]) => path === "/auth/local/login")).toHaveLength(1);
    await act(async () => { resolveLogin(json(sessionFor())); }); await waitFor(() => expect(screen.getByTestId("identity").textContent).toBe(local.username));
  });
  it.each([[401,"invalid_credentials","用户名或密码不正确"], [403,"member_disabled","当前账号已停用"], [403,"origin_rejected","无法验证请求来源"], [429,"account_locked","账号暂时锁定"], [429,"rate_limited","操作过于频繁"], [503,"auth_unavailable","登录服务尚未配置完成"]])("shows safe %s/%s form errors without losing the page", async (status, code, message) => {
    authReply = () => json({ detail: { code, message: "Traceback token=SECRET" } }, Number(status), { "Retry-After": "45" });
    show(); const button = await ready(); fillLogin(); fireEvent.click(button);
    const alert = await screen.findByRole("alert"); expect(alert.textContent).toContain(message); if (status === 429) expect(alert.textContent).toContain("45 秒后重试");
    expect(document.body.textContent).not.toMatch(/Traceback|SECRET/); expect(screen.getByTestId("location").textContent).toBe("/login"); expect(latestState?.message).toBe(""); await ready();
  });
  it.each(["network", "timeout"])("shows a safe %s failure", async kind => {
    authReply = () => kind === "network" ? Promise.reject(new TypeError("secret network token")) : new Promise(() => {});
    show(); const button = await ready(); fillLogin();
    if (kind === "timeout") vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    fireEvent.click(button);
    if (kind === "timeout") { await act(async () => { await vi.advanceTimersByTimeAsync(30_001); }); vi.useRealTimers(); }
    expect((await screen.findByRole("alert")).textContent).toContain(kind === "network" ? "无法连接登录服务" : "登录请求超时"); expect(document.body.textContent).not.toContain("secret network token");
  });
  it.each([["login", "before"], ["register", "before"], ["login", "during"], ["register", "during"]])("keeps pending %s alive when a focus check started %s auth returns anonymous", async (kind, timing) => {
    const register = kind === "register";
    show(`/${kind}?next=%2Freports%3Fversion%3Dabc`); const button = await ready(register);
    const cleared = vi.spyOn(latestState!.api, "clear");
    let resolveCheck!: (response: Response) => void, resolveAuth!: (response: Response) => void;
    sessionReply = () => new Promise(done => { resolveCheck = done; });
    authReply = () => new Promise(done => { resolveAuth = done; });
    if (timing === "before") await act(async () => { fireEvent(window, new Event("focus")); });
    if (register) fillRegister(); else fillLogin();
    fireEvent.click(button);
    if (timing === "during") await act(async () => { fireEvent(window, new Event("focus")); });
    expect(fetcher.mock.calls.filter(([path]) => path === "/api/session")).toHaveLength(2);
    const request = fetcher.mock.calls.find(([path]) => path === `/auth/local/${kind}`)!;
    expect(request[1].method).toBe("POST"); const signal = request[1].signal as AbortSignal;
    await act(async () => { resolveCheck(anonymous()); });
    expect(latestState?.validating).toBe(false); expect(screen.getByTestId("identity").textContent).toBe("anonymous");
    expect(signal.aborted).toBe(false); expect(cleared).not.toHaveBeenCalled();
    expect((screen.getByRole("button", { name: register ? "正在注册…" : "正在登录…" }) as HTMLButtonElement).disabled).toBe(true);
    const session = sessionFor(); sessionReply = () => json(session);
    await act(async () => { resolveAuth(json(session, register ? 201 : 200)); });
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/reports?version=abc"));
    expect(screen.getByTestId("identity").textContent).toBe(local.username); await header().findByLabelText(`账号菜单 ${local.username}`);
    expect(signal.aborted).toBe(false); expect(latestState?.message).toBe(""); expect(latestState?.checkError).toBe(""); expect(screen.queryAllByRole("alert")).toHaveLength(0);
  });
  it("keeps a newly accepted session when an earlier anonymous poll completes late", async () => {
    show(); const button = await ready(); let resolve!: (response: Response) => void;
    sessionReply = () => new Promise(done => { resolve = done; });
    await act(async () => { fireEvent(window, new Event("focus")); }); fillLogin(); fireEvent.click(button);
    await waitFor(() => expect(screen.getByTestId("identity").textContent).toBe(local.username));
    await act(async () => { resolve(anonymous()); }); expect(screen.getByTestId("identity").textContent).toBe(local.username); expect(screen.getByTestId("location").textContent).toBe("/research");
    expect(latestState?.checking).toBe(false); expect(latestState?.validating).toBe(false);
  });
  it("shows OAuth notices only inside the card and clears them on successful local login", async () => {
    sessionReply = () => json({ detail: { code: "oauth_failed", message: "SECRET" } }, 401); show(); await ready();
    expect(screen.getAllByText("本次 GitHub 登录未完成，请重新登录。")).toHaveLength(1); expect(screen.queryByLabelText("账号状态")).toBeNull();
    fillLogin(); fireEvent.click(screen.getByRole("button", { name: "登录" })); await waitFor(() => expect(screen.getByTestId("identity").textContent).toBe(local.username)); expect(latestState?.message).toBe("");
  });
  it("retries session failures inside the card and avoids GitHub prefixes for local disabled accounts", async () => {
    sessionReply = () => Promise.reject(new TypeError("SECRET")); show(); const retry = await screen.findByRole("button", { name: "重试" });
    expect(screen.queryByLabelText("账号状态")).toBeNull(); sessionReply = () => json({ detail: { code: "member_disabled", username: local.username, github_login: null } }, 403); fireEvent.click(retry);
    await screen.findByText("当前账号已停用，请联系管理员。"); expect(document.body.textContent).not.toContain("GitHub @");
  });
});

describe.each([false, true])("session concurrency (StrictMode=%s)", strict => {
  describe.each(["login", "register"])("local %s", kind => {
    it.each(["same turn", "during adoption", "after adoption"])("preserves Alice's CSRF when an older anonymous check finishes after auth (%s)", async timing => {
      window.location.hash = `#/${kind}`;
      render(<HashRouter>{strict ? <StrictMode><TestApp /></StrictMode> : <TestApp />}</HashRouter>);
      const button = await ready(kind === "register");
      let resolveCheck!: (response: Response) => void, resolveAuth!: (response: Response) => void;
      sessionReply = () => new Promise(done => { resolveCheck = done; });
      authReply = () => new Promise(done => { resolveAuth = done; });
      otherReply = () => new Response(null, { status: 204 });
      await act(async () => { fireEvent(window, new Event("focus")); });
      expect(resolveCheck).toBeTypeOf("function");
      if (kind === "register") fillRegister(); else fillLogin();
      fireEvent.click(button);
      const alice = { ...sessionFor(), csrf_token: "alice-csrf" };
      const stale = anonymous();
      // Body readers can settle independently of the response headers.
      stale.json = () => Promise.resolve({ detail: { code: "authentication_required" } });
      if (timing === "after adoption") {
        await act(async () => { resolveAuth(json(alice)); });
        expect(screen.getByTestId("identity").textContent).toBe(local.username);
        await act(async () => { resolveCheck(stale); });
      } else {
        await act(async () => {
          resolveAuth(json(alice));
          // Let login's body parsing advance so the stale rejection reaches the provider
          // between the API publishing CSRF and React accepting the new session.
          if (timing === "during adoption") for (let i = 0; i < 4; i++) await Promise.resolve();
          resolveCheck(stale);
        });
      }
      expect(screen.getByTestId("identity").textContent).toBe(local.username);
      expect(screen.getByTestId("location").textContent).toBe("/research");
      expect((await header().findByLabelText(`账号菜单 ${local.username}`)).textContent).toContain("Alice");
      await latestState!.api.logout();
      expect(fetcher.mock.calls.find(([path]) => path === "/api/session/logout")![1]).toMatchObject({ method: "POST", headers: { "X-CSRF-Token": "alice-csrf" } });
      expect(latestState?.message).toBe(""); expect(latestState?.checkError).toBe("");
    });
  });
});

describe("session adoption", () => {
  it("synchronizes the accepted identity and CSRF even when the client credentials were cleared", async () => {
    show(); await ready();
    otherReply = () => new Response(null, { status: 204 });
    await act(async () => {
      latestState!.api.clear();
      latestState!.acceptSession({ ...sessionFor(), csrf_token: "alice-csrf" });
    });
    expect(screen.getByTestId("identity").textContent).toBe(local.username);
    await latestState!.api.logout();
    expect(fetcher.mock.calls.find(([path]) => path === "/api/session/logout")![1].headers["X-CSRF-Token"]).toBe("alice-csrf");
  });
});

describe.each(["login", "register"])("logout during local %s", kind => {
  it.each([false, true])("revokes a server cookie before confirming logout (all=%s)", async all => {
    let resolveAuth!: (response: Response) => void, cookie = false;
    const alice = { ...sessionFor(), csrf_token: "server-csrf" };
    sessionReply = () => cookie ? json(alice) : anonymous();
    authReply = () => { cookie = true; return new Promise(done => { resolveAuth = done; }); };
    const logoutPath = `/api/session/${all ? "logout-all" : "logout"}`;
    otherReply = (path, options) => {
      expect(path).toBe(logoutPath);
      expect(options).toMatchObject({ method: "POST", headers: { "X-CSRF-Token": "server-csrf" } });
      cookie = false; return new Response(null, { status: 204 });
    };
    show(`/${kind}`); const button = await ready(kind === "register");
    if (kind === "register") fillRegister(); else fillLogin();
    fireEvent.click(button);
    await act(async () => { await latestState!.logout(all); });
    expect(fetcher.mock.calls.find(([path]) => path === `/auth/local/${kind}`)![1].signal.aborted).toBe(true);
    expect(fetcher.mock.calls.filter(([path]) => path === "/api/session")).toHaveLength(2);
    expect(fetcher.mock.calls.filter(([path]) => path === logoutPath)).toHaveLength(1);
    expect(latestState?.message).toBe(all ? "已退出所有设备。" : "已退出当前设备。");
    expect(latestState?.logoutRetry).toBeNull(); expect(cookie).toBe(false);
    await act(async () => { resolveAuth(json(alice)); fireEvent(window, new Event("focus")); });
    expect(fetcher.mock.calls.filter(([path]) => path === "/api/session")).toHaveLength(3);
    expect(screen.getByTestId("identity").textContent).toBe("anonymous");
    expect(header().queryByLabelText(/账号菜单/)).toBeNull();
    await expect(latestState!.api.logout()).rejects.toMatchObject({ code: "authentication_required" });
  });
  it("verifies a cookie from authentication started directly through the shared API", async () => {
    let resolveAuth!: (response: Response) => void;
    show(`/${kind}`); await ready(kind === "register");
    authReply = () => { sessionReply = () => json({ ...sessionFor(), csrf_token: "server-csrf" }); return new Promise(done => { resolveAuth = done; }); };
    otherReply = () => new Response(null, { status: 204 });
    await act(async () => {
      const api = latestState!.api;
      const auth = kind === "login" ? api.localLogin("Alice", "password") : api.localRegister("Alice", "password");
      const cancelled = expect(auth).rejects.toMatchObject({ name: "AbortError" });
      await latestState!.logout(false); await cancelled; resolveAuth(json(sessionFor()));
    });
    expect(fetcher.mock.calls.find(([path]) => path === "/api/session/logout")![1].headers["X-CSRF-Token"]).toBe("server-csrf");
    expect(latestState?.message).toBe("已退出当前设备。"); expect(latestState?.logoutRetry).toBeNull();
  });
  it("accepts a 401 from the revocation request as confirmation that the session is gone", async () => {
    let resolveAuth!: (response: Response) => void;
    authReply = () => { sessionReply = () => json({ ...sessionFor(), csrf_token: "server-csrf" }); return new Promise(done => { resolveAuth = done; }); };
    otherReply = () => anonymous();
    show(`/${kind}`); const button = await ready(kind === "register");
    if (kind === "register") fillRegister(); else fillLogin();
    fireEvent.click(button);
    await act(async () => { await latestState!.logout(false); resolveAuth(json(sessionFor())); });
    expect(fetcher.mock.calls.find(([path]) => path === "/api/session/logout")![1].headers["X-CSRF-Token"]).toBe("server-csrf");
    expect(latestState?.logoutRetry).toBeNull(); expect(latestState?.checking).toBe(false);
    expect(latestState?.message).toBe("登录会话已失效，请重新登录。");
    expect(screen.getByTestId("identity").textContent).toBe("anonymous");
  });
  it.each(["authentication_required", "session_expired", "session_revoked"])("confirms logout when the server reports %s", async code => {
    let resolveAuth!: (response: Response) => void;
    authReply = () => new Promise(done => { resolveAuth = done; });
    show(`/${kind}`); const button = await ready(kind === "register");
    if (kind === "register") fillRegister(); else fillLogin();
    fireEvent.click(button);
    sessionReply = () => json({ detail: { code } }, 401);
    await act(async () => { await latestState!.logout(false); resolveAuth(json(sessionFor())); });
    expect(fetcher.mock.calls.filter(([path]) => path === "/api/session")).toHaveLength(2);
    expect(fetcher.mock.calls.some(([path]) => path.startsWith("/api/session/logout"))).toBe(false);
    expect(latestState?.message).toBe("已退出当前设备。"); expect(latestState?.logoutRetry).toBeNull();
    expect(latestState?.checking).toBe(false); expect(screen.getByTestId("identity").textContent).toBe("anonymous");
  });
  it.each([[false, "network"], [true, "network"], [false, "server"], [false, "unexpected401"], [true, "logout"]] as const)("retries unconfirmed logout (all=%s, failure=%s)", async (all, failure) => {
    let resolveAuth!: (response: Response) => void, cookie = false, fail = true;
    const alice = { ...sessionFor(), csrf_token: "server-csrf" };
    authReply = () => { cookie = true; return new Promise(done => { resolveAuth = done; }); };
    show(`/${kind}`); const button = await ready(kind === "register");
    sessionReply = () => {
      if (fail && failure === "network") return Promise.reject(new TypeError("network unavailable"));
      if (fail && failure === "server") return json({ detail: { code: "unavailable" } }, 503);
      if (fail && failure === "unexpected401") return json({ detail: { code: "unexpected" } }, 401);
      return cookie ? json(alice) : anonymous();
    };
    const logoutPath = `/api/session/${all ? "logout-all" : "logout"}`;
    otherReply = (path, options) => {
      expect(path).toBe(logoutPath);
      expect(options.headers).toMatchObject({ "X-CSRF-Token": "server-csrf" });
      if (fail) return json({ detail: { code: "unavailable" } }, 503);
      cookie = false; return new Response(null, { status: 204 });
    };
    if (kind === "register") fillRegister(); else fillLogin();
    fireEvent.click(button);
    await act(async () => { await latestState!.logout(all); });
    expect(latestState?.logoutRetry).toBe(all); expect(cookie).toBe(true);
    expect(latestState?.message).toContain("退出请求尚未确认");
    expect(header().getByLabelText("退出尚未确认").textContent).toContain("退出待确认");
    expect(screen.getByTestId("identity").textContent).toBe("anonymous");
    const calls = fetcher.mock.calls.length;
    await act(async () => { resolveAuth(json(alice)); fireEvent(window, new Event("focus")); });
    expect(fetcher).toHaveBeenCalledTimes(calls);
    fail = false; fireEvent.click(screen.getByRole("button", { name: "重试退出" }));
    await screen.findByText(all ? "已退出所有设备。" : "已退出当前设备。");
    expect(latestState?.logoutRetry).toBeNull(); expect(latestState?.checking).toBe(false);
    expect(fetcher.mock.calls.filter(([path]) => path === "/api/session")).toHaveLength(failure === "logout" ? 2 : 3);
    expect(fetcher.mock.calls.filter(([path]) => path === logoutPath)).toHaveLength(failure === "logout" ? 2 : 1);
    expect(latestState?.message).toBe(all ? "已退出所有设备。" : "已退出当前设备。");
    expect(cookie).toBe(false); expect(screen.getByTestId("identity").textContent).toBe("anonymous");
    await act(async () => { fireEvent(window, new Event("focus")); });
    expect(screen.getByTestId("identity").textContent).toBe("anonymous");
  });
});

describe("open registration", () => {
  it("validates username, password and confirmation live without sending a request", async () => {
    show("/register"); await ready(true); input("用户名", "_bad"); expect(screen.getByLabelText("用户名").getAttribute("aria-invalid")).toBe("true");
    input("密码", "short"); expect(screen.getByText(/密码须为 8–128/)).toBeTruthy(); input("确认密码", "different"); expect(screen.getByText("两次输入的密码不一致。")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "注册并登录" })); expect(fetcher.mock.calls.some(([path]) => path.startsWith("/auth/local/"))).toBe(false);
    fillRegister(); expect(screen.queryAllByRole("alert")).toHaveLength(0);
    expect(screen.getByLabelText("显示名称（选填）").getAttribute("maxlength")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "显示确认密码" })); expect(screen.getByLabelText("确认密码").getAttribute("type")).toBe("text");
  });
  it("checks Unicode character/byte bounds and control characters without trimming passwords", () => {
    expect(passwordError(" ".repeat(8))).toBe(""); expect(passwordError("😀".repeat(128))).toBe(""); expect(passwordError("😀".repeat(129))).not.toBe(""); expect(passwordError("a".repeat(129))).not.toBe("");
    expect(displayNameError("Alice\u0000")).not.toBe(""); expect(displayNameError(" Alice\n")).toBe(""); expect(displayNameError("a".repeat(65))).not.toBe(""); expect(displayNameError(" Alice ")).toBe("");
    expect(displayNameError("\tAlice\t")).toBe(""); expect(displayNameError("\t\n")).toBe(""); expect(displayNameError("A\u0007B")).toBe("显示名称不能包含控制字符。");
    expect(displayNameError("\uFEFF")).toBe("");
    for (const name of ["Alice\uFEFFBob", "Alice\u202EBob", "Alice\u200B", "Alice\u0085"]) expect(displayNameError(name)).toBe("显示名称不能包含控制字符。");
    expect(displayNameError("😀".repeat(64))).toBe(""); expect(displayNameError("😀".repeat(65))).toBe("显示名称最多为 64 个字符。");
  });
  it.each([" Alice ", "   ", "\uFEFF", "\tAlice\t", "😀".repeat(64)])("registers with strict payload and immediately logs in (displayName=%s)", async displayName => {
    show("/register?next=%2Ftopics%2Faclgraph"); const button = await ready(true); fillRegister(displayName); fireEvent.click(button);
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/topics/aclgraph")); expect(screen.getByTestId("identity").textContent).toBe(local.username);
    const request = fetcher.mock.calls.find(([path]) => path === "/auth/local/register")!;
    expect(JSON.parse(request[1].body)).toEqual({ username: "Alice.dev_1", password: "  password  ", ...(displayName.trim() ? { displayName: displayName.trim() } : {}) });
    expect(request[1].headers).toEqual({ "Content-Type": "application/json" }); expect(JSON.parse(request[1].body).confirmPassword).toBeUndefined();
  });
  it.each([["😀".repeat(65), "显示名称最多为 64 个字符。"], ["A\u0007B", "显示名称不能包含控制字符。"]])("blocks invalid display name %j before submission", async (name, message) => {
    show("/register"); const button = await ready(true); fillRegister(name); fireEvent.click(button);
    expect(screen.getByRole("alert").textContent).toBe(message);
    expect(fetcher.mock.calls.some(([path]) => path.startsWith("/auth/local/"))).toBe(false);
  });
  it.each(["Alice\u202EBob", "Alice\u200B", "Alice\uFEFFBob", "Alice\u0085"])("rejects Unicode control characters in display name %j on #/register", async name => {
    window.location.hash = "#/register"; render(<HashRouter><TestApp /></HashRouter>);
    const button = await ready(true); fillRegister(name); fireEvent.click(button);
    expect(screen.getByRole("alert").textContent).toBe("显示名称不能包含控制字符。");
    expect(screen.getByLabelText("显示名称（选填）").getAttribute("aria-invalid")).toBe("true");
    expect(fetcher.mock.calls.some(([path]) => path.startsWith("/auth/local/"))).toBe(false);
    expect(window.location.hash).toBe("#/register");
  });
  it("keeps next in the return-to-login link and blocks duplicate registrations", async () => {
    let resolve!: (response: Response) => void; authReply = () => new Promise(done => { resolve = done; });
    show("/register?next=%2Fresearch%2Farchives"); const button = await ready(true); expect(screen.getByRole("link", { name: "返回登录" }).getAttribute("href")).toBe("/login?next=%2Fresearch%2Farchives");
    fillRegister(); fireEvent.click(button); fireEvent.submit(screen.getByRole("form", { name: "注册账号" }));
    expect((screen.getByRole("button", { name: "正在注册…" }) as HTMLButtonElement).disabled).toBe(true); expect(fetcher.mock.calls.filter(([path]) => path === "/auth/local/register")).toHaveLength(1);
    await act(async () => { resolve(json(sessionFor(), 201)); });
  });
  it.each([[409,"username_taken","该用户名已被使用"], [400,"invalid_input","输入内容不符合要求"], [429,"rate_limited","操作过于频繁"], [503,"auth_unavailable","登录服务尚未配置完成"]])("renders safe %s/%s errors", async (status, code, message) => {
    authReply = () => json({ detail: { code, message: "Traceback SECRET" } }, Number(status)); show("/register"); const button = await ready(true); fillRegister(); fireEvent.click(button);
    expect((await screen.findByRole("alert")).textContent).toContain(message); expect(document.body.textContent).not.toContain("SECRET"); await ready(true);
  });
});

describe.each(["login", "register"])("shared %s input and error contract", kind => {
  it.each([" Alice", "Alice ", " Alice "])("rejects username whitespace without silently trimming %j", async username => {
    expect(usernameError(username)).not.toBe(""); expect(usernameError("Alice")).toBe("");
    show(`/${kind}`); const button = await ready(kind === "register");
    if (kind === "register") fillRegister(); else fillLogin();
    input("用户名", username); fireEvent.click(button);
    expect(screen.getByRole("alert").textContent).toBe(kind === "login" ? "用户名不能包含首尾空格。" : usernameError(username));
    expect(fetcher.mock.calls.some(([path]) => path.startsWith("/auth/local/"))).toBe(false);
  });
  it.each([
    [503, "auth_unavailable", "登录服务尚未配置完成，请联系管理员。"],
    [408, "input_timeout", "提交超时，请重试。"],
    [400, "invalid_host", "请通过固定研究工作台地址访问。"],
  ])("uses exact safe copy for %s/%s", async (status, code, message) => {
    authReply = () => json({ detail: { code, message: "SECRET" } }, Number(status));
    show(`/${kind}`); const button = await ready(kind === "register");
    if (kind === "register") fillRegister(); else fillLogin();
    fireEvent.click(button); expect((await screen.findByRole("alert")).textContent).toBe(message);
  });
});

describe("auth routing and deployment modes", () => {
  it.each(["/login", "/register"])("renders legacy App %s while catalog remains pending", async route => {
    otherReply = () => new Promise(() => {});
    render(<MemoryRouter initialEntries={[route]}><WorkbenchSessionProvider><App /></WorkbenchSessionProvider></MemoryRouter>);
    await screen.findByRole("heading", { name: route === "/login" ? "登录" : "创建账号" });
    await ready(route === "/register");
    expect(fetcher.mock.calls.some(([path]) => String(path).includes("catalog.json"))).toBe(true);
    expect(screen.queryByText("正在加载日报档案…")).toBeNull();
    expect(screen.getByRole("form", { name: route === "/login" ? "用户名密码登录" : "注册账号" })).toBeTruthy();
  });
  it.each(["/login", "/register"])("redirects an authenticated visitor away from %s", async route => {
    sessionReply = () => json(sessionFor()); show(`${route}?next=%2Fresearch%2Farchives`);
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/research/archives")); expect(screen.queryByRole("form")).toBeNull();
  });
  it.each(["//evil.com", "https://evil.com", "javascript:alert(1)", "/\\evil.com", "%2F%2Fevil.com", "/login", "/register"])("falls back to /research after login for malicious next=%s", async next => {
    show("/login?next=" + encodeURIComponent(next)); const button = await ready();
    expect(new URL(screen.getByRole("link", { name: "使用 GitHub 账号登录" }).getAttribute("href")!, "https://test.org").searchParams.get("return_to")).toBe("/#/research");
    fillLogin(); fireEvent.click(button); await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/research"));
  });
  it.each(["/login", "/register"])("defaults authenticated %s visits with unsafe next to research", async route => {
    sessionReply = () => json(sessionFor()); show(`${route}?next=//evil.com`); await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/research"));
  });
  it.each(["/login", "/register"])("renders %s before catalog loading and hides the assistant", async route => {
    render(<MemoryRouter initialEntries={[route]}><WorkbenchSessionProvider><DocxPreview /></WorkbenchSessionProvider></MemoryRouter>);
    await screen.findByRole("heading", { name: route === "/login" ? "登录" : "创建账号" });
    expect(fetcher.mock.calls.some(([path]) => String(path).includes("catalog.json"))).toBe(false); expect(screen.queryByRole("button", { name: "向 AI 提问" })).toBeNull(); expect(document.querySelector(".auth-card script")).toBeNull();
  });
  it.each(["/login", "/register"])("uses the configured origin on static %s without local auth requests", async route => {
    vi.stubEnv("VITE_WORKBENCH_MODE", ""); vi.stubEnv("VITE_WORKBENCH_ORIGIN", "https://workbench.example.org"); show(route);
    expect(screen.getByRole("link", { name: route === "/login" ? "前往登录" : "前往注册" }).getAttribute("href")).toBe(`https://workbench.example.org/#${route}`);
    expect(screen.queryByRole("form")).toBeNull(); await act(async () => { fireEvent(window, new Event("focus")); }); expect(fetcher).not.toHaveBeenCalled();
  });
  it.each(["/login", "/register"])("shows an unavailable card when static %s has no valid origin", route => {
    vi.stubEnv("VITE_WORKBENCH_MODE", ""); vi.stubEnv("VITE_WORKBENCH_ORIGIN", "https://unsafe.example.org/path"); show(route);
    expect(within(screen.getByRole("main")).getByText("登录暂不可用，请联系管理员。")).toBeTruthy(); expect(screen.queryByRole("form")).toBeNull(); expect(fetcher).not.toHaveBeenCalled();
  });
});

describe("pure local member administration", () => {
  it("renders source and local identity and saves quota/disable actions without null links", async () => {
    let member = { ...local }; sessionReply = () => json(sessionFor({ ...local, user_id: "admin", is_admin: true }));
    otherReply = (path, options) => {
      if (path.startsWith("/api/admin/members?")) return json({ members: [member], next_offset: null });
      if (path === `/api/admin/members/${local.user_id}` && options.method === "PATCH") { member = { ...member, ...JSON.parse(options.body as string) }; return json({ member }); }
      return json({}, 404);
    };
    show("/research/admin"); const row = within(await screen.findByTestId(`member-row-${local.user_id}`)); expect(row.getByText("本地账号")).toBeTruthy(); expect(row.getByText(local.username)).toBeTruthy(); expect(row.getByText("Alice")).toBeTruthy(); expect(row.getByText(/账号 ID/)).toBeTruthy();
    expect(screen.getByRole("main").textContent).not.toContain("null"); expect(document.querySelector('a[href*="null"]')).toBeNull();
    fireEvent.change(row.getByRole("spinbutton", { name: /每日生成上限/ }), { target: { value: "9" } }); fireEvent.click(row.getByRole("button", { name: "保存上限" })); await row.findByText("上限已更新");
    fireEvent.click(row.getByRole("button", { name: "停用成员" })); const dialog = await screen.findByRole("dialog"); expect(dialog.textContent).toContain(local.username); expect(dialog.textContent).toContain("账号 ID"); expect(dialog.textContent).not.toContain("GitHub ID"); expect(dialog.textContent).not.toContain("null");
    fireEvent.click(within(dialog).getByRole("button", { name: "确认" })); await row.findByText("成员已停用");
    const patches = fetcher.mock.calls.filter(([, options]) => options.method === "PATCH"); expect(patches.map(([, options]) => JSON.parse(options.body))).toEqual([{ daily_generation_limit: 9, active_job_limit: 1 }, { status: "disabled" }]);
    expect(patches.every(([, options]) => options.headers["X-CSRF-Token"] === "a".repeat(64))).toBe(true);
  });
  it("shows local usernames in queue, usage, research and audit tables", () => {
    const identity = { githubLogin: null, username: local.username }, date = "2026-11-28T00:00:00Z";
    render(<><QueueTable items={[{ ...identity, id: "j", studyId: "s", ownerUserId: local.user_id, status: "queued" }]} />
      <UsageTable usage={{ day: "2026-11-28", items: [{ ...identity, userId: local.user_id, usage: {} }] }} />
      <AllGenerationTable entries={[{ ...identity, id: "j", studyId: "s", ownerId: local.user_id, number: 1, query: "问题", status: "complete", createdAt: date }]} available onRecord={() => {}} />
      <ReportArchiveTable entries={[{ ...identity, id: "j", studyId: "s", ownerId: local.user_id, number: 1, query: "问题", archived: true, contentReady: false }]} available onReport={() => {}} />
      <AuditTable items={[{ id: "event", action: "auth.local.login", actorUserId: local.user_id, actorGithubLogin: null, actorUsername: local.username, targetUserId: "target", targetGithubLogin: null, targetUsername: "Bob.dev_2", result: "ok" }]} /></>);
    expect(screen.getAllByText(local.username)).toHaveLength(5); expect(screen.getByText("Bob.dev_2")).toBeTruthy(); expect(screen.getByText("本地账号登录")).toBeTruthy(); expect(document.body.textContent).not.toContain("null");
  });
});

it("keeps real administrator reads available while disabling acceptance writes", async () => {
  sessionReply = () => json(sessionFor({ ...local, is_admin: true, read_only: true }));
  otherReply = (path) => path.startsWith("/api/admin/members?") ? json({ members: [local], next_offset: null }) : json({}, 404);
  show("/research/admin");
  const row = within(await screen.findByTestId(`member-row-${local.user_id}`));
  expect(screen.getByText(/只读验收账号/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "新增用户" })).toBeNull();
  expect((row.getByRole("button", { name: "停用成员" }) as HTMLButtonElement).disabled).toBe(true);
  expect((row.getByRole("spinbutton", { name: /每日生成上限/ }) as HTMLInputElement).disabled).toBe(true);
  expect((screen.getByRole("button", { name: "刷新" }) as HTMLButtonElement).disabled).toBe(false);
  expect(fetcher.mock.calls.filter(([, options]) => ["POST", "PATCH", "DELETE", "PUT"].includes(options.method))).toHaveLength(0);
});
