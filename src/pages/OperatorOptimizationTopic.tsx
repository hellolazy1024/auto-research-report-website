import { Link, useSearchParams } from "react-router-dom";
import AclGraphAnalysis from "./AclGraphAnalysis";
import type { AclGraphProblem } from "./aclgraph-analysis";
import TopicDetailLayout from "./TopicDetailLayout";
import TopicDirectoryCard from "./TopicDirectoryCard";
import type { Topic } from "./TopicPages";

const sections = [
  { id: "guide", label: "导引", search: "" },
  { id: "analysis", label: "专题剖析", search: "?view=analysis" },
] as const;

const problems: readonly AclGraphProblem[] = [
  {
    id: "shared-prefix-hbm-reads",
    slug: "shared-prefix-hbm-reads",
    index: 1,
    title: "共享前缀 KV 如何在算子内减少重复读取？",
    shortTitle: "前缀 KV 读取",
    priorityBadge: "待调研",
    gap: {
      background: "当同一批的多个请求引用同一段前缀 KV 时，关注注意力算子如何加载这些 KV，以及同一份数据能否供多个请求的 Q 使用。",
      existingLimitations: "待核查现有注意力后端的加载与分块方式，分别记录 Prefill 和 Decode 的适用条件。",
      researchOpportunity: "在固定批量与前缀长度下，对比逐请求读取与同批共享读取，记录设备内存读量、算子延迟和输出误差。",
    },
    papers: [],
    prs: [],
  },
  {
    id: "fusion-intermediate-traffic",
    slug: "fusion-intermediate-traffic",
    index: 2,
    title: "算子融合在什么条件下能减少中间张量读写？",
    shortTitle: "融合与中间张量",
    priorityBadge: "待调研",
    gap: {
      background: "从归一化、投影和激活等相邻操作入手，核对执行时是否需要将中间结果写回设备内存。",
      existingLimitations: "待对照同一后端的融合路径与分离路径，记录支持的张量形状、数据类型及回退条件。",
      researchOpportunity: "固定输入和精度配置，对比融合前后的设备内存读写量、算子耗时和数值误差，检查收益是否随输入形状变化。",
    },
    papers: [],
    prs: [],
  },
];

const analysisPresentation = {
  title: "大模型推理中的算子优化问题",
  gapHeadings: ["背景与场景", "现有工作与进展", "研究机会"] as const,
  emptyMaterials: "论文和 PR 待核查后补充。",
};

export function OperatorOptimizationTopicCard({ topic }: { topic: Topic }) {
  return <TopicDirectoryCard
    title={topic.title}
    description={topic.description}
    path={`/topics/${topic.id}`}
    status="框架初稿"
    sections={sections}
  />;
}

export default function OperatorOptimizationTopic({ topic }: { topic: Topic }) {
  const [query] = useSearchParams();
  const section = query.get("view") === "analysis" ? "analysis" : "guide";
  const path = `/topics/${topic.id}`;

  return <TopicDetailLayout
    title={topic.title}
    subtitle={topic.description}
    sections={sections.map(({ id, label, search }) => ({
      label,
      to: { pathname: path, search },
      current: section === id ? "page" : undefined,
    }))}
  >
    {section === "analysis" ? <AclGraphAnalysis problems={problems} presentation={analysisPresentation} /> : (
      <section className="acl-analysis-overview" aria-labelledby="operator-optimization-guide">
        <h2 id="operator-optimization-guide">大模型推理为什么需要优化算子？</h2>
        <p>注意力、矩阵乘法和归一化等计算由设备上的算子执行。分析一次算子执行时，可以沿着数据读取、片上计算和结果写回三个环节，判断时间花在哪里。</p>
        <p>本专题先从注意力的前缀 KV 读取和相邻算子的融合入手，按推理阶段、输入形状、数据类型和 GPU 或 NPU 后端整理原理、实现与验证条件。</p>
        <Link to={{ pathname: path, search: "?view=analysis" }}>查看专题剖析</Link>
      </section>
    )}
  </TopicDetailLayout>;
}
