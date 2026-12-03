// @vitest-environment jsdom
import { StrictMode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Link, MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import SiteLayout from "./SiteLayout";
import { WorkbenchSessionProvider } from "../pages/WorkbenchSession";
import { safeNextPath } from "../pages/workbench-navigation";

const member = { user_id: "a", github_id: 11, github_login: "controlled-a", is_admin: false, status: "active", daily_generation_limit: 5, active_job_limit: 1 };
const session = { authenticated: true, member, csrf_token: "controlled-csrf", expires_at: "2099-01-01T00:00:00Z" };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const anonymous = () => json({ detail: { code: "authentication_required" } }, 401);
let fetcher: ReturnType<typeof vi.fn>;
function Page() { const location = useLocation(); return <><p data-testid="page-location">{location.pathname + location.search}</p><Link to="/reports">前往日报档案</Link></>; }
function show(path = "/topics/aclgraph", strict = false) {
  const tree = <WorkbenchSessionProvider><SiteLayout days={[]}><Page /></SiteLayout></WorkbenchSessionProvider>;
  return render(<MemoryRouter initialEntries={[path]}>{strict ? <StrictMode>{tree}</StrictMode> : tree}</MemoryRouter>);
}
const header = () => within(screen.getByRole("banner"));
beforeEach(() => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "enabled"); vi.stubEnv("VITE_WORKBENCH_ORIGIN", "");
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  fetcher = vi.fn().mockImplementation(async () => anonymous()); vi.stubGlobal("fetch", fetcher);
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); vi.restoreAllMocks(); });

describe("shared same-origin login entry", () => {
  it.each(["/", "/reports", "/reports/2026-11-28?version=abc&section=chapter-3", "/topics/aclgraph", "/group-mods/mod-1", "/research?study=s1&job=j1&token=discard"])("offers login without restricting the public page at %s", async (path) => {
    show(path); const link = await header().findByRole("link", { name: "登录" });
    const href = new URL(link.getAttribute("href")!, "https://workbench.example.org");
    const [pathname, query] = path.split("?");
    expect(href.pathname).toBe("/login"); expect(href.searchParams.get("next")).toBe(safeNextPath(pathname + (query ? "?" + query : "")));
    expect(screen.getByTestId("page-location").textContent).toBe(path);
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull();
    expect(fetcher.mock.calls.map(([input]) => input)).toEqual(["/api/session"]);
  });
  it("automatically adopts login from another tab and keeps the current public route", async () => {
    show(); await header().findByRole("link", { name: "登录" });
    fetcher.mockResolvedValue(json(session));
    await act(async () => { fireEvent(window, new Event("focus")); fireEvent(window, new Event("pageshow")); fireEvent(document, new Event("visibilitychange")); });
    await header().findByLabelText("账号菜单 @controlled-a"); expect(fetcher).toHaveBeenCalledTimes(2);
    expect(header().queryByRole("link", { name: "登录" })).toBeNull();
    expect(screen.getByTestId("page-location").textContent).toBe("/topics/aclgraph");
  });
  it.each([false, true])("reuses the account menu for real logout semantics (all=%s)", async (all) => {
    fetcher.mockResolvedValueOnce(json(session)); show("/reports");
    fireEvent.click(await header().findByLabelText("账号菜单 @controlled-a"));
    expect(header().queryByRole("link", { name: "管理后台" })).toBeNull();
    fetcher.mockImplementation(async (path) => String(path).startsWith("/api/session/logout") ? new Response(null, { status: 204 }) : anonymous());
    fireEvent.click(header().getByRole("button", { name: all ? "退出所有设备" : "退出当前设备" }));
    await screen.findByText(all ? "已退出所有设备。" : "已退出当前设备。");
    const request = fetcher.mock.calls.find(([path]) => path === (all ? "/api/session/logout-all" : "/api/session/logout"));
    expect(request?.[1].headers["X-CSRF-Token"]).toBe("controlled-csrf");
    await header().findByRole("link", { name: "登录" });
    expect(screen.getByTestId("page-location").textContent).toBe("/reports");
  });
  it("retains an unconfirmed logout and exposes only its explicit retry", async () => {
    fetcher.mockResolvedValueOnce(json(session)); show(); fireEvent.click(await header().findByLabelText("账号菜单 @controlled-a"));
    fetcher.mockRejectedValue(new TypeError("raw logout token=private")); fireEvent.click(header().getByRole("button", { name: "退出当前设备" }));
    const retry = await screen.findByRole("button", { name: "重试退出" });
    expect(header().queryByRole("link", { name: "登录" })).toBeNull(); expect(header().getByLabelText("退出尚未确认")).toBeTruthy();
    const before = fetcher.mock.calls.length; fireEvent(window, new Event("focus")); expect(fetcher.mock.calls).toHaveLength(before);
    fetcher.mockResolvedValue(new Response(null, { status: 204 })); fireEvent.click(retry);
    await screen.findByText("已退出当前设备。"); await header().findByRole("link", { name: "登录" });
    expect(document.body.textContent).not.toContain("token=private");
  });
});

