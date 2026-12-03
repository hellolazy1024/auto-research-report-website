// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import actualIndex from "../../public/word-reports/topics.json";
import TopicPages, { type TopicIndex } from "./TopicPages";
import { INFERENCE_DIAGNOSIS_PROBLEMS as problems, INFERENCE_DIAGNOSIS_PATH as path } from "./inference-diagnosis";
import { validateAclGraphProblems, getAclGraphAnalysisStats } from "./aclgraph-analysis";
import { diagnosisScenarios } from "./inference-diagnosis-data/scenarios";

const index = actualIndex as unknown as TopicIndex;
function page(search = "") {
  return render(<MemoryRouter initialEntries={[`${path}${search}`]}><Routes><Route path="/topics/:topicId" element={<TopicPages index={index} />} /></Routes></MemoryRouter>);
}
beforeEach(() => {
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("inference diagnosis topic", () => {
  it("validates unique evidence identities and keeps partial reading distinct from full-text reading", () => {
    expect(validateAclGraphProblems(problems)).toEqual([]);
    expect(getAclGraphAnalysisStats(problems)).toMatchObject({ problems: 7, papers: 2, fulltextPapers: 0, prs: 4, totalCards: 6 });
  });
  it("routes the guide with broad workloads and accessible illustrative figures", () => {
    page();
    expect(screen.getByRole("heading", { name: "推理优化定位", level: 1 })).toBeTruthy();
    expect(screen.getByText("离线批量生成、评测或数据处理")).toBeTruthy();
    expect(screen.getByText("多卡、多机、MoE 或 P/D 分离")).toBeTruthy();
    expect(screen.getAllByRole("img")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "专题剖析" }).getAttribute("href")).toBe(`${path}?view=analysis`);
  });
  it("filters PRs, searches details, opens and closes a card", () => {
    page("?view=analysis");
    fireEvent.click(screen.getByRole("button", { name: "仅看 PR (4)" }));
    expect(document.querySelectorAll(".acl-summary-card")).toHaveLength(4);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "semaphore" } });
    expect(document.querySelectorAll(".acl-summary-card")).toHaveLength(1);
    fireEvent.click(document.querySelector<HTMLButtonElement>(".acl-summary-card")!);
    expect(within(screen.getByRole("dialog")).getByText(/9e905f7450fb556c4f43e49d4ece0f728cbfda2b/)).toBeTruthy();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });
  it("switches diagnostic scenarios and follows the selected problem into analysis", () => {
    page();
    const select = screen.getByRole("combobox", { name: "选择推理场景" });
    for (const scenario of diagnosisScenarios) {
      fireEvent.change(select, { target: { value: scenario.id } });
      expect(screen.getByText(scenario.validation)).toBeTruthy();
      expect(screen.getByText(scenario.alternatives)).toBeTruthy();
      const links = within(screen.getByRole("navigation", { name: "当前场景的深入阅读" })).getAllByRole("link");
      expect(links.map(link => link.getAttribute("href"))).toEqual(scenario.questions.map(id => `${path}?view=analysis&problem=${id}`));
    }
    fireEvent.click(within(screen.getByRole("navigation", { name: "当前场景的深入阅读" })).getAllByRole("link")[0]);
    expect(screen.getByRole("heading", { name: problems.find(problem => problem.id === "q1")!.title })).toBeTruthy();
    expect(screen.queryByRole("combobox", { name: "选择推理场景" })).toBeNull();
  });
  it("moves keyboard focus to a guide section without changing the topic route", () => {
    page();
    const nav = screen.getByRole("navigation", { name: "导引章节" });
    fireEvent.click(within(nav).getByRole("button", { name: "怎样选择分析方法" }));
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "怎样选择分析方法" }));
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled();
  });
  it("shows end-to-end savings rather than equating local and global speedup", () => {
    page();
    expect(screen.getByText("整体加速 1.11 倍，耗时减少 10.0%")).toBeTruthy();
    fireEvent.change(screen.getByRole("slider", { name: "待优化阶段占比" }), { target: { value: "80" } });
    expect(screen.getByText("整体加速 1.67 倍，耗时减少 40.0%")).toBeTruthy();
    fireEvent.change(screen.getByRole("slider", { name: "该阶段加速倍数" }), { target: { value: "1" } });
    expect(screen.getByText("整体加速 1.00 倍，耗时减少 0.0%")).toBeTruthy();
    const nav = screen.getByRole("navigation", { name: "导引章节" });
    fireEvent.click(within(nav).getByRole("button", { name: "按自己的负载分析" }));
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "拿到负载，先从哪里开始？" }));
  });
  it("opens paper deep links and retains experimental limits", () => {
    page("?view=analysis&card=paper-striatrace");
    const modal = screen.getByRole("dialog");
    expect(within(modal).getByText(/5.2%→0.6%/)).toBeTruthy();
    expect(within(modal).getByRole("link", { name: "查看 arXiv / 论文原文" }).getAttribute("href")).toContain("usenix.org");
  });
  it("keeps the evidence-validation question searchable even without a duplicate card", () => {
    page("?view=analysis");
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "稳定低效" } });
    expect(screen.getByRole("heading", { name: "如何区分工作量变化、性能异常与稳定低效" })).toBeTruthy();
  });
  it("keeps tool evidence separate from paper cards and exposes the research candidates", () => {
    page("?view=analysis&problem=q6");
    expect(screen.getByRole("heading", { name: "补充工具：LLM-Analysis 的解析估算路线" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "可继续验证的研究候选" })).toBeTruthy();
    expect(screen.getAllByRole("img")).toHaveLength(2);
  });
  it("links a question to shared evidence without duplicating the paper card", () => {
    page("?view=analysis&problem=q0");
    fireEvent.click(screen.getByRole("link", { name: "Vidur：负载与配置" }));
    expect(within(screen.getByRole("dialog")).getByRole("heading", { name: "Vidur: A Large-Scale Simulation Framework for LLM Inference" })).toBeTruthy();
    expect(document.querySelectorAll('[data-card-id="paper-vidur"]')).toHaveLength(1);
  });
});
