import { useState } from "react";
import { Link } from "react-router-dom";
import { candidates, roundExample, estimateRound } from "./specdec-mechanism";
import "./specdec.css";
import "./specdec-mechanism.css";

const coreSource = "https://github.com/vllm-project/vllm/blob/24bf1ef10180c6c773ac67ef722877e0f0b4ab22/";
const ascendSource = "https://github.com/vllm-project/vllm-ascend/blob/518e373bc375500675e0568eb091495e28eb0ac3/";
const official = [
  { name: "经典推测采样论文（ICML 2023）", url: "https://proceedings.mlr.press/v202/leviathan23a.html" },
  { name: "vLLM · Speculative Decoding 使用指南", url: coreSource + "docs/features/speculative_decoding/README.md" },
  { name: "vLLM · Dynamic Speculative Decoding", url: coreSource + "docs/features/speculative_decoding/dynamic_speculative_decoding.md" },
  { name: "vLLM · Adaptive Verification", url: coreSource + "docs/features/speculative_decoding/adaptive_verification.md" },
  { name: "vLLM · Acceptance Metrics", url: coreSource + "docs/features/speculative_decoding/acceptance_metrics.md" },
  { name: "vLLM Ascend · Speculative Decoding 使用指南", url: ascendSource + "docs/source/user_guide/feature_guide/speculative_decoding.md" },
  { name: "vLLM Ascend · Graph Mode", url: ascendSource + "docs/source/user_guide/feature_guide/graph_mode.md" },
  { name: "vLLM · Speculators 草稿训练与部署", url: "https://github.com/vllm-project/speculators" },
  { name: "DFlash · 论文、模型与实现", url: "https://github.com/z-lab/dflash" },
] as const;

function GuideOverview() {
  const steps = [
    ["specdec-start", "01", "为什么需要推测解码"],
    ["specdec-round-heading", "02", "一轮草稿、验证与提交"],
    ["specdec-structure-heading", "03", "草稿与候选结构"],
    ["specdec-cost-heading", "04", "收益和负收益"],
    ["specdec-runtime", "05", "真实 Serving 执行"],
    ["specdec-research-heading", "06", "进入专题剖析"],
  ];
  return <header className="specdec-mech-section specdec-guide-overview">
    <p className="specdec-guide-eyebrow">从零开始 · 基础与进阶</p>
    <h2>推测解码：先猜后验，少跑几次目标模型</h2>
    <p><strong>核心：</strong>先用便宜的草稿计算提出多个候选，再由目标模型一次前向并行计算这些候选位置的分布，只输出合法的前缀和修正或额外 token。减少串行目标前向才可能带来收益，并非每轮输出都更多。</p>
    <p>首次阅读先看 01–02，了解草稿为何能并行验证以及错误时怎样继续；03–05 进入不同方法、成本与实际引擎执行。</p>
    <nav className="specdec-guide-steps" aria-label="机制模型分步导读">{steps.map(([id, number, label]) => <button type="button" key={id} onClick={() => document.getElementById(id)?.scrollIntoView({block:"start"})}><strong>{number}</strong> {label}</button>)}</nav>
  </header>;
}

