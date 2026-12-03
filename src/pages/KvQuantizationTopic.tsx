import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import AclGraphAnalysis from "./AclGraphAnalysis";
import { resolveAclGraphSearch } from "./AclGraphTopic";
import TopicDetailLayout from "./TopicDetailLayout";
import TopicDirectoryCard from "./TopicDirectoryCard";
import type { Topic } from "./TopicPages";
import { getAclGraphAnalysisStats, type AclGraphProblem } from "./aclgraph-analysis";
import { kvFp8Benchmark, kvQuantizationProblems } from "./kv-quantization-data";
import "./kv-quantization.css";

const path = "/topics/kv-quantization";
const minInputTokens = 1_000;
const maxInputTokens = 120_000;
const inputExamples = [
  { label: "较短文档", tokens: 4_000 },
  { label: "较长文档", tokens: 64_000 },
] as const;
const sections = [
  { id: "guide", label: "导引", search: "" },
  { id: "analysis", label: "专题剖析", search: "view=analysis" },
] as const;

export const kvQuantizationStats = getAclGraphAnalysisStats(kvQuantizationProblems);

function analysisLink(problem: string, card?: string) {
  const params = new URLSearchParams({ view: "analysis", problem });
  if (card) params.set("card", card);
  return `${path}?${params}`;
}

const progressCards: Record<string, readonly (readonly [string, string])[]> = {
  "quantization-granularity": [["paper-kivi", "KIVI 的分组实验"], ["paper-kvquant", "KVQuant 的质量对照"]],
  "paged-layout": [["paper-kitty", "Kitty 的页布局"], ["pr-ascend-11228", "Ascend C8 容量对照"]],
  "attention-consumption": [["paper-bitdecoding", "BitDecoding 的算术路径"], ["pr-vllm-24914", "Q 量化融合 PR"]],
  "serving-benefit": [["pr-vllm-33695", "滑窗层的 BF16／FP8 对照"], ["paper-rethinking", "输出长度与服务吞吐"]],
};

function ProgressLinks(problem: AclGraphProblem) {
  return <ul className="kv-progress-links" aria-label={`${problem.shortTitle}证据`}>
    {problem.id === "serving-benefit" && <li>
      <a href={kvFp8Benchmark.url} target="_blank" rel="noreferrer">vLLM 的单 H100 对照（图 2、表 3）</a>
    </li>}
    {progressCards[problem.id]?.map(([card, label]) => <li key={card}>
      <Link replace to={analysisLink(problem.id, card)}>{label}</Link>
    </li>)}
  </ul>;
}

export function KvQuantizationTopicCard({ topic }: { topic: Topic }) {
  const { problems, papers, prs, upstreamPrs, ascendPrs } = kvQuantizationStats;
  return <TopicDirectoryCard
    title={topic.title}
    description={topic.description}
    path={path}
    summary={`${problems} 个技术问题 · ${prs} 条工程 PR`}
    detail={`${papers} 篇论文`}
    repositories={{ vllm: upstreamPrs, "vllm-ascend": ascendPrs }}
    sections={sections}
  />;
}

function cacheSizeLabel(gib: number) {
  return gib < 1
    ? `${Math.round(gib * 1024)} MiB`
    : `${gib.toLocaleString("en", { maximumFractionDigits: 2 })} GiB`;
}

function CacheSizeFigure({ inputTokens }: { inputTokens: number }) {
  // Llama-3.1-8B has 32 layers, each with 8 KV heads of size 128, for K and V.
  const bf16GiB = inputTokens * 32 * 8 * 128 * 2 * 2 / 1024 ** 3;
  const fp8GiB = bf16GiB / 2;
  const width = inputTokens / maxInputTokens * 100;
  return <figure className="kv-quant-figure">
    <figcaption>输入处理完，要存多少 K/V？</figcaption>
    <p>按 Llama-3.1-8B 的 32 层、8 个 KV 头和每头 128 个元素估算。</p>
    <div className="kv-size-bars">
      <div className="kv-series-bf16"><span>BF16</span><span className="kv-size-track" aria-hidden="true"><i style={{ width: `${width}%` }} /></span><strong>{cacheSizeLabel(bf16GiB)}</strong></div>
      <div className="kv-series-fp8"><span>FP8</span><span className="kv-size-track" aria-hidden="true"><i style={{ width: `${width / 2}%` }} /></span><strong>{cacheSizeLabel(fp8GiB)}</strong></div>
    </div>
    <p>图中只计输入所占的 K/V 数据。实际显存还包括缩放系数、对齐、页内空槽及其他运行时用量。</p>
  </figure>;
}

