import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

function CardLink({ id, children }: { id: string; children: ReactNode }) {
  return <Link to={`?view=analysis&card=${id}`}>{children}</Link>;
}

function Comparison({ caption, columns, rows }: {
  caption: string; columns: string[]; rows: string[][];
}) {
  return <table className="slo-comparison"><caption>{caption}</caption>
    <thead><tr>{columns.map(c => <th scope="col" key={c}>{c}</th>)}</tr></thead>
    <tbody>{rows.map(([label, ...values]) => <tr key={label}><th scope="row">{label}</th>
      {values.map((v,i) => <td key={columns[i+1]}>{v}</td>)}</tr>)}</tbody>
  </table>;
}

const ablation = {
  OpenChat: [["只混批","0.53 s","0.68 s"],["只分块","1.04 s","0.17 s"],["分块并混批","0.76 s","0.14 s"]],
  arXiv: [["只混批","3.78 s","1.38 s"],["只分块","5.38 s","0.20 s"],["分块并混批","3.90 s","0.17 s"]],
};

function MixedIterations() {
  const [dataset, setDataset] = useState<keyof typeof ablation>("OpenChat");
  const [budget, setBudget] = useState(64);
  const available = budget - 8;
  const rounds = Math.ceil(240 / available);
  const chunks = Array.from({length:rounds}, (_,i) => Math.min(available, 240-i*available));
  return <>
    <h3>分几轮读完，和每轮要等多久，是两个问题</h3>
    <p>假设 8 条请求都在输出，每轮各生成 1 个 token，谁也不退出。新请求 B 有 240 个未缓存输入 token。下面只改变一轮能处理的 token 总数，假设无抢占、投机或块对齐限制。</p>
    <div className="slo-switch" role="group" aria-label="每轮 token 预算">
      {[64,256].map(value => <button key={value} aria-pressed={budget===value} onClick={()=>setBudget(value)}>{value} token / 轮</button>)}
    </div>
    <div className="slo-ledger" aria-live="polite">
      <ol>{chunks.map((chunk,i) => <li key={i}><small>第 {i+1} 轮</small><b>{chunk} 输入</b><span>+ 8 Decode</span></li>)}</ol>
      <p>每轮先留出 8 个位置，B 最多用 {available} 个。B 在第 <b>{rounds}</b> 轮算完输入，才能交付首 token。已有请求每轮都获准生成，仍要等同轮前向结束。这里仅从预算推出轮数，轮耗时要在设备上测。</p>
    </div>
    <p>同轮执行也有层次。早期 vLLM 把两段 token 拼成扁平输入，注意力分别读取 Prefill 和 Decode 的元数据；POD-Attention 更进一步，让两段注意力在同一 GPU 多处理器上同时执行；QoServe 则按现有请求的时间余量改变下一轮的块长。三者分别改变执行布局、内核并发和每轮工作量。</p>
    <div className="slo-switch" role="group" aria-label="选择消融实验数据集">
      {(["OpenChat","arXiv"] as const).map(name => <button key={name} aria-pressed={dataset===name} onClick={()=>setDataset(name)}>{name==="arXiv"?"arXiv 摘要":"OpenChat 对话"}</button>)}
    </div>
    <div aria-live="polite">
      <Comparison caption={`Sarathi-Serve 表 4 · ${dataset} · 作者实测`} columns={["执行方式","P50 首 token","P99 相邻间隔"]} rows={ablation[dataset]}/>
      <p>{dataset==="OpenChat" ? "对话负载中，在只混批的基础上再分块，P99 间隔从 680 降到 140 ms，但 P50 首 token 从 530 增到 760 ms。若对照改成只分块，混批又使两个分位数同时下降。" : "论文摘要负载中，相同改动让 P99 间隔从 1.38 降到 0.17 s，P50 首 token 则从 3.78 增到 3.90 s。保留只分块这组对照，才能看见混批本身省下的等待。"}</p>
    </div>
    <p>两组均为 Yi-34B、2 张 A100、128 个请求、预算 1024。对每条请求只产生一次 TTFT，但一个长回答贡献许多间隔。要计算“一条回答同时满足两项时限”的比例，还需每条请求的原始时间戳。图 14 另测分块本身的成本，512-token 块下 Prefill 最多额外耗时约 25%。</p>
    <p>回到服务现场，先在固定输入和到达时间下只改块预算，分别记录老请求的最长间隔与新请求的首 token。若短请求主要等在另一个长 Prefill 后面，还要检查能同时推进几个部分提示。vLLM V0 曾提供这个选项，V1 的预算路径已经变化。</p>
    <nav><CardLink id="sarathi-serve">表 4 与图 14</CardLink><CardLink id="pr-3884">同批如何执行</CardLink><CardLink id="pod-attention">两段注意力如何重叠</CardLink><CardLink id="pr-10235">V0 与 V1 的差别</CardLink></nav>
  </>;
}