function StartHere() {
  const [mode, setMode] = useState<"ar" | "spec">("ar");
  return <section className="specdec-mech-section" aria-labelledby="specdec-start">
    <p className="specdec-guide-eyebrow">01 · 从普通解码出发</p>
    <h2 id="specdec-start">自回归解码为什么会拖慢模型推理？</h2>
    <p>大语言模型的推理通常分为 Prefill（预填充）和 Decode（解码）两个阶段。Prefill 并行处理已知的输入 token（词元），建立上下文缓存；Decode 则逐步生成未知的输出 token。普通自回归解码每次运行目标模型（Target），根据当前前缀的条件分布选出下一个 token，再将它作为下一轮输入。这个数据依赖使生成过程难以直接跨位置并行。</p><p>普通解码无法事先知道后续位置的输入；推测解码先给出可能的输入，Target 才能像处理已知文本一样并行计算相应的条件分布。它不是让目标模型直接猜出多个未知 token。</p>
    <p>假设当前前缀为“今天”，后续生成“天气、很、好”三个词元。普通解码需要三次串行目标前向；若草稿已提供前两个候选，就能在一次目标前向中并行计算它们所在前缀的条件分布。</p>
    <div className="specdec-mech-presets" role="group" aria-label="选择生成方式">
      <button type="button" aria-pressed={mode === "ar"} onClick={() => setMode("ar")}>普通解码</button>
      <button type="button" aria-pressed={mode === "spec"} onClick={() => setMode("spec")}>推测解码</button>
    </div>
    <figure className="specdec-intuition specdec-intro-figure" aria-live="polite">
      <figcaption><div><span className="specdec-intro-label">已知前缀</span><strong>今天</strong></div><div className="specdec-intro-count"><strong>{mode === "ar" ? 3 : 1}</strong><span>次 Target 前向</span></div></figcaption>
      <div className="specdec-intro-track">
        {mode === "ar" ? ["天气","很","好"].map((token,i)=><div className="specdec-intro-step" key={token}><div className="specdec-intro-operation"><small>Target {i+1}</small><span>模型前向</span></div><span className="specdec-intro-arrow" aria-hidden="true">↓</span><b className="specdec-intro-token">{token}</b></div>) : <>
          <div className="specdec-intro-step"><div className="specdec-intro-operation draft"><small>Draft</small><span>生成候选</span></div><span className="specdec-intro-arrow" aria-hidden="true">↓</span><div className="specdec-intro-tokens"><b>天气</b><b>很</b></div></div>
          <div className="specdec-intro-step"><div className="specdec-intro-operation"><small>Target 1</small><span>并行验证</span></div><span className="specdec-intro-arrow" aria-hidden="true">↓</span><div className="specdec-intro-tokens"><b>天气</b><b>很</b><b>好</b></div></div>
          <div className="specdec-intro-step"><div className="specdec-intro-operation commit"><small>Commit</small><span>确认输出</span></div><span className="specdec-intro-arrow" aria-hidden="true">↓</span><div className="specdec-intro-tokens"><b>天气</b><b>很</b><b>好</b></div></div>
        </>}
      </div>
      <p>{mode === "ar" ? "每次前向只生成一个新 token，后一个位置依赖前一个位置的输出。" : "两个草稿全部接受时，目标模型在同一次前向中验证候选并产生一个额外 token。"}</p>
      <p className="specdec-mech-note">词元划分为示意；方框表示逻辑操作，不表示实际耗时。</p>
    </figure>
    <h3>从串行生成到并行验证</h3>
    <p>低并发 Decode 常常受模型权重读取和设备带宽限制：每次只处理少量 token，却需要访问大量权重。若一次 Target 前向能处理多个已知候选位置，就可能复用权重读取并利用空闲计算资源。草稿模型、模型自带预测头或历史检索提供便宜的候选，Target 仍负责最终判断。</p>
    <p><strong>推测解码（Speculative Decoding）用额外的候选计算，换取更少的串行 Target 前向。</strong> 采用精确验证时，输出遵循目标模型的参考解码规则。</p>
  </section>;
}


const directions = [
  { title: "草稿生成优化", question: "如何更快地生成更可靠的候选？", text: "对齐训练、并行草稿、自推测与检索分别改变候选质量、计算依赖或信息来源。", methods: "EAGLE-3 · DFlash · DSpark · LayerSkip · REST" },
  { title: "验证优化", question: "哪些候选值得验证，如何确定输出？", text: "共享前缀计算、选择验证预算、改变接受与修正规则；随机验证仍受采样分布约束。", methods: "SpecInfer · EVICT · HybridSpec · Block Verification" },
  { title: "状态与内存管理", question: "拒绝候选后，怎样正确而高效地继续？", text: "维护有效 KV 与递推状态，减少中间快照及草稿历史的存储和访问。", methods: "ReplaySSM · Twig · MagicDec · Windowed-MTP" },
  { title: "系统级优化", question: "负载变化时，怎样分配和组织推测计算？", text: "动态长度、共享预算、流水重叠与解耦部署，需要结合实际后端和服务目标。", methods: "SpecDec++ · DSpark · ForeSpark · SmartSpec" },
] as const;

