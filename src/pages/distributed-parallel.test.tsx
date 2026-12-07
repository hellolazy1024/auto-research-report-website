// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import DistributedParallelTopic from "./DistributedParallelTopic";
import { illustrativeStep } from "./DistributedParallelGuide";
import { DISTRIBUTED_PARALLEL_PROBLEMS as problems, DISTRIBUTED_PARALLEL_PATH as path } from "./distributed-parallel";
import { getAclGraphAnalysisStats, getAclGraphRepositoryCounts, validateAclGraphProblems } from "./aclgraph-analysis";
import { resolveAclGraphSearch } from "./AclGraphTopic";

function page(search = "") { return render(<MemoryRouter initialEntries={[`${path}${search}`]}><DistributedParallelTopic /></MemoryRouter>); }
beforeEach(() => {
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("distributed parallel topic", () => {
  it("validates source identities and distinguishes targeted reading from full-text claims", () => {
    expect(validateAclGraphProblems(problems)).toEqual([]);
    expect(getAclGraphAnalysisStats(problems)).toMatchObject({ problems: 5, papers: 5, prs: 4, fulltextPapers: 0 });
    expect(getAclGraphRepositoryCounts(problems)).toEqual({ "vllm-project/vllm": 1, "vllm-project/vllm-ascend": 2, "sgl-project/sglang": 1 });
    const repair = problems.flatMap(p => p.prs).find(p => p.number === 23597)!;
    expect(repair.effectsAndLimits.resultSummary).toContain("没有独立性能结论");
    expect(problems.flatMap(p => p.papers).every(p => p.evidenceRefs.some(ref => ref.section.includes("2026-12-02")))).toBe(true);
  });
  it("shows teaching figures and gives keyboard navigation a real focus target", () => {
    page();
    expect(screen.getAllByRole("img")).toHaveLength(8);
    fireEvent.click(screen.getByRole("button", { name: "02 · 再看设备之间" }));
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "02 · 再看设备之间" }));
  });
  it("illustrates expert imbalance with fixed workload and excludes communication from teaching times", () => {
    page();
    expect(screen.getByRole("img", { name: /忽略通信的专家计算时间线/ }).getAttribute("aria-label")).toContain("整组在4单位后齐备");
    fireEvent.change(screen.getByRole("combobox", { name: "教学路由分布" }), { target: { value: "hotspot" } });
    expect(screen.getByRole("img", { name: /忽略通信的专家计算时间线/ }).getAttribute("aria-label")).toContain("卡B计算2单位并等待4单位；整组在6单位后齐备");
    expect(screen.getByRole("img", { name: /专家并行教学图/ }).getAttribute("aria-label")).toContain("本例每个token只选一个专家");
    expect(document.querySelector(`a[href="${path}?view=analysis&problem=p5"]`)).toBeTruthy();
    fireEvent.change(screen.getByRole("combobox", { name: "教学路由分布" }), { target: { value: "balanced" } });
    expect(screen.getByRole("img", { name: /忽略通信的专家计算时间线/ }).getAttribute("aria-label")).toContain("卡B计算4单位并等待0单位");
  });
  it("counts SGLang separately and opens its engineering evidence under the expert hotspot question", () => {
    page("?view=analysis&card=pr-sglang-47574");
    expect(document.querySelector(".acl-analysis-stats")?.textContent).toMatch(/Ascend 2.*vLLM 1.*SGLang 1/);
    const modal = within(screen.getByRole("dialog"));
    expect(modal.getByRole("link", { name: "SGLang #47574" }).getAttribute("href")).toBe("https://github.com/sgl-project/sglang/pull/47574");
    expect(modal.getByText("Ascend 适用性依据")).toBeTruthy();
    const alpa = problems[0].papers.find(paper => paper.id === "paper-alpaserve")!;
    expect(alpa.readDepth).toBe("sections");
    expect(alpa.effectsAndLimits.limitations).toContain("非自回归");
  });
  it("shows that a communication-bound two-card step can be slower and labels the assumptions", () => {
    page();
    fireEvent.change(screen.getByRole("combobox", { name: "教学计算场景" }), { target: { value: "decode" } });
    fireEvent.change(screen.getByRole("combobox", { name: "教学通信开销" }), { target: { value: "slow" } });
    expect(screen.getByRole("status").textContent).toContain("8.0 ms · 相对单卡 变慢");
    fireEvent.change(screen.getByRole("slider"), { target: { value: "100" } });
    expect(screen.getByRole("status").textContent).toContain("6.0 ms");
    expect(illustrativeStep(4, 2, 6, 1).total).toBe(6);
    expect(screen.getByText(/所有数字均为虚构/)).toBeTruthy();
  });
  it("filters, searches details, exposes empty results, and restores a filtered problem", () => {
    page("?view=analysis");
    expect(screen.getAllByRole("heading", { name: /^学术论文 ·/ })).toHaveLength(4);
    expect(screen.queryByRole("heading", { name: /学术论文精读/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "仅看 PR (4)" }));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "VLLM_BATCH_INVARIANT" } });
    expect(document.querySelectorAll(".acl-summary-card")).toHaveLength(1);
    fireEvent.click(document.querySelector<HTMLButtonElement>(".acl-summary-card")!);
    expect(within(screen.getByRole("dialog")).getByText(/没有独立性能结论/)).toBeTruthy();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "no-such-material-138" } });
    expect(screen.getByText("当前筛选条件下没有匹配的论文或 PR 卡片")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /布局与拓扑/ }));
    expect(screen.getByRole("heading", { name: problems[0].title })).toBeTruthy();
    expect(screen.getByRole("searchbox").getAttribute("value")).toBe("");
  });
  it("opens every stable card deep link with complete three-part details and original sources", () => {
    for (const problem of problems) for (const card of [...problem.papers, ...problem.prs]) {
      page(`?view=analysis&problem=p1&card=${card.id}`);
      const modal = within(screen.getByRole("dialog"));
      for (const name of ["1. 研究问题", "2. 优化方法", "3. 效果与边界"]) expect(modal.getByRole("heading", { name })).toBeTruthy();
      expect(modal.getAllByRole("link").some(link => link.getAttribute("href") === card.url)).toBe(true);
      const resolved = resolveAclGraphSearch(new URLSearchParams(`view=analysis&problem=p1&card=${card.id}`), problems);
      expect(resolved.problemId).toBe(problem.id);
      cleanup();
    }
  });
  it("normalizes invalid deep links and preserves campaign metadata", () => {
    const resolved = resolveAclGraphSearch(new URLSearchParams("view=analysis&problem=bad&card=bad&utm_source=test"), problems);
    expect(resolved.normalizedParams.toString()).toBe("utm_source=test&view=analysis");
    expect(resolved.needsNormalize).toBe(true);
  });
});
