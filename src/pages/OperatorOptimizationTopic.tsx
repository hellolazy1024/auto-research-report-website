import { useState } from "react";
import { ArrowDown, ArrowRight, ArrowUpRight } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import material from "../../topics/operator-optimization/problems.json";
import AclGraphAnalysis from "./AclGraphAnalysis";
import { loadProblems } from "./aclgraph-analysis";
import TopicDetailLayout from "./TopicDetailLayout";
import type { Topic } from "./TopicPages";
import "./operator-optimization.css";

const problems = loadProblems([material]);
const archive = "https://github.com/vLLM-HUST/vllm-hust-benchmark/blob/819b1975f346dca514f58880ca62518850100b2d/archive/mod-git-20261022/vllm-hust-opset/snapshot/docs/optimizations/";
const fusionReport = archive + "linear-swiglu-graph.md";
const matmulReport = archive + "persistent-matmul-empty.md";
const experimentReports: Record<string, string> = {
  "output-initialization": matmulReport,
  "linear-swiglu": fusionReport,
  "shape-dispatch": fusionReport,
};

// OPset's Qwen2.5-7B BF16 projection. Times are recorded means in ms.
const samples = [
  { rows: 1, native: 0.5001, fused: 0.4204, reduction: 15.93 },
  { rows: 32, native: 0.4989, fused: 0.4095, reduction: 17.92 },
  { rows: 128, native: 0.5416, fused: 0.4507, reduction: 16.79 },
  { rows: 256, native: null },
] as const;

function FusionComparison() {
  const [sample, setSample] = useState<(typeof samples)[number]>(samples[1]);
  const { rows } = sample;
  // Gate and up are each M × N. BF16 uses two bytes per value.
  const intermediateBytes = rows * 2 * 18944 * 2;
  const traffic = intermediateBytes * 2 / (1024 * 1024);
  return (
    <section className="op-experiment" aria-labelledby="fusion-title">
      <div className="op-experiment-head">
        <h2 id="fusion-title">融合后，哪次读写消失了？</h2>
        <div className="op-picker" role="group" aria-label="选择输入行数 M">
          <span>输入行数 M</span>
          {samples.map(item => (
            <button key={item.rows} type="button" aria-pressed={sample === item} onClick={() => setSample(item)}>
              {item.rows}
            </button>
          ))}
        </div>
      </div>
      <p>在 Qwen2.5-7B 的前馈层，Linear 为每个 token 算出 gate 和 up 两组特征。SwiGLU 用 gate 控制 up 的通过量，再把结果交给下投影。M 表示这次矩阵乘处理的 token 行数。</p>
      <div className="op-comparison" aria-live="polite">
        <div className="op-lanes">
          <div className="op-lane">
            <h3>原生路径</h3>
            <div className="op-steps">
              <span>矩阵乘</span><ArrowRight aria-hidden="true" />
              <span className="op-memory">写出再读回<small>{rows} × 37,888</small></span>
              <ArrowRight aria-hidden="true" /><span>SwiGLU</span>
            </div>
          </div>
          <div className="op-lane">
            <h3>OPset</h3>
            {sample.native === null ? (
              <div className="op-fallback">M 超过 128，回退到原生路径</div>
            ) : (
              <div className="op-fused">
                <span>矩阵乘</span><ArrowRight aria-hidden="true" />
                <strong>片上门控</strong><ArrowRight aria-hidden="true" />
                <span>写回结果<small>{rows} × 18,944</small></span>
              </div>
            )}
          </div>
          <p className="op-estimate">
            {sample.native === null
              ? "原生路径保留中间张量。本例展示分派规则，归档未提供 256 行的计时。"
              : <>按 BF16 张量大小估算，融合省去一次写出和一次读回，共 <strong>{Number(traffic.toFixed(3))} MiB</strong> 的逻辑读写。</>}
          </p>
        </div>
        <div className="op-times">
          {sample.native === null ? <>
            <h3>为什么要回退？</h3>
            <p>大形状融合测试中曾出现片上缓冲区溢出，部分多分块形状还出现了数值错误。当前实现只在已验证范围内启用。</p>
          </> : <>
            <h3>算子耗时实测 <span>毫秒</span></h3>
            <div className="op-bar"><span>原生</span><span>{sample.native.toFixed(4)}</span></div>
            <div className="op-track"><div /></div>
            <div className="op-bar"><span>融合</span><span>{sample.fused.toFixed(4)}</span></div>
            <div className="op-track op-track-fused"><div style={{ width: (sample.fused / sample.native * 100) + "%" }} /></div>
            <strong><ArrowDown size={20} aria-hidden="true" /> 耗时降低 {sample.reduction}%</strong>
          </>}
        </div>
      </div>
      <details>
        <summary>计算依据与实验条件</summary>
        <p>矩阵乘的输入宽度 K = 3,584，单路中间宽度 N = 18,944。gate 和 up 合起来有 M × 2N 个 BF16 元素，每个占 2 字节。省去的逻辑读写量为 M × 2N × 2 × 2 字节。缓存命中、分块和片上溢出都会影响实际 HBM 流量。</p>
        <p>图中只比较 gate/up 投影到激活输出的区间。融合内核在片上计算 gate × sigmoid(gate) × up，两条路径的最终输出均为 M × N。实验使用未量化的 Graph/Triton 路径，每组预热 10 次，取 50 次同步采样的均值。图结构不匹配时，即使 M ≤ 128 也会回退。<a href={fusionReport}>查阅逐形状均值与标准差</a></p>
      </details>
    </section>
  );
}