describe("non-research login feedback", () => {
  it.each([
    [403, "member_not_allowed", "GitHub @controlled-a：当前 GitHub 账号尚未开通研究权限，请联系管理员。"],
    [403, "member_disabled", "GitHub @controlled-a：当前账号已停用，请联系管理员。"],
    [401, "session_expired", "登录会话已过期，请重新登录。"],
    [401, "session_revoked", "登录会话已失效，请重新登录。"],
    [401, "oauth_failed", "本次 GitHub 登录未完成，请重新登录。"],
    [503, "github_unavailable", "GitHub 登录暂不可用，请稍后重新登录。"],
  ])("keeps one-use %s/%s visible across anonymous rechecks and navigation", async (status, code, notice) => {
    fetcher.mockResolvedValueOnce(json({ detail: { code, github_login: "controlled-a", message: "raw token=private" } }, Number(status)));
    show("/topics/aclgraph", true); await screen.findByText(String(notice)); expect(fetcher).toHaveBeenCalledTimes(1);
    await act(async () => { fireEvent(window, new Event("focus")); }); expect(fetcher).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByRole("link", { name: "前往日报档案" }));
    expect(screen.getByText(String(notice))).toBeTruthy(); expect(screen.queryByRole("button", { name: "重试" })).toBeNull();
    const link = header().getByRole("link", { name: "登录" }); expect(link.getAttribute("href")).toContain(encodeURIComponent("/reports"));
    expect(document.body.textContent).not.toContain("token=private");
  });
  it.each(["network", "service"])("shows a safe %s failure and removes retry on recovery", async (kind) => {
    if (kind === "network") fetcher.mockRejectedValue(new TypeError("raw endpoint token=private"));
    else fetcher.mockResolvedValue(json({ detail: { code: "auth_unavailable", message: "raw endpoint token=private" } }, 503));
    show("/group-mods/mod-1"); const retry = await screen.findByRole("button", { name: "重试" });
    expect(screen.getByRole("alert").textContent).toContain(kind === "network" ? "无法连接登录服务" : "登录服务暂时不可用");
    expect(document.body.textContent).not.toContain("token=private");
    fetcher.mockResolvedValue(json(session)); fireEvent.click(retry); await header().findByLabelText("账号菜单 @controlled-a");
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull(); expect(screen.queryByLabelText("账号状态")).toBeNull();
    expect(screen.getByTestId("page-location").textContent).toBe("/group-mods/mod-1");
  });
});

describe("Pages stays outside the private session origin", () => {
  it.each(["/", "/reports/2026-11-28?version=abc", "/topics/aclgraph", "/group-mods/mod-1", "/research?study=s1&job=j1"])("uses only the configured fixed host from %s", async (path) => {
    vi.stubEnv("VITE_WORKBENCH_MODE", ""); vi.stubEnv("VITE_WORKBENCH_ORIGIN", "https://research.example.org"); show(path);
    const link = header().getByRole("link", { name: "登录" }); const href = new URL(link.getAttribute("href")!);
    expect(href.href).toBe("https://research.example.org/#/login");
    await act(async () => { fireEvent(window, new Event("focus")); fireEvent(window, new Event("pageshow")); }); expect(fetcher).not.toHaveBeenCalled();
    expect(screen.queryByLabelText(/账号菜单 @/)).toBeNull();
  });
  it.each(["", "http://example.org", "https://name:secret@example.org", "https://example.org/path", "https://example.org/?token=x", "https://temporary.trycloudflare.com", "https://a.trycloudflare.com.", "https:evil.com", "https://example.org.\n", "https://trycloudflare.com"])("offers no local or unsafe auth request for configuration %s", (configured) => {
    vi.stubEnv("VITE_WORKBENCH_MODE", ""); vi.stubEnv("VITE_WORKBENCH_ORIGIN", configured); show("/");
    expect(header().queryByRole("link", { name: "登录" })).toBeNull(); expect(screen.getByText("登录暂不可用，请联系管理员。")).toBeTruthy();
    expect(fetcher).not.toHaveBeenCalled(); expect(document.querySelector('a[href^="/auth/"]')).toBeNull();
  });
});
