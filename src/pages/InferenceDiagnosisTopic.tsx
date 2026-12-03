import { Fragment, useEffect, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import TopicDetailLayout from "./TopicDetailLayout";
import TopicDirectoryCard from "./TopicDirectoryCard";
import AclGraphAnalysis from "./AclGraphAnalysis";
import { resolveAclGraphSearch } from "./AclGraphTopic";
import { getAclGraphAnalysisStats, safeAnalysisUrl } from "./aclgraph-analysis";
import { INFERENCE_DIAGNOSIS_PATH as path, INFERENCE_DIAGNOSIS_PROBLEMS as problems } from "./inference-diagnosis";
import guide, { type ContentBlock } from "./inference-diagnosis-data/guide";
import supplement from "./inference-diagnosis-data/supplement";
import InferenceDiagnosisExplorer from "./InferenceDiagnosisExplorer";
import InferenceOptimizationDemo from "./InferenceOptimizationDemo";
import "./inference-diagnosis.css";

const title = "推理优化定位";
const description = "面向不同负载与运行环境的 LLM 推理性能分析、瓶颈定位与优化决策。";
const sections = [{ id: "guide", label: "导引", search: "" }, { id: "analysis", label: "专题剖析", search: "view=analysis" }];
const relatedEvidence: Record<string, { id: string; label: string }[]> = {
  q0: [{ id: "paper-vidur", label: "Vidur：负载与配置" }],
  q2: [{ id: "paper-striatrace", label: "StriaTrace：工作量相关基线及持续退化边界" }],
  q3: [{ id: "paper-striatrace", label: "StriaTrace：请求、框架与设备关联" }],
  q4: [{ id: "paper-striatrace", label: "StriaTrace：跨 rank 诊断案例" }],
  q5: [{ id: "paper-striatrace", label: "StriaTrace：诊断与实验边界" }],
};

// Only the authored inline subset is supported; all text is React-escaped.
function Inline({ text }: { text: string }) {
  const parts: ReactNode[] = [];
  const pattern = /\*\*([^*]+)\*\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|`([^`]+)`/g;
  let offset = 0;
  for (const match of text.matchAll(pattern)) {
    parts.push(text.slice(offset, match.index));
    const key = match.index;
    if (match[1]) parts.push(<strong key={key}>{match[1]}</strong>);
    else if (match[4]) parts.push(<code key={key}>{match[4]}</code>);
    else {
      const href = safeAnalysisUrl(match[3]);
      parts.push(href ? <a key={key} href={href} target="_blank" rel="noreferrer">{match[2]}</a> : match[2]);
    }
    offset = match.index! + match[0].length;
  }
  parts.push(text.slice(offset));
  return <>{parts}</>;
}

function ContentBlocks({ blocks }: { blocks: readonly ContentBlock[] }) {
  return <>{blocks.map((block, index) => <Fragment key={index}>
      {block.kind === "heading" && <h2 id={block.id} tabIndex={block.id ? -1 : undefined}>{block.text}</h2>}
      {block.kind === "paragraph" && <p><Inline text={block.text!} /></p>}
      {block.kind === "table" && <div className="inference-table-wrap" tabIndex={0} role="region" aria-label={block.rows![0].join("、")}>
        <table><thead><tr>{block.rows![0].map(cell => <th key={cell} scope="col"><Inline text={cell} /></th>)}</tr></thead>
          <tbody>{block.rows!.slice(1).map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}><Inline text={cell} /></td>)}</tr>)}</tbody>
        </table>
      </div>}
      {block.kind === "list" && (block.ordered
        ? <ol>{block.items!.map(item => <li key={item}><Inline text={item} /></li>)}</ol>
        : <ul>{block.items!.map(item => <li key={item}><Inline text={item} /></li>)}</ul>)}
      {block.kind === "image" && <figure><a href={`${import.meta.env.BASE_URL}topic-assets/inference-diagnosis/${block.src}`} target="_blank" rel="noreferrer" aria-label={`打开原图：${block.text}`}><img src={`${import.meta.env.BASE_URL}topic-assets/inference-diagnosis/${block.src}`} alt={block.text} loading="lazy" /></a><figcaption>{block.text}。可打开原图放大阅读。</figcaption></figure>}
    </Fragment>)}</>;
}

function Guide() {
  return <article className="inference-guide">
    <p className="inference-lead">给定一份推理负载及其运行环境，怎样理解当前性能、找到限制目标指标的原因，并选择与验证有效的优化方法？</p>
    <p>研究对象涵盖在线服务、离线批处理、单请求交互、长上下文、多轮与 Agent 工作流，以及单设备、多设备和分布式部署。稳定运行的系统也可能存在效率、容量或成本问题。</p>
    <p>StriaTrace 是跨层追踪与诊断的重要参考，在线异常诊断是其中一个场景。专题沿着负载、目标、测量、定位、优化与验证展开。</p>
    <nav className="inference-guide-nav" aria-label="导引章节">
      {[
        {id: "diagnosis-demo", text: "先看懂优化收益"},
        {id: "inference-explorer-title", text: "按自己的负载分析"},
        ...guide.filter(block => block.kind === "heading" && block.id),
      ].map(block => <button key={block.id} type="button" onClick={() => {
        const heading = document.getElementById(block.id!);
        heading?.focus({ preventScroll: true });
        heading?.scrollIntoView({ block: "start", behavior: window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
      }}>{block.text}</button>)}
      <Link to={`${path}?view=analysis`}>进入问题与研究材料</Link>
    </nav>
    <InferenceOptimizationDemo />
    <InferenceDiagnosisExplorer />
    <ContentBlocks blocks={guide} />
    <p><Link to={`${path}?view=analysis&card=paper-striatrace`}>阅读 StriaTrace 的方法、效果与边界</Link> · <Link to={`${path}?view=analysis&card=paper-vidur`}>阅读 Vidur 的配置探索方法</Link></p>
  </article>;
}

export function InferenceDiagnosisTopicCard() {
  const stats = getAclGraphAnalysisStats(problems);
  return <TopicDirectoryCard title={title} path={path} description={description} status="技术专题 · 性能分析与优化决策" summary={`${stats.problems} 个问题 · ${stats.prs} 条工程 PR`} detail={`${stats.papers} 篇论文 · 正文重点核读`} repositories={{ vllm: stats.upstreamPrs }} sections={sections} />;
}

export default function InferenceDiagnosisTopic() {
  const [query, setQuery] = useSearchParams();
  const resolved = resolveAclGraphSearch(query, problems);
  const normalized = resolved.normalizedParams.toString();
  useEffect(() => {
    if (resolved.needsNormalize) setQuery(normalized, { replace: true });
  }, [resolved.needsNormalize, normalized, setQuery]);
  useEffect(() => {
    if (!resolved.problemId && !resolved.cardId) window.scrollTo(0, 0);
  }, [resolved.section, resolved.problemId, resolved.cardId]);
  return <TopicDetailLayout title={title} subtitle={description} sections={sections.map(section => ({ label: section.label, to: { pathname: path, search: section.search }, current: resolved.section === section.id ? "page" : undefined }))}>
    <aside className="inference-scope">资料核查：2026-12-01。来源结果、专题综合分析和待验证设想分别表述；本专题未运行新的性能实验。首版证据偏向 vLLM 与在线系统，离线、长上下文及异构环境的专门材料仍待补充。</aside>
    {resolved.section === "guide" ? <Guide /> : <>
      <AclGraphAnalysis problems={problems} copy={{ eyebrow: "WORKLOAD · EVIDENCE · OPTIMIZATION", title: "从负载与环境出发，用证据定位瓶颈并验证优化", background: "背景与场景", progress: "现有工作与进展", opportunity: "研究机会" }} renderRelatedEvidence={problem => relatedEvidence[problem.id]?.length ? <p className="inference-related">关联材料：{relatedEvidence[problem.id].map(item => <Link key={item.id} to={`${path}?view=analysis&card=${item.id}`}>{item.label}</Link>)}</p> : null} />
      <section className="inference-guide" aria-label="证据与问题的对应关系">
        <h2>证据怎样连接这些问题</h2>
        <p>每项材料只保留一张详情卡。Vidur 关联基线、配置选择和环境迁移；StriaTrace 关联观测、瓶颈机制和诊断验证；PR #63096 关联优化选择与整体收益验证。工程 PR 与论文的方法联系由本专题建立，不表示原作者直接集成或复现了 StriaTrace。</p>
        <ul>{problems.flatMap(problem => [...problem.papers, ...problem.prs]).map(card => <li key={card.id}><Link to={`${path}?view=analysis&card=${card.id}`}>{card.kind === "paper" ? card.title : `vLLM #${card.number} · ${card.displayTitle}`}</Link></li>)}</ul>
        <p><a href="https://docs.vllm.ai/en/stable/contributing/profiling/" target="_blank" rel="noreferrer">vLLM profiling</a> · <a href="https://docs.nvidia.com/nsight-compute/ProfilingGuide/index.html" target="_blank" rel="noreferrer">Nsight Compute</a> · <a href="https://docs.vllm.ai/projects/ascend/en/main/developer_guide/performance_and_debug/service_profiling_guide.html" target="_blank" rel="noreferrer">Ascend profiling</a></p>
        <ContentBlocks blocks={supplement} />
      </section>
    </>}
  </TopicDetailLayout>;
}
