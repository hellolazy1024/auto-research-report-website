import { BookOpen } from "lucide-react";
import type { TopicIndex } from "./TopicPages";
import type { DirectoryIndex } from "./topic-directory-model";
import { OperatorOptimizationCard, PipelineReorderingTopicCard, AclGraphTopicCard, SpecDecTopicCard, ControlPlaneCard, SloExecutionCard, KvQuantizationTopicCard, KvEvictionTopicCard, PdDisaggregationTopicCard, SparseKvTopicCard, DistributedParallelTopicCard, InferenceDiagnosisTopicCard, RsiTopicCard, EngineeringTopicCard, TopicReportCard, AcademicPaperCard } from "./TopicDirectoryCards";
import data from "virtual:topic-directory-stats";
import "./topics.css";

export default function TopicDirectory({ index, error }: { index?: TopicIndex | DirectoryIndex; error?: string }) {
  // Directory and statistics form one snapshot, never a partially loaded list.
  if (error) return <div className="overview-status-card error" role="alert">专题索引暂不可用。</div>;
  if (!index) return <div className="overview-status-card" role="status">正在加载专题…</div>;
  if (![1, 2].includes(index.schemaVersion) || !Array.isArray(index.topics)) return <div className="overview-status-card error" role="alert">专题索引格式不受支持。</div>;
  const publishedTopics = index.topics;
  const operator = publishedTopics.find(row => row.id === "operator-optimization");
  const totalTopicPRs = publishedTopics.reduce((sum, t) => {
    if (t.id === "operator-optimization") return sum + data.operator.prs;
    if (t.id === "aclgraph") return sum + data.acl.prs;
    if (t.id === "kv-quantization") return sum + data.kvQuantization.prs;
    if (t.id === "kv-eviction") return sum + data.kvEviction.stats.prs;
    if (t.id === "pd-disaggregation") return sum + data.pd.prs;
    if (t.id === "sparse-kv") return sum + data.sparseKv.stats.prs;
    return sum + (t.counts?.total ?? 0);
  }, data.pipeline.stats.prs);

  return (
    <div className="topic-page">
      <header className="topic-heading topic-dir-hero">
        <div>
          <span className="docx-eyebrow">
            <BookOpen size={14} aria-hidden /> TECHNICAL TOPICS
          </span>
          <h1>技术专题</h1>
          <p>综合前沿论文与多期社区工程证据，深入理解关键推理技术机制、优化路线与适用边界。</p>
        </div>
        <div className="topic-dir-summary">
          <div>
            <strong>{publishedTopics.length + 1}</strong>
            <span>核心专题</span>
          </div>
          <div>
            <strong>{totalTopicPRs}</strong>
            <span>专题工程证据</span>
          </div>
        </div>
      </header>

      <ul className="topic-directory">
        {publishedTopics.filter(row => row !== operator).map((row) =>
          row.id === "distributed-parallel-optimization" ? (
            <DistributedParallelTopicCard key={row.id} />
          ) : row.id === "inference-diagnosis" ? (
            <InferenceDiagnosisTopicCard key={row.id} />
          ) : row.id === "distributed-inference-control-plane" ? (
            <ControlPlaneCard key={row.id} topic={row} />
          ) : row.id === "aclgraph" ? (
            <AclGraphTopicCard key={row.id} />
          ) : row.id === "speculative-decoding" ? (
            <SpecDecTopicCard key={row.id} topic={row} />
          ) : row.id === "slo-inference-execution" ? (
            <SloExecutionCard key={row.id} topic={row} />
          ) : row.id === "kv-quantization" ? (
            <KvQuantizationTopicCard key={row.id} topic={row} />
          ) : row.id === "kv-eviction" ? (
            <KvEvictionTopicCard key={row.id} />
          ) : row.id === "pd-disaggregation" ? (
            <PdDisaggregationTopicCard key={row.id} topic={row} />
          ) : row.id === "rsi" ? (
            <RsiTopicCard key={row.id} topic={row} />
          ) : row.id === "sparse-kv" ? (
            <SparseKvTopicCard key={row.id} topic={row} />
          ) : row.academicPaper ? (
            <AcademicPaperCard key={row.id} topic={row} paper={row.academicPaper} />
          ) : row.report && index?.schemaVersion === 2 ? (
            <TopicReportCard key={row.id} topic={row} report={row.report} />
          ) : (
            <EngineeringTopicCard key={row.id} topic={row} />
          ),
        )}
        <PipelineReorderingTopicCard />
        {operator && <OperatorOptimizationCard topic={operator} />}
      </ul>
    </div>
  );
}