function AttentionComparison() {
  const [tokens, setTokens] = useState(2048);
  // One BF16 KV head, dimension 128. The two dense attention matrices use one query head.
  const prefixMiB = tokens * 128 * 2 * 2 / (1024 * 1024);
  const matricesMiB = tokens * tokens * 2 * 2 / (1024 * 1024);
  return (
    <section className="op-experiment" aria-labelledby="attention-title">
      <div className="op-experiment-head">
        <h2 id="attention-title">同一篇文章，两次提问，哪些读写能省？</h2>
        <div className="op-picker op-length-picker" role="group" aria-label="选择文章长度">
          <span>文章长度（token）</span>
          {[1024, 2048, 4096].map(length => (
            <button key={length} type="button" aria-pressed={tokens === length} onClick={() => setTokens(length)}>
              {length}
            </button>
          ))}
        </div>
      </div>
      <p>甲请模型提取文章的结论，乙请模型列出依据。两段输入从同一篇文章开始。模型、前文和位置都相同时，两个请求可以共享文章的键 K 和值 V，但各自的问题和回答仍有独立的 KV。</p>
      <div className="op-readings op-attention">
        <article>
          <h3>预填充 · FlashAttention</h3>
          <p>处理整篇文章时，每个查询 Q 和可见的 K 打分，softmax 把分数变成权重，再对 V 加权求和。分开执行时，分数和权重会在内核之间各写出、读回一次。</p>
          <dl aria-live="polite">
            <div><dt>两张完整矩阵的理论大小</dt><dd>{matricesMiB} MiB</dd></div>
          </dl>
          <p>FlashAttention 把三个步骤融合起来，在片上逐块更新归一化因子和部分输出，省去两张完整矩阵的写回。文章长度翻倍时，这两张稠密矩阵会扩大到四倍。</p>
          <Link to="?view=analysis&problem=fusion-intermediate-traffic">查看分块融合与测量条件 <ArrowRight size={16} aria-hidden="true" /></Link>
        </article>
        <article>
          <h3>逐步解码 · Hydragen</h3>
          <p>生成下一个 token 时，甲、乙各有一个 Q。若两个任务独立从高带宽内存（HBM）加载文章的 KV，即使只存了一份，也可能要读两次。</p>
          <dl aria-live="polite">
            <div><dt>前缀 KV 读量估算（独立 → 合批）</dt><dd>{2 * prefixMiB} → {prefixMiB} MiB</dd></div>
          </dl>
          <p>Hydragen 让两个 Q 共用已加载的前缀块，再分别计算私有后缀。每个 Q 按前后两段的归一化因子合并结果，得到自己的注意力输出，再交给输出投影。</p>
          <Link to="?view=analysis&problem=shared-prefix-hbm-reads">查看共享前缀与级联注意力 <ArrowRight size={16} aria-hidden="true" /></Link>
        </article>
      </div>
      <details>
        <summary>这些估算和实测有什么区别？</summary>
        <p>设文章长度为 L，按单层、头维度 128、每个 BF16 元素 2 字节估算。预填充按一个查询头的两张 L × L 稠密矩阵计算，共 4L² 字节。这里算的是张量大小，不含读回，实际实现可能跳过被掩码的位置。</p>
        <p>解码只统计一个 KV 头的公共前缀。读一遍 K 和 V 共 L × 128 × 2 × 2 字节。假设两次独立读取均未命中缓存，合批后每块只加载一次。实际流量还取决于缓存、分块和分组方式。两组算例都不能直接推算服务加速比。</p>
      </details>
    </section>
  );
}