function RoundDemo() {
  const [accepted, setAccepted] = useState(1);
  const round = roundExample(accepted);
  const stateLabels = { accepted: "接受", rejected: "首次拒绝", discarded: "后缀丢弃" };
  const retained = ["x", ...round.retained].join(" ");
  return <section className="specdec-mech-round" aria-labelledby="specdec-round-heading">
    <p className="specdec-guide-eyebrow">02 · 一轮推测如何执行</p><h2 id="specdec-round-heading">一次 Target 前向，能确认几个 token？</h2>
    <p>普通解码确定一个 token 后，才能构造下一次目标模型输入。推测解码先生成候选，再利用一次目标前向计算多个候选前缀下的条件分布。以已知前缀末端的待计算 anchor x 和三个草稿 token 为例（更早的 KV 已缓存，图中省略）。</p><p>Draft 已经给出 a、b、c，Target 就能在同一次前向中利用因果注意力同时评分这些候选位置：每个位置只能访问对应的前缀。评分得到的是多个条件分布，而非直接确认整段文本。</p>
    <div className="specdec-mech-control">
      <span id="specdec-accept-label">本轮接受的草稿数</span>
      <div role="group" aria-labelledby="specdec-accept-label">
        {[0, 1, 2, 3].map(n => <button key={n} type="button" aria-pressed={accepted === n} onClick={() => setAccepted(n)}>{n === 3 ? "全部接受" : n + " 个"}</button>)}
      </div>
    </div>
    <div className="specdec-mech-round-content" aria-live="polite" aria-atomic="true">
      <div className="specdec-mech-lane">
        <h3>普通解码 <small>Autoregressive</small></h3>
        <div className="specdec-mech-chain">{round.output.map((token, i) => <div className="specdec-mech-unit" key={i}><small>Target {i + 1}</small><strong>{token}</strong></div>)}</div>
        <p>生成同样数量的有效 token，需要 {round.targetCallsAR} 次串行 Target 前向。</p>
      </div>
      <div className="specdec-mech-lane specdec-mech-lane-active">
        <h3>推测解码 <small>Draft → Verify → Commit</small></h3>
        <div className="specdec-mech-stage"><span>草稿生成</span><div className="specdec-mech-tokens"><b className="specdec-mech-prefix">x</b>{candidates.map(token => <b key={token}>{token}</b>)}</div></div>
        <div className="specdec-mech-stage"><span>一次 Target 验证</span><div className="specdec-mech-tokens">{[1,2,3,4].map(i => <b key={i}>p<sub>{i}</sub></b>)}</div></div>
        <div className="specdec-mech-stage"><span>按顺序接受</span><div className="specdec-mech-decisions">{candidates.map((token,i) => <div key={token} data-status={round.status[i]}><b>{token}</b><small>{stateLabels[round.status[i] as keyof typeof stateLabels]}</small></div>)}</div></div>
        <div className="specdec-mech-stage"><span>实际输出</span><div className="specdec-mech-tokens">{round.retained.map(token => <b className="specdec-mech-accepted" key={token}>{token}</b>)}<b className="specdec-mech-pending">{round.pending}</b><small>{round.allAccepted ? "额外 token" : "修正 token"}</small></div></div>
      </div>
      <div className="specdec-mech-result"><strong>{round.output.length} 个输出 token</strong><span>接受 {accepted} 个草稿 + 1 个{round.allAccepted ? "额外" : "修正"} token</span><span>Target 调用：{round.targetCallsAR} → 1 次</span></div>
      <details className="specdec-mech-state-details"><summary>进阶：拒绝之后，模型状态怎么办？</summary><div className="specdec-mech-state">
        <div><h3>注意力 KV</h3><p>保留前缀 <code>{retained}</code> 的 KV；{round.allAccepted ? "没有被拒绝的草稿条目。" : "使未接受路径上的 KV 条目失效。"}</p></div>
        <div><h3>递推状态</h3><p>{round.allAccepted ? <>保留候选末端状态 <code>s<sub>3</sub></code>。</> : <>恢复或保留 <code>s<sub>{accepted}</sub></code>；候选末端的 <code>s<sub>3</sub></code> 不再有效。</>}</p></div>
      </div>
      <p className="specdec-mech-note">本示例中 {round.pending} 已输出，但对应的目标状态留待下一轮计算。输出序列为 <code>x {round.output.join(" ")}</code>，有效已计算前缀为 <code>{retained}</code>。</p></details>
    </div>
    <p className="specdec-mech-note">示意：固定三枚草稿、未遇到 EOS 或长度限制，选择一个可能的接受结果。p₁ 至 p₄ 对应 x、xa、xab、xabc 下的目标分布；候选后缀虽然已评分，首次拒绝后不再用于接受。</p>
    <details><summary>贪心验证与随机采样有什么区别？</summary><p>贪心验证要求候选与目标模型的确定性选择一致。标准随机推测采样对从实际提议分布 q 采样的候选 v，以 min(1, p(v)/q(v)) 的概率接受；拒绝后从归一化的正残差 [p−q]₊ 采样修正 token。两者分别保证相同贪心规则下的输出序列与参考采样分布；随机采样不要求两次独立运行得到相同文本。</p></details>
  </section>;
}

