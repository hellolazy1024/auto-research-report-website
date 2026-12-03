import { useEffect } from "react";
import { useSearchParams } from "react-router-dom";
import type { Topic } from "./TopicPages";
import TopicDirectoryCard from "./TopicDirectoryCard";
import TopicDetailLayout from "./TopicDetailLayout";
import AclGraphAnalysis from "./AclGraphAnalysis";
import { resolveAclGraphSearch } from "./AclGraphTopic";
import { getAclGraphAnalysisStats, loadProblems } from "./aclgraph-analysis";
import material from "../../topics/slo-inference-execution/problems.json";
import SloProblemEvidence from "./SloProblemEvidence";
import SloExecutionGuide from "./SloExecutionGuide";

const problems = loadProblems([material]);
const stats = getAclGraphAnalysisStats(problems);
const sections = [{ label: "导引", search: "" }, { label: "专题剖析", search: "view=analysis" }];
const editorial = {
  title: "执行中的哪一段时间，让请求错过了时限？",
  background: "背景与场景", progress: "现有工作与进展", opportunity: "研究机会",
};

export function SloExecutionCard({ topic }: { topic: Topic }) {
  return <TopicDirectoryCard title={topic.title} description={topic.description} path={`/topics/${topic.id}`}
    summary={`${stats.problems} 个问题 · ${stats.prs} 条工程 PR`} detail={`${stats.papers} 篇论文`}
    repositories={{ vllm: stats.upstreamPrs, "vllm-ascend": stats.ascendPrs }} sections={sections} />;
}

export default function SloExecutionTopic({ topic }: { topic: Topic }) {
  const [query, setQuery] = useSearchParams();
  const target = new URLSearchParams(query);
  if (!target.has("view") && (target.has("card") || target.has("problem"))) target.set("view", "analysis");
  const { normalizedParams, section, problemId } = resolveAclGraphSearch(target, problems);
  const canonical = normalizedParams.toString();
  useEffect(() => {
    if (canonical !== query.toString()) setQuery(canonical, { replace: true });
  }, [canonical, query, setQuery]);
  useEffect(() => {
    if (!problemId) window.scrollTo(0, 0);
  }, [section, problemId]);

  return <TopicDetailLayout title={topic.title} subtitle={topic.description}
    sections={sections.map(({ label, search }) => ({
      label, to: { pathname: `/topics/${topic.id}`, search },
      current: Boolean(search) === (section === "analysis") ? "page" : undefined,
    }))}>
    {section === "analysis" ? <AclGraphAnalysis problems={problems} copy={editorial}
      renderRelatedEvidence={problem => <SloProblemEvidence id={problem.id} />} /> : <SloExecutionGuide problems={problems} />}
  </TopicDetailLayout>;
}
