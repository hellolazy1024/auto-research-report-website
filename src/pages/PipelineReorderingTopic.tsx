import { useEffect } from "react";
import { useSearchParams } from "react-router-dom";
import TopicDetailLayout from "./TopicDetailLayout";
import TopicDirectoryCard from "./TopicDirectoryCard";
import AclGraphAnalysis from "./AclGraphAnalysis";
import PipelineReorderingGuide from "./PipelineReorderingGuide";
import {
  PIPELINE_DESCRIPTION, PIPELINE_PATH, PIPELINE_PROBLEMS, PIPELINE_TITLE,
  pipelineCategoryHref, pipelineSections, pipelineStats, resolvePipelineSearch,
} from "./pipeline-reordering";
import "./pipeline-reordering.css";

const analysisProblems = PIPELINE_PROBLEMS.map((problem, index) => ({ ...problem, index: index + 1 }));

export function PipelineReorderingTopicCard() {
  return <TopicDirectoryCard
    title={PIPELINE_TITLE}
    description={PIPELINE_DESCRIPTION}
    path={PIPELINE_PATH}
    status="技术专题 · 持续整理"
    summary={pipelineStats.problems + " 个问题 · " + pipelineStats.totalCards + " 份材料"}
    detail={pipelineStats.papers + " 篇论文 · " + pipelineStats.prs + " 条 PR · 连续导引与问题剖析"}
    repositories={{ vllm: pipelineStats.upstreamPrs, "vllm-ascend": pipelineStats.ascendPrs }}
    sections={pipelineSections}
  />;
}

export default function PipelineReorderingTopic() {
  const [query, setQuery] = useSearchParams();
  const { section, category, reference, params, needsNormalize, hasTarget } = resolvePipelineSearch(query);
  const guideCase = reference?.kind === "guide-case";
  useEffect(() => {
    if (needsNormalize) setQuery(params, { replace: true });
  }, [needsNormalize, params, setQuery]);
  useEffect(() => {
    if (needsNormalize || typeof window === "undefined") return;
    if (section === "guide" && (query.has("category") || query.has("section"))) {
      document.getElementById("pipeline-" + (query.get("section") ?? category.id))?.scrollIntoView?.({ block: "start" });
    } else if (!hasTarget) window.scrollTo(0, 0);
  }, [section, category.id, hasTarget, needsNormalize, query]);

  return <TopicDetailLayout
    title={PIPELINE_TITLE}
    subtitle="沿一次前向，从阶段交接看到主机准备与算子间重叠"
    className="pipeline-topic"
    navLabel="流水线优化专题分区"
    sections={pipelineSections.map(({ id, label }) => ({
      label, to: id === "guide" ? PIPELINE_PATH : pipelineCategoryHref(category.id, id), current: section === id ? "page" : undefined,
    }))}
  >
    {section === "guide" ? <PipelineReorderingGuide /> : <AclGraphAnalysis
      key={reference ? "reference-" + reference.problem.id : "analysis"}
      problems={reference ? [reference.problem] : analysisProblems}
      heading={guideCase ? "导引工程案例，不计入本轮专题剖析" : reference ? "相邻专题参考，不计入本专题" : "流水线优化：问题与进展"}
      eyebrow={guideCase ? "GUIDE CASE · 工程案例" : reference ? "RELATED MATERIALS · 背景阅读" : "PIPELINE OPTIMIZATION · 专题剖析"}
      testId="pipeline-reordering-analysis"
      globalScopeLabel={guideCase ? "导引案例" : reference ? "参考材料" : "全专题"}
      problemLabels={{
        background: "背景与场景", progress: "现有工作与进展", opportunity: "研究机会",
        count: "个问题", navigation: "专题问题导航", papers: "学术论文",
        empty: "当前尚未收录材料。问题、论文和 PR 按相关性补充，不设固定数量。",
      }}
    />}
  </TopicDetailLayout>;
}
