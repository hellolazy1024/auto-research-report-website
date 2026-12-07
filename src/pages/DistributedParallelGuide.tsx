import { useState } from "react";
import { Link } from "react-router-dom";
import { CONTEXT_DOC_URL, PARALLEL_DOC_URL, DISTRIBUTED_PARALLEL_PATH as path } from "./distributed-parallel";

const sections = [
  ["split", "01 · 先看切分对象"], ["topology", "02 · 再看设备之间"],
  ["timeline", "03 · 多卡为何未必更快"], ["context", "04 · 长上下文的边界"],
] as const;

export function illustrativeStep(compute: number, devices: number, communication: number, overlap: number) {
  const local = compute / devices;
  const hidden = Math.min(local, communication) * overlap;
  return { local, hidden, total: local + communication - hidden };
}

function ExpertParallelExample() {
  const [distribution, setDistribution] = useState("balanced");
  const counts = distribution === "balanced" ? [4, 4] : [6, 2];
  const duration = Math.max(...counts);
  return <figure className="parallel-ep-example">
    <h3>EP · 把 token 送到对应专家</h3>
    <p>专家权重分布在不同设备上。路由器为 token 选择专家，设备交换 token，专家计算后再将结果送回原位置；多专家路由还需按权重合并结果。</p>
    <label className="parallel-ep-control">教学路由分布
      <select value={distribution} onChange={event => setDistribution(event.target.value)}>
        <option value="balanced">均衡 · 两个专家各接收 4 token</option>
        <option value="hotspot">热点 · 专家 A 接收 6，专家 B 接收 2</option>
      </select>
    </label>
    <div className="parallel-ep-flow" role="img" aria-label={`专家并行教学图：8个token经过路由分派到两张卡，卡A上的专家A处理${counts[0]}个，卡B上的专家B处理${counts[1]}个，然后结果返回原token位置。本例每个token只选一个专家。`}>
      <div className="parallel-flow-step"><strong>① 路由与分派</strong><span>8 个 token · 每个只选 1 个专家</span><small>根据目的设备发送 token</small></div>
      <b className="parallel-flow-arrow" aria-hidden="true">↓ dispatch</b>
      <strong className="parallel-expert-stage">② 专家计算</strong>
      <div className="parallel-expert-ranks">{counts.map((count, index) => <div key={index}>
        <strong>卡 {index === 0 ? "A" : "B"} · 专家 {index === 0 ? "A" : "B"}</strong>
        <span>{count} 个 token → 专家计算</span>
      </div>)}</div>
      <b className="parallel-flow-arrow" aria-hidden="true">↓ combine</b>
      <div className="parallel-flow-step"><strong>③ 返回与还原</strong><span>恢复 token 原位置，进入后续计算</span><small>需要的专家结果齐备后才能继续</small></div>
    </div>
    <p className="parallel-expert-scale">共同刻度：0–6 个时间单位；条带之外的空白不计入本组耗时。</p>
    <div className="parallel-expert-timing" role="img" aria-label={`忽略通信的专家计算时间线：卡A计算${counts[0]}单位并等待${duration-counts[0]}单位；卡B计算${counts[1]}单位并等待${duration-counts[1]}单位；整组在${duration}单位后齐备。`}>
      {counts.map((count, index) => <div className="parallel-expert-time-row" key={index}>
        <strong>卡 {index === 0 ? "A" : "B"}</strong>
        <div className="parallel-expert-time-track"><span className="parallel-compute" style={{ flex: count }}>计算 {count}</span>{duration > count && <span className="parallel-expert-wait" style={{ flex: duration-count }}>等待 {duration-count}</span>}{duration < 6 && <i style={{ flex: 6-duration }} />}</div>
      </div>)}
    </div>
    <p className="parallel-ep-result" aria-live="polite">本例专家结果在 {duration} 个时间单位后齐备；卡 B 等待 {duration - counts[1]} 个单位。</p>
    <figcaption>原创教学假设：8 token、2 卡、每卡 1 专家、top-1 路由；每个 token 计算固定为 1 单位，两卡同时开始，忽略通信与启动开销。实际专家批处理并非线性耗时，多专家选择、共享专家和不同算子也会改变工作量。此图不能预测 EP 的实测加速比。</figcaption>
  </figure>;
}

