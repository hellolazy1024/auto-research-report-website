// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import WorkbenchMemoryPanel from "./WorkbenchMemoryPanel";
import type { MemoryClientLike } from "./workbench-agent-contracts";

afterEach(cleanup);
const settle = () => act(async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); });
const empty = { items: [], hasMore: false, offset: 0, limit: 100 };
function setup(list = vi.fn<MemoryClientLike["listMemories"]>().mockResolvedValue(empty)) {
  const onClose = vi.fn();
  render(<WorkbenchMemoryPanel open memoryApi={{ listMemories: list } as unknown as MemoryClientLike}
    onClose={onClose} sessionId="session-1" memoryMode="confirm_first" studyId="s1" projects={[{ id: "s1", name: "测试项目" }]} />);
  return { list, onClose };
}
it("explains successful-answer extraction and offers a return to conversation", async () => {
  const { onClose } = setup(); await settle();
  expect(screen.getByText("还没有已保存的记忆")).toBeTruthy();
  expect(screen.getByText(/助手回答成功保存后/)).toBeTruthy();
  expect(screen.getByText("共 0 条记忆")).toBeTruthy();
  expect(screen.queryByText(/正在生成/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "回到对话" })); expect(onClose).toHaveBeenCalledOnce();
});
it("distinguishes filter misses and resets every filter in one action", async () => {
  const { list } = setup(); await settle();
  fireEvent.change(screen.getByLabelText("来源项目"), { target: { value: "s1" } });
  fireEvent.change(screen.getByLabelText("类型"), { target: { value: "preference" } });
  fireEvent.change(screen.getByLabelText("搜索记忆"), { target: { value: "MEM_UI" } }); await settle();
  expect(screen.getByText("没有匹配的记忆")).toBeTruthy(); expect(screen.queryByText("还没有已保存的记忆")).toBeNull();
  expect(screen.getByText("匹配 0 条记忆")).toBeTruthy();
  expect(list.mock.calls.at(-1)?.[0]).toMatchObject({ studyId: "s1", q: "MEM_UI", kind: "preference" });
  fireEvent.click(screen.getByRole("button", { name: "重置全部筛选" })); await settle();
  expect((screen.getByLabelText("来源项目") as HTMLSelectElement).value).toBe("all");
  expect((screen.getByLabelText("类型") as HTMLSelectElement).value).toBe("");
  expect((screen.getByLabelText("搜索记忆") as HTMLInputElement).value).toBe("");
  expect(list.mock.calls.at(-1)?.[0]).toEqual({ status: "committed", limit: 100, offset: 0 });
  expect(screen.getByText("还没有已保存的记忆")).toBeTruthy();
});
it("shows a request failure with retry instead of a misleading empty state", async () => {
  const list = vi.fn<MemoryClientLike["listMemories"]>().mockRejectedValueOnce(new Error("offline")).mockResolvedValue(empty);
  setup(list); await settle(); expect(screen.queryByText("还没有已保存的记忆")).toBeNull();
  expect(screen.queryByText("共 0 条记忆")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "重试加载记忆" })); await settle();
  expect(screen.getByText("还没有已保存的记忆")).toBeTruthy();
});
it("waits for the list response before showing counts or empty guidance", async () => {
  let resolve!: (value: typeof empty) => void;
  setup(vi.fn<MemoryClientLike["listMemories"]>().mockReturnValue(new Promise(yes => { resolve = yes; })));
  expect(screen.getByText("正在加载长期记忆…")).toBeTruthy(); expect(screen.queryByText("还没有已保存的记忆")).toBeNull();
  await act(async () => resolve(empty)); expect(screen.getByText("共 0 条记忆")).toBeTruthy();
});
