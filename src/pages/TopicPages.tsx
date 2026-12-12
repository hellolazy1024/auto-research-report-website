import TopicDirectory from "./TopicDirectory";
import PipelineReorderingTopic from "./PipelineReorderingTopic";
import { Link, useParams, useSearchParams } from "react-router-dom";
import "./topics.css";
import RelatedGroupMods from "../features/group-mods/RelatedGroupMods";
import TopicResearchReport from "./TopicResearchReport";
import { PinnedAnalysis } from "./AnalysisSelection";
import PublicTopicVersion from "./PublicTopicVersion";
import type { ResearchReport } from "./topic-report";
import TopicAcademicPaper from "./TopicAcademicPaper";
import type { AcademicPaper } from "./academic-paper";
import type { TopicSurvey } from "./topic-survey";
import ControlPlaneTopic from "./ControlPlaneTopic";
import AclGraphTopic from "./AclGraphTopic";
import SloExecutionTopic from "./SloExecutionTopic";
import SpecDecTopic from "./SpecDecTopic";
import KvQuantizationTopic from "./KvQuantizationTopic";
import KvEvictionTopic from "./KvEvictionTopic";
import EngineeringTopicWorkbench from "./EngineeringTopicWorkbench";
import PdDisaggregationTopic from "./PdDisaggregationTopic";
import InferenceDiagnosisTopic from "./InferenceDiagnosisTopic";
import DistributedParallelTopic from "./DistributedParallelTopic";
import RsiTopic from "./RsiTopic";
import SparseKvTopic from "./SparseKvTopic";
import OperatorOptimizationTopic from "./OperatorOptimizationTopic";

export type Entry = {
  workId: string;
  title: string;
  repository: "vllm" | "vllm-ascend";
  url: string;
  day: string;
  version: string;
  number: string;
  label: string;
  reason: string;
  method: "manual" | "rule";
  summary: string;
  stage?: string;
};

export type Topic = {
  id: string;
  title: string;
  description: string;
  labels: Record<string, string>;
  coverage: { firstDay: string; lastDay: string; days: number; prs: number };
  counts: { total: number; byRepository: Record<string, number> };
  entries: Entry[];
  candidateBaseline?: string[];
  /** Editorial context for an explicitly pinned retired report, not a live publication. */
  archivedSurvey?: TopicSurvey;
  report?: ResearchReport;
  academicPaper?: AcademicPaper;
  survey?: TopicSurvey;
};

export type TopicIndex = { schemaVersion: 1 | 2; topics: Topic[] };

export default function TopicPages({ index, error }: { index?: TopicIndex; error?: string }) {
  const { topicId } = useParams();
  const [query] = useSearchParams();
  const view = query.get("view");
  if (!topicId) return <TopicDirectory index={index} error={error} />;

  if (topicId === "pipeline-reordering") return <div className="topic-page"><PipelineReorderingTopic /></div>;
  const validIndex = index && [1, 2].includes(index.schemaVersion) && Array.isArray(index.topics);
  if (topicId && error) return <div className="overview-status-card error" role="alert">暂无可用的专题索引。<Link to="/reports">查看日报档案</Link></div>;
  if (topicId && !index) return <div className="overview-status-card" role="status">正在加载专题…</div>;
  if (topicId && !validIndex) return <div className="overview-status-card error" role="alert">专题索引格式不受支持。</div>;
  const publishedTopics = validIndex ? index.topics : [];

  const topic = publishedTopics.find((row) => row.id === topicId);
  if (topicId && !topic) {
    return (
      <div className="overview-status-card">
        没有找到该专题。<Link to="/topics">查看全部专题</Link>
      </div>
    );
  }

  return (
    <div className="topic-page">
      {topic && <RelatedGroupMods topicId={topic.id} hideEmpty={topic.id === "rsi" || topic.id === "operator-optimization"} />}
      {topic ? (
        view === "analysis-source" ? (
          <PinnedAnalysis topic={topic.id} version={query.get("version") ?? ""} />
        ) : view === "report" && query.has("version") ? (
          <PublicTopicVersion topic={topic} version={query.get("version")!} />
        ) : topic.id === "distributed-parallel-optimization" ? (
          <DistributedParallelTopic />
        ) : topic.id === "inference-diagnosis" ? (
          <InferenceDiagnosisTopic />
        ) : topic.id === "distributed-inference-control-plane" ? (
          <ControlPlaneTopic topic={topic} />
        ) : topic.id === "aclgraph" ? (
          <AclGraphTopic />
        ) : topic.id === "speculative-decoding" ? (
          <SpecDecTopic topic={topic} />
        ) : topic.id === "slo-inference-execution" ? (
          <SloExecutionTopic topic={topic} />
        ) : topic.id === "kv-quantization" ? (
          <KvQuantizationTopic topic={topic} />
        ) : topic.id === "kv-eviction" ? (
          <KvEvictionTopic />
        ) : topic.id === "pd-disaggregation" ? (
          <PdDisaggregationTopic topic={topic} />
        ) : topic.id === "rsi" ? (
          <RsiTopic topic={topic} />
        ) : topic.id === "sparse-kv" ? (
          <SparseKvTopic topic={topic} />
        ) : topic.id === "operator-optimization" ? (
          <OperatorOptimizationTopic topic={topic} />
        ) : topic.academicPaper && (view !== "report" || !topic.report) ? (
          <TopicAcademicPaper key={topic.academicPaper.version} topic={topic} paper={topic.academicPaper} reportAvailable={index?.schemaVersion === 2 && Boolean(topic.report)} />
        ) : index?.schemaVersion === 2 && topic.report ? (
          <TopicResearchReport key={topic.report.version} topic={topic} report={topic.report} />
        ) : (
          <EngineeringTopicWorkbench key={topic.id} topic={topic} />
        )
      ) : null}
    </div>
  );
}