function Timeline() {
  const [phase, setPhase] = useState("prefill");
  const [network, setNetwork] = useState("fast");
  const [overlap, setOverlap] = useState(0);
  const compute = phase === "prefill" ? 16 : 4;
  const communication = network === "fast" ? 1 : 6;
  const { local, hidden, total } = illustrativeStep(compute, 2, communication, overlap / 100);
  const scale = Math.max(compute, total);
  return <section className="parallel-experiment" aria-labelledby="parallel-timeline">
    <h2 id="parallel-timeline" tabIndex={-1}>03 · 多卡为何未必更快</h2>
    <p>只看一段可均分的计算与一次必要通信。改变假设，观察缩短的计算是否被等待抵消。</p>
    <div className="parallel-controls">
      <label>教学计算场景<select value={phase} onChange={event => setPhase(event.target.value)}><option value="prefill">Prefill 式大块计算 · 16 ms</option><option value="decode">Decode 式小步计算 · 4 ms</option></select></label>
      <label>教学通信开销<select value={network} onChange={event => setNetwork(event.target.value)}><option value="fast">低开销链路 · 1 ms</option><option value="slow">高开销链路 · 6 ms</option></select></label>
      <label>假设可重叠比例 · {overlap}%<input aria-label="假设可重叠比例" type="range" min="0" max="100" step="25" value={overlap} onChange={event => setOverlap(Number(event.target.value))} /></label>
    </div>
    <div className="parallel-time-legend"><span className="parallel-compute">计算</span><span className="parallel-comm">通信</span><span>横轴：同一时间比例；条带相交表示重叠</span></div>
    <div className="parallel-time-row"><span>单卡基线</span><div className="parallel-track" aria-hidden="true"><i className="parallel-compute" style={{ width: `${compute / scale * 100}%` }} /></div><strong>{compute.toFixed(1)} ms</strong></div>
    <div className="parallel-time-row"><span>两卡协作</span><div className="parallel-track parallel-track-double" aria-hidden="true"><i className="parallel-compute" style={{ width: `${local / scale * 100}%` }} /><i className="parallel-comm" style={{ left: `${(local - hidden) / scale * 100}%`, width: `${communication / scale * 100}%` }} /></div><strong>{total.toFixed(1)} ms</strong></div>
    <p className="parallel-result" role="status">教学段耗时 {total.toFixed(1)} ms · 相对单卡 {total < compute ? "加快" : total > compute ? "变慢" : "相同"} · 比值 {(compute / total).toFixed(2)}×</p>
    <details><summary>展开假设与计算边界</summary><p>所有数字均为虚构，单位 ms。假设模型能放入单卡，计算理想均分为 C/2；两卡通信耗时 K；最多隐藏 r × min(C/2, K)，因此 T = C/2 + K − r × min(C/2, K)。未计入排队、启动、内存带宽竞争、尾部依赖及其他模型层。Prefill/Decode 标签只表示计算粒度直觉，并非实际模型的测量值。</p><p>r 是人为假设，不是任意可调的生产参数。实际重叠需要块级数据就绪、通信协议匹配和足够执行资源；下一步若依赖全部通信结果，就不能按此公式隐藏整段等待。图示既不预测 TP=2 的性能，也不推荐部署配置。</p></details>
    <Link to={`${path}?view=analysis&problem=p2`}>深入：通信压缩与细粒度重叠的证据</Link>
  </section>;
}

