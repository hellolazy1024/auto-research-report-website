import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import actualIndex from "../../public/word-reports/topics.json";
import TopicPages, { type Topic, type TopicIndex } from "./TopicPages";
import TopicResearchReport from "./TopicResearchReport";
import { specDecProblems, specDecBaselineSources, specDecRelevance } from "./specdec-analysis";
import { specDecEvidence } from "./specdec-evidence";
import { filterSpecDecProblems, findSpecDecEntry } from "./SpecDecAnalysis";

const index = actualIndex as unknown as TopicIndex;
const spec = index.topics.find(item => item.id === "speculative-decoding") as Topic;
function render(path: string): string {
  return renderToStaticMarkup(<MemoryRouter initialEntries={[path]}>
    <Routes><Route path="/topics/:topicId" element={<TopicPages index={index} />} /></Routes>
  </MemoryRouter>);
}

describe("SpecDec novice-to-research reading contract", () => {
  it("does not publish retired manuscript or report metadata", () => {
    expect(spec.academicPaper).toBeUndefined();
    expect(spec.report).toBeUndefined();
    expect(spec.survey).toBeUndefined();
    expect(spec.candidateBaseline).toHaveLength(105);
    expect(spec.archivedSurvey?.reportVersion).toMatch(/^[a-f0-9]{64}$/);
    const historical = render("/topics/speculative-decoding?view=report&version=" + spec.archivedSurvey!.reportVersion);
    expect(historical).toContain("正在加载原文对应版本");
    expect(historical).not.toContain("PR 收录趋势");
  });

  it("keeps the mechanism guide and exposes only active topic sections", () => {
    const guide = render("/topics/speculative-decoding");
    expect(guide).toContain("一次 Target 前向");
    expect(guide).toContain("从零开始，如何阅读本专题？");
    expect(guide).toContain("PR 与趋势");
    expect(guide).not.toContain("阅读综述");
    expect(guide).not.toContain("学术综述");
    expect(guide).not.toContain("社区报告档案");
    expect(guide).not.toContain("view=paper");
    expect(guide).not.toContain("view=report");
    for (const label of ["机制模型", "本轮接受的草稿数", "首次拒绝", "注意力 KV", "递推状态", "理论局部解码速率比", "1.61×"]) expect(guide).toContain(label);
    for (const id of ["specdec-k", "specdec-alpha", "specdec-verify-cost"]) expect(guide).toContain('id="' + id + '"');
    expect(render("/topics/speculative-decoding?view=paper")).not.toContain("下载同版 PDF");
    expect(render("/topics/speculative-decoding?view=report")).toContain("PR 收录趋势");
  });

  it("teaches the execution path before linking research assets", () => {
    const guide = render("/topics/speculative-decoding");
    const intro = guide.indexOf('id="specdec-start"');
    const round = guide.indexOf('id="specdec-round-heading"');
    const runtime = guide.indexOf('id="specdec-runtime"');
    expect(intro).toBeGreaterThan(-1);
    expect(round).toBeGreaterThan(intro);
    expect(runtime).toBeGreaterThan(round);
    expect(guide).toContain("Scheduler · 调度本轮工作");
    expect(guide).toContain("Rejection Sampler · 验证与纠正");
    expect(guide).toContain("vllm/v1/worker/gpu/spec_decode/rejection_sampler.py");
    expect(guide).toContain("vLLM Ascend · Speculative Decoding 使用指南");
    expect(guide).toContain("adaptive_verification.md");
    expect(guide).toContain("机制模型分步导读");
    expect(guide).toContain("逻辑候选不等于物理执行形状");
    expect(guide).toContain('id="specdec-draft-cost"');
    expect(guide).toContain("普通解码：2");
  });

  it("exposes the problem-driven analysis and live PR route", () => {
    const analysis = render("/topics/speculative-decoding?view=analysis");
    for (const id of ["physical-budget","state-commit","history","distributed","critical-path","profitability","tree-verification","draft-alignment"]) {
      expect(analysis).toContain('id="sd-problem-'+id+'"');
    }
    expect(analysis).toContain("背景（痛点与场景）");
    expect(analysis).toContain("现有工作与进展");
    expect(analysis).toContain("研究机会");
    const detail = render("/topics/speculative-decoding?view=analysis&problem=critical-path&card=vllm-ascend%2323657");
    expect(detail).toContain("优化方法");
    expect(detail).toContain("效果与边界");
    expect(detail).toContain("188.62");
    expect(detail).toContain('class="sd-evidence-dialog"');
    const evict = render("/topics/speculative-decoding?view=analysis&problem=distributed&card=paper%3AEVICT");
    expect(evict).toContain("176.34");
    expect(evict).toContain("分布式投机的通信契约与专家负载协调");
    expect(analysis).toContain("官方文档与公开实现");
    expect(analysis).toContain("github.com/vllm-project/vllm/pull/70191");
    expect(analysis).toContain("Windowed-MTP");
    expect(analysis).toContain("SPEED-Bench");
    expect(analysis).toContain("github.com/sgl-project/sglang/pull/50966");
    expect(analysis).toContain("github.com/sgl-project/sglang/pull/40001");
    expect(analysis).toContain("/group-mods/diffspec?view=compare");
    expect(analysis).toContain("view=evidence");
    expect(analysis).not.toContain("view=paper");
    expect(analysis).not.toContain("view=report");
    expect(render("/topics/speculative-decoding")).toContain("view=analysis");
  });

  it("keeps canonical IDs, evidence links and source boundaries consistent", () => {
    const all = specDecProblems.flatMap(problem => problem.evidence);
    const ids = new Set(all.map(card => card.id));
    expect(ids.size).toBe(Object.keys(specDecEvidence).length);
    for (const problem of specDecProblems) {
      expect(new Set(problem.evidence.map(card => card.id)).size).toBe(problem.evidence.length);
      expect(specDecBaselineSources[problem.id]?.length).toBeGreaterThan(0);
      const resources = [...problem.evidence, ...specDecBaselineSources[problem.id]];
      for (const source of resources) expect(source.href).not.toMatch(/github\.com\/(?:intellistream|vllm-hust)\//i);
    }
    for (const card of all) {
      expect(card.id).toBeTruthy();
      expect(card.href).toMatch(/^https:\/\//);
      expect(card.problem && card.method && card.outcome && card.locator).toBeTruthy();
    }
    expect(findSpecDecEntry("distributed","paper:HybridSpec")?.problem.id).toBe("distributed");
    expect(findSpecDecEntry("invalid","paper:HybridSpec")?.card.title).toBe("HybridSpec");
    expect(findSpecDecEntry(null,"missing")).toBeUndefined();
    const megaTree = filterSpecDecProblems("pr","23324 MegaTree").flatMap(row=>row.evidence);
    expect(megaTree.some(card=>card.id==="vllm-ascend#23324")).toBe(true);
    expect(megaTree.every(card=>card.kind==="pr")).toBe(true);
    expect(filterSpecDecProblems("paper","JetSpec").flatMap(row=>row.evidence).some(card=>card.id==="paper:JetSpec")).toBe(true);
    expect(filterSpecDecProblems("all","nonexistent-xyz987")).toHaveLength(0);
  });

  it("retires SpecDec report routes while preserving ACLGraph historical reader", () => {
    for (const search of ["view=report", "view=report&edition=2026-11-18", "view=report&tab=archive", "view=report&read=full", "part=survey-section-0"]) {
      const html = render("/topics/speculative-decoding?" + search);
      expect(html).toContain("PR 收录趋势");
      expect(html).not.toContain('id="survey-analysis"');
      expect(html).not.toContain("每周研究报告");
      expect(html).not.toContain("历史版本");
    }
    const acl = index.topics.find(item => item.id === "aclgraph")!;
    const brief = renderToStaticMarkup(<MemoryRouter initialEntries={["/topics/aclgraph?read=brief"]}><TopicResearchReport topic={acl} report={acl.report!} embedded /></MemoryRouter>);
    const full = renderToStaticMarkup(<MemoryRouter initialEntries={["/topics/aclgraph?read=full"]}><TopicResearchReport topic={acl} report={acl.report!} embedded /></MemoryRouter>);
    expect(brief).toContain("研究范围与方法");
    expect(brief).toContain("如何使用这些来源");
    const outer = (html: string) => html.match(/<details[^>]*id="survey-analysis"[^>]*>/)?.[0];
    const chapters = (html: string) => [...html.matchAll(/<details[^>]*class="survey-body-section"[^>]*>/g)].map(match => match[0]);
    expect(outer(brief)).toBeDefined();
    expect(outer(brief)).not.toContain('open=""');
    expect(chapters(brief)).toHaveLength(8);
    expect(chapters(brief).every(tag => !tag.includes('open=""'))).toBe(true);
    expect(outer(full)).toContain('open=""');
    expect(chapters(full)).toHaveLength(8);
    expect(chapters(full).every(tag => tag.includes('open=""'))).toBe(true);
  });

  it("keeps live candidates in the PR library even through retired report URLs", () => {
    const incoming = { ...spec.entries[0], workId: "github:vllm-project/vllm#999999",
      title: "New PR: dynamic speculative verification", url: "https://github.com/vllm-project/vllm/pull/999999", day: "2026-11-19" };
    const next = { ...spec, entries: [...spec.entries, incoming] };
    const nextIndex = { ...index, topics: index.topics.map(item => item.id === spec.id ? next : item) };
    const renderNext = (search: string) => renderToStaticMarkup(<MemoryRouter initialEntries={["/topics/speculative-decoding?"+search]}>
      <Routes><Route path="/topics/:topicId" element={<TopicPages index={nextIndex} />} /></Routes>
    </MemoryRouter>);
    expect(renderNext("view=report")).toContain(incoming.title);
    expect(renderNext("view=evidence&q=999999")).toContain(incoming.title);
    expect(renderNext("view=evidence&week=2026-11-22&q=999999")).toContain(incoming.title);
  });

  it("preserves canonical cards and presents guideline-required metadata", () => {
    const all = specDecProblems.flatMap(problem => problem.evidence);
    const unique = new Map(all.map(card => [card.id, card]));
    expect(specDecProblems.length).toBeGreaterThan(0);
    expect(unique.size).toBe(Object.keys(specDecEvidence).length);
    expect(new Set(specDecProblems.map(problem => problem.id)).size).toBe(specDecProblems.length);
    for (const problem of specDecProblems) {
      expect(new Set(problem.evidence.map(card => card.id)).size).toBe(problem.evidence.length);
    }
    for (const card of unique.values()) {
      expect(card.fullTitle).toBeTruthy();
      expect(card.review?.result).toBeTruthy();
      expect(card.review?.conditions).toBeTruthy();
      expect(card.review?.limits).toBeTruthy();
      expect(card.evidenceRefs?.length).toBeGreaterThan(0);
      for (const ref of card.evidenceRefs ?? []) {
        expect(ref.section).toBeTruthy();
        expect(ref.excerpt).toBeTruthy();
        expect(ref.sourceUrl).toMatch(/^https:\/\//);
        const originalHost = new URL(card.href).hostname;
        const sourceHost = new URL(ref.sourceUrl).hostname;
        if (ref.kind === "原文摘要镜像") {
          const originalId = card.href.match(/\/abs\/([^/]+)$/)?.[1];
          expect(originalId).toBeTruthy();
          expect(new URL(ref.sourceUrl).pathname).toBe("/abs/" + originalId);
          expect(["searcharxiv.org", "arxiv.cnoctave.top"]).toContain(sourceHost);
        } else if (card.kind === "paper" && sourceHost === "arxiv.org" && originalHost !== sourceHost) {
          const preprints: Record<string, string> = {
            "paper:AdaServe": "2501.12162",
            "paper:EAGLE-3": "2503.01840v1",
            "paper:MagicDec": "2408.11049v3",
            "paper:LongSpec": "2502.17421v1",
            "paper:BanditSpec": "2505.15141v1",
            "paper:CAST": "2510.26577v1",
            "paper:DistillSpec": "2310.08461",
            "paper:NanoSpec": "2605.26444v2",
            "paper:SPEED-Bench": "2604.09557v2",
            "paper:ECHO": "2604.09603v1",
            "paper:MineDraft": "2603.18016v1",
            "paper:Saguaro": "2603.03251v1",
          };
          const id = preprints[card.id!];
          expect(id).toBeTruthy();
          expect(["/abs/" + id, "/html/" + id]).toContain(new URL(ref.sourceUrl).pathname);
        } else {
          expect(sourceHost).toBe(originalHost);
        }
      }
      if (card.kind === "paper") {
        expect(card.readDepth).toBeTruthy();
        expect(card.sourceReview?.date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
        expect(card.sourceReview?.level).toBeTruthy();
        expect(card.authors?.length).toBeGreaterThan(0);
        expect(card.venue).toBeTruthy();
        expect(card.paperDetail?.scenario).toBeTruthy();
        expect(card.paperDetail?.impact).toBeTruthy();
        expect(card.paperDetail?.engineering).toBeTruthy();
        expect(card.paperDetail?.designs.length).toBeGreaterThan(0);
        for (const design of card.paperDetail?.designs ?? []) {
          expect(design.title).toBeTruthy();
          expect(design.mechanism).toBeTruthy();
        }
      } else {
        expect(card.repository).toBeTruthy();
        expect(card.evidenceRefs?.some(ref => ref.kind === "原文数据摘要")).toBe(true);
        expect(card.evidenceRefs?.some(ref => ref.section.startsWith("关键实现 diff"))).toBe(true);
        expect(card.sourceReview?.level).toContain("关键实现diff");
        expect(card.number).toBeGreaterThan(0);
        expect(card.status).toBeTruthy();
        expect(card.platform?.label).toBeTruthy();
        expect(card.platform?.basis).toBeTruthy();
        expect(card.checkedAt).toMatch(/^\d{4}-\d{2}-\d{2}$/);
      }
    }
    const shared = new Set(all.filter((card, i) => all.findIndex(other => other.id === card.id) !== i).map(card => card.id));
    for (const problem of specDecProblems) {
      for (const card of problem.evidence) {
        if (shared.has(card.id)) expect(specDecRelevance[problem.id]?.[card.id!]).toBeTruthy();
      }
    }
    const guide = render("/topics/speculative-decoding");
    expect(guide).toContain("导引");
    const analysis = render("/topics/speculative-decoding?view=analysis");
    expect(analysis).toContain("推测采样的输出正确性与生成约束");
    expect(analysis).toContain("标准线性精确推测采样已有成熟解决方法");
    expect(analysis).toContain("Ascend A2 · 910B3");
    expect(analysis).toContain("论文机制与实验");
    const detail = render("/topics/speculative-decoding?view=analysis&problem=state-commit&card=vllm-ascend%2322548");
    expect(detail).toContain("173.15");
    expect(detail).toContain("2474.65");
    expect(detail).toContain("实验条件");
    expect(detail).toContain("Ascend 适用性依据");
    expect(detail).toContain("证据出处");
    expect(detail).toContain("原文数据摘要");
    const paperDetail = render("/topics/speculative-decoding?view=analysis&problem=history&card=paper%3AWindowed-MTP");
    expect(paperDetail).toContain("工程适用性");
    expect(paperDetail).toContain("核心设计");
    expect(paperDetail).toContain("21.9–30.6%");
    expect(paperDetail).toContain("ring buffer 尚未上游");
    expect(paperDetail).toContain("https://arxiv.org/html/2607.21535v2");
    expect(paperDetail).toContain("原文复核");
    const block = render("/topics/speculative-decoding?view=analysis&problem=sampling-correctness&card=paper%3ABlock%20Verification");
    expect(block).toContain("1.66%/+4.24%/+6.07%");
    expect(block).toContain("温度0退化为逐token验证");
    const rollout = render("/topics/speculative-decoding?view=analysis&problem=profitability&card=paper%3AEfficientRollout");
    expect(rollout).toContain("24.2%");
    expect(rollout).toContain("15.6%");
    expect(rollout).toContain("NeurIPS 2026");
    const tune = render("/topics/speculative-decoding?view=analysis&problem=profitability&card=paper%3ATableTune");
    expect(tune).toContain("正式 v2 全文");
    expect(tune).toContain("https://arxiv.org/html/2610.38968v2");
    expect(tune).toContain("1.3–1.9×");
    expect(tune).not.toContain("原文摘要镜像");
    const tree = render("/topics/speculative-decoding?view=analysis&problem=tree-verification&card=paper%3AD3Tree");
    expect(tree).toContain("https://arxiv.org/html/2611.11371v1");
    expect(tree).toContain("1.81×");
    expect(tree).not.toContain("原文摘要镜像");
    const expert = findSpecDecEntry("physical-budget", "paper:Expert Bytes / Best Draft Length")?.card;
    expect(expert?.sourceReview?.level).toContain("Table 4");
    expect(expert?.review?.limits).toContain("22.5%");
    const hybrid = findSpecDecEntry("sampling-correctness", "paper:HybridSpec");
    expect(hybrid?.problem.id).toBe("sampling-correctness");
    expect(hybrid?.card.review?.limits).toContain("point-mass");
    expect(findSpecDecEntry("sampling-correctness", "paper:D-cut")?.problem.id).toBe("sampling-correctness");
    const fork = findSpecDecEntry("tree-verification", "paper:DForkTree")?.card;
    expect(fork?.href).toBe("https://arxiv.org/abs/2611.12356v2");
    expect(fork?.authors).toContain("Tianxiang Zhao");
    expect(fork?.review?.result).toContain("置信区间含零");
    expect(fork?.evidenceRefs?.every(ref => ref.sourceUrl === "https://arxiv.org/html/2611.12356v2")).toBe(true);
    expect(filterSpecDecProblems("pr", "vllm#61589").flatMap(row => row.evidence).every(card => card.id === "vllm#61589")).toBe(true);
    const lookahead = findSpecDecEntry("history", "vllm#61589")?.card;
    expect(lookahead?.review?.result).toContain("9.09→12.43");
    expect(findSpecDecEntry("distributed", "vllm#62769")?.card.review?.result).toContain("64–68μs");
    expect(findSpecDecEntry("state-commit", "vllm-ascend#23193")?.card.status).toBe("已合并");
    expect(filterSpecDecProblems("pr", "Narrow the DFlash/DFlash2 draft block").flatMap(row => row.evidence).some(card => card.id === "vllm#66612")).toBe(true);
  });

});