function OperatorGuide() {
  return (
    <div className="op-guide">
      <FusionComparison />
      <div className="op-readings">
        <section>
          <h2>这次清零可以省吗？</h2>
          <p>在另一项 OPset 优化中，Persistent MatMul 原先用 <code>torch.zeros</code> 分配输出。核对尾块后发现，内核会覆盖每个有效元素，于是可以用 <code>torch.empty</code> 分配空间，直接写入结果。</p>
          <dl>
            <div><dt>ZerosLike 调用次数</dt><dd>59,365 → 1,057</dd></div>
            <div><dt>占设备算子时间的比例</dt><dd>2.4809% → 0.0836%</dd></div>
          </dl>
          <p>Ascend 910B2，CANN 9.1.0-beta.3。正确性检查覆盖 36 组形状与数据类型、108 次启动。该结论限于已核验的 Triton 内核。服务对照中首轮存在冷启动异常值。</p>
          <a href={matmulReport}>查看清零消除实验 <ArrowUpRight size={15} aria-hidden="true" /></a>
        </section>
        <section>
          <h2>用户等一个 token 能快多少？</h2>
          <p>一次生成还要经过注意力、其余线性层和调度。只有命中融合路径的部分能节省时间。组内在 Qwen2.5-7B-Instruct 上另做了三轮配对测试。</p>
          <dl>
            <div><dt>每个输出 token 耗时</dt><dd>19.35 → 18.61 ms</dd></div>
            <div><dt>输出吞吐</dt><dd>187.56 → 197.39 token/s</dd></div>
          </dl>
          <p>Ascend 910B2，CANN 9.0.0，BF16，开启批不变模式的 Graph 执行。预热 8 个请求后，ShareGPT 64 请求、并发 4、输出长度 128，稳态 TPOT 降低 3.82%。未预热时首次编译曾使 TPOT 变差。</p>
          <a href={fusionReport}>查看融合与服务实验 <ArrowUpRight size={15} aria-hidden="true" /></a>
        </section>
      </div>
      <AttentionComparison />
      <div className="op-links">
        <Link to="/group-mods/vllm-hust-opset?view=overview">组内 OPset 实现与兼容范围</Link>
        <Link to="?view=analysis">进入专题剖析 <ArrowRight size={16} aria-hidden="true" /></Link>
      </div>
    </div>
  );
}

export default function OperatorOptimizationTopic({ topic }: { topic: Topic }) {
  const [query] = useSearchParams();
  const analysis = query.get("view") === "analysis" || query.has("problem") || query.has("card");
  const path = `/topics/${topic.id}`;
  return (
    <TopicDetailLayout title={topic.title} subtitle={topic.description} sections={[
      { label: "导引", to: path, current: analysis ? undefined : "page" },
      { label: "专题剖析", to: path + "?view=analysis", current: analysis ? "page" : undefined },
    ]}>
      {analysis ? (
        <AclGraphAnalysis problems={problems} generalTopic testId="operator-analysis"
          copy={{
            eyebrow: "", title: "从矩阵乘到注意力，哪些数据搬运能省？",
            scope: "从 OPset 的清零消除与门控融合出发，结合 Hydragen 和 FlashAttention，分析输出覆盖、内核选择、跨请求复用与分块融合的条件。",
            background: "背景与场景", progress: "现有工作与进展", opportunity: "研究机会", showStepTags: false,
          }}
          problemLabels={{ count: "个问题", papers: "相关论文" }}
          renderProgressLinks={problem => experimentReports[problem.id] && (
            <a href={experimentReports[problem.id]}>核对 OPset 实验记录</a>
          )}
        />
      ) : <OperatorGuide />}
    </TopicDetailLayout>
  );
}
