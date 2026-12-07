// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PipelineReorderingTopic from "./PipelineReorderingTopic";
import { PIPELINE_PATH } from "./pipeline-reordering";

function LocationProbe() {
  const location = useLocation();
  const navigate = useNavigate();
  return <><output aria-label="当前地址">{location.pathname + location.search}</output><button onClick={() => navigate(-1)}>浏览器后退</button></>;
}
function show(search: string) {
  return render(<MemoryRouter initialEntries={[PIPELINE_PATH + search]}>
    <PipelineReorderingTopic /><LocationProbe />
  </MemoryRouter>);
}
beforeEach(() => {
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  Object.defineProperty(Element.prototype, "scrollIntoView", { configurable: true, value: vi.fn() });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("continuous guide and selected problem analysis", () => {
  it("opens summary cards without dismissing on the opening click, and still closes on an outside gesture", () => {
    const { container } = show("?view=analysis");
    fireEvent.click(container.querySelector('[data-card-id="paper-zuo2025cloudmatrix384"]')!);
    const dialog = screen.getByRole("dialog");
    const backdrop = dialog.parentElement!;
    fireEvent.click(backdrop);
    expect(screen.getByRole("dialog")).toBeTruthy();
    fireEvent.pointerDown(dialog);
    fireEvent.click(backdrop);
    expect(screen.getByRole("dialog")).toBeTruthy();
    fireEvent.pointerDown(backdrop);
    fireEvent.click(backdrop);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("retains the latest stage model and source references in the continuous guide", () => {
    const { container } = show("?category=cross-device");
    const results = () => container.querySelector(".pipeline-stage-results")!.textContent;
    expect(results()).toContain("阶段流水完成10");
    fireEvent.click(screen.getByRole("button", { name: "S2 较慢" }));
    expect(results()).toContain("阶段流水完成16");
    expect(results()).toContain("逐微批串行完成20");
    expect(container.querySelectorAll(".pipeline-guide-chapter")).toHaveLength(6);
    const references = container.querySelector(".pipeline-related-materials") as HTMLElement;
    fireEvent.click(references.querySelector("summary")!);
    fireEvent.click(within(references).getByRole("link", { name: "Revisiting Pipeline Parallelism for LLM Serving" }));
    expect(screen.getByRole("heading", { name: "相邻专题参考，不计入本专题" })).toBeTruthy();
    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain("SGLang 0.4.1");
    expect(dialog.textContent).toContain("恶化 15%");
    fireEvent.click(within(dialog).getByRole("button", { name: "参考材料" }));
    expect(dialog.textContent).toContain("参考材料 · 第 1 / 1 张");
    fireEvent.keyDown(document, { key: "Escape" });
    fireEvent.click(screen.getByRole("link", { name: "专题剖析" }));
    expect(container.querySelectorAll("[data-card-id]")).toHaveLength(12);
    expect(screen.getByLabelText("当前地址").textContent).toBe(PIPELINE_PATH + "?view=analysis");
  });

  it("keeps all guide chapters and both interactions mounted during same-page navigation and back", () => {
    const { container } = show("?category=compute-communication");
    expect(screen.getByLabelText("当前地址").textContent).toBe(PIPELINE_PATH + "?category=operator");
    fireEvent.click(screen.getByRole("button", { name: "S2 较慢" }));
    const slider = screen.getByRole("slider", { name: "每个微批的组内通信耗时" }) as HTMLInputElement;
    fireEvent.change(slider, { target: { value: "5" } });
    const contents = screen.getByRole("navigation", { name: "完整导引阅读位置" });
    fireEvent.click(within(contents).getByRole("link", { name: "主机与设备协同流水" }));
    expect(screen.getByLabelText("当前地址").textContent).toBe(PIPELINE_PATH + "?category=host-device");
    expect(slider.value).toBe("5");
    expect(container.querySelector(".pipeline-stage-results")!.textContent).toContain("阶段流水完成16");
    fireEvent.click(within(contents).getByRole("link", { name: "设备内算子间流水" }));
    fireEvent.click(screen.getByRole("button", { name: "浏览器后退" }));
    expect(screen.getByLabelText("当前地址").textContent).toBe(PIPELINE_PATH + "?category=host-device");
    expect(slider.value).toBe("5");
    fireEvent.click(within(contents).getByRole("link", { name: "回到整体" }));
    expect(screen.getByLabelText("当前地址").textContent).toBe(PIPELINE_PATH + "?section=combination");
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled();
    expect(container.querySelectorAll(".pipeline-guide-chapter")).toHaveLength(6);
    const ids = [...container.querySelectorAll("[id]")].map(node => node.id);
    expect(new Set(ids).size).toBe(ids.length);
    fireEvent.click(screen.getByRole("button", { name: "资源争用" }));
    expect(container.querySelector(".pipeline-result")!.textContent).toContain("局部示意回退 1 个时间单位");
    fireEvent.click(screen.getByRole("link", { name: "专题剖析" }));
    expect(container.querySelectorAll("[data-card-id]")).toHaveLength(12);
    fireEvent.click(screen.getByRole("link", { name: "导引" }));
    expect(container.querySelectorAll(".pipeline-guide-chapter")).toHaveLength(6);
    expect(screen.getByLabelText("当前地址").textContent).toBe(PIPELINE_PATH);
  });

  it.each(["cross-device", "host-device", "operator", "compute-communication"])("shows the same flat reference structure for old analysis category %s", category => {
    const { container } = show("?view=analysis&category=" + category);
    expect(screen.getByLabelText("当前地址").textContent).toBe(PIPELINE_PATH + "?view=analysis");
    expect(container.querySelector(".pipeline-categories")).toBeNull();
    expect(container.querySelector(".pipeline-reading-pagination")).toBeNull();
    expect(container.querySelector(".pipeline-material-relations")).toBeNull();
    expect(container.querySelector(".pipeline-operator-supplement")).toBeNull();
    expect(container.querySelector(".pipeline-comparison")).toBeNull();
    expect(container.querySelector(".pipeline-scope-note")).toBeNull();
    expect(container.querySelector(".pipeline-related-materials")).toBeNull();
    const problems = container.querySelectorAll(".acl-problem-section");
    expect(problems).toHaveLength(4);
    expect([...problems].map(problem => problem.id)).toEqual([
      "problem-resource-order", "problem-microbatch", "problem-distributed", "problem-operator-state",
    ]);
    for (const problem of problems) {
      expect([...problem.children].map(child => child.className)).toEqual([
        "acl-problem-header", "acl-gap-panel", "acl-cards-block",
      ]);
    }
    expect([...container.querySelectorAll(".acl-problem-number")].map(node => node.textContent)).toEqual([
      "问题 01", "问题 02", "问题 03", "问题 04",
    ]);
    expect(container.querySelectorAll("[data-card-id]")).toHaveLength(12);
    expect(screen.getByRole("navigation", { name: "专题问题导航" })).toBeTruthy();
  });

  it("filters all topic materials by type and keyword and resets filters when navigating to a hidden problem", () => {
    const { container } = show("?view=analysis");
    fireEvent.click(screen.getByRole("button", { name: "仅看论文 (5)" }));
    expect(container.querySelectorAll("[data-card-id]")).toHaveLength(5);
    fireEvent.click(screen.getByRole("button", { name: "仅看 PR (7)" }));
    expect(container.querySelectorAll("[data-card-id]")).toHaveLength(7);
    const search = screen.getByRole("searchbox", { name: "筛选论文或 PR 卡片" }) as HTMLInputElement;
    fireEvent.change(search, { target: { value: "shared-indexer" } });
    expect(container.querySelectorAll("[data-card-id]")).toHaveLength(1);
    expect(container.querySelector('[data-card-id="pr-vllm-60734"]')).toBeTruthy();
    fireEvent.change(search, { target: { value: "no-material-matches-this" } });
    expect(screen.getByText("当前筛选条件下没有匹配的论文或 PR 卡片")).toBeTruthy();
    fireEvent.click(within(screen.getByRole("navigation", { name: "专题问题导航" })).getByRole("button", { name: /并发争用与收益回退/ }));
    expect(search.value).toBe("");
    expect(container.querySelectorAll("[data-card-id]")).toHaveLength(12);
    expect(screen.getByLabelText("当前地址").textContent).toBe(PIPELINE_PATH + "?view=analysis&problem=resource-order");
  });

  it("keeps a closed proposal distinct from an active RFC in summaries and full details", () => {
    const { container } = show("?view=analysis&category=operator");
    const summary = container.querySelector('[data-card-id="pr-vllm-ascend-19909"]') as HTMLElement;
    expect(summary.textContent).toContain("已关闭");
    expect(summary.textContent).not.toContain("RFC / 草案");
    fireEvent.click(summary);
    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain("已关闭");
    expect(dialog.textContent).toContain("已关闭且未合入");
    expect(dialog.textContent).not.toContain("RFC / 草案");
    expect(within(dialog).getByRole("heading", { name: "1. 研究问题" })).toBeTruthy();
    expect(within(dialog).getByRole("heading", { name: "2. 优化方法" })).toBeTruthy();
    expect(within(dialog).getByRole("heading", { name: "3. 效果与边界" })).toBeTruthy();
  });

  it.each([
    ["pr-vllm-56476", "operator-state", "开放", "20 MiB"],
    ["pr-vllm-60734", "operator-state", "开放", "216 MiB"],
    ["pr-vllm-60735", "operator-state", "已合入", "吞吐开销"],
  ])("opens new inter-operator evidence in its owning problem: %s", (card, problem, state, condition) => {
    show("?view=analysis&category=host-device&problem=host-device&card=" + card);
    const dialog = screen.getByRole("dialog");
    expect(screen.getByLabelText("当前地址").textContent).not.toContain("category=");
    expect(screen.getByLabelText("当前地址").textContent).toContain("problem=" + problem);
    expect(dialog.textContent).toContain(state);
    expect(dialog.textContent).toContain(condition);
    fireEvent.click(within(dialog).getByRole("button", { name: "全专题" }));
    expect(dialog.textContent).toContain("/ 12 张");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it.each([
    ["pr-vllm-64145", "host-device", "async-scheduling-depth"],
    ["pr-vllm-66052", "host-buffer", "逐步保留元数据"],
  ])("retains guide-only engineering cases without adding them to the selected analysis: %s", (card, problem, detail) => {
    const { container } = show("");
    const hostChapter = container.querySelector("#pipeline-host-device") as HTMLElement;
    const link = within(hostChapter).getAllByRole("link").find(item => item.getAttribute("href")?.includes("card=" + card))!;
    fireEvent.click(link);
    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain(detail);
    expect(screen.getByRole("heading", { name: "导引工程案例，不计入本轮专题剖析" })).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "导引案例" }));
    expect(dialog.textContent).toContain("导引案例 · 第 1 / 1 张");
    expect(screen.getByLabelText("当前地址").textContent).toContain("problem=" + problem);
    expect(screen.getByLabelText("当前地址").textContent).not.toContain("category=");
    fireEvent.keyDown(document, { key: "Escape" });
    fireEvent.click(screen.getByRole("link", { name: "专题剖析" }));
    expect(container.querySelectorAll(".acl-problem-section")).toHaveLength(4);
    expect(container.querySelector('[data-card-id="' + card + '"]')).toBeNull();
    expect(container.querySelectorAll("[data-card-id]")).toHaveLength(12);
  });
});
