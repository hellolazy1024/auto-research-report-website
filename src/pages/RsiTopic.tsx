import { useEffect } from "react";
import { Link, useSearchParams } from "react-router-dom";
import AclGraphAnalysis from "./AclGraphAnalysis";
import { findAclGraphCardById, type AclGraphProblem } from "./aclgraph-analysis";
import RsiGuide from "./RsiGuide";
import TopicDetailLayout from "./TopicDetailLayout";
import type { Topic } from "./TopicPages";
import { resolveRsiProblemId, rsiAnalysisPath, rsiPath, rsiProblemGroups, rsiProblems, rsiRepositoryCounts, rsiResearchCutoff, rsinferSource, rsiStats } from "./rsi-analysis";

const sections = [
  { id: "guide", label: "导引", search: "" },
  { id: "analysis", label: "专题剖析", search: "view=analysis" },
] as const;

const problemReferences: Readonly<Record<string, readonly [label: string, href: string][]>> = {
  "kernel-search": [
    ["EngineTailor 怎样把局部候选带到完整引擎", rsiAnalysisPath("engine-architecture", "enginetailor")],
    ["Kevin 多轮强化学习", "https://arxiv.org/abs/2507.11948"],
    ["KernelAgent 的硬件剖析反馈", "https://pytorch.org/blog/kernelagent-hardware-guided-gpu-kernel-optimization-via-multi-agent-orchestration/"],
  ],
  "kernel-integration": [
    ["RSInfer 如何委托并集成 AKA 候选", `${rsinferSource}/.claude/skills/optimize-kernels-with-aka/SKILL.md`],
    ["AI CUDA Engineer 初版的候选与评测档案", "https://huggingface.co/datasets/SakanaAI/AI-CUDA-Engineer-Archive"],
    ["SWE-GPU-Bench 的仓库级补丁验证", "https://arxiv.org/abs/2611.41278"],
    ["引擎级独立验收", rsiAnalysisPath("acceptance")],
  ],
  "kernel-portability": [
    ["Kernel-Smith 的 NVIDIA 与 MetaX 评测", rsiAnalysisPath("kernel-integration", "kernel-smith")],
    ["ForgeKernel 的 GPU 与 Ascend 910C 实测", rsiAnalysisPath("kernel-search", "forgekernel")],
    ["GEAK 的单算子和整引擎工作流", "https://rocm.docs.amd.com/projects/geak/en/latest/what-is-geak.html"],
  ],
  "engine-architecture": [
    ["Atrex 如何从生产轨迹选取形状", rsiAnalysisPath("kernel-integration", "atrex")],
    ["ForgeKernel 如何继承已验收的内核", rsiAnalysisPath("kernel-search", "forgekernel")],
    ["RSInfer 的目标分支策略", `${rsinferSource}/README.md#develop--evolve-a-tree-of-rsi-branches`],
  ],
  "live-state": [
    ["状态兼容与迁移规格", `${rsinferSource}/doc/specs/state-changes.md`],
    ["RSInfer 变更协议", `${rsinferSource}/doc/specs/change.md`],
    ["TLA+ 验证范围及实现回放", `${rsinferSource}/tests/framework/formal/README.md`],
    ["EPLB 映射失配的修复与复测", `${rsinferSource}/doc/framework-bugs/2026-11-16-eplb-model-reload-resets-maps-without-restoring-weights.md`],
  ],
  acceptance: [
    ["SEIS 的开发检查与事后验证", rsiAnalysisPath("engine-architecture", "seis")],
    ["EngineTailor 的独立验收", rsiAnalysisPath("engine-architecture", "enginetailor")],
    ["Humanity’s Last System 的留出验收与预算对照", "https://syfi.cs.washington.edu/blog/2026-11-20-introducing-hls/"],
  ],
};

const analysisCopy = {
  eyebrow: "",
  title: "算子与框架的自进化",
  scope: `检索截至 ${rsiResearchCutoff}。算子部分关注候选的搜索、集成与迁移，框架部分关注引擎的演化、热更新与验收。`,
  background: "背景与场景",
  progress: "现有工作与进展",
  opportunity: "研究机会",
  showStepTags: false,
};

function renderProblemReferences(problem: AclGraphProblem) {
  const references = problemReferences[problem.id];
  if (!references?.length) return null;
  return <div className="rsi-problem-references">
    {references.map(([label, href]) => href.startsWith(rsiPath)
      ? <Link key={href} to={href}>{label}</Link>
      : <a key={href} href={href} target="_blank" rel="noreferrer">{label} ↗</a>)}
  </div>;
}

export { RsiTopicCard } from "./TopicDirectoryCards";

export default function RsiTopic({ topic }: { topic: Topic }) {
  const [query, setQuery] = useSearchParams();
  const section = query.get("view") === "analysis" ? "analysis" : "guide";
  const requestedProblem = query.get("problem");
  const card = query.get("card");
  const cardProblem = card ? findAclGraphCardById(card, rsiProblems)?.problem.id : undefined;
  const targetProblem = cardProblem ?? (requestedProblem ? resolveRsiProblemId(requestedProblem) : null);
  const hasTarget = section === "analysis" && rsiProblems.some(problem => problem.id === targetProblem);

  useEffect(() => {
    if (!hasTarget) window.scrollTo(0, 0);
  }, [section, hasTarget]);

  useEffect(() => {
    if (section !== "analysis" || !targetProblem || targetProblem === requestedProblem) return;
    const nextQuery = new URLSearchParams(query);
    nextQuery.set("problem", targetProblem);
    setQuery(nextQuery, { replace: true });
  }, [section, targetProblem, requestedProblem, query, setQuery]);

  return <TopicDetailLayout
    title={topic.title}
    subtitle={topic.description}
    sections={sections.map(({ id, label, search }) => ({
      label,
      to: { pathname: rsiPath, search },
      current: section === id ? "page" : undefined,
    }))}
  >
    {section === "guide" ? <RsiGuide /> : <AclGraphAnalysis
      problemGroups={rsiProblemGroups}
      copy={analysisCopy}
      problemLabels={{ count: "个问题", navigation: "研究问题导航", empty: "暂无专题剖析内容。" }}
      renderProblemFooter={renderProblemReferences}
      testId="rsi-analysis"
      generalTopic
    />}
  </TopicDetailLayout>;
}
