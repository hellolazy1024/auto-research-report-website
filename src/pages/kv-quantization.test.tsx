import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it } from "vitest";
import index from "../../public/word-reports/topics.json";
import TopicPages, { type TopicIndex } from "./TopicPages";
import { filterAclGraphProblems } from "./AclGraphAnalysis";
import { validateAclGraphProblems } from "./aclgraph-analysis";
import { kvFp8Benchmark, kvQuantizationProblems } from "./kv-quantization-data";

function renderTopic(path: string) {
  return renderToStaticMarkup(<MemoryRouter initialEntries={[path]}>
    <Routes>
      <Route path="/topics/:topicId" element={<TopicPages index={index as unknown as TopicIndex} />} />
    </Routes>
  </MemoryRouter>);
}

describe("KV cache quantization topic", () => {
  it("uses source-backed, individually searchable cards", () => {
    expect(validateAclGraphProblems(kvQuantizationProblems)).toEqual([]);
    for (const problem of kvQuantizationProblems) {
      for (const card of [...problem.papers, ...problem.prs]) {
        expect(card.url).toMatch(/^https:\/\//);
        expect(card.evidenceRefs.every(ref => ref.sourceUrl && ref.quoteExcerpt.startsWith("摘要｜"))).toBe(true);
      }
      for (const pr of problem.prs) {
        const matches = filterAclGraphProblems(kvQuantizationProblems, "pr", String(pr.number));
        expect(matches.flatMap(match => match.prs.map(card => card.id))).toEqual([pr.id]);
      }
    }
  });

  it("links the guide's latency comparison to the service question and its original benchmark", () => {
    const guide = renderTopic("/topics/kv-quantization");
    expect(guide).toContain("7.81 GiB");
    expect(guide).toContain("8.10 ms");
    expect(guide).toContain('href="/topics/kv-quantization?view=analysis&amp;problem=serving-benefit"');
    expect(guide).toContain(`href="${kvFp8Benchmark.url}"`);

    const analysis = renderTopic("/topics/kv-quantization?view=analysis&problem=serving-benefit");
    expect(analysis).toContain(`href="${kvFp8Benchmark.url}"`);
    expect(analysis).toContain('problem=serving-benefit&amp;card=paper-rethinking');
    expect(analysis).toContain('problem=serving-benefit&amp;card=pr-vllm-33695');
  });

  it("states the task, inputs, output and constraints in each paper's first section", () => {
    for (const topicProblem of kvQuantizationProblems) {
      for (const paper of topicProblem.papers) {
        const html = renderTopic(`/topics/kv-quantization?view=analysis&problem=${topicProblem.id}&card=${paper.id}`);
        expect("question" in paper.problem).toBe(true);
        const definition = html.match(/<section[^>]*aria-labelledby="acl-v2-problem"[^>]*>([\s\S]*?)<\/section>/)?.[1];
        expect(definition).toContain("1. 问题定义");
        for (const label of ["输入", "输出", "约束"]) expect(definition).toContain(`<dt>${label}</dt>`);
        expect(definition).not.toContain("已有 Gap");
      }
    }
  });

  it("opens a source card from a direct link in the normal topic route", () => {
    const html = renderTopic("/topics/kv-quantization?view=analysis&problem=paged-layout&card=pr-ascend-11228");
    expect(html).toContain("<h1>KV Cache 量化</h1>");
    expect(html).toContain('id="problem-paged-layout"');
    expect(html).toContain('role="dialog"');
    expect(html).toContain("为昇腾 A3 稀疏注意力接入打包的 C8 KV 布局");
    expect(html).toContain('href="https://github.com/vllm-project/vllm-ascend/pull/11228"');
  });
});
