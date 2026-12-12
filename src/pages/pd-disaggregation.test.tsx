import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it } from "vitest";
import index from "../../public/word-reports/topics.json";
import { filterAclGraphProblems } from "./AclGraphAnalysis";
import { validateAclGraphProblems } from "./aclgraph-analysis";
import { estimateKvTransfer } from "./PdDisaggregationGuide";
import { pdProblems } from "./pd-disaggregation-data";
import TopicPages, { type TopicIndex } from "./TopicPages";

const path = "/topics/pd-disaggregation";

function renderTopic(search = "") {
  return renderToStaticMarkup(<MemoryRouter initialEntries={[path + search]}>
    <Routes><Route path="/topics/:topicId" element={<TopicPages index={index as unknown as TopicIndex} />} /></Routes>
  </MemoryRouter>);
}

describe("PD disaggregation topic", () => {
  it("uses the shared schema, with stable identities and explicit original evidence for every card", () => {
    expect(validateAclGraphProblems(pdProblems)).toEqual([]);
    for (const problem of pdProblems) {
      expect(problem.papers.length + problem.prs.length).toBeGreaterThan(0);
      for (const paper of problem.papers) {
        expect(paper.problem).toHaveProperty("inputs");
        expect(paper.problem).toHaveProperty("output");
        expect(paper.problem).toHaveProperty("constraints");
      }
      for (const card of [...problem.papers, ...problem.prs]) {
        expect(card.url).toMatch(/^https:\/\//);
        expect(card.evidenceRefs.every(ref => ref.sourceUrl?.startsWith("https://"))).toBe(true);
        const html = renderTopic(`?view=analysis&problem=${problem.id}&card=${card.id}`);
        expect(html).toContain('role="dialog"');
        expect(html).toContain(card.evidenceRefs[0].sourceUrl);
        expect(html).toContain("效果与边界");
      }
    }
  });

  it("filters engine PRs by repository and number independently of the papers", () => {
    expect(filterAclGraphProblems(pdProblems, "pr", "sglang 54554").flatMap(row => row.prs.map(card => card.id)))
      .toEqual(["pr-sglang-54554"]);
    expect(filterAclGraphProblems(pdProblems, "paper", "AMPD").flatMap(row => row.prs)).toEqual([]);
    expect(filterAclGraphProblems(pdProblems, "paper", "AMPD").flatMap(row => row.papers.map(card => card.id)))
      .toContain("paper-ampd");
  });

  it("still opens the HiSparse card from its original cache-reuse link", () => {
    const html = renderTopic("?view=analysis&problem=cache-reuse&card=pr-vllm-66502");
    expect(html).toContain('role="dialog"');
    expect(html).toContain('class="acl-modal-breadcrumb">问题 03 · KV 交接协议');
    expect(html).toContain("https://github.com/vllm-project/vllm/pull/66502/files");
  });

  it("links the in-flight handoff from the guide and opens a publisher-only paper", () => {
    const target = "?view=analysis&problem=multiturn-handoff";
    const guide = renderTopic();
    expect(guide).toContain(`${path}?view=analysis&amp;problem=multiturn-handoff`);
    expect(guide).toContain("D₁ 代算，回 D₀ 生成");
    expect(guide).toContain("D₁ 接管后续生成");
    const html = renderTopic(target + "&card=paper-libra");
    expect(html).toContain('class="acl-modal-breadcrumb">问题 08 · 多轮增量 Prefill 的轮中交接');
    expect(html).toContain("https://www.usenix.org/conference/nsdi26/presentation/ruan-libra");
    expect(html).toContain("https://arxiv.org/html/2612.07221v1#S3.SS3");
    expect(html).not.toContain("arxiv.org/abs/undefined");
  });

  it("keeps guide links and the byte/bandwidth example in the normal topic route", () => {
    const html = renderTopic();
    expect(html).toContain("<h1>PD 分离</h1>");
    expect(html).toContain(`${path}?view=analysis&amp;problem=network-tail`);
    expect(html).toContain("512 MiB");
    expect(html).toContain("42.9 ms");
    expect(estimateKvTransfer(4096, 200).milliseconds).toBeCloseTo(21.47483648);
    expect(estimateKvTransfer(8192, 100).mib).toBe(1024);
  });
});
