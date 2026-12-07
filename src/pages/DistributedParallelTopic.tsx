import { useEffect } from "react";
import { Link, useSearchParams } from "react-router-dom";
import TopicDetailLayout from "./TopicDetailLayout";
import TopicDirectoryCard from "./TopicDirectoryCard";
import AclGraphAnalysis from "./AclGraphAnalysis";
import { resolveAclGraphSearch } from "./AclGraphTopic";
import { formatRepositoryLabel, getAclGraphAnalysisStats, getAclGraphRepositoryCounts } from "./aclgraph-analysis";
import { DISTRIBUTED_PARALLEL_PROBLEMS as problems, DISTRIBUTED_PARALLEL_PATH as path, PARALLEL_DOC_URL } from "./distributed-parallel";
import DistributedParallelGuide from "./DistributedParallelGuide";
import "./distributed-parallel.css";

const title = "分布式并行计算优化";
const description = "大模型推理的多设备协同：并行配置、通信重叠、流水线与专家负载、上下文分片。";
const sections = [{ id: "guide", label: "导引", search: "" }, { id: "analysis", label: "专题剖析", search: "view=analysis" }];

export function DistributedParallelTopicCard() {
  const stats = getAclGraphAnalysisStats(problems);
  const repositories = Object.fromEntries(Object.entries(getAclGraphRepositoryCounts(problems)).map(([repository, count]) => [repository === "vllm-project/vllm" ? "vllm" : repository === "vllm-project/vllm-ascend" ? "vllm-ascend" : formatRepositoryLabel(repository), count]));
  return <TopicDirectoryCard title={title} path={path} description={description} status="技术专题 · 多设备推理执行" summary={`${stats.problems} 个问题 · ${stats.prs} 条工程 PR`} detail={`${stats.papers} 篇论文 · 正文重点核读`} repositories={repositories} sections={sections} />;
}

export default function DistributedParallelTopic() {
  const [query, setQuery] = useSearchParams();
  const resolved = resolveAclGraphSearch(query, problems);
  const normalized = resolved.normalizedParams.toString();
  useEffect(() => { if (resolved.needsNormalize) setQuery(normalized, { replace: true }); }, [resolved.needsNormalize, normalized, setQuery]);
  useEffect(() => { if (!resolved.problemId && !resolved.cardId) window.scrollTo(0, 0); }, [resolved.section, resolved.problemId, resolved.cardId]);
  return <TopicDetailLayout title={title} subtitle={description} className="parallel-topic" sections={sections.map(section => ({ label: section.label, to: { pathname: path, search: section.search }, current: resolved.section === section.id ? "page" : undefined }))}>
    <aside className="parallel-evidence-note">资料核查：2026-12-02 · 论文正文重点核读；PR 补丁与验证记录核查。来源结果、教学假设与专题判断分别标注；未进行真实硬件复验。</aside>
    {resolved.section === "guide" ? <DistributedParallelGuide /> : <AclGraphAnalysis problems={problems} copy={{ eyebrow: "PARTITION · COMMUNICATE · VALIDATE", title: "从并行布局到分片正确性，核对收益发生的条件", background: "背景与场景", progress: "现有工作与进展", opportunity: "研究机会", paperGroup: "学术论文" }} renderRelatedEvidence={problem => <div className="parallel-related">
      {problem.id === "p1" && <p>关联证据：<a href={PARALLEL_DOC_URL} target="_blank" rel="noreferrer">vLLM 并行部署文档（固定版本）</a> · <Link to={`${path}?view=analysis&card=paper-compression`}>通信压缩的不同硬件结果</Link> · <Link to={`${path}?view=analysis&card=paper-serving-pp`}>在线 PP</Link> · <Link to={`${path}?view=analysis&card=paper-loongserve`}>长上下文分片</Link>。这些材料共同提供配置边界，不表示一个系统已集成全部方法。</p>}
      {problem.id === "p3" && <p>专题分工：<a href="https://github.com/intellistream/auto-research-report-website/issues/99" target="_blank" rel="noreferrer">#99 负责具体执行重排和缓冲寿命</a>。</p>}
      {problem.id === "p4" && <p>交叉案例：<Link to="/topics/aclgraph?view=analysis&problem=p4">ACL Graph p4：图执行中的跨 rank 通信一致性</Link>。一般分片正确性与图捕获/重放约束需分别验证。</p>}
      {problem.id === "p5" && <p>继续阅读：<a href="https://github.com/intellistream/auto-research-report-website/issues/120" target="_blank" rel="noreferrer">MoE 专家并行与负载均衡专题</a>。本题解释专家热点、数据交换与同步等待；完整 EPLB 算法比较留在该专题。</p>}
    </div>} />}
  </TopicDetailLayout>;
}
