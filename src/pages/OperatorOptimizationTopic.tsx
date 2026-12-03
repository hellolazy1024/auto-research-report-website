import { Link, useSearchParams } from "react-router-dom";
import AclGraphAnalysis from "./AclGraphAnalysis";
import { getAclGraphAnalysisStats, loadProblems } from "./aclgraph-analysis";
import problemData from "./operator-optimization-problems.json";
import TopicDetailLayout from "./TopicDetailLayout";
import TopicDirectoryCard from "./TopicDirectoryCard";
import type { Topic } from "./TopicPages";

const sections = [
  { id: "guide", label: "导引", search: "" },
  { id: "analysis", label: "专题剖析", search: "?view=analysis" },
] as const;

const problems = loadProblems([problemData]);
export const operatorStats = getAclGraphAnalysisStats(problems);

export function OperatorOptimizationTopicCard({ topic }: { topic: Topic }) {
  return <TopicDirectoryCard
    title={topic.title}
    description={topic.description}
    path={`/topics/${topic.id}`}
    summary={`${operatorStats.problems} 个问题 · ${operatorStats.papers} 篇论文 · ${operatorStats.prs} 条 PR`}
    repositories={{ vllm: operatorStats.upstreamPrs, "vllm-ascend": operatorStats.ascendPrs }}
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
    {section === "analysis" ? <AclGraphAnalysis
      problems={problems}
      copy={{
        eyebrow: "", title: "注意力算子的两类内存开销",
        background: "背景与场景", progress: "现有工作与进展", opportunity: "研究机会",
        showStepTags: false,
      }}
      problemLabels={{ count: "个问题", papers: "相关论文" }}
    /> : (
      <section className="acl-analysis-overview" aria-labelledby="operator-optimization-guide">
        <h2 id="operator-optimization-guide">大模型推理为什么需要优化算子？</h2>
        <p>假设甲和乙读的是同一篇文章。甲请模型提取结论，乙请模型列出依据。模型先处理输入（Prefill），在每个全注意力层为读过的位置保存键 K 和值 V。文章位于两段输入的开头，同一模型、同一位置和相同前文使这段 KV 可以共享。</p>
        <h3>生成下一个词时，数据去了哪里？</h3>
        <ol>
          <li><strong>读取。</strong>在逐步生成阶段（Decode），甲、乙各有一个查询向量 Q，代表各自当前位置要寻找的信息。设备从高带宽内存（HBM）分块读取历史 K、V，放入靠近计算单元的片上存储。</li>
          <li><strong>计算。</strong>每个 Q 分别和可见位置的 K 打分。softmax 将分数变成总和为 1 的权重，再用这些权重对 V 求加权和。甲、乙即使读取同一段文章，也会因提问和已生成文本不同而得到各自的输出。</li>
          <li><strong>写回并使用。</strong>这一层把每个位置的注意力输出交给输出投影。后续层继续处理，模型最后才给出下一个 token 的预测。历史 KV 仍可供后续解码步读取。</li>
        </ol>
        <h3>哪些搬运可以省下来？</h3>
        <p><strong>同一份输入被多个请求读取。</strong>如果把甲、乙的 Q 分给两个独立任务，它们都要加载文章的 KV。把两个 Q 放进能共享片上数据的计算任务，就有机会让一块 KV 服务两次查询。各自问题和回答形成的私有后缀仍要单独计算。</p>
        <p><strong>相邻操作传递中间结果。</strong>同样的注意力计算在处理整篇文章时会产生许多分数。若打分、softmax 和加权和分属三个内核，分数和权重可能分别写回 HBM 再读入。算子融合把相邻步骤放进同一个设备内核，当前块的中间值可以直接交给下一步。片上空间有限，长序列还需要分块并正确合并。</p>
        <Link to={{ pathname: path, search: "?view=analysis" }}>查看专题剖析</Link>
      </section>
    )}
  </TopicDetailLayout>;
}