const itlTicks = [6, 8, 10, 12];
const tokenTicks = [minInputTokens, 30_000, 60_000, 90_000, maxInputTokens];
const plotX = (tokens: number) => (tokens - minInputTokens) / (maxInputTokens - minInputTokens) * 100;
const plotY = (ms: number) => (12 - ms) / 6 * 100;

function DecodeLatencyFigure({ inputTokens }: { inputTokens: number }) {
  const series = kvFp8Benchmark.fits.map(fit => ({
    format: fit.format,
    className: `kv-series-${fit.format.toLowerCase()}`,
    latency: fit.intercept + fit.slope * inputTokens,
    startY: plotY(fit.intercept + fit.slope * minInputTokens),
    endY: plotY(fit.intercept + fit.slope * maxInputTokens),
  }));
  const bf16 = series[0].latency.toFixed(2);
  const fp8 = series[1].latency.toFixed(2);
  const difference = Number(fp8) - Number(bf16);
  const faster = difference < 0 ? "FP8 间隔更短。" : difference > 0
    ? "BF16 间隔略短。" : "两者间隔接近。";
  const selectedX = plotX(inputTokens);
  return <figure className="kv-quant-figure kv-itl-figure">
    <figcaption>开始生成后，每个 token 要等多久？</figcaption>
    <p>{kvFp8Benchmark.conditions}</p>
    <div className="kv-itl-chart" aria-hidden="true">
      <span className="kv-itl-unit">ITL（ms）</span>
      <div className="kv-itl-plot">
        {itlTicks.map(tick => <div className="kv-itl-gridline" key={tick} style={{ top: `${plotY(tick)}%` }} />)}
        <div className="kv-itl-break-even" style={{ left: `${plotX(kvFp8Benchmark.breakEvenTokens)}%` }} />
        <div className="kv-itl-cursor" style={{ left: `${selectedX}%` }} />
        {series.map(({ format, className, latency, startY, endY }) => <div key={format} className={className}>
          <div className="kv-itl-trend" style={{
            clipPath: `polygon(0 calc(${startY}% - 1.5px), 100% calc(${endY}% - 1.5px), 100% calc(${endY}% + 1.5px), 0 calc(${startY}% + 1.5px))`,
          }} />
          <div className="kv-itl-point" style={{ left: `${selectedX}%`, top: `${plotY(latency)}%` }} />
        </div>)}
        {itlTicks.map(tick => <span className="kv-itl-y" key={tick} style={{ top: `${plotY(tick)}%` }}>{tick}</span>)}
        {tokenTicks.map(tick => <span className="kv-itl-x" key={tick} style={{ left: `${plotX(tick)}%` }}>{tick / 1000}K</span>)}
      </div>
      <span className="kv-itl-x-title">输入 token 数</span>
    </div>
    <dl className="kv-itl-values" aria-label="所选长度的 ITL 拟合值">
      {series.map(({ format, className, latency }) => <div key={format} className={className}>
        <dt>{format}</dt><dd>{latency.toFixed(2)} ms</dd>
      </div>)}
    </dl>
    <p role="status">{faster}</p>
    <p>曲线和读数来自 vLLM 公开的拟合系数。虚线标出原报告约 7,000 输入 token 的交点，适用于图示配置。</p>
  </figure>;
}

