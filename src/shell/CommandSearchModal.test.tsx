import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import actualIndex from "../../public/word-reports/topics.json";
import type { TopicIndex } from "../pages/TopicPages";
import type { Catalog } from "../pages/report-preview-data";
import { makeAclGraphProblems } from "../pages/aclgraph-analysis.fixtures";
import { DISTRIBUTED_PARALLEL_PROBLEMS } from "../pages/distributed-parallel";
import CommandSearchModal, { computeCommandSearchResults } from "./CommandSearchModal";

const request = vi.hoisted(() => ({ topics: undefined as unknown, paths: [] as (string | undefined)[] }));
vi.mock("../pages/report-preview-data", async importOriginal => {
  const original = await importOriginal<typeof import("../pages/report-preview-data")>();
  return { ...original, useJson: (path?: string) => {
    request.paths.push(path);
    return path === "topics.json" && request.topics ? { path, data: request.topics } : undefined;
  } };
});
vi.mock("../features/group-mods/search", () => ({ useModSearchIndex: () => ({ data: { modSearchIndex: [] } }) }));

const fixtureProblems = makeAclGraphProblems();
const topics = (actualIndex as unknown as TopicIndex).topics;
const aclArchive = topics.find(topic => topic.id === "aclgraph")!;
const inputs: Parameters<typeof computeCommandSearchResults>[0] = {
  query: "", category: "all", topics, days: [], deduplicatedPRs: [], mods: [], aclProblems: fixtureProblems,
};
const stale = ["view=paper", "学术综述全文", "综述稿", "动态报告", aclArchive.description];

beforeEach(() => { request.topics = undefined; request.paths = []; });

describe("command search loaded topics and fallback", () => {
  it.each(["loaded", "fallback"])("renders current ACL entries with %s topics", mode => {
    if (mode === "loaded") request.topics = actualIndex;
    expect(aclArchive.academicPaper).toBeDefined();
    expect(aclArchive.description.length).toBeGreaterThan(0);
    const html = renderToStaticMarkup(<MemoryRouter><CommandSearchModal open onClose={() => {}} days={[]} /></MemoryRouter>);
    expect(request.paths).toContain("topics.json");
    expect(html).toContain('role="dialog"');
    expect(html).toContain("ACL Graph · 导引");
    expect(html).toContain("ACL Graph · 专题剖析");
    expect(html).toContain("分布式推理控制面");
    for (const text of stale) expect(html).not.toContain(text);
    const results = computeCommandSearchResults({ ...inputs, topics: mode === "loaded" ? topics : undefined });
    expect(results.find(row => row.title === "ACL Graph · 导引")?.to).toBe("/topics/aclgraph");
    expect(results.find(row => row.title === "ACL Graph · 专题剖析")?.to).toBe("/topics/aclgraph?view=analysis");
    expect(results.find(row => row.id === "topic-distributed-inference-control-plane")?.to).toBe("/topics/distributed-inference-control-plane");
    for (const text of stale) expect(JSON.stringify(results)).not.toContain(text);
  });

  it("stays closed without requesting the topic index", () => {
    expect(renderToStaticMarkup(<MemoryRouter><CommandSearchModal open={false} onClose={() => {}} days={[]} /></MemoryRouter>)).toBe("");
    expect(request.paths).not.toContain("topics.json");
  });
});

