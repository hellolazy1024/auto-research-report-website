// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import WorkbenchSelectionAssistant from "./WorkbenchSelectionAssistant";
import { useAgentSelection } from "../pages/AgentSelectionContext";
import type { WorkbenchSessionState } from "../pages/WorkbenchSession";
import type { WorkbenchAgentWorkspaceProps } from "../pages/WorkbenchAgentWorkspace";
import { WorkbenchApi, WorkbenchError } from "../pages/workbench-api";

const fixture = vi.hoisted(() => ({ state: null as WorkbenchSessionState | null, clear: undefined as (() => void) | undefined, mounts: vi.fn() }));
vi.mock("../pages/WorkbenchSession", () => ({ useWorkbenchSession: () => fixture.state }));
vi.mock("../pages/WorkbenchAgentWorkspace", () => ({ default: (props: WorkbenchAgentWorkspaceProps) => { fixture.mounts(props); return <p>工作台选文：{props.initialSelection?.quote}</p>; } }));
const reference = { id: "selected", kind: "public_selection" as const, label: "日报选文", dailyReportId: `daily:2026-12-02@${"a".repeat(64)}`, anchor: "pub-sel:v1?ptr=%2Fintro%2F0&s=0&e=2" };
function Reader() {
  const bridge = useAgentSelection(), navigate = useNavigate();
  return <><button onClick={() => bridge?.openSelection(reference, "只在本地的选文")}>送入</button><button onClick={() => bridge?.openSelection({ id: "private", kind: "section", label: "报告", reportId: "r1", studyId: "p1" }, "私人选文")}>私人送入</button><button onClick={() => navigate("/topics")}>换页</button></>;
}
function tree() { return <MemoryRouter initialEntries={["/reports/latest"]}><WorkbenchSelectionAssistant><Reader /></WorkbenchSelectionAssistant></MemoryRouter>; }
beforeEach(() => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "enabled");
  fixture.mounts.mockClear(); fixture.clear = undefined;
  fixture.state = { api: new WorkbenchApi(), session: { csrf_token: "fixture-csrf", member: { user_id: "owner-a", authz_version: 1 } }, checking: false, validating: false, checkError: "", notifyAuthRejected: vi.fn(), onClearMemory: (callback: () => void) => { fixture.clear = callback; return () => {}; } } as unknown as WorkbenchSessionState;
});
afterEach(() => { cleanup(); vi.unstubAllEnvs(); });
it("opens the existing workspace only on explicit action and clears on navigation", async () => {
  render(tree()); expect(fixture.mounts).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "送入" }));
  expect(await screen.findByText("工作台选文：只在本地的选文")).toBeTruthy();
  expect(fixture.mounts.mock.lastCall?.[0].initialSelection.reference).toEqual(reference);
  fireEvent.click(screen.getByRole("button", { name: "换页" }));
  expect(screen.queryByRole("dialog", { name: "小马 AI 检索" })).toBeNull();
});
it("resizes without remounting the workspace or losing selection and restores the default size", async () => {
  render(tree()); fireEvent.click(screen.getByRole("button", { name: "送入" }));
  await screen.findByText("工作台选文：只在本地的选文");
  const dialog = screen.getByRole("dialog", { name: "小马 AI 检索" });
  const resize = screen.getByRole("button", { name: "调整小马 AI 窗口大小" });
  vi.spyOn(dialog, "getBoundingClientRect").mockReturnValue({ x: 200, y: 100, width: 640, height: 500, right: 840, bottom: 600, top: 100, left: 200, toJSON() {} });
  vi.spyOn(screen.getByRole("button", { name: "打开小马 AI 检索" }), "getBoundingClientRect").mockReturnValue({ x: 750, y: 620, width: 90, height: 48, right: 840, bottom: 668, top: 620, left: 750, toJSON() {} });
  const originalApi = fixture.mounts.mock.lastCall![0].api;
  const originalDraft = fixture.mounts.mock.lastCall![0].initialSelection;
  fireEvent.keyDown(resize, { key: "ArrowLeft" });
  expect(dialog.style.width).toBe("656px");
  fireEvent.keyDown(resize, { key: "ArrowUp" });
  expect(dialog.style.height).toBe("516px");
  expect(fixture.mounts.mock.lastCall![0].api).toBe(originalApi);
  expect(fixture.mounts.mock.lastCall![0].initialSelection).toBe(originalDraft);
  fireEvent.click(screen.getByRole("button", { name: "关闭 AI 检索" }));
  fireEvent.click(screen.getByRole("button", { name: "打开小马 AI 检索" }));
  expect(screen.getByRole("dialog", { name: "小马 AI 检索" }).style.height).toBe("516px");
  fireEvent.keyDown(screen.getByRole("button", { name: "调整小马 AI 窗口大小" }), { key: "Home" });
  expect(screen.getByRole("dialog", { name: "小马 AI 检索" }).style.width).toBe("");
});