function QuantizationComparison() {
  const [inputTokens, setInputTokens] = useState<number>(inputExamples[1].tokens);
  const length = inputTokens.toLocaleString("zh-CN");
  return <>
    <div className="kv-size-picker">
      <label className="kv-size-control">
        <span>摘要输入长度 <strong>{length} tokens</strong></span>
        <input type="range" min={minInputTokens} max={maxInputTokens} step={1000} value={inputTokens}
          aria-label="摘要输入长度" aria-valuetext={`${length} 个输入 token`}
          onChange={event => setInputTokens(Number(event.target.value))} />
      </label>
      <div className="kv-size-presets" role="group" aria-label="示例输入长度">
        {inputExamples.map(({ label, tokens }) => <button key={tokens} type="button" aria-pressed={inputTokens === tokens}
          onClick={() => setInputTokens(tokens)}>{label} · {tokens / 1000}K</button>)}
      </div>
    </div>
    <div className="kv-compare-grid">
      <CacheSizeFigure inputTokens={inputTokens} />
      <DecodeLatencyFigure inputTokens={inputTokens} />
    </div>
  </>;
}

function AttentionPathsFigure() {
  return <figure className="kv-quant-figure kv-attention-figure">
    <figcaption>同一份历史 KV，三种用法</figcaption>
    <div className="kv-attention-source">
      <strong>显存里存着低比特 KV</strong>
      <span className="kv-attention-pages" aria-hidden="true">
        <span>页 1</span><span>页 2</span><span>页 3</span>
      </span>
    </div>
    <ul className="kv-quant-paths" role="list">
      <li>
        <h3>先把要用的页全部转好</h3>
        <div className="kv-path-steps">
          <span>转成 BF16，写入显存中的临时区</span>
          <span aria-hidden="true">↓</span>
          <span>从临时区读出，再用 BF16 计算</span>
        </div>
        <p>读写临时区会增加显存流量。</p>
      </li>
      <li>
        <h3>一次只转一小块</h3>
        <div className="kv-path-steps">
          <span>读入一小块，在计算过程中转成 BF16</span>
          <span aria-hidden="true">↓</span>
          <span>用 BF16 算当前块，再处理下一块</span>
        </div>
        <p>每块都要转换，可以省去整段临时区。</p>
      </li>
      <li>
        <h3>用低精度做乘法</h3>
        <div className="kv-path-steps">
          <span>为乘法准备匹配的低精度输入</span>
          <span aria-hidden="true">↓</span>
          <span>让低精度 K 或 V 参与乘法</span>
        </div>
        <p>硬件和注意力实现都要支持对应格式。</p>
      </li>
    </ul>
  </figure>;
}