function DraftStructures() {
  return <section className="specdec-mech-section" aria-labelledby="specdec-structure-heading">
    <p className="specdec-guide-eyebrow">03 · 草稿的不同来源</p><h2 id="specdec-structure-heading">草稿如何生成，候选如何组织？</h2>
    <p>草稿来源和计算依赖是不同维度。检索可以复用文本，自推测可以复用目标模型的一部分计算；神经草稿还可以改变预测位置之间的依赖。</p>
    <div className="specdec-mech-directions">
      <article><h3>独立小模型</h3><p>用较便宜的语言模型预测，目标模型独立验证；需要额外权重与草稿 KV。</p></article>
      <article><h3>目标模型辅助预测</h3><p>MTP 使用模型配套的预测模块，实际执行可能逐步递推；EAGLE-3 利用 Target 多层隐藏特征生成候选。两者都需匹配模型与草稿实现。</p></article>
      <article><h3>自推测 / Early Exit</h3><p>LayerSkip 等复用目标模型的浅层或跳层路径生成候选，减少独立草稿权重；仍需完整目标验证。</p></article>
      <article><h3>历史检索</h3><p>N-gram、Suffix 从已有文本找匹配片段，无需额外神经草稿权重，效果取决于文本重复性。</p></article>
    </div>
    <h3>候选生成时，哪些计算需要串行？</h3>
    <div className="specdec-mech-structures">
      <figure><figcaption><strong>自回归草稿</strong><span>每步使用前序预测</span></figcaption><div className="specdec-mech-chain">{candidates.map((v,i) => <div key={v} className="specdec-mech-unit"><small>前向 {i+1}</small><strong>{v}</strong></div>)}</div><p>传统小模型草稿、EAGLE 类逐步预测。</p></figure>
      <figure><figcaption><strong>并行块草稿</strong><span>共享一次草稿主干前向</span></figcaption><div className="specdec-mech-backbone">并行主干</div><div className="specdec-mech-branches">{candidates.map(v => <b key={v}>{v}</b>)}</div><p>DFlash 等在同一块内并行预测多个位置。</p></figure>
      <figure><figcaption><strong>半自回归草稿</strong><span>并行主干 + 轻量顺序精化</span></figcaption><div className="specdec-mech-backbone">并行主干</div><div className="specdec-mech-chain specdec-mech-refine">{candidates.map(v => <div key={v} className="specdec-mech-unit"><small>精化</small><strong>{v}</strong></div>)}</div><p>DSpark、Domino 利用前序实际候选改善后续预测。</p></figure>
    </div>
    <div className="specdec-mech-tree">
      <div><h3>链式候选</h3><svg viewBox="0 0 240 82" role="img" aria-label="x 到 a 到 b 到 c，三个候选位置"><path d="M24 40H216" className="specdec-tree-edge"/>{["x","a","b","c"].map((v,i) => <g key={v} transform={"translate("+(24+i*64)+" 40)"}><circle r="14" className={i===0?"specdec-tree-root":"specdec-tree-node"}/><text dy="5">{v}</text></g>)}</svg><p>3 个候选位置，每个深度一条路径。</p></div>
      <div><h3>树形候选</h3><svg viewBox="0 0 240 82" role="img" aria-label="a 为共享前缀，其后有 b c 与 d e 两条路径"><path d="M24 40H88L152 18H216M88 40L152 64H216" className="specdec-tree-edge"/>{[["x",24,40],["a",88,40],["b",152,18],["c",216,18],["d",152,64],["e",216,64]].map(([v,x,y]) => <g key={v} transform={"translate("+x+" "+y+")"}><circle r="14" className={v==="x"?"specdec-tree-root":"specdec-tree-node"}/><text dy="5">{v}</text></g>)}</svg><p>5 个不同候选节点，共享 a，扩大备选覆盖。</p></div>
    </div>
    <p>树形验证使用路径可见性约束共享前缀，不能让不同分支互相读取状态。更多节点可能提高接受长度，也可能增加实际验证工作；并行块草稿本身不等于树形验证。</p>
  </section>;
}

