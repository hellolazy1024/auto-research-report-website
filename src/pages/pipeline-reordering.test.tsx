import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import TopicPages from "./TopicPages";
import PipelineReorderingTopic from "./PipelineReorderingTopic";
import {
  PIPELINE_PATH, PIPELINE_PROBLEMS, PIPELINE_SOURCE_PROBLEMS, PIPELINE_REFERENCES, PIPELINE_CATEGORIES, PIPELINE_GUIDE_CASES, buildPipelineSchedule, pipelineCategoryHref, pipelineCardHref, pipelineStats, resolvePipelineSearch,
} from "./pipeline-reordering";
import { validateAclGraphProblems } from "./aclgraph-analysis";
import { computeCommandSearchResults } from "../shell/CommandSearchModal";

const render = (path: string) => renderToStaticMarkup(<MemoryRouter initialEntries={[path]}><PipelineReorderingTopic /></MemoryRouter>);

describe("pipeline schedule teaching model", () => {
  it.each([
    [4, 3, 0, 14, 11],
    [3, 6, 0, 18, 15],
    [4, 3, 5, 14, 16],
  ])("accounts for completion time and overlap slowdown (%s,%s,%s)", (c, m, penalty, serialTotal, overlapTotal) => {
    expect(buildPipelineSchedule(c, m, false).total).toBe(serialTotal);
    expect(buildPipelineSchedule(c, m, true, penalty).total).toBe(overlapTotal);
  });

  it("preserves each batch dependency and serializes each resource across the slider range", () => {
    for (const compute of [3, 4]) for (let comm = 1; comm <= 8; comm++) for (const overlap of [false, true]) for (const penalty of [0, 5]) {
      const { tasks, total } = buildPipelineSchedule(compute, comm, overlap, penalty);
      const [a, ca, b, cb] = tasks;
      expect(ca.start).toBeGreaterThanOrEqual(a.end);
      expect(cb.start).toBeGreaterThanOrEqual(b.end);
      expect(b.start).toBeGreaterThanOrEqual(a.end);
      expect(cb.start).toBeGreaterThanOrEqual(ca.end);
      expect(total).toBe(Math.max(...tasks.map(t => t.end)));
      expect(tasks.every(t => t.end > t.start)).toBe(true);
      expect(ca.end - ca.start).toBe(comm);
      expect(cb.end - cb.start).toBe(comm);
    }
  });

  it.each([[0, 2, 0], [2, -1, 0], [2, 3, -1], [Infinity, 3, 0]])("rejects invalid durations", (compute, comm, penalty) => {
    expect(() => buildPipelineSchedule(compute, comm, true, penalty)).toThrow(RangeError);
  });
});