function LongPrefill() {
  return <>
    <h3>先算这次真正新增了多少注意力工作</h3>
    <p>设能复用的前缀为 P 个 token，新后缀为 U 个。对标准因果全注意力，每层每个查询头在逻辑上要看 U×P + U×(U+1)/2 对位置。前缀复用省下旧前缀的前向，但新后缀仍要读取旧 KV。滑动窗口、稀疏注意力和实际分块会改变工作量或访存方式。</p>
    <Comparison caption="同为 4096-token 输入 · 教学计数" columns={["缓存状态","新查询数","可见的位置对"]} rows={[
      ["冷缓存","4096","8,390,656"],["前 3072 个 token 命中","1024","3,670,528"]]}/>
    <p>第二行只有四分之一的查询需要计算，注意力位置对仍有第一行的约 44%。这两个比例都不能直接当作 TTFT 比例。投影和 MLP 的输入行数、片上分块导致的实际读写、专家是否常驻，都会影响整步时间。</p>
    <p>全模型常驻时，可先对齐未缓存输入量，分开计时注意力、投影、MLP 和层间通信。若专家驻主存，再记录权重到达与计算起点：已与前层重叠的 H2D 传输不应重复加到 TTFT。在本地 MoE 论文的 20K 单层微基准中，SmallEP 比普通 EP 进一步降低约 18% 层延迟；服务请求是否赶上 30 秒预算则看图 14。</p>
    <nav><CardLink id="flashattention">注意力前向 · 表 18</CardLink><CardLink id="local-moe">权重流式加载 · 图 3、14</CardLink><CardLink id="loongserve">长输入分给几张卡</CardLink><CardLink id="sglang-radix">前缀怎样复用</CardLink></nav>
  </>;
}

function GraphPadding() {
  return <>
    <h3>用无填充的一组检验慢卡解释</h3>
    <Comparison caption="Ascend #20242 · 同一配置切换填充掩码 · 作者实测" columns={["并发","填充 / 执行行","关闭时 TPOT","开启时 TPOT"]} rows={[
      ["1","8 / 16","92.5 ms","83.9 ms"],["9","8 / 80","108.5 ms","106.1 ms"],["16","0 / 128","113.1 ms","113.3 ms"]]}/>
    <p>并发 1 和 9 都补了 8 行，但用户收益分别是 8.6 和 2.4 ms。并发 16 时一个占位行都没有，TPOT 也近乎不变。比较应在同一行横向做；纵向改变并发还改变了真实工作量。实验使用截短 Kimi-K3、单节点 A3、TP16/EP16，草稿接受率接近零。</p>
    <p>并发 9 时，最慢卡专家矩阵乘从 491 降至 353 µs，合并区间从 201 降至 118 µs；从分派开始到合并结束的层跨度约从 654 降至 583 µs。这些是不同区间的汇总统计，不能把各自下降的数相加。若热点主要来自真实输入本身，屏蔽占位行后热点仍会保留。</p>
    <p>要判断尾延迟，用请求 ID 对齐超时的那一轮、各卡收到的真实/填充行数、最后一张卡到达合并点的时间。无填充轮作负对照；还要检查真实 token 的路由与输出是否一致。</p>
    <nav><CardLink id="pr-20242">A3 配置、profile 和正确性范围</CardLink><CardLink id="pr-48979">CUDA 的另一条实现路径</CardLink><CardLink id="craft">屏蔽后仍有热点 · CRAFT 图 8</CardLink><CardLink id="polygraph">固定网格的零填充对照 · PolyGraph</CardLink></nav>
  </>;
}

