// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import CommandSearchModal from "./CommandSearchModal";
import type { FlowIndex } from "../pages/chapter-intros";

const request = vi.hoisted(() => ({ flow: undefined as { data?: FlowIndex; error?: string } | undefined }));
vi.mock("../pages/report-preview-data", async importOriginal => ({
  ...await importOriginal<typeof import("../pages/report-preview-data")>(),
  useJson: (path?: string) => path === "flow-index.json" ? request.flow : undefined,
}));
vi.mock("../features/group-mods/search", () => ({ useModSearchIndex: () => ({ data: { modSearchIndex: [] } }) }));

function Location() {
  const location = useLocation();
  return <div data-testid="location">{location.pathname}{location.search}</div>;
}

function show() {
  const onClose = vi.fn();
  const view = render(<MemoryRouter initialEntries={["/topics"]}>
    <CommandSearchModal open onClose={onClose} days={[]} /><Location />
  </MemoryRouter>);
  const input = screen.getByRole("searchbox", { name: "全局搜索关键词" });
  fireEvent.click(screen.getByRole("tab", { name: /工程 PR/ }));
  return { ...view, input, onClose };
}

beforeEach(() => {
  request.flow = undefined;
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("command search with partial PR indexes", () => {
  it.each(["loading", "failed"])("keeps a visible local PR selectable with the keyboard while the daily index is %s", state => {
    if (state === "failed") request.flow = { error: "HTTP 503" };
    const { input, onClose } = show();
    expect(screen.getByRole("tab", { name: "工程 PR (4 已知)" })).toBeTruthy();
    expect(screen.getByRole(state === "failed" ? "alert" : "status").textContent).toContain("专题 PR");
    fireEvent.change(input, { target: { value: "47574" } });
    const results = within(screen.getByRole("listbox", { name: "搜索结果" }));
    const options = results.getAllByRole("option");
    expect(options).toHaveLength(1);
    expect(options[0].textContent).toContain("SGLang #47574");
    expect(options[0].getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByTestId("location").textContent).toBe("/topics/distributed-parallel-optimization?view=analysis&problem=p5&card=pr-sglang-47574");
    expect(onClose).toHaveBeenCalledOnce();
  });

  it.each(["loading", "failed"])("does not select a hidden result after an unmatched query while the daily index is %s", state => {
    if (state === "failed") request.flow = { error: "HTTP 503" };
    const { input, onClose } = show();
    fireEvent.change(input, { target: { value: "47574" } });
    expect(within(screen.getByRole("listbox")).getAllByRole("option")).toHaveLength(1);
    fireEvent.change(input, { target: { value: "no-matching-pr-138" } });
    expect(within(screen.getByRole("listbox")).queryAllByRole("option")).toHaveLength(0);
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByTestId("location").textContent).toBe("/topics");
    expect(onClose).not.toHaveBeenCalled();
  });

  it("counts the union of daily and topic identities, including SGLang without counting duplicated vLLM cards twice", () => {
    const entry = (workId: string, number: string) => ({ workId, number, title: "Daily PR", day: "2026-12-01", version: "version", stage: "decode" });
    request.flow = { data: { schemaVersion: 1, entries: [
      entry("github:vllm-project/vllm#66027", "V1"),
      entry("github:vllm-project/vllm#66027", "V1"),
      entry("github:vllm-project/vllm-ascend#22983", "A1"),
      entry("github:vllm-project/vllm-ascend#23597", "A2"),
      entry("github:vllm-project/vllm#555", "V2"),
    ] } };
    show();
    expect(screen.getByRole("tab", { name: "工程 PR (5)" })).toBeTruthy();
    expect(screen.queryByText(/正在载入日报 PR 索引/)).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