describe("pipeline evidence and navigation", () => {
  it("integrates every chapter of the latest continuous guide with the four selected analysis problems", () => {
    expect(PIPELINE_CATEGORIES.map(category => category.id)).toEqual(["cross-device", "host-device", "operator"]);
    expect(PIPELINE_PROBLEMS.map(problem => problem.id)).toEqual(["resource-order", "microbatch", "distributed", "operator-state"]);
    const analysis = render(PIPELINE_PATH + "?view=analysis");
    expect(analysis).toContain("流水线优化：问题与进展");
    expect((analysis.match(/data-card-id=/g) ?? []).length).toBe(12);
    expect(analysis).not.toContain('class="pipeline-categories"');
    expect(analysis).not.toContain('class="pipeline-reading-pagination"');
    for (const problem of PIPELINE_PROBLEMS) expect(analysis).toContain('id="problem-' + problem.id + '"');
    expect(analysis).not.toContain('id="problem-host-device"');
    expect(analysis).not.toContain('id="problem-host-buffer"');
    for (const category of PIPELINE_CATEGORIES) {
      const guide = render(pipelineCategoryHref(category.id, "guide"));
      expect(guide).toContain('aria-label="流水线优化完整导引"');
      const offsets = ["overview", "cross-device", "host-device", "operator", "combination", "materials"].map(id => guide.indexOf('id="pipeline-' + id + '"'));
      expect(offsets.every(offset => offset >= 0)).toBe(true);
      expect(offsets).toEqual([...offsets].sort((a, b) => a - b));
      expect(guide).not.toContain('class="pipeline-category-card"');
      expect(guide).not.toContain('aria-label="按分类继续阅读"');
      expect(guide).toContain('href="' + pipelineCategoryHref(category.id, "guide") + '"');
      expect(guide).toContain('href="' + PIPELINE_PATH + '?view=analysis"');
      expect(pipelineCategoryHref(category.id, "analysis")).toBe(PIPELINE_PATH + "?view=analysis");
      expect(render(PIPELINE_PATH + "?view=analysis&category=" + category.id)).toBe(analysis);
      for (const problem of PIPELINE_PROBLEMS) expect(guide).toContain('?view=analysis&amp;problem=' + problem.id);
    }
  });

  it("keeps card and problem identities while dropping category parameters from analysis", () => {
    const card = resolvePipelineSearch(new URLSearchParams("category=operator&card=pr-vllm-66052"));
    expect(card.category.id).toBe("host-device");
    expect(card.params.get("category")).toBeNull();
    expect(card.params.get("problem")).toBe("host-buffer");
    expect(pipelineCardHref("host-buffer", "pr-vllm-66052")).toBe(PIPELINE_PATH + "?view=analysis&problem=host-buffer&card=pr-vllm-66052");
    const problem = resolvePipelineSearch(new URLSearchParams("category=operator&problem=microbatch"));
    expect(problem.params.toString()).toBe("view=analysis&problem=microbatch");
    const unknown = resolvePipelineSearch(new URLSearchParams("view=analysis&category=unknown"));
    expect(unknown.params.toString()).toBe("view=analysis");
    expect(resolvePipelineSearch(new URLSearchParams("category=unknown")).params.toString()).toBe("");
  });

  it("normalizes old overlap category URLs and preserves out-of-scope cards as clearly marked references", () => {
    const overlap = resolvePipelineSearch(new URLSearchParams("category=compute-communication"));
    expect(overlap.category.id).toBe("operator");
    expect(overlap.params.toString()).toBe("category=operator");
    for (const reference of PIPELINE_REFERENCES) {
      const old = resolvePipelineSearch(new URLSearchParams("view=analysis&problem=" + reference.problemId + "&card=" + reference.cardId));
      expect(old.reference).toBeDefined();
      expect(old.params.get("card")).toBe(reference.cardId);
      const html = render(PIPELINE_PATH + "?" + old.params.toString());
      expect(html).toContain("相邻专题参考，不计入本专题");
      expect(html).toContain(reference.topic.replaceAll("&", "&amp;"));
      expect(html).toContain('role="dialog"');
    }
    const archivedProblem = resolvePipelineSearch(new URLSearchParams("problem=stage-bubbles"));
    expect(archivedProblem.reference?.problem.papers).toHaveLength(2);
  });

  it("keeps evidence identities and valid problem-to-material relationships", () => {
    expect(validateAclGraphProblems(PIPELINE_PROBLEMS)).toEqual([]);
    const cards = PIPELINE_SOURCE_PROBLEMS.flatMap(p => [...p.papers, ...p.prs]);
    expect(cards.map(card => card.id).sort()).toEqual([
      "paper-agrawal2024sarathi", "paper-hwang2026pipeline", "paper-liang2026streamep",
      "paper-zhu2025nanoflow", "paper-chen2025opara", "paper-hong2026flashoverlap", "paper-zuo2025cloudmatrix384",
      "pr-vllm-64145", "pr-vllm-66052", "pr-vllm-63483", "pr-vllm-66465", "pr-vllm-60734", "pr-vllm-60735", "pr-vllm-56476",
      "pr-vllm-ascend-19716", "pr-vllm-ascend-19909", "pr-vllm-ascend-22200", "pr-vllm-ascend-20242",
    ].sort());
    for (const problem of PIPELINE_PROBLEMS) {
      const ownIds = [...problem.papers, ...problem.prs].map(card => card.id);
      expect(problem.relations.length).toBeGreaterThan(0);
      for (const relation of problem.relations) {
        expect(relation.summary.trim()).not.toBe("");
        expect(relation.cardIds.every(id => ownIds.includes(id))).toBe(true);
      }
    }
    const primaryIds = PIPELINE_PROBLEMS.flatMap(problem => [...problem.papers, ...problem.prs].map(card => card.id));
    const referenceIds = PIPELINE_REFERENCES.map(reference => reference.cardId);
    expect(primaryIds.filter(id => referenceIds.includes(id))).toEqual([]);
    const guideIds = PIPELINE_GUIDE_CASES.map(item => item.cardId);
    expect([...primaryIds, ...referenceIds, ...guideIds].sort()).toEqual(cards.map(card => card.id).sort());
    expect(primaryIds.some(id => guideIds.includes(id))).toBe(false);
    expect(pipelineStats.totalCards).toBe(12);
    expect(pipelineStats.problems).toBe(4);
    expect(PIPELINE_REFERENCES).toHaveLength(4);
  });

  it.each(["problem=operator-lifetime", "problem=operator-lifetime&card=pr-vllm-60735"])("preserves links when concrete faults are grouped into a common problem: %s", search => {
    const resolved = resolvePipelineSearch(new URLSearchParams(search));
    expect(resolved.params.get("problem")).toBe("operator-state");
    expect(resolved.category.id).toBe("operator");
    if (search.includes("card=")) expect(resolved.params.get("card")).toBe("pr-vllm-60735");
  });

  it("opens a card in its actual problem and drops unrelated or invalid query values", () => {
    const resolved = resolvePipelineSearch(new URLSearchParams("problem=distributed&card=pr-vllm-64145&debug=1&utm_source=review"));
    expect(resolved.section).toBe("analysis");
    expect(resolved.params.get("problem")).toBe("host-device");
    expect(resolved.params.get("card")).toBe("pr-vllm-64145");
    expect(resolved.params.get("debug")).toBeNull();
    expect(resolved.params.get("utm_source")).toBe("review");
    expect(resolvePipelineSearch(new URLSearchParams("view=unknown&problem=unknown&card=unknown")).params.toString()).toBe("");
  });

  it("retains old card links when a concrete fixed problem is separated from host scheduling", () => {
    const resolved = resolvePipelineSearch(new URLSearchParams("view=analysis&problem=host-device&card=pr-vllm-66052"));
    expect(resolved.params.get("problem")).toBe("host-buffer");
    expect(resolved.params.get("card")).toBe("pr-vllm-66052");
    const html = render(PIPELINE_PATH + "?" + resolved.params.toString());
    expect(html).toContain('role="dialog"');
    expect(html).toContain("逐步保留元数据");
    expect(html).toContain("暂无明确新增研究机会");
  });

  it("retains selected progress and the completed guide repair case with clear statistical boundaries", () => {
    const html = render(PIPELINE_PATH + "?view=analysis");
    expect(html).toContain("背景与场景");
    expect(html).toContain("现有工作与进展");
    expect(html).toContain("研究机会");
    expect(html).not.toContain("材料对应关系");
    const guideCase = render(PIPELINE_PATH + "?view=analysis&problem=host-buffer");
    expect(guideCase).toContain("导引工程案例，不计入本轮专题剖析");
    expect(guideCase).toContain("工程问题 · 已有合入修复");
    expect(guideCase).toContain("暂无明确新增研究机会");
    const evidence = render(PIPELINE_PATH + "?view=analysis&card=pr-vllm-ascend-19716");
    expect(evidence).toContain("原文与补丁归纳");
    expect(html).not.toContain("现有工作局限</h3>");
    expect(html).not.toContain("研究机会（Research Gap）");
    for (const problem of PIPELINE_PROBLEMS) {
      for (const card of [...problem.papers, ...problem.prs]) expect(html).toContain('data-card-id="' + card.id + '"');
    }
  });

  it("preserves every historical card identity and its details after selecting the main problems", () => {
    for (const problem of PIPELINE_SOURCE_PROBLEMS) for (const card of [...problem.papers, ...problem.prs]) {
      const resolved = resolvePipelineSearch(new URLSearchParams("category=host-device&problem=" + problem.id + "&card=" + card.id));
      expect(resolved.params.get("card")).toBe(card.id);
      expect(resolved.params.get("category")).toBeNull();
      const html = render(PIPELINE_PATH + "?" + resolved.params.toString());
      expect(html).toContain('role="dialog"');
      expect(html).toContain(card.url!.replaceAll("&", "&amp;"));
      if (PIPELINE_GUIDE_CASES.some(item => item.cardId === card.id)) expect(resolved.reference?.kind).toBe("guide-case");
      else if (PIPELINE_REFERENCES.some(item => item.cardId === card.id)) expect(resolved.reference?.kind).toBe("boundary");
      else expect(resolved.reference).toBeUndefined();
    }
  });

  it("preserves valid guide chapter anchors and drops invalid or analysis-only values", () => {
    expect(resolvePipelineSearch(new URLSearchParams("section=combination&utm_source=review&debug=1")).params.toString()).toBe("utm_source=review&section=combination");
    expect(resolvePipelineSearch(new URLSearchParams("section=materials")).params.toString()).toBe("section=materials");
    expect(resolvePipelineSearch(new URLSearchParams("section=unknown")).params.toString()).toBe("");
    expect(resolvePipelineSearch(new URLSearchParams("view=analysis&section=materials&category=operator")).params.toString()).toBe("view=analysis");
  });

  it("serves the static topic even when the generated topic index is unavailable", () => {
    const html = renderToStaticMarkup(<MemoryRouter initialEntries={[PIPELINE_PATH]}><Routes><Route path="/topics/:topicId" element={<TopicPages error="index unavailable" />} /></Routes></MemoryRouter>);
    expect(html).toContain("流水线优化专题分区");
    expect(html).toContain("流水线优化完整导引");
    expect(html).not.toContain("暂无可用的专题索引");
  });

  it("uses the shared analysis and modal on this topic's deep links", () => {
    const html = render(PIPELINE_PATH + "?view=analysis&card=pr-vllm-64145&problem=host-device");
    expect(html).toContain('data-testid="pipeline-reordering-analysis"');
    expect(html).toContain('role="dialog"');
    expect(html).toContain("async-scheduling-depth");
    expect(html).toContain("https://github.com/vllm-project/vllm/pull/64145");
    expect(html).not.toContain("剥离伪 Gap");
    expect(html).not.toContain("稍后将展示 6 大核心问题");
  });

  it.each(["流水线优化", "流水线重排", "StreamEP", "DBO", "Opara", "跨设备执行", "流水空泡"])("finds the topic through global search for %s", query => {
    const matches = computeCommandSearchResults({
      query, category: "topic", topics: [{ id: "aclgraph", title: "ACL Graph", description: "" }],
      days: [], deduplicatedPRs: [], mods: [], aclProblems: [],
    });
    expect(matches.some(m => m.to === PIPELINE_PATH)).toBe(true);
  });
});