export default function DistributedParallelGuide() {
  return <article className="parallel-guide">
    <div className="parallel-intro"><p className="parallel-kicker">ONE MODEL · MULTIPLE DEVICES</p><h2>一份模型，为什么需要多张卡协作？</h2><p>一张卡装不下模型，或者一次执行太慢时，可以尝试把计算和需要保存的数据分到多张卡。接下来要弄清楚：谁计算哪一部分、谁保存已经处理过的内容、下一步又需要从哪里取数据？设备增加，数据交换与等待也随之出现。</p><p className="parallel-scope">首期聚焦大模型推理的跨卡、跨节点执行。从一条请求的处理过程开始，再看五种并行方式各自划分什么、如何协作。</p></div>
    <nav className="parallel-guide-nav" aria-label="导引章节">{sections.map(([id, label]) => <button key={id} type="button" onClick={() => { const target = document.getElementById(`parallel-${id}`); target?.focus({ preventScroll: true }); target?.scrollIntoView({ block: "start", behavior: window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" }); }}>{label}</button>)}</nav>

    <section aria-labelledby="parallel-split"><h2 id="parallel-split" tabIndex={-1}>01 · 先看切分对象</h2>
      <div className="parallel-request-basics">
        <h3>先跟着一条请求，看计算和数据从哪里来</h3>
        <p>一次提问连同待处理的输入构成一条请求。输入先被切成 token（文本片段，不一定是一个字或一个词）。假设这条请求的输入共有 8 个 token，模型只有四层；每层接收上一层的中间计算结果，继续加工。这样的中间结果称为<strong>激活</strong>，图中的 L1–L4 就是依次执行的四层。</p>
        <p>首次处理输入的阶段叫 <strong>Prefill</strong>：这 8 个 token 在各层完成计算，为开始生成做准备。随后 <strong>Decode</strong> 逐步续写；在这里不使用推测解码的例子中，每条请求每步处理一个新 token，但仍需要利用前面已经处理过的内容。</p>
        <p>在每层的注意力计算中，当前位置产生一个<strong>查询 Q</strong>，用于与允许访问的位置的<strong>键 K</strong>计算相关程度，再据此汇总这些位置的<strong>值 V</strong>。K 和 V 是模型算出的向量，不是原始文字；把已经处理过的位置在各层的 K/V 保存下来，就是 <strong>KV Cache</strong>。后续查询可以复用这些状态，减少重复计算。</p>
        <p>本页教学图假设每张卡由一个执行进程驱动。进程在某个通信组中的编号叫 <strong>rank</strong>；在这个例子中，一个 rank 对应一张参与协作的卡。真实部署中的分组和编号以实际配置为准。</p>
      </div>
      <p>下面沿用这份四层模型，看 TP、PP、CP 三种切法，再看 DP 如何分配请求、EP 如何分配专家工作。图中每个格子代表工作或状态的归属，不代表真实张量形状与耗时。</p>
      <div className="parallel-split-grid">
        <figure><h3>TP · 同层张量切分</h3><div className="parallel-matrix" role="img" aria-label="张量并行示意：四层各分为A卡和B卡两片，每层可能需要合并分片结果">{[1,2,3,4].map(layer => <div key={layer}><span>L{layer} · A 片</span><span>L{layer} · B 片</span></div>)}</div><figcaption>每张卡参与每一层。减少单卡权重和计算量，同时引入层内集合通信；具体通信由切分维度决定。</figcaption></figure>
        <figure><h3>PP · 按模型层切分</h3><div className="parallel-pipeline" role="img" aria-label="流水线并行示意：A卡处理第1至2层，再把激活传给处理第3至4层的B卡；每个微批都沿此路径通过两阶段"><span>A 卡 · L1 → L2</span><b>↓ 激活：前两层的计算结果</b><span>B 卡 · L3 → L4</span></div><figcaption>每张卡持有部分层。调度器一次安排的一组请求工作称为批次；为了让阶段交错执行，可以把这一批工作拆成更小的组，称为微批。一个微批可以包含一条或多条请求本轮要处理的 token。每个微批依次经过两张卡，不同微批可同时处在不同阶段。</figcaption></figure>
        <figure><h3>CP · 按上下文切分</h3><div className="parallel-context" role="img" aria-label="上下文并行示意：Prefill的8个输入token分为两片，A卡保存token1至4的KV，B卡保存token5至8的KV；B卡计算第8个位置的查询Q，需要两片信息，通过跨卡交换数据并合并注意力结果完成计算"><span>A 卡 · token 1–4 的 K/V</span><span>B 卡 · token 5–8 的 K/V</span><b>B 卡计算第 8 个位置的 Q → 两片 K/V<br />跨卡交换 → 合并注意力结果</b></div><figcaption>以 Prefill 中第 8 个位置的注意力计算为例：它可以利用第 1–8 个位置的信息，只看 B 卡上的一片还不够。实现可以传送所需 K/V，也可以交换查询与局部计算结果，再合成完整注意力结果；两条路径的通信内容不同。其他位置只使用自身及更早的位置，这一限制称为因果遮罩。输出还需对应回原 token 位置。CP 可按 token 位置分担查询计算或 K/V 保存，具体布局由实现决定。</figcaption></figure>
      </div>
      <div className="parallel-cooperation-grid">
        <figure className="parallel-dp-example"><h3>DP · 把请求分给模型副本</h3><p>用相同权重建立多个副本，不同副本处理不同请求。在这个最小示例中，每张卡都能容纳完整模型；副本之间无需为这两个独立请求合并逐层激活。</p>
          <div className="parallel-dp-flow" role="img" aria-label="数据并行教学图：请求甲发给卡A的完整模型副本，请求乙发给卡B的相同模型副本；两张卡各自生成答案，分别返回对应请求。每个副本包含第1至4层。">
            <div className="parallel-flow-step"><strong>独立请求分配</strong><span>请求甲、请求乙</span></div>
            <b className="parallel-flow-arrow" aria-hidden="true">↓ 分到不同副本</b>
            <div className="parallel-replica-lanes">{["甲", "乙"].map((request, index) => <div key={request}>
              <strong>请求{request}</strong><span aria-hidden="true">↓</span><div><b>卡 {index === 0 ? "A" : "B"}</b><span>完整模型副本</span><small>L1 → L2 → L3 → L4</small></div><span aria-hidden="true">↓</span><strong>答案{request}</strong>
            </div>)}</div>
          </div>
          <figcaption>DP 增加可同时处理请求的副本数，不会仅凭复制模型就降低单请求的模型容量需求或执行时间。请求分布、缓存与排队会影响总吞吐；每个副本内部仍可组合 TP、PP 或 CP。</figcaption>
          <p><Link to="/topics/distributed-inference-control-plane">跨实例路由、KV 驻留与实例池管理</Link>由控制面专题展开，这里只说明 DP 的执行单位。</p>
        </figure>
        <ExpertParallelExample />
      </div>
      <div className="parallel-ep-boundary"><h3>专家热点：先分清在哪一段等待</h3><dl>
        <div><dt>计算不均</dt><dd>选中某个专家的 token 更多，持有该专家的 rank 可能更晚完成。等待它的设备即使算力空闲，也不能提前使用缺失结果；相同专家数不等于相同负载。</dd></div>
        <div><dt>数据交换</dt><dd>分派和返回需要跨设备交换 token，通常涉及 All-to-All 或专门通信路径。消息大小、目的分布和链路拥塞都会影响传输，不能从 token 数直接推断通信耗时。</dd></div>
        <div><dt>结果依赖与同步</dt><dd>局部计算完成不等于下游所需结果已齐备。通信与计算可按条件重叠，但必须保持路由、合并与跨 rank 协议一致；测量时要区分计算、传输和依赖等待。</dd></div>
      </dl><p>本专题解释专家工作如何映射到设备，以及热点怎样影响并行组推进。具体专家重排、复制与 EPLB 策略关联 <a href="https://github.com/intellistream/auto-research-report-website/issues/96" target="_blank" rel="noreferrer">MoE 专题 #96</a> / <a href="https://github.com/intellistream/auto-research-report-website/issues/120" target="_blank" rel="noreferrer">#120</a>；是否值得搬运专家，还需把权重迁移和同步成本计入。<Link to={`${path}?view=analysis&problem=p5`}>深入：专家热点与跨 rank 等待</Link>。</p></div>
      <p><strong>先看切分对象，再看名称。</strong>名称相近的并行方式，切分的数据和需要的通信也可能不同。具体实现的术语辨析放在第四节末尾的进阶说明中。</p>
    </section>

    <section aria-labelledby="parallel-topology"><h2 id="parallel-topology" tabIndex={-1}>02 · 再看设备之间</h2><p>下图是两节点、每节点两卡的候选 TP=2、PP=2 布局。层内频繁交换优先放在低开销链路上，阶段之间传激活。它只说明映射思路，不证明该布局最优。</p>
      <figure className="parallel-topology"><div className="parallel-nodes" role="img" aria-label="两节点拓扑：节点1的卡0和卡1组成第一流水阶段的TP组；节点2的卡2和卡3组成第二阶段TP组；阶段之间通过节点间链路传激活">
        <div><h3>节点 1 · PP 阶段 0</h3><div className="parallel-device-row"><span>卡 0</span><b>↔ TP</b><span>卡 1</span></div><p>层 1–2 · 节点内链路</p></div><b className="parallel-node-link">激活 →<small>节点间链路</small></b><div><h3>节点 2 · PP 阶段 1</h3><div className="parallel-device-row"><span>卡 2</span><b>↔ TP</b><span>卡 3</span></div><p>层 3–4 · 节点内链路</p></div>
      </div><figcaption>真实机器还需核对 PCIe/NVLink、网卡亲和性、交换机与拥塞；Ascend 的 HCCS/HCCL 路径须单独验证，不能沿用 NCCL 测量。</figcaption></figure>
      <div className="parallel-collectives"><h3>交换的不只是字节，还有依赖</h3><dl><div><dt>AllReduce</dt><dd>各卡局部结果按求和等运算规约，每卡获得完整规约结果。</dd></div><div><dt>AllGather</dt><dd>把各卡已有分片拼接，让每卡获得完整张量。</dd></div><div><dt>ReduceScatter</dt><dd>规约之后分片，每卡仅保留结果的一部分。</dd></div></dl><p>粗略看，一次传输耗时由启动延迟与“字节数 / 有效带宽”共同决定；集合算法还涉及多轮交换与拓扑。接口带宽不能直接代替应用观测的有效带宽。</p></div>
      <p>vLLM 文档将节点内 TP、节点间 PP 作为部署起点，并讨论无 NVLink 等例外。<a href={PARALLEL_DOC_URL} target="_blank" rel="noreferrer">查看固定提交的官方说明</a> · <Link to={`${path}?view=analysis&problem=p1`}>进入布局与拓扑问题</Link></p>
    </section>

    <Timeline />

    <section aria-labelledby="parallel-pp"><h2 id="parallel-pp">PP 还要跨过慢阶段</h2><p>沿用前面的四层模型：阶段 0 在第一张卡执行 L1–L2，阶段 1 在第二张卡执行 L3–L4。时间线中的 A、B、C 是同一轮批次拆出的三个微批，各自包含一组请求本轮要处理的 token。假设三组输入均已就绪、组间没有前后生成依赖；字母表示微批，不是卡的编号。</p><p>每阶段处理一个微批都耗时 1 个单位，并忽略传输。第 2 个时间单位里，阶段 0 处理 B，阶段 1 同时处理 A；最后一个微批 C 在第 4 个单位完成。微批较少时，启动填满流水线和末尾排空占用的比例较大；若阶段耗时不同，稳态吞吐还会受较慢阶段限制。</p><figure className="parallel-pp-figure"><div role="img" aria-label="两阶段三微批流水时间线：A、B、C代表同一轮批次拆出的三组请求工作；阶段0依次运行A、B、C后空闲，阶段1先空闲再运行A、B、C，四个时间单位后完成"><div className="parallel-pp-row"><strong>阶段 0</strong><span>A</span><span>B</span><span>C</span><i>空闲</i></div><div className="parallel-pp-row"><strong>阶段 1</strong><i>空闲</i><span>A</span><span>B</span><span>C</span></div></div><figcaption>教学离散时间线，横向从左至右，每列 1 个时间单位。同一个字母在两行表示同一微批依次通过两阶段；第一行末尾与第二行开头的空闲分别对应排空和填充。</figcaption></figure><p>现实中层数相同，阶段耗时也可能不同。Prefill 大块计算、Decode 读取已保存的 K/V，以及首尾层开销都会改变平衡。请求数与微批配置还会改变等待；不能通过无限增加微批保证延迟收益。<Link to={`${path}?view=analysis&problem=p3`}>阅读 PP 在线推理研究</Link>。</p></section>

    <section aria-labelledby="parallel-context"><h2 id="parallel-context" tabIndex={-1}>04 · 长上下文的边界</h2><p>把前面的 8-token 输入换成一篇长文，Prefill 需要计算的查询和保存的 K/V 都会增多。到 Decode 时，每条请求这一轮的新查询虽少，却仍可能需要访问整段历史的 K/V。PCP（Prefill 上下文并行）侧重分担输入阶段的查询计算；DCP（Decode 上下文并行）侧重分散生成阶段的 K/V 保存及相关注意力计算。两者都要处理“本轮查询所需的数据在别的卡上”的依赖，具体交换查询、K/V 还是局部结果，要看后端。</p>
      <div className="parallel-edge"><h3>一个小请求，暴露大并行度的边界</h3><p>假设一条短请求本轮只有 3 个输入 token 需要做注意力计算，对应 3 个有效查询；把它们分给 4 个执行进程，每个进程驱动一张卡，在通信组中编号为 rank 0–3。分配可以是 1、1、1、0，因此最后一张卡没有本地查询要算。</p><p>但如果它仍保存其他查询需要的 K/V，或参与本轮 K/V 更新与交换，就仍需完成相应协作。为统一存储形状而补出的占位行称为 padding，它不代表真实查询；是否调用本地注意力算子，要依据有效查询数判断。把各片结果还原时，还要保持原 token 顺序，以及每个位置允许访问的范围一致。</p><p>这是说明空分片依赖的教学例子，不是 #23597 的完整实现。<Link to={`${path}?view=analysis&problem=p4`}>逐项核对 ShardQ、PCP 尾块与空查询修复</Link>。</p></div>
      <details className="parallel-advanced"><summary>进阶：相近的并行名称，具体实现有什么区别？</summary>
        <p>第一节的 CP 图说明按 token 位置分担注意力计算或 K/V 保存。Megatron 训练论文中的 sequence parallel（SP）则把 LayerNorm、Dropout 等非 TP 区域的激活沿序列维切分；这里的 LayerNorm、Dropout 分别指层归一化和训练时的随机失活。LoongServe 的 ESP 面向服务中的注意力序列分片，并可调整参与执行的设备数。它们切分的对象和处理的阶段不同，不能仅凭缩写判断通信和 K/V 布局。</p>
        <p>在所核读的 vLLM 文档里，DCP 使用已有 TP 组内设备进一步切分 K/V，不额外乘一组卡；PCP 的设备组织则依实现而定。LoongServe 的 ESP 或 Ascend 的 PCP 分派需要按各自实现理解。<a href={CONTEXT_DOC_URL} target="_blank" rel="noreferrer">查看固定提交的 PCP/DCP 定义与限制</a>。</p>
      </details>
    </section>

    <section className="parallel-reading"><h2>带着同一组条件比较结果</h2><p>记录模型与精度、硬件互连、DP/TP/PP/EP/CP 组合、输入输出长度、批量/并发和基线；MoE 还需记录专家路由分布。分别比较 TTFT、每 token 延迟与吞吐，并观察峰值显存及各 rank 的计算、通信和等待。来源中的“最高加速”只对应其试验范围；本专题没有执行 GPU/NPU 复验。</p><nav aria-label="相邻专题"><Link to="/topics/inference-diagnosis">推理优化定位</Link><Link to="/topics/distributed-inference-control-plane">分布式推理控制面</Link><Link to="/topics/aclgraph?view=analysis&problem=p4">ACL Graph：图执行与多卡一致性</Link><a href="https://github.com/intellistream/auto-research-report-website/issues/99" target="_blank" rel="noreferrer">#99 流水线执行重排</a></nav><p>单卡算子、请求调度、KV 复用/量化、具体 MoE EPLB 策略与 SLO 专项优化由相邻专题主讲。本页在执行内部分片、专家热点与通信处与它们衔接。</p><Link className="parallel-next" to={`${path}?view=analysis`}>进入专题剖析 →</Link></section>
  </article>;
}
