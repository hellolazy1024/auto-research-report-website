import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it } from "vitest";
import topicIndex from "../../public/word-reports/topics.json";
import { filterAclGraphProblems } from "./AclGraphAnalysis";
import { getAclGraphCardEntries, validateAclGraphProblems } from "./aclgraph-analysis";
import { resolveRsiProblemId, rsiAnalysisPath, rsiPath, rsiProblemGroups, rsiProblems, rsiRepositoryCounts, rsiStats } from "./rsi-analysis";
import TopicPages, { type TopicIndex } from "./TopicPages";

const index = topicIndex as unknown as TopicIndex;

function renderRoute(path: string) {
  return renderToStaticMarkup(<MemoryRouter initialEntries={[path]}>
    <Routes><Route path="/topics/:topicId?" element={<TopicPages index={index} />} /></Routes>
  </MemoryRouter>);
}

describe("RSI technical topic", () => {
  it("publishes unique evidence with source links and matching directory counts", () => {
    expect(validateAclGraphProblems(rsiProblems)).toEqual([]);
    expect(rsiStats).toMatchObject({ problems: 6, papers: 35, prs: 8 });
    const entries = getAclGraphCardEntries(rsiProblems);
    expect(entries.every(({ card }) => card.evidenceRefs.every(({ sourceUrl }) => sourceUrl))).toBe(true);
    expect(index.topics.find(({ id }) => id === "rsi")?.counts).toEqual({
      total: rsiStats.prs,
      byRepository: rsiRepositoryCounts,
    });
    const directory = renderRoute("/topics");
    expect(directory).toContain(`href="${rsiPath}"`);
    expect(directory).toContain(`href="${rsiAnalysisPath()}"`);
  });

  it("presents three questions under each of the two parts", () => {
    expect(rsiProblemGroups.map(group => [group.title, group.problems.map(problem => problem.id)])).toEqual([
      ["算子自进化", ["kernel-search", "kernel-integration", "kernel-portability"]],
      ["框架自进化", ["engine-architecture", "live-state", "acceptance"]],
    ]);
    const guide = renderRoute(rsiPath);
    const analysis = renderRoute(rsiAnalysisPath());
    expect(guide.match(/<h2[^>]*>(算子自进化|框架自进化)<\/h2>/g)).toHaveLength(2);
    expect(analysis).toContain('role="group" aria-label="算子自进化"');
    expect(analysis).toContain('role="group" aria-label="框架自进化"');
    expect(analysis.match(/class="acl-problem-section"/g)).toHaveLength(6);
    expect(resolveRsiProblemId("kernel-evaluation")).toBe("kernel-integration");
    expect(resolveRsiProblemId("optimization-budget")).toBe("acceptance");
  });

  it("links the guide to the SEIS paper and preserves problem and card deep links", () => {
    const guide = renderRoute(rsiPath);
    expect(guide).toContain("problem=live-state&amp;card=rsinfer-paper");
    expect(guide).toContain("problem=engine-architecture&amp;card=seis");
    const analysis = renderRoute(rsiAnalysisPath("live-state"));
    expect(analysis).toContain('id="problem-live-state"');
    expect(analysis).toContain("现有工作与进展");
    const paper = renderRoute(rsiAnalysisPath("inheritance", "seis"));
    expect(paper).toContain('role="dialog"');
    expect(paper).toContain("https://arxiv.org/pdf/2610.04646v1");
    const pr = renderRoute(rsiAnalysisPath("live-state", "rsinfer-5"));
    expect(pr).toContain("已合入 2026-11-30");
    expect(pr).toContain("https://github.com/open-agent-infra/RSInfer/pull/5");
  });

  it("filters across the topic using its actual PR status and method keywords", () => {
    const prs = filterAclGraphProblems(rsiProblems, "pr", "已合入 Mooncake", false, true).flatMap(row => row.prs);
    expect(prs.map(card => card.id)).toEqual(["rsinfer-5"]);
    const papers = filterAclGraphProblems(rsiProblems, "paper", "prompt lookup", false, true).flatMap(row => row.papers);
    expect(papers.map(card => card.id)).toEqual(["seis"]);
  });

  it("links the guide to each kernel problem and resolves native-device and merged-PR evidence", () => {
    const guide = renderRoute(rsiPath);
    for (const [problem, card] of [
      ["kernel-search", "kernelfoundry"], ["kernel-integration", "atrex"],
      ["kernel-integration", "kernel-smith"], ["kernel-portability", "ascendoptimizer"],
    ]) {
      expect(guide).toContain(`problem=${problem}&amp;card=${card}`);
    }
    const ascend = renderRoute(rsiAnalysisPath("kernel-portability", "ascendoptimizer"));
    expect(ascend).toContain("Ascend 910B2");
    expect(ascend).toContain("101 个算子");
    const kernelPr = renderRoute(rsiAnalysisPath("kernel-integration", "sglang-20778"));
    expect(kernelPr).toContain("已合入 2026-03-22");
    expect(kernelPr).toContain("4.78×");
    expect(kernelPr).toContain("1.75%");
  });

  it("makes EngineTailor reachable from the guide and the kernel search problem", () => {
    const guide = renderRoute(rsiPath);
    const kernels = renderRoute(rsiAnalysisPath("kernel-search"));
    for (const html of [guide, kernels]) {
      expect(html).toContain("problem=engine-architecture&amp;card=enginetailor");
    }
    const engineTailor = renderRoute(rsiAnalysisPath("inheritance", "enginetailor"));
    expect(engineTailor).toContain('role="dialog"');
    expect(engineTailor).toContain("https://arxiv.org/pdf/2611.37129v1");
    expect(engineTailor).toContain("https://github.com/qhy991/EngineTailor");
    expect(engineTailor).toContain("3,078.6 → 4,654.8");
  });

  it("links the new research from the guide to the matching analysis cards", () => {
    const guide = renderRoute(rsiPath);
    expect(guide).toContain('dateTime="2026-12-07"');
    for (const [problem, card, arxiv] of [
      ["live-state", "rsinfer-paper", "2612.05815v1"],
      ["acceptance", "swe-serve", "2609.26777v1"],
      ["kernel-search", "forgekernel", "2611.04998v1"],
      ["kernel-search", "justgoal", "2610.36434v1"],
      ["kernel-search", "houmao", "2608.14560v1"],
      ["kernel-integration", "autotunebench", "2609.18123v1"],
      ["kernel-integration", "kernelopt", "2609.30059v3"],
      ["kernel-portability", "metainfer", "2607.12875v3"],
      ["engine-architecture", "vibeserve", "2605.06068v3"],
      ["engine-architecture", "weavelayer", "2612.03253v1"],
      ["engine-architecture", "rooflang", "2609.12551v2"],
      ["acceptance", "a2optimizer", "2611.36831v1"],
      ["acceptance", "arbor", "2606.12563v2"],
      ["acceptance", "simthesizer", "2608.24650v2"],
    ]) {
      expect(guide).toContain(`problem=${problem}&amp;card=${card}`);
      const work = renderRoute(rsiAnalysisPath(problem, card));
      expect(work).toContain('role="dialog"');
      expect(work).toContain(`href="https://arxiv.org/pdf/${arxiv}"`);
    }
  });
});