it("clears private draft immediately on the shared auth-memory signal", async () => {
  render(tree()); fireEvent.click(screen.getByRole("button", { name: "送入" }));
  await screen.findByText("工作台选文：只在本地的选文");
  act(() => fixture.clear?.());
  expect(screen.queryByText(/只在本地的选文/)).toBeNull();
});
it("opens private selections in their owning project before applying the reference", async () => {
  render(tree()); fireEvent.click(screen.getByRole("button", { name: "私人送入" }));
  await screen.findByText("工作台选文：私人选文");
  expect(fixture.mounts.mock.lastCall?.[0].researchSearch).toBe("?project=p1");
});
it("anonymous users get a login state without mounting the private workspace", () => {
  fixture.state = null; render(tree()); fireEvent.click(screen.getByRole("button", { name: "送入" }));
  expect(screen.getByRole("link", { name: "登录工作台" })).toBeTruthy(); expect(fixture.mounts).not.toHaveBeenCalled();
});
it("account changes discard the previous selection before the next workspace opens", async () => {
  const view = render(tree()); fireEvent.click(screen.getByRole("button", { name: "送入" }));
  await screen.findByText("工作台选文：只在本地的选文");
  fixture.state = { ...fixture.state!, session: { ...fixture.state!.session!, member: { ...fixture.state!.session!.member, user_id: "owner-b" } } };
  view.rerender(tree());
  expect(screen.queryByText(/只在本地的选文/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "打开小马 AI 检索" }));
  await screen.findByText("工作台选文：");
  expect(fixture.mounts.mock.lastCall?.[0].initialSelection).toBeUndefined();
});
it("private result navigation opens the reader route and closes the floating workspace", async () => {
  render(tree()); fireEvent.click(screen.getByRole("button", { name: "送入" }));
  await screen.findByText("工作台选文：只在本地的选文");
  act(() => fixture.mounts.mock.lastCall?.[0].onNavigate("/research?view=reports&job=report-1&section=%2Fsections%2F0"));
  expect(screen.queryByRole("dialog", { name: "小马 AI 检索" })).toBeNull();
});
it("static public mode does not mount or promise a backend assistant", () => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "public"); render(tree()); fireEvent.click(screen.getByRole("button", { name: "送入" }));
  expect(screen.queryByRole("button", { name: "打开小马 AI 检索" })).toBeNull(); expect(fixture.mounts).not.toHaveBeenCalled();
});
it("refreshes floating credentials without cancelling requests and forwards authentication rejection", async () => {
  const view = render(tree()); fireEvent.click(screen.getByRole("button", { name: "送入" }));
  await screen.findByText("工作台选文：只在本地的选文");
  const api: WorkbenchApi = fixture.mounts.mock.lastCall![0].api;
  expect(api).not.toBe(fixture.state!.api);
  expect(api.getCsrfToken()).toBe("fixture-csrf");
  const cancel = vi.spyOn(api, "cancelPending");
  fixture.state = { ...fixture.state!, session: { ...fixture.state!.session!, csrf_token: "refreshed-csrf" } };
  view.rerender(tree());
  expect(fixture.mounts.mock.lastCall![0].api).toBe(api);
  expect(api.getCsrfToken()).toBe("refreshed-csrf");
  expect(cancel).not.toHaveBeenCalled();
  const error = new WorkbenchError("expired", "session_expired", 401);
  api.notifySessionRejected(error);
  expect(fixture.state!.notifyAuthRejected).toHaveBeenCalledWith(error);
  act(() => fixture.clear?.());
  expect(api.getCsrfToken()).toBe("");
  expect(api.getSessionOwner()).toBe("");
  expect(cancel).toHaveBeenCalled();
  expect(screen.queryByRole("dialog", { name: "小马 AI 检索" })).toBeNull();
});


it("opens the supported full workspace route and retains the active session", async () => {
  render(tree()); fireEvent.click(screen.getByRole("button", {name:"送入"}));
  await screen.findByText("工作台选文：只在本地的选文");
  expect(screen.getByRole("link",{name:"完整工作台"}).getAttribute("href")).toBe("/research");
  act(()=>fixture.mounts.mock.lastCall?.[0].onNavigate("/research?session=one-session"));
  expect(screen.getByRole("link",{name:"完整工作台"}).getAttribute("href")).toBe("/research?session=one-session");
  fireEvent.click(screen.getByRole("link",{name:"完整工作台"}));
  expect(screen.queryByRole("dialog",{name:"小马 AI 检索"})).toBeNull();
});