describe("pure command search query filtering", () => {
  it.each(["loaded", "fallback"])("finds distributed parallel entry points and source cards with %s topics", mode => {
    const source = mode === "loaded" ? topics : undefined;
    for (const query of ["分布式并行计算优化", "PCP", "tensor parallelism", "data parallelism", "expert parallelism"]) {
      const results = computeCommandSearchResults({ ...inputs, topics: source, query, category: "topic" });
      expect(results.find(row => row.title === "分布式并行计算优化 · 导引")?.to).toBe("/topics/distributed-parallel-optimization");
      expect(results.find(row => row.title === "分布式并行计算优化 · 专题剖析")?.to).toBe("/topics/distributed-parallel-optimization?view=analysis");
    }
    const problem = DISTRIBUTED_PARALLEL_PROBLEMS.find(row => row.prs.some(card => card.number === 23597))!;
    const card = problem.prs.find(row => row.number === 23597)!;
    const results = computeCommandSearchResults({ ...inputs, topics: source, query: "#23597", category: "topic" });
    const entry = results.find(row => row.to.includes(`card=${card.id}`));
    expect(entry?.to).toBe(`/topics/distributed-parallel-optimization?view=analysis&problem=${problem.id}&card=${card.id}`);
    expect(entry?.title).toContain("vllm-project/vllm-ascend #23597");
    expect(results.some(row => row.id.includes(`problem-${problem.id}`))).toBe(true);
    const prResults = computeCommandSearchResults({ ...inputs, topics: source, query: "23597", category: "pr" });
    expect(prResults.some(row => row.kind === "pr" && row.to === entry?.to)).toBe(true);
  });

  it("searches paper limitations and evidence without turning them into daily PRs", () => {
    const card = DISTRIBUTED_PARALLEL_PROBLEMS.flatMap(row => row.papers)[0];
    const results = computeCommandSearchResults({ ...inputs, query: card.effectsAndLimits.limitations, category: "topic" });
    expect(results.some(row => row.to.includes(`card=${card.id}`))).toBe(true);
    expect(results.every(row => row.kind === "topic")).toBe(true);
  });
  it.each(["loaded", "fallback"])("indexes AlpaServe and distinguishes SGLang from vLLM with %s topics", mode => {
    const source = mode === "loaded" ? topics : undefined;
    const papers = computeCommandSearchResults({ ...inputs, topics: source, query: "AlpaServe", category: "topic" });
    expect(papers.some(row => row.to.endsWith("problem=p1&card=paper-alpaserve"))).toBe(true);
    const prs = computeCommandSearchResults({ ...inputs, topics: source, query: "47574", category: "pr" });
    const card = prs.find(row => row.to.includes("card=pr-sglang-47574"));
    expect(card?.badge).toBe("SGLang #47574");
    expect(card?.badgeTone).toBe("topic");
    expect(card?.to).toContain("problem=p5");
  });

  it.each(["loaded", "fallback"])("finds the control-plane topic by name and RIDE with %s topics", mode => {
    const source = mode === "loaded" ? topics : undefined;
    for (const query of ["", "RIDE", "分布式推理控制面"]) {
      const results = computeCommandSearchResults({ ...inputs, topics: source, query, category: "topic" });
      expect(results.find(row => row.id === "topic-distributed-inference-control-plane")?.to).toBe("/topics/distributed-inference-control-plane");
    }
  });

  it.each(["loaded", "fallback"])("finds problem keywords and PR numbers with %s topics", mode => {
    const source = mode === "loaded" ? topics : undefined;
    for (const query of ["GraphBreak", "72000", "# 72000", "graph replay study 1-1"]) {
      const results = computeCommandSearchResults({ ...inputs, topics: source, query, category: "topic" });
      const problems = results.filter(row => row.id.startsWith("topic-aclgraph-problem-"));
      expect(problems.map(row => row.id)).toEqual(["topic-aclgraph-problem-p1"]);
      expect(problems[0].to).toBe("/topics/aclgraph?view=analysis&problem=p1");
      for (const text of stale) expect(JSON.stringify(results)).not.toContain(text);
    }
  });

  it.each(["loaded", "fallback"])("keeps ACL keywords out of other topics with %s topics", mode => {
    const source = mode === "loaded" ? topics : undefined;
    const results = computeCommandSearchResults({ ...inputs, topics: source, query: "  ACLGRAPH  ", category: "topic" });
    expect(results.length).toBeGreaterThanOrEqual(2);
    expect(results.every(row => row.to.startsWith("/topics/aclgraph"))).toBe(true);
    const spec = computeCommandSearchResults({ ...inputs, topics: source, query: "speculative", category: "topic" });
    expect(spec.find(row => row.id === "topic-speculative-decoding")?.to).toBe("/topics/speculative-decoding");
  });

  it("encodes problem IDs, uses fixture statistics and leaves inputs unchanged", () => {
    const problems = makeAclGraphProblems();
    problems[0].id = "p 1/&?";
    const original = structuredClone(problems);
    const results = computeCommandSearchResults({ ...inputs, query: "GraphBreak", aclProblems: problems });
    expect(results.find(row => row.id === "topic-aclgraph-analysis")?.subtitle).toContain("6 大核心问题 · 24 篇论文 · 24 条 PR");
    const result = results.find(row => row.id === "topic-aclgraph-problem-p 1/&?")!;
    expect(result.to).toBe("/topics/aclgraph?view=analysis&problem=p+1%2F%26%3F");
    expect(problems).toEqual(original);
    expect(computeCommandSearchResults({ ...inputs, query: "unmatchable-keyword" })).toEqual([]);
  });

  it("preserves daily report, stage, PR and MOD results and category boundaries", () => {
    const catalog: Catalog = { schemaVersion: 1, days: { "2026-11-18": { current: "version", versions: [
      { sha256: "version", path: "2026-11-18/version/report.json", counts: { upstream: 2, ascend: 3, papers: 1 } },
    ] } } };
    const deduplicatedPRs: typeof inputs.deduplicatedPRs = [{ workId: "github:vllm-project/vllm#555", title: "Cache plan", day: "2026-11-18", version: "version", number: "V1", stage: "decode" }];
    const mods: typeof inputs.mods = [{ componentId: "engine-mod", displayName: "Graph runtime MOD", aliases: ["engine"], problemSummary: "Cache execution plans", maintainerNames: ["Alice"], stageIds: ["decode"], eligibilityLabel: "有依据" }];
    const source = { ...inputs, catalog, days: ["2026-11-18"], deduplicatedPRs, mods };
    expect(computeCommandSearchResults({ ...source, query: "2026-11", category: "report" }).map(row => row.to)).toEqual(["/reports/2026-11-18"]);
    const report = computeCommandSearchResults({ ...source, query: "", category: "report" })[0];
    expect(report.subtitle).toBe("vLLM 2 项 · vLLM Ascend 3 项 · 论文 1 篇");
    expect(computeCommandSearchResults({ ...source, query: "555", category: "pr" }).map(row => row.to)).toEqual(["/reports/2026-11-18?section=V1&version=version"]);
    expect(computeCommandSearchResults({ ...source, query: "Alice", category: "mod" }).map(row => row.to)).toEqual(["/group-mods/engine-mod"]);
    expect(computeCommandSearchResults({ ...source, query: "decode", category: "topic" }).some(row => row.to === "/?stage=decode")).toBe(true);
    for (const [category, kind] of [["report", "report"], ["pr", "pr"], ["mod", "mod"]] as const) expect(computeCommandSearchResults({ ...source, query: "", category }).every(row => row.kind === kind)).toBe(true);
  });
});