function CostDemo() {
  const [k,setK] = useState(3);
  const [alpha,setAlpha] = useState(.8);
  const [extra,setExtra] = useState(.15);
  const [draftCost,setDraftCost] = useState(.1);
  const cost = estimateRound(k,alpha,extra,draftCost);
  const barMax = Math.max(cost.expectedOutput,cost.roundTime);
  return <section className="specdec-mech-section" aria-labelledby="specdec-cost-heading">
    <p className="specdec-guide-eyebrow">04 · 收益与边界</p><h2 id="specdec-cost-heading">接受更多，就一定更快吗？</h2>
    <p>加速取决于每轮有效输出与总耗时的比值。调节草稿长度、条件接受概率和额外验证成本，比较同等期望生成进度所需的时间。</p>
    <div className="specdec-mech-cost">
      <div className="specdec-mech-sliders">
        <label htmlFor="specdec-k">草稿长度 K <output htmlFor="specdec-k">{k}</output></label>
        <input id="specdec-k" type="range" min="0" max="8" step="1" value={k} onChange={e=>setK(Number(e.target.value))}/>
        <label htmlFor="specdec-alpha">条件接受概率 α <output htmlFor="specdec-alpha">{Math.round(alpha*100)}%</output></label>
        <input id="specdec-alpha" type="range" min="0" max="1" step=".05" value={alpha} onChange={e=>setAlpha(Number(e.target.value))}/>
        <label htmlFor="specdec-draft-cost">每个草稿位置的成本 <output htmlFor="specdec-draft-cost">{draftCost.toFixed(2)}</output></label>
        <input id="specdec-draft-cost" type="range" min="0" max=".5" step=".05" value={draftCost} onChange={e=>setDraftCost(Number(e.target.value))}/>
        <label htmlFor="specdec-verify-cost">每个新增验证位置的成本 <output htmlFor="specdec-verify-cost">{extra.toFixed(2)}</output></label>
        <input id="specdec-verify-cost" type="range" min="0" max=".8" step=".05" value={extra} onChange={e=>setExtra(Number(e.target.value))}/>
        <div className="specdec-mech-presets"><button type="button" onClick={()=>setExtra(.1)}>验证成本较低</button><button type="button" onClick={()=>setExtra(.65)}>验证成本较高</button></div>
      </div>
      <div className="specdec-mech-cost-result" aria-live="polite" aria-atomic="true">
        <span>理论局部解码速率比</span><strong>{cost.speedup.toFixed(2)}×</strong><span>{cost.speedup > 1.000001 ? "此配置获得加速" : cost.speedup < .999999 ? "普通解码更有利" : "两者速率相当"}</span>
        <p>期望输出 {cost.expectedOutput.toFixed(2)} token / 轮</p>
        <div className="specdec-mech-bar-label"><span>普通解码</span><b>{cost.expectedOutput.toFixed(2)}</b></div><div className="specdec-mech-bar"><span className="specdec-mech-ar-bar" style={{width:cost.expectedOutput/barMax*100+"%"}}/></div>
        <div className="specdec-mech-bar-label"><span>推测解码</span><b>{cost.roundTime.toFixed(2)}</b></div><div className="specdec-mech-bar" aria-label="草稿、验证、其他开销">{([["draft",cost.draft],["verify",cost.verify],["other",cost.other]] as const).map(([name,value]) => <span key={name} data-cost={name} style={{width:value/barMax*100+"%"}}/>)}</div>
        <div className="specdec-mech-legend"><span data-cost="draft">草稿 {cost.draft.toFixed(2)}</span><span data-cost="verify">验证 {cost.verify.toFixed(2)}</span><span data-cost="other">其他 {cost.other.toFixed(2)}</span></div>
      </div>
    </div>
    <p className="specdec-mech-note">模型假设：普通解码单 token 耗时为 1，每个草稿位置的成本可调（默认 0.10），其他轮次成本为 0.08；阶段串行、条件接受概率恒定，忽略 EOS、排队和重叠。K=0 表示保留投机运行时的关闭草稿模式；真正 AR 基线耗时为1。</p>
    <details><summary>计算关系与适用条件</summary><p>期望输出 E[L] = 1 + α + α² + … + αᴷ；轮次耗时 T = cK + (1 + δK) + 0.08，其中 c 为每个草稿位置成本，δ 为新增验证位置成本。速率比 S = E[L] / T。α 是此前候选均被接受条件下的接受概率，不要求实际事件独立。真实验证成本与批大小、上下文、专家路由及内核布局有关，不能由此直接推算 Serving 吞吐量。</p></details>
  </section>;
}