function KvQuantizationGuide() {
  return <article className="kv-quant-guide" aria-label="KV Cache 量化导引">
    <section>
      <h2>模型生成下一个 token 时，要再读一遍哪些数据？</h2>
      <p>以生成一份长文档摘要为例。模型先处理输入（Prefill），把各个注意力层产生的 Key 和 Value 写入缓存。此后每生成一个 token（Decode），新 Query 与需要关注的历史 Key 计算分数，再按分数读取和汇总历史 Value。把 K 和 V 留在缓存中，可以省掉重复计算。全注意力能读到整个上下文，因此历史越长，需要保存和读取的 K/V 就越多。</p>
      <figure className="kv-quant-figure">
        <figcaption>从输入文档到逐 token 生成</figcaption>
        <ol className="kv-quant-flow">
          <li><strong>Prefill 写入</strong><span>读完输入，缓存每层的历史 K 和 V</span></li>
          <li><strong>Decode 读取</strong><span>新 Q 与历史 K 算注意力分数，用分数加权历史 V</span></li>
          <li><strong>追加新 K/V</strong><span>把本轮处理位置的 K/V 留给下一轮，缓存随上下文增长</span></li>
        </ol>
      </figure>
    </section>
    <section>
      <h2>同一份文档，缓存减半后生成会更快吗？</h2>
      <p>把摘要请求的 K/V 从 BF16 改成 FP8，每个元素由 16 位缩到 8 位。拖动输入长度，容量图计算文档占用的缓存，延迟图用公开的同模型实验对照相邻两个输出 token 之间的时间（ITL）。</p>
      <QuantizationComparison />
      <p>短文就能少占缓存空间。随着输入变长，每轮生成要读更多历史 K/V，图中 ITL 增长较慢的 FP8 开始占优。要判断用户是否更快拿到完整摘要，还要看首 token 延迟（TTFT）和实际输出长度。</p>
      <div className="kv-guide-links">
        <Link to={analysisLink("serving-benefit")}>进入「服务收益」</Link>
        <a href={kvFp8Benchmark.url} target="_blank" rel="noreferrer">查看 vLLM 原图与实验条件</a>
      </div>
    </section>
    <section aria-labelledby="kv-cache-reading">
      <h2 id="kv-cache-reading">缓存变小以后，模型怎么算出下一个 token？</h2>
      <p>还是这份长文摘要。生成下一个 token 时，注意力层会读取之前保存的 K 和 V，用 K 判断该关注哪些位置，再用 V 汇总这些位置的信息。推理引擎把缓存分成许多小块，每块叫一页。下图用三页表示这一步要读的历史缓存。</p>
      <p>缓存用低比特保存，读出来以后有些实现会把数值转换成 BF16 近似值，再做乘法。这个转换叫<strong>反量化</strong>。如果硬件和注意力实现支持对应的低精度乘法，K 或 V 也可以用低精度参与计算。</p>
      <AttentionPathsFigure />
      <p><strong>看性能时要同时看存储和计算。</strong>三条路径都能用更小的格式保存历史 KV，生成速度还取决于每轮读写多少数据、转换多少次、实际用了哪种乘法。</p>
      <details className="kv-attention-details">
        <summary>进阶：QK 和 PV 分别算什么？</summary>
        <p>第一步用当前的 Query（Q）与历史 Key（K）做点积，得到各位置的相关性分数。分数经 softmax 转成注意力权重 P。第二步用 P 对历史 Value（V）加权求和。QK 和 PV 可以选用不同精度，乘法的累加也可以使用更高精度。</p>
      </details>
      <div className="kv-guide-links">
        <Link to={analysisLink("quantization-granularity")}>K 和 V 怎么分组</Link>
        <Link to={analysisLink("paged-layout")}>量化缓存怎么分页</Link>
        <Link to={analysisLink("attention-consumption")}>不同后端怎么计算</Link>
      </div>
    </section>
  </article>;
}

export default function KvQuantizationTopic({ topic }: { topic: Topic }) {
  const [query, setQuery] = useSearchParams();
  const { section, problemId, cardId, normalizedParams, needsNormalize } = resolveAclGraphSearch(query, kvQuantizationProblems);
  const hasTarget = Boolean(problemId || cardId);

  useEffect(() => {
    if (!hasTarget) window.scrollTo(0, 0);
  }, [section, hasTarget]);
  useEffect(() => {
    if (needsNormalize) setQuery(normalizedParams, { replace: true });
  }, [needsNormalize, normalizedParams, setQuery]);

  return <TopicDetailLayout
    title={topic.title}
    subtitle="从缓存字节数到输出质量、注意力执行与推理服务表现"
    navLabel="KV Cache 量化专题分区"
    sections={sections.map(({ id, label, search }) => ({
      label,
      to: { pathname: path, search },
      current: section === id ? "page" : undefined,
    }))}
  >
    {section === "guide" ? <KvQuantizationGuide /> : <AclGraphAnalysis problems={kvQuantizationProblems} copy={{
      eyebrow: "",
      title: "量化如何改变缓存、计算和服务表现？",
      scope: "聚焦推理中历史 K/V 的低精度表示与消费。论文和 PR 分别提供算法、实现和服务证据，结论以各自的模型、后端、硬件和负载为准。",
      background: "背景与场景",
      progress: "现有工作与进展",
      opportunity: "研究机会",
      showStepTags: false,
    }} renderProgressLinks={ProgressLinks} />}
  </TopicDetailLayout>;
}