function ContextMix() {
  return <>
    <h3>总 KV 相同，最长的一条仍可能拖住整批</h3>
    <Comparison caption="四条请求各生成一 token · 教学负载" columns={["四条上下文长度","合计","最长"]} rows={[
      ["1024、1024、1024、1024","4096","1024"],["256、256、256、3328","4096","3328"]]}/>
    <p>如果执行器给每条序列一个同等大小的工作单元，第二批前三个单元会先结束。长 KV 若能被多个线程块并行读取，再归并部分 softmax 结果，这个拖尾就可能缩短。若本来已受整卡带宽限制，增加分片也可能只增加归并和临时读写。</p>
    <p>JITServe 改变批成员，可能引入组批等待；FlashInfer 改变既定批次内的分工。比较两者时，先用上表这种等总量对照测内核步时，再让相同请求按原到达时间进入服务，同时计入入批等待和整答截止时间。FlashInfer 图 8 的均匀组为 512–1024，其平均长度与固定 1024 组不同。</p>
    <nav><CardLink id="jitserve">按长度组批 · 图 8</CardLink><CardLink id="flashinfer">内核内拆分 KV · 图 8</CardLink></nav>
  </>;
}

function DecodeBytes() {
  return <>
    <h3>把一个 Decode 步的两笔读取分开算</h3>
    <p>在标准全注意力中，所有活跃请求的逻辑历史 KV 字节数约为 2 × 层数 × KV 头数 × 头维 × 每元素字节数 × 各请求上下文长度之和。系数 2 代表 K 和 V。这个估算描述完整模型的有效数据；设备分片、缓存复用、量化元数据、内核重复读都会改变实测带宽。</p>
    <p>例：32 层、8 个 KV 头、头维 128、BF16，一个历史 token 对应 128 KiB KV。单条 4096-token 上下文是 512 MiB，16 条是 8 GiB。权重则能在批内共享。于是增加批宽可摊薄每个 token 的权重成本，同时也增加本轮读取的 KV 总量。</p>
    <Comparison caption="从实际瓶颈选择对照" columns={["改变什么","保持什么一致","要读的结果"]} rows={[
      ["权重位宽","固定 KV 格式、批宽、输出长度","步时、完整回答质量"],["KV 位宽","固定权重与批宽，再另测最大批宽","解量化耗时、ITL、容量"],["KV 头数","比较对应训练好的模型","任务质量、每样本耗时"]]}/>
    <nav><CardLink id="squeezellm">权重 · 128-token 生成</CardLink><CardLink id="gqa">KV 头数 · T5 对照</CardLink><CardLink id="kivi">KV 精度 · 同显存对照</CardLink></nav>
  </>;
}

function KvRecovery() {
  return <>
    <h3>同一份 KV，在请求前和请求中丢失，影响不同</h3>
    <Comparison caption="先定位丢失发生在什么时候" columns={["现场","额外工作","影响哪段时限"]} rows={[
      ["新请求的前缀已回收","重新跑未命中的 Prefill","TTFT"],["正在生成的请求被抢占","重新调度，再重算或换入 KV","下一次 ITL、整答"],["仍有完整公共前缀","只算新后缀，读取已有 KV","TTFT 可能缩短"]]}/>
    <p>例如一个 4096-token 前缀被十次引用，块表共享能省物理容量，命中还能省前缀计算。但让已结束请求的 KV 留在设备上，也占掉后来请求可能要用的块。缓存命中率升高与活跃请求变少完全可以同时发生。</p>
    <p>记录相同请求顺序下每次命中的 token 数、空闲块、抢占时点、恢复字节和恢复步数。若 GPU 一直满载，自身 TTFT 的改善还可能以其他请求更长排队为代价，要同时看请求级达标率。</p>
    <nav><CardLink id="pagedattention">块大小与恢复 · 图 19</CardLink><CardLink id="sglang-radix">公共前缀的命中消融 · 图 8</CardLink></nav>
  </>;
}

