import flowIndex from "../../public/word-reports/flow-index.json";
import { uniquePRs } from "../pages/ReportTrends";
import type { IndexedPR } from "../pages/InferenceMap";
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
  it.each(["OPset", "SwiGLU", "冗余清零", "Hydragen", "FlashAttention", "级联注意力"])("finds the operator topic for %s before and after loading", query => {
    for (const source of [topics, undefined]) {
      const results = computeCommandSearchResults({ ...inputs, topics: source, query, category: "topic" });
      expect(results.find(row => row.id === "topic-operator-optimization")?.to).toBe("/topics/operator-optimization");
    }
  });

  it.each([
    ["EngineTailor", "engine-architecture", "enginetailor"],
    ["2611.37129", "engine-architecture", "enginetailor"],
    ["https://arxiv.org/pdf/2611.37129", "engine-architecture", "enginetailor"],
    ["Atrex-Bench", "kernel-integration", "atrex"],
    ["AKA", "kernel-integration", "atrex"],
  ])("opens the RSI paper for %s", (query, problem, card) => {
    for (const source of [topics, undefined]) {
      const results = computeCommandSearchResults({ ...inputs, topics: source, query, category: "topic" });
      const paper = results.find(row => row.id === `topic-rsi-card-${card}`);
      expect(paper?.to).toBe(`/topics/rsi?view=analysis&problem=${problem}&card=${card}`);
    }
  });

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


describe("published bilingual daily PR search (#240)", () => {
  const prs = uniquePRs(flowIndex.entries);
  const search = (query: string, entries = prs) => computeCommandSearchResults({ ...inputs, category: "pr", query, deduplicatedPRs: entries });
  it.each([
    ["sleep", "vllm-ascend", "20427"], ["SLEEP", "vllm-ascend", "20427"],
    ["offload", "vllm-ascend", "18604"], ["offload", "vllm-ascend", "21256"],
    ["workspace", "vllm", "67279"], ["workspaces", "vllm", "67279"],
    ["in process shutdown", "vllm", "67279"], ["in-process shutdown", "vllm", "67279"],
    ["exact-expert offload", "vllm-ascend", "18604"], ["休眠", "vllm-ascend", "20427"],
    ["卸载", "vllm-ascend", "18604"], ["工作区", "vllm", "67279"], ["#20427", "vllm-ascend", "20427"],
  ])("finds daily %s -> %s #%s with its pinned destination", (query, repo, number) => {
    const workId = `github:vllm-project/${repo}#${number}`;
    const row = prs.find(item => item.workId === workId)!;
    const result = search(query).find(item => item.id === `pr-${workId}`);
    expect(result?.to).toBe(`/reports/${row.day}?section=${row.number}&version=${row.version}`);
    expect(result?.title).toBe(row.title);
  });
  it("retains date, repository and stage searches and keeps topics distinct from daily reports", () => {
    const row = prs.find(item => item.workId.endsWith("#67279"))!;
    for (const query of [row.day, "vllm", "资源回收", "67279"]) expect(search(query, [row]).some(item => item.id === `pr-${row.workId}`)).toBe(true);
    const results = search("workspace");
    expect(results.some(item => item.id.startsWith("topic-pr-"))).toBe(true);
    expect(results.some(item => item.id === `pr-${row.workId}`)).toBe(true);
    expect(search("unrelated-zebra-submarine-999999")).toEqual([]);
  });
  it("merges later English and Chinese aliases without changing the first fixed link or source inputs", () => {
    const first = { day: "2026-11-20", version: "first", stage: "decode", number: "A2", workId: "github:vllm-project/vllm-ascend#99999", title: "新中文标题" };
    const later = { ...first, day: "2026-11-18", version: "older", number: "A7", stage: "prefill", title: "旧中文标题", originalTitle: "Expert offload", searchText: "paged-workspaces" };
    const snapshots = JSON.stringify([first, later]);
    const merged = uniquePRs([first, later]);
    expect(merged[0]).toMatchObject({ ...first, stage: "classification_conflict" });
    for (const query of ["offload", "paged workspaces", "旧中文标题", "新中文标题"]) expect(search(query, merged).find(item => item.id === `pr-${first.workId}`)?.to).toBe("/reports/2026-11-20?section=A2&version=first");
    expect(JSON.stringify([first, later])).toBe(snapshots);
  });
  it("searches actual flow_index output when the latest report omits the optional originalTitle", async () => {
    // The browser TS config has no Node globals; keep these test-only imports dynamic.
    const childProcessModule = "node:child_process", processModule = "node:process";
    const [{ execFileSync }, { default: process }] = await Promise.all([import(childProcessModule), import(processModule)]);
    const python = process.env.RESEARCH_WORKBENCH_PYTHON || process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
    const index: { entries: IndexedPR[] } = JSON.parse(execFileSync(python, ["scripts/pr_search_fixture.py"], { encoding: "utf8" }));
    const snapshots = structuredClone(index.entries);
    const workId = "github:vllm-project/vllm-ascend#20427";
    const observations = index.entries.filter(item => item.workId === workId);
    expect(observations).toHaveLength(2);
    const [first, older] = observations;
    expect(first.day > older.day).toBe(true);
    expect(first).not.toHaveProperty("originalTitle");
    expect(first.searchText?.toLowerCase()).not.toContain("sleep");
    expect(older.originalTitle?.toLowerCase()).toContain("sleep");

    const merged = uniquePRs(index.entries);
    expect(merged).toHaveLength(2);
    for (const query of ["sleep", "SLEEP", "Older display title"]) {
      expect(search(query, merged).filter(item => item.id === `pr-${workId}`)).toEqual([
        expect.objectContaining({ title: first.title, to: `/reports/${first.day}?section=${first.number}&version=${first.version}` }),
      ]);
      expect(search(query, merged).some(item => item.id === "pr-github:vllm-project/vllm#20427")).toBe(false);
    }
    const sameNumber = search("20427", merged).filter(item => item.id.startsWith("pr-github:"));
    expect(sameNumber.map(item => item.id)).toEqual([`pr-${workId}`, "pr-github:vllm-project/vllm#20427"]);
    expect(sameNumber.map(item => item.to)).toEqual([
      `/reports/${first.day}?section=A2&version=${first.version}`,
      `/reports/${first.day}?section=V1&version=${first.version}`,
    ]);
    expect(index.entries).toEqual(snapshots);
  });
});