function BatchShapeDemo() {
  const [adaptive,setAdaptive] = useState(true);
  const widths = adaptive ? [3,1,0,2] : [3,3,3,3];
  const logical = widths.reduce((sum,k)=>sum+k+1,0);
  const rectangular = widths.length*(Math.max(...widths)+1);
  return <section className="specdec-batch-demo" aria-labelledby="specdec-batch-shape">
    <h3 id="specdec-batch-shape">同一个 Serving Step：逻辑候选不等于物理执行形状</h3>
    <p>四个请求的接受概率不同。每个请求至少有一个待计算 token；自适应预算可以给不同请求分配不同数量的草稿。</p>
    <div className="specdec-mech-presets" role="group" aria-label="候选预算方式">
      <button type="button" aria-pressed={!adaptive} onClick={()=>setAdaptive(false)}>统一 K=3</button>
      <button type="button" aria-pressed={adaptive} onClick={()=>setAdaptive(true)}>逐请求 K</button>
    </div>
    <div className="specdec-batch-rows" aria-live="polite">{widths.map((k,i)=><div key={i} className="specdec-batch-row">
      <span>请求 {String.fromCharCode(65+i)}</span>
      {[0,1,2,3].map(j=><b key={j} data-kind={j===0?"anchor":j<=k?"draft":"padding"} aria-label={j===0?"待计算 token":j<=k?"候选 "+j:"可能的填充"}>{j===0?"x":j<=k?"d"+j:"—"}</b>)}
      <small>K={k}</small>
    </div>)}</div>
    <p><strong>有效逻辑行 {logical} · 矩形布局示例 {rectangular} 行</strong></p>
    <p className="specdec-mech-note">x：待计算 token；d：草稿；虚线：可能的填充。支持 ragged query 的实现可以压紧逻辑行，实际 graph bucket、kernel plan 和 KV/专家布局还会影响物理成本。这里不是特定后端实测。</p>
    <Link to={{search:"view=analysis&problem=physical-budget"}}>进一步研究：草稿与验证联合预算 ↗</Link>
  </section>;
}

