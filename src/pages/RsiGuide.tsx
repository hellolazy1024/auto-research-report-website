import { ArrowDown, ArrowRight, ArrowUpRight } from "lucide-react";
import { Link } from "react-router-dom";
import { rsiAnalysisPath, rsiProblemGroups, rsiResearchCutoff, rsinferRepository, rsinferSource } from "./rsi-analysis";
import "./rsi-guide.css";

const changeBench = [
  { engine: "RSInfer 热更新", seconds: 1.41 },
  { engine: "SGLang 0.5.23 重启", seconds: 67.40 },
  { engine: "vLLM 0.26.0 重启", seconds: 96.85 },
];

type Reading = {
  problem: string;
  detail: string;
  works: readonly (readonly [name: string, card: string])[];
};

const operatorReading: readonly Reading[] = [
  {
    problem: "kernel-search",
    detail: "从现有内核出发，试不同的计算安排和数据读写方式，再用检查结果和耗时选择下一轮。",
    works: [["ForgeKernel", "forgekernel"], ["JustGoal", "justgoal"], ["KernelFoundry", "kernelfoundry"], ["CUDA Agent", "cuda-agent"], ["KernelSeek", "kernelseek"], ["Houmao", "houmao"]],
  },
  {
    problem: "kernel-integration",
    detail: "用搜索时没见过的输入检查结果，再把候选放回引擎，实测真实请求有没有变快。",
    works: [["Atrex-Bench / AKA", "atrex"], ["AutoTuneBench", "autotunebench"], ["SOL-ExecBench", "sol-execbench"], ["FlashInfer-Bench", "flashinfer-bench"], ["KernelOPT", "kernelopt"], ["Kernel-Smith", "kernel-smith"]],
  },
  {
    problem: "kernel-portability",
    detail: "不同加速卡擅长的计算和数据搬运方式不同。把经验带到新设备，再验证哪些改法有效。",
    works: [["MetaInfer", "metainfer"], ["GEAK", "geak"], ["KernelEvolve", "kernelevolve"], ["AscendOptimizer", "ascendoptimizer"], ["EvoKernel", "evokernel"]],
  },
];

const frameworkReading: readonly Reading[] = [
  {
    problem: "engine-architecture",
    detail: "先测时间花在哪里，再持续改进引擎。SEIS 继承上一轮的代码，EngineTailor 在不同引擎间复用可运行的方案。",
    works: [["SEIS", "seis"], ["EngineTailor", "enginetailor"], ["Herschel", "herschel"], ["VibeServe", "vibeserve"], ["WeaveLayer", "weavelayer"], ["RoofLang", "rooflang"]],
  },
  {
    problem: "live-state",
    detail: "更新运行中的代码时保留可复用的模型参数和缓存。多卡切换要对齐版本，失败时撤回或进入恢复流程。",
    works: [["RSInfer 技术报告", "rsinfer-paper"], ["跨重载前缀缓存", "rsinfer-5"]],
  },
  {
    problem: "acceptance",
    detail: "先筛选值得上机测试的候选，再用没参与优化的请求核对输出、长短请求的延迟，以及每秒有多少请求在时限内成功完成。",
    works: [["A2Optimizer", "a2optimizer"], ["Arbor", "arbor"], ["Simthesizer", "simthesizer"], ["SWE-Serve", "swe-serve"], ["DistServe", "distserve"]],
  },
];

function ReadingLinks({ group, items }: { group: (typeof rsiProblemGroups)[number]; items: readonly Reading[] }) {
  return <div className="rsi-notes rsi-reading">
    {group.problems.map(({ id, shortTitle }) => {
      const reading = items.find(item => item.problem === id);
      if (!reading) return null;
      return <div key={id}>
        <h3><Link to={rsiAnalysisPath(id)}>{shortTitle} <ArrowUpRight size={15} aria-hidden="true" /></Link></h3>
        <p>{reading.detail}</p>
        <ul aria-label={`${shortTitle}的代表工作`}>
          {reading.works.map(([name, card]) => <li key={card}><Link to={rsiAnalysisPath(id, card)}>{name}</Link></li>)}
        </ul>
      </div>;
    })}
  </div>;
}