function DistributedStep() {
  return <>
    <h3>把同一次传输的“持续时间”和“多等的时间”分开</h3>
    <p>在同一时钟域内，假设一份数据在第 4 ms 就绪，传输至第 10 ms；消费者还要独立计算到第 8 ms。忽略资源争用时，暴露在这条依赖链上的等待是 2 ms。若没有这段可并行计算，6 ms 传输就可能全部落在关键路径上。</p>
    <Comparison caption="四类依赖要分别打时间戳" columns={["依赖","下游在等什么","对照"]} rows={[
      ["层内 TP","各卡分片的归约结果","固定批宽与拓扑，再改 TP"],["上下文并行","不同卡的历史 KV 注意力结果","对比容量、归并耗时和输出"],["P/D 交接","对应 KV 块可供 Decode 读取","同机与跨机，记录交接和排队"],["跨小批重叠","相邻计算与通信都完成","未切批、只切批、切批并重叠"]]}/>
    <p>NanoFlow 图 9 的“只切批”损失 13.2%，说明拆分并非免费的。DistServe 图 10 的传输占比则按所有请求的各段累计时间统计。若要判断单个用户的长停顿，应看该请求的传输分位数与消费者的空闲段。</p>
    <nav><CardLink id="pr-24864">DCP 分片怎样归并</CardLink><CardLink id="distserve">P/D 放置 · 图 10</CardLink><CardLink id="nanoflow">小批重叠消融 · 图 9</CardLink></nav>
  </>;
}

function HostDispatch() {
  return <>
    <h3>在时间线上先找 GPU 空档的两端</h3>
    <Comparison caption="按空档的位置选择验证方法" columns={["空档位置","候选原因","最直接的检查"]} rows={[
      ["上一轮结束到下一轮启动","主机在等结果、更新调度或准备输入","固定图模式，对比同步和异步调度"],["同一轮相邻设备核之间","CPU 逐核启动速度不足","同一形状比较 eager 与预热后的重放"],["核本身占满整轮","计算、访存或通信主导","减少下发后实测整步与核时长"]]}/>
    <p>异步调度让下一轮提前准备，但刚到的新请求可能赶不上这轮。#19970 的初版就报告了 TPOT 与 TTFT 方向不同。图重放还要支付输入更新和可能的填充代价。先检查 GPU 的实际空闲是否消失，再检查客户端整答是否更早完成。</p>
    <nav><CardLink id="deepspeed-inference">轮内下发与图重放 · SC 2022</CardLink><CardLink id="pr-19970">初版 AsyncScheduler</CardLink><CardLink id="nanoflow">轮间组批与计算重叠 · §4.2.1</CardLink><CardLink id="blink">主机干扰对照 · Blink</CardLink></nav>
  </>;
}

const exhibits: Record<string, () => ReactNode> = {
  "long-prefill": LongPrefill, "mixed-iterations": MixedIterations, "graph-padding": GraphPadding,
  "context-mix": ContextMix, "decode-bytes": DecodeBytes, "kv-recovery": KvRecovery,
  "distributed-step": DistributedStep, "host-dispatch": HostDispatch,
};

export default function SloProblemEvidence({ id }: { id: string }) {
  const Exhibit = exhibits[id];
  return Exhibit && <section className="slo-study" aria-label="机制与对照"><Exhibit /></section>;
}