function RuntimeGuide() {
  const [backend, setBackend] = useState<"gpu" | "ascend">("gpu");
  const [load, setLoad] = useState<"small" | "large">("small");
  const stages = [
    { title: "Scheduler · 调度本轮工作", text: "从运行中请求收集未计算 token 与已有草稿，按 token 预算及 KV 容量安排验证位置；动态 K 可在这里随负载变化。", href: coreSource + "vllm/v1/core/sched/scheduler.py#L1027-L1044" },
    { title: "Model Runner · 目标前向", text: "把不同请求的 token、位置与 cache 映射组织成批次，选择注意力后端与执行形状，执行 Target 并取得候选位置的 logits。", href: coreSource + "vllm/v1/worker/gpu/model_runner.py#L1865" },
    { title: "Rejection Sampler · 验证与纠正", text: "根据配置的验证规则及采样参数确定接受前缀和修正/额外 token。未接受的后缀不能成为有效输出。", href: coreSource + "vllm/v1/worker/gpu/spec_decode/rejection_sampler.py" },
    { title: "状态更新与 Speculator · 准备下一轮", text: "更新有效 token 数与请求状态，草稿模块根据已确认历史、目标特征或草稿自身状态产生下一轮候选，交回调度器；被拒绝位置不可污染有效 KV 或递推状态。", href: coreSource + "vllm/v1/worker/gpu/model_runner.py#L2422-L2468" },
  ];
  return <section className="specdec-mech-section" aria-labelledby="specdec-runtime">
    <p className="specdec-guide-eyebrow">05 · 从算法走向真实 Serving</p>
    <h2 id="specdec-runtime">vLLM 与 vLLM-Ascend 怎样运行投机解码？</h2>
    <p>在线服务不只处理一个请求。Continuous Batching 会在每轮加入、推进或移除不同请求。草稿与验证构成循环，而不是独立运行的两个模型：通常本轮目标验证之后，才为下一轮准备新的候选。vLLM Model Runner V2 将这些职责分布在调度器、执行器和采样器中，异步调度还可重叠相邻轮次的工作。</p>
    <ol className="specdec-runtime-flow">{stages.map((s,i) => <li key={s.title}><span className="specdec-guide-eyebrow">0{i+1}</span><h3>{s.title}</h3><p>{s.text}</p><a href={s.href} target="_blank" rel="noreferrer">查看源码 ↗</a></li>)}</ol>
    <div className="specdec-mech-presets" role="group" aria-label="选择推理后端">
      <button type="button" aria-pressed={backend === "gpu"} onClick={() => setBackend("gpu")}>vLLM</button>
      <button type="button" aria-pressed={backend === "ascend"} onClick={() => setBackend("ascend")}>vLLM-Ascend</button>
    </div>
    <div className="specdec-intuition" aria-live="polite">
      {backend === "gpu" ? <><h3>通用调度与 GPU 执行实现</h3><p>核心配置选择 method、草稿模型和最大草稿长度。上述源码版本中的 GPU speculator 实现在 worker/gpu/spec_decode 中，包含 MTP、EAGLE、DFlash、DSpark 等。Adaptive Verification 根据逐请求接受估计和实测形状成本决定验证预算，Dynamic SD 则可按批大小配置 K；两者不是同一个控制层。</p><a href={coreSource + "vllm/v1/worker/gpu/spec_decode/speculator.py"} target="_blank" rel="noreferrer">Speculator 接口 ↗</a></> : <><h3>复用引擎协议，适配昇腾执行</h3><p>Ascend Model Runner V2 通过 init_speculator 将上游草稿类映射为对应 NPU 实现，部分通用方法复用上游。NPU runner 组织实际 query 行和注意力元数据，并通过 rejection sampler 取得采样与拒绝计数。ACL Graph、设备长度、后端和状态布局决定实际运行成本，不能把 GPU 支持矩阵直接套到 NPU 上。</p><a href={ascendSource + "vllm_ascend/worker/v2/spec_decode/__init__.py"} target="_blank" rel="noreferrer">Ascend Speculator 映射 ↗</a>{" · "}<a href={ascendSource + "vllm_ascend/worker/v2/model_runner.py"} target="_blank" rel="noreferrer">Ascend Model Runner ↗</a></>}
    </div>
    <h3>同样的 K，为什么在线服务的收益不同？</h3>
    <div className="specdec-mech-presets" role="group" aria-label="选择服务负载">
      <button type="button" aria-pressed={load === "small"} onClick={() => setLoad("small")}>2 个请求</button>
      <button type="button" aria-pressed={load === "large"} onClick={() => setLoad("large")}>64 个请求</button>
    </div>
    <div className="specdec-intuition" aria-live="polite"><strong>普通解码：{load === "small" ? 2 : 64} 行 · K=3 验证：{load === "small" ? 8 : 256} 行</strong><p>{load === "small" ? "短批次的额外候选可能利用原本空闲的计算资源，单请求延迟收益往往更明显。" : "额外验证行可能挤占正常请求的计算、通信与显存预算。即使接受概率没变，也可能降低整机吞吐，需要减少实际验证工作或关闭投机。"}</p><p className="specdec-mech-note">示意：每请求一个待计算 token，加三枚草稿；只计逻辑 query 行，实际后端可能额外填充或裁剪。</p></div>
    <BatchShapeDemo/>
    <h3>怎样在自己的环境开启？</h3>
    <pre className="specdec-runtime-code"><code>{'vllm serve <target-model> \\\n  --speculative-config \'{"method":"mtp","num_speculative_tokens":3}\''}</code></pre>
    <p>这是支持原生 MTP 的模型配置示意，并非所有模型通用。独立草稿通常还需 model 参数；NPU 需要匹配 vLLM、vLLM-Ascend、CANN 及模型权重。先按下方官方文档确认兼容性，再对比相同模型与负载的普通解码、固定 K 和适用的动态策略，记录接受长度、ITL/TPOT、输出吞吐及显存。</p>
  </section>;
}

export default function SpecDecGuide() {
  return <article className="specdec-guide specdec-mechanism">
    <GuideOverview/>
    <StartHere/>
    <RoundDemo/>
    <DraftStructures/>
    <CostDemo/>
    <RuntimeGuide/>
    <section className="specdec-mech-section" aria-labelledby="specdec-research-heading">
      <h2 id="specdec-research-heading">从零开始，如何阅读本专题？</h2>
      <p>上面的执行过程引出四类优化问题。每类方法改变不同的计算、状态或调度环节；同一系统可能同时包含多个机制。</p>
      <div className="specdec-mech-directions">{directions.map(item=><article key={item.title}><h3>{item.title}</h3><strong>{item.question}</strong><p>{item.text}</p><p className="specdec-mech-methods">{item.methods}</p></article>)}</div>
      <div className="specdec-mech-reading"><Link to={{search:"view=analysis"}}>进入专题剖析 →</Link><Link to={{search:"view=evidence"}}>PR 与趋势 →</Link></div>
    </section>
    <footer className="specdec-mech-sources"><strong>官方文档、源码与开源项目</strong>{official.map(item=><a key={item.url} href={item.url} target="_blank" rel="noreferrer">{item.name} ↗</a>)}</footer>
  </article>;
}
