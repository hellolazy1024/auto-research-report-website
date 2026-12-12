// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import WorkbenchAdmin from "./WorkbenchAdmin";
import { WorkbenchApi, parseMember, type Member, type MemberPatch } from "./workbench-api";
import type { LocalFileLimits } from "./workbench-local-files-types";
const mib = 1048576;
const member: Member = { user_id: "a", auth_provider: "local", github_id: null, github_login: null, username: "quota-a", display_name: "Quota A", is_admin: false,
  status: "active", daily_generation_limit: 5, active_job_limit: 1, local_file_bytes_limit: 200 * mib, local_file_count_limit: 100 };
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });
let members: Member[], limits: LocalFileLimits, fetcher: ReturnType<typeof vi.fn>, loseWrite: boolean, defaultsFail: boolean, nextOffset: number | null;
beforeEach(() => {
  members = [{ ...member }, { ...member, user_id: "b", username: "quota-b" }];
  limits = { accountBytes: 200 * mib, accountFiles: 100, singleFileBytes: { pdf: 20 * mib, txt: 10 * mib, md: 10 * mib, html: 10 * mib } };
  loseWrite = defaultsFail = false; nextOffset = null;
  fetcher = vi.fn(async (input: string, options: RequestInit = {}) => {
    const url = new URL(input, "http://localhost"), method = options.method ?? "GET";
    if (url.pathname === "/api/session") return json({ authenticated: true, member: { ...member, is_admin: true }, csrf_token: "test-csrf", expires_at: "2099-01-01T00:00:00Z" });
    if (url.pathname === "/api/admin/members") return json({ members: url.searchParams.get("offset") === "100" ? members.slice(1) : nextOffset ? members.slice(0,1) : members, next_offset: url.searchParams.get("offset") === "100" ? null : nextOffset });
    if (url.pathname.startsWith("/api/admin/members/") && method === "PATCH") {
      const target = members.find(m => url.pathname.endsWith("/" + m.user_id))!;
      Object.assign(target, JSON.parse(String(options.body)));
      if (loseWrite) { loseWrite = false; throw new TypeError("response lost"); }
      return json({ member: target });
    }
    if (url.pathname === "/api/admin/local-files/limits") {
      if (defaultsFail) return json({ error: { code: "unavailable", message: "暂时不可用" } }, 503);
      if (method === "PUT") limits = JSON.parse(String(options.body));
      return json({ limits });
    }
    throw new Error("Unexpected " + method + " " + input);
  });
  vi.stubGlobal("fetch", fetcher);
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
const row = (id = "a") => within(screen.getByTestId("member-row-" + id));
const field = (name: string, id = "a") => row(id).getByRole("spinbutton", { name: new RegExp(name) }) as HTMLInputElement;
const edit = (name: string, value: string, id = "a") => fireEvent.change(field(name,id), { target: { value } });
const writes = () => fetcher.mock.calls.filter(([, options]) => options.method === "PATCH").map(([path, options]) => ({ path, patch: JSON.parse(String(options.body)) as MemberPatch }));
async function show(readOnly = false) {
  const api = new WorkbenchApi(); await api.session(); const view = render(<WorkbenchAdmin api={api} available readOnly={readOnly} />);
  await screen.findByTestId("member-row-a"); await waitFor(() => expect((screen.getByRole("button", { name: "刷新" }) as HTMLButtonElement).disabled).toBe(false)); return view;
}
async function save(id = "a") { fireEvent.click(row(id).getByRole("button", { name: "保存上限" })); await row(id).findByText("上限已更新"); await waitFor(() => expect((screen.getByRole("button", { name: "刷新" }) as HTMLButtonElement).disabled).toBe(false)); }
describe("member upload limits in the original table", () => {
  it("shows stored member numbers without inheritance controls and reads initial settings once", async () => {
    await show();
    expect(screen.queryByRole("button", { name: "上传限额" })).toBeNull();
    expect(screen.getAllByRole("columnheader").map(x => x.textContent)).toEqual(["用户名", "身份", "状态", "每日生成上限", "未完成任务上限", "上传容量上限（MiB）", "文件数上限", "操作"]);
    expect(field("上传容量").value).toBe("200"); expect(field("文件数").value).toBe("100");
    expect(field("上传容量").placeholder).toBe(""); expect(screen.queryByText(/继承默认|单独设置|恢复继承/)).toBeNull();
    expect(fetcher.mock.calls.filter(([path]) => path === "/api/admin/local-files/limits")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "默认上传设置" }));
    expect(screen.getByLabelText("新成员初始上传容量（MiB）")).toBeTruthy();
    expect(fetcher.mock.calls.filter(([path]) => path === "/api/admin/local-files/limits")).toHaveLength(1);
  });
  it("saves capacity through the original button and retains the stored file count", async () => {
    await show(); edit("上传容量", "1.5"); await save();
    expect(writes()[0]).toEqual({ path: "/api/admin/members/a", patch: { daily_generation_limit: 5, active_job_limit: 1, local_file_bytes_limit: 1.5 * mib } });
    expect(field("上传容量").value).toBe("1.5"); expect(field("文件数").value).toBe("100");
    expect(members[1].local_file_bytes_limit).toBe(200 * mib);
  });
  it.each(["上传容量", "文件数"])("treats blank %s as incomplete and never sends null or zero", async name => {
    await show(); edit(name, "");
    expect((row().getByRole("button", { name: "保存上限" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.submit(row().getByRole("button", { name: "保存上限" }).closest("form")!);
    expect(writes()).toHaveLength(0); expect(row().getByText(/均须填写/)).toBeTruthy();
  });
  it("saves generation and both upload edits together and converts MiB to bytes exactly", async () => {
    await show(); edit("每日生成", "9"); edit("上传容量", String(1 / mib)); edit("文件数", "2"); await save();
    expect(writes()[0].patch).toEqual({ daily_generation_limit: 9, active_job_limit: 1, local_file_bytes_limit: 1, local_file_count_limit: 2 });
  });
  it.each([["上传容量", "0"], ["上传容量", "-1"], ["上传容量", "0.000001"], ["文件数", "1.5"], ["文件数", "0"], ["文件数", "9007199254740992"]])("rejects invalid %s %s without a request", async (name,value) => {
    await show(); edit(name,value);
    expect((row().getByRole("button", { name: "保存上限" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.submit(row().getByRole("button", { name: "保存上限" }).closest("form")!); expect(writes()).toHaveLength(0);
  });
  it("changing new-member initial settings leaves existing numbers and drafts unchanged", async () => {
    members[1].local_file_count_limit = 4; await show(); edit("上传容量", "7");
    fireEvent.click(screen.getByRole("button", { name: "默认上传设置" }));
    fireEvent.change(screen.getByLabelText("新成员初始上传容量（MiB）"), { target: { value: "300" } });
    fireEvent.change(screen.getByLabelText("新成员初始文件数"), { target: { value: "200" } });
    fireEvent.change(screen.getByLabelText("TXT（MiB）"), { target: { value: "8" } });
    fireEvent.click(screen.getByRole("button", { name: "保存默认上传设置" })); await screen.findByText(/上传设置已保存，成员初始额度仅用于之后创建的新成员/);
    expect(limits.accountBytes).toBe(300 * mib); expect(limits.singleFileBytes.txt).toBe(8 * mib);
    expect(field("上传容量").value).toBe("7"); expect(field("文件数").value).toBe("100"); expect(field("文件数", "b").value).toBe("4");
    expect(members[0].local_file_bytes_limit).toBe(200 * mib); expect(members[0].local_file_count_limit).toBe(100);
    await save(); expect(writes()[0].patch.local_file_count_limit).toBeUndefined();
  });
  it("renders a subsequently created member from its own server numbers after initial values change", async () => {
    members = [{ ...member }]; await show();
    fireEvent.click(screen.getByRole("button", { name: "默认上传设置" }));
    expect(screen.getByText("新成员初始额度")).toBeTruthy(); expect(screen.getByText("全站各格式单文件上限")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("新成员初始上传容量（MiB）"), { target: { value: "300" } });
    fireEvent.change(screen.getByLabelText("新成员初始文件数"), { target: { value: "150" } });
    fireEvent.click(screen.getByRole("button", { name: "保存默认上传设置" })); await screen.findByText(/上传设置已保存/);
    members.push({ ...member, user_id: "b", username: "new-quota-b", local_file_bytes_limit: limits.accountBytes, local_file_count_limit: limits.accountFiles });
    fireEvent.click(screen.getByRole("button", { name: "刷新" })); await screen.findByTestId("member-row-b");
    expect(field("上传容量").value).toBe("200"); expect(field("文件数").value).toBe("100");
    expect(field("上传容量", "b").value).toBe("300"); expect(field("文件数", "b").value).toBe("150");
  });
  it("preserves drafts across refresh, pagination removal, defaults changes and reappearance", async () => {
    nextOffset = 100; await show(); edit("上传容量", "6");
    fireEvent.click(screen.getByRole("button", { name: "加载更多成员" })); await screen.findByTestId("member-row-b"); edit("文件数", "3", "b");
    limits.accountFiles = 150; fireEvent.click(screen.getByRole("button", { name: "刷新" }));
    await waitFor(() => expect(screen.queryByTestId("member-row-b")).toBeNull());
    expect(field("上传容量").value).toBe("6");
    fireEvent.click(screen.getByRole("button", { name: "加载更多成员" })); await screen.findByTestId("member-row-b");
    expect(field("文件数", "b").value).toBe("3"); expect(field("文件数").value).toBe("100");
    expect(fetcher.mock.calls.filter(([path]) => path === "/api/admin/local-files/limits")).toHaveLength(2);
  });
  it("retains loaded member pages and other drafts after saving a later page", async () => {
    nextOffset = 100; await show(); edit("上传容量", "6");
    fireEvent.click(screen.getByRole("button", { name: "加载更多成员" })); await screen.findByTestId("member-row-b");
    edit("文件数", "3", "b"); await save("b");
    expect(field("文件数", "b").value).toBe("3"); expect(field("上传容量").value).toBe("6");
    expect(fetcher.mock.calls.filter(([path]) => String(path).startsWith("/api/admin/members?")).length).toBe(2);
    expect(fetcher.mock.calls.filter(([path]) => path === "/api/admin/local-files/limits")).toHaveLength(1);
  });
  it("confirms an uncertain upload write by refresh without resending", async () => {
    await show(); loseWrite = true; edit("文件数", "3"); fireEvent.click(row().getByRole("button", { name: "保存上限" }));
    await row().findByText("保存结果待确认，请刷新核对。");
    expect((row().getByRole("button", { name: "保存上限" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "刷新" })); await row().findByText("上限已更新"); expect(writes()).toHaveLength(1);
    expect(field("文件数").value).toBe("3"); expect(row().queryByText("未保存")).toBeNull();
  });
  it("disables both row and default edits for read-only admins, including form submission", async () => {
    await show(true); expect(field("文件数").disabled).toBe(true); expect(field("每日生成").disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "默认上传设置" }));
    const settings = within(screen.getByRole("region", { name: "默认上传设置" }));
    expect((settings.getByLabelText("新成员初始文件数") as HTMLInputElement).closest("fieldset")!.disabled).toBe(true);
    fireEvent.submit(settings.getByRole("button", { name: "保存默认上传设置" }).closest("form")!);
    expect(fetcher.mock.calls.filter(([, options]) => ["PATCH", "PUT"].includes(options.method))).toHaveLength(0);
  });
  it("keeps original quota editing usable with old member responses", async () => {
    delete members[0].local_file_bytes_limit; delete members[0].local_file_count_limit;
    await show(); expect(field("上传容量").disabled).toBe(true);
    edit("每日生成", "8"); await save(); expect(writes()[0].patch).toEqual({ daily_generation_limit: 8, active_job_limit: 1 });
  });
  it("shows a defaults read failure without losing generation edits, and refresh recovers", async () => {
    defaultsFail = true;
    const api = new WorkbenchApi(); await api.session(); render(<WorkbenchAdmin api={api} available />);
    await screen.findByText(/默认上传设置读取失败/); expect(field("上传容量").disabled).toBe(false);
    expect(field("上传容量").value).toBe("200");
    edit("每日生成", "8"); defaultsFail = false; fireEvent.click(screen.getByRole("button", { name: "刷新" }));
    await waitFor(() => expect(field("上传容量").disabled).toBe(false)); expect(field("每日生成").value).toBe("8");
    await save(); expect(writes()[0].patch).toEqual({ daily_generation_limit: 8, active_job_limit: 1 });
  });
  it("retains default drafts while collapsed and through a refresh", async () => {
    await show(); const toggle = screen.getByRole("button", { name: "默认上传设置" }); fireEvent.click(toggle);
    fireEvent.change(screen.getByLabelText("新成员初始文件数"), { target: { value: "9" } });
    fireEvent.click(toggle); limits.accountFiles = 110; fireEvent.click(screen.getByRole("button", { name: "刷新" }));
    await waitFor(() => expect((screen.getByRole("button", { name: "刷新" }) as HTMLButtonElement).disabled).toBe(false)); fireEvent.click(toggle);
    expect(field("文件数").value).toBe("100");
    expect((screen.getByLabelText("新成员初始文件数") as HTMLInputElement).value).toBe("9");
  });
});
describe("member SDK stored upload limits", () => {
  it("preserves stored values and tolerates missing legacy fields without inventing defaults", () => {
    expect(parseMember(member)).toMatchObject({ local_file_bytes_limit: 200 * mib, local_file_count_limit: 100 });
    expect(parseMember({ ...member, local_file_bytes_limit: null, local_file_count_limit: null })).not.toHaveProperty("local_file_bytes_limit");
    expect(parseMember({ ...member, local_file_bytes_limit: 1, local_file_count_limit: 7 })).toMatchObject({ local_file_bytes_limit: 1, local_file_count_limit: 7 });
    const old = { ...member }; delete old.local_file_bytes_limit; delete old.local_file_count_limit;
    expect(parseMember(old)).not.toHaveProperty("local_file_bytes_limit");
  });
  it("requires raw upload fields in new PATCH receipts while accepting legacy quota receipts", async () => {
    const old = { ...member }; delete old.local_file_bytes_limit; delete old.local_file_count_limit;
    const api = new WorkbenchApi(); await api.session();
    fetcher.mockImplementation(async () => json({ member: old }));
    await expect(api.updateMember("a", { local_file_count_limit: 3 })).rejects.toMatchObject({ uncertain: true });
    await expect(api.updateMember("a", { local_file_bytes_limit: mib })).rejects.toMatchObject({ uncertain: true });
    fetcher.mockImplementation(async () => json({ member: { ...member, local_file_bytes_limit: null } }));
    await expect(api.updateMember("a", { local_file_bytes_limit: mib })).rejects.toMatchObject({ uncertain: true });
    fetcher.mockImplementation(async () => json({ member: old }));
    await expect(api.updateMember("a", { daily_generation_limit: 7 })).resolves.toMatchObject({ user_id: "a" });
  });
  it.each([null, 0, -1, 1.5, "100", true, Number.MAX_SAFE_INTEGER + 1])("rejects invalid outgoing stored quota %j before dispatch", async value => {
    const api = new WorkbenchApi(); await api.session(); const before = fetcher.mock.calls.length;
    await expect(api.updateMember("a", { local_file_bytes_limit: value } as unknown as MemberPatch)).rejects.toMatchObject({ code: "invalid_input" });
    await expect(api.updateMember("a", { local_file_count_limit: value } as unknown as MemberPatch)).rejects.toMatchObject({ code: "invalid_input" });
    expect(fetcher.mock.calls).toHaveLength(before);
  });
  it.each([0, -1, 1.5, "100", true, Number.MAX_SAFE_INTEGER + 1])("rejects malformed raw limit %s", value => {
    expect(() => parseMember({ ...member, local_file_bytes_limit: value })).toThrow();
    expect(() => parseMember({ ...member, local_file_count_limit: value })).toThrow();
  });
});