export default function RsiGuide() {
  const [operators, framework] = rsiProblemGroups;
  return <article className="rsi-guide" aria-label="推理引擎自进化导引">
    <div className="rsi-guide-intro">
      <p>推理引擎是让模型处理请求的软件。它安排哪些请求一起算、管理请求缓存，并调用注意力、矩阵乘法等算子。算子描述要做的计算，内核是这项计算在 GPU 或 NPU 上运行的代码。编程 Agent 根据测量结果改算子或引擎代码，再跑测试。RSI（Recursive Self-Improvement，递归自优化）就是让这轮改进的结果成为下一轮的起点。</p>
      <p>以注意力内核为例，先在目标设备上用一组固定输入记录原实现的输出和耗时，把它作为基线。Agent 发现时间主要花在读取数据上，就尝试改变每次读取的数据块大小。用同一组输入检查候选输出是否符合允许误差，再按同样方式计时。通过检查且更快就保留候选，否则沿用旧实现。把代码、测量条件、结果和失败原因交给下一轮，后续可以接着试，也能避开已知的弯路。</p>
    </div>

    <section className="rsi-guide-section" aria-labelledby="rsi-operators-heading">
      <h2 id="rsi-operators-heading">{operators.title}</h2>
      <p>把新内核接回推理引擎后，还要用真实请求复测，看看单次计算省下的时间能带来多少服务收益。</p>
      <ReadingLinks group={operators} items={operatorReading} />
      <figure className="rsi-figure">
        <div className="rsi-unit-pair rsi-kernel-results">
          <div><strong>4.78×</strong><span>SGLang 解码元数据算子在指定形状的加速</span></div>
          <div><strong>−0.35% 至 +1.75%</strong><span>同一改动在 24 个服务测点的延迟改善幅度</span></div>
        </div>
        <figcaption>Kernel-Smith 在 H200 上分别测量元数据算子和 Llama-3.1-8B-Instruct 服务。 <Link to={rsiAnalysisPath("kernel-integration", "sglang-20778")}>合入 PR 与实验条件 <ArrowUpRight size={14} aria-hidden="true" /></Link></figcaption>
      </figure>
      <p>RSInfer 也在 <code>optimized-deepinfer</code> 分支接入了 AKA 为 SM100 搜索的 Prefill 实现。 <a href={`${rsinferSource}/.claude/skills/optimize-kernels-with-aka/SKILL.md`} target="_blank" rel="noreferrer">AKA 集成说明 ↗</a></p>
    </section>

    <section className="rsi-guide-section" aria-labelledby="rsi-framework-heading">
      <h2 id="rsi-framework-heading">{framework.title}</h2>
      <p>把调度、缓存、通信与执行路径一起优化。从线上瓶颈形成候选，经更新、测量与独立验收后再作为新起点。</p>
      <ReadingLinks group={framework} items={frameworkReading} />

      <div className="rsi-framework-figures">
        <figure className="rsi-figure">
          <div className="rsi-architecture">
            <div className="rsi-core">
              <strong>RSInfer 微内核</strong>
              <span>规划重载、提交和撤回</span>
            </div>
            <ArrowDown size={20} aria-hidden="true" />
            <div className="rsi-unit-pair">
              <div><strong>逻辑单元</strong><span>调度、模型层与算子</span></div>
              <div><strong>状态单元</strong><span>模型参数、请求缓存与多卡通信组</span></div>
            </div>
          </div>
          <figcaption>切换前，微内核判断现有资源可以继续用，还是需要重新准备执行步骤、等待在途请求退出或迁移缓存。 <a href={rsinferRepository} target="_blank" rel="noreferrer">RSInfer 项目 ↗</a></figcaption>
        </figure>
        <figure className="rsi-figure rsi-benchmark">
          <div className="rsi-benchmark-label">修改先到先服务策略到新版本可接收请求的耗时</div>
          <ul>
            {changeBench.map(({ engine, seconds }) => <li key={engine}>
              <span>{engine}</span>
              <div className="rsi-benchmark-track" aria-hidden="true"><div style={{ width: `${seconds}%` }} /></div>
              <strong>{seconds.toFixed(2)} s</strong>
            </li>)}
          </ul>
          <figcaption>1×SM100，Qwen3.8-27B BF16、TP1，空闲引擎，权重文件已在页缓存。各组 5 次取中位数。 <a href={`${rsinferSource}/doc/evaluations/reload-time-vs-vllm-sglang.md`} target="_blank" rel="noreferrer">原始测试口径 ↗</a></figcaption>
        </figure>
      </div>
    </section>

    <footer className="rsi-guide-footer">
      <small>检索截至 <time dateTime={rsiResearchCutoff}>{rsiResearchCutoff}</time></small>
      <Link className="rsi-next" to={rsiAnalysisPath()}>进入专题剖析 <ArrowRight size={18} aria-hidden="true" /></Link>
    </footer>
  </article>;
}
