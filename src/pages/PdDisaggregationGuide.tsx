import { useState } from "react";
import { Link } from "react-router-dom";
import "./pd-disaggregation.css";

const analysis = "/topics/pd-disaggregation?view=analysis";
const interference = [
  { label: "共置 · 整段 Prefill", batches: [
    { label: "B · 整段 Prefill", span: 4, kind: "prefill" },
    { label: "A · 下一步 Decode", span: 2, kind: "decode" },
  ] },
  { label: "共置 · Chunked Prefill", batches: [
    { label: "A · Decode + B · 第 1 块", span: 3, kind: "mixed" },
    { label: "A · Decode + B · 第 2 块", span: 3, kind: "mixed" },
  ] },
  { label: "严格分离 · P 实例", batches: [
    { label: "B · 整段 Prefill", span: 4, kind: "prefill" },
    { label: "B · 交接 KV", span: 2, kind: "transfer" },
  ] },
  { label: "严格分离 · D 实例", batches: [
    { label: "A · Decode", span: 2, kind: "decode" },
    { label: "A · Decode", span: 2, kind: "decode" },
    { label: "A · Decode", span: 2, kind: "decode" },
  ] },
] as const;

const stages = [
  { label: "整段交接", prefill: "1 / 5", transfer: "5 / 8", decode: "8 / 11" },
  { label: "按层重叠", prefill: "1 / 5", transfer: "3 / 6", decode: "6 / 9" },
] as const;

function topicLink(id: string, card?: string) {
  return `${analysis}&problem=${id}${card ? `&card=${card}` : ""}`;
}

export function estimateKvTransfer(tokens: number, bandwidthGbps: number) {
  // Llama 3.1 8B full-attention GQA in BF16, one logical copy across all shards.
  const bytes = tokens * 32 * 2 * 8 * 128 * 2;
  return { mib: bytes / 1024 ** 2, milliseconds: bytes * 8 / (bandwidthGbps * 1e6) };
}

function InterferenceFigure() {
  return <figure className="pd-figure">
    <figcaption>正在生成的 A 遇到长输入 B</figcaption>
    <div className="pd-timelines">
      {interference.map(({ label, batches }) => <div key={label}>
        <strong>{label}</strong>
        <ol className="pd-batch-track" aria-label={label}>
          {batches.map((batch, index) => <li key={index} className={`pd-${batch.kind}`}
            style={{ gridColumn: `span ${batch.span}` }}>{batch.label}</li>)}
        </ol>
      </div>)}
    </div>
    <p>示意时间从左向右。第一行演示 Prefill 优先的共置策略。第二行的 A 和 B 在同一批次执行，A 每轮都能推进，但每轮仍会变长。最后两行是同一时段的两组设备。A 的生成与 B 的 Prefill 并行，B 得等 KV 交接才可在 D 接续。图中长度用于说明依赖关系。</p>
  </figure>;
}

function TransferCalculator() {
  const [tokens, setTokens] = useState(4096);
  const [bandwidth, setBandwidth] = useState(100);
  const { mib, milliseconds } = estimateKvTransfer(tokens, bandwidth);
  return <figure className="pd-figure">
    <figcaption>缺失的 KV 要搬多少？</figcaption>
    <p>以 Llama 3.1 8B 的 32 层、8 个 KV 头、每头 128 个元素为例。K 和 V 均以 BF16 保存，每个 token 产生 128 KiB 逻辑 KV。这个大小按唯一数据计，单卡占用和实际传输量取决于分片、复本和页布局。</p>
    <div className="pd-controls">
      <label>待传 token 数 <strong>{tokens.toLocaleString("en")}</strong>
        <input type="range" min="1024" max="32768" step="1024" value={tokens}
          onChange={event => setTokens(Number(event.target.value))} />
      </label>
      <label>算例链路带宽
        <select value={bandwidth} onChange={event => setBandwidth(Number(event.target.value))}>
          {[25, 100, 200, 400].map(value => <option key={value} value={value}>{value} Gb/s</option>)}
        </select>
      </label>
    </div>
    <p className="pd-formula"><code>字节数 = 缺失 token × 层数 × 2 × KV 头数 × 头维度 × 每元素字节数</code></p>
    <dl className="pd-calculation" aria-live="polite">
      <div><dt>逻辑 KV 大小</dt><dd>{mib.toLocaleString("en")} MiB</dd></div>
      <div><dt>理想搬运时间</dt><dd>{milliseconds.toFixed(1)} ms</dd></div>
    </dl>
    <p>理想时间按 8 × 字节数 ÷ 带宽计算，假设这些字节各传一次并独占一条跑满的链路。缺失 token 指目标端缺少的有效 KV。实际字节数还要考虑页对齐、重复分片及层级窗口，MLA 与量化格式也得按各自布局重新估算。</p>
    <p><a href="https://github.com/meta-llama/llama-models/blob/main/models/sku_list.py#L232-L245" target="_blank" rel="noreferrer">查看模型参数</a></p>
  </figure>;
}

export default function PdDisaggregationGuide() {
  return <article className="pd-guide" aria-label="PD 分离导引">
    <section>
      <h2>处理几千个输入 token，与生成一个 token，有什么区别？</h2>
      <p>设 A 正在输出摘要，B 刚提交一份长文。对 B，<strong>Prefill</strong> 先处理已知的全部输入。各层注意力利用历史位置的 Key 和 Value（简称 KV），引擎把这些中间结果保留下来。在通常的自回归执行中，最后一个输入位置给出预测第一个输出 token 的 logits，采样得到 y₁。接下来的 <strong>Decode</strong> 以 y₁ 为新输入，读已有 KV、写入 y₁ 对应的 KV，然后得到 y₂。这个依赖使同一请求不能提前知道普通 Decode 后续轮次的输入。</p>
      <p>权重是模型参数，KV 是当前文本处理后留下的逐层状态。复用 KV 可以跳过已计算位置的前向过程，下一步注意力仍需读取它需要关注的历史。长 Prefill 把很多输入位置一起过线性层，容易复用已经读入的权重并让计算单元忙起来。Decode 每轮通常只处理每条活跃序列的一个新位置，少量请求时权重和历史 KV 的显存读取更显眼。批量、上下文、注意力结构和并行方式都会改变实际瓶颈。</p>
    </section>
    <section>
      <h2>两个阶段共用一组设备，为什么可能相互拖慢？</h2>
      <p>共置引擎可以把不同请求的 Prefill 和 Decode 合批，两者共享权重和空闲时段。遇到 B 的长输入，若这一轮把它整段算完，A 已经开始的流式生成要等更长时间。若一直优先让 A 等活跃请求生成，B 又可能迟迟拿不到首 token。</p>
      <InterferenceFigure />
      <p><strong>Chunked Prefill</strong> 是批次调度方法。以 Sarathi-Serve 为例，先给活跃 Decode 留预算，再用剩余预算处理 B 的一块输入。后一块沿用前一块的 KV，长输入会经历多轮，块大小和当前批次共同决定每轮用时。<strong>严格 PD 分离</strong> 是部署方式。它把 Prefill 放进 P 实例池、生成放进 D 实例池，让两组能各自选择并行规模和扩容。P 自己也可以使用 Chunked Prefill，例如为了控制长请求的单轮执行时间。</p>
      <p><a href="https://www.usenix.org/system/files/osdi24-agrawal.pdf" target="_blank" rel="noreferrer">Sarathi-Serve §3–4 · 分块与混合批次</a></p>
    </section>
    <section>
      <h2>把 B 分给两组实例后，请求怎样接力？</h2>
      <ol className="pd-handoff-flow">
        <li><strong>选址与准入。</strong> 代理选择可承担 B 的 P 和 D，两端可以一起选，也可以先后选。需要知道 P 是否能及时处理输入，D 是否有足够接收页、执行槽和继续生成的显存。</li>
        <li><strong>生成状态。</strong> P 补算未命中的输入后缀，保留已完成的 KV。P 的页号和 D 的页号分别由各自的内存分配器产生。同一逻辑 token 在两端也可能分布到不同层、设备或 KV 头。</li>
        <li><strong>传数据与通知。</strong> 控制消息传递请求身份、布局、块位置和完成状态，连接器实际移动 KV。常见设计是 D 发 READ 从 P 拉取，或在收到目的页信息后由 P 发 WRITE。两种方式的主要 KV 流向都是 P→D，注册和通知顺序由协议定义。</li>
        <li><strong>接续和释放。</strong> D 等足够的 KV 可用后恢复请求。P 的源页需活到搬运结束，D 的接收页要等消费结束或取消清理后释放。若协议允许把缓存保留给下一轮，还要管理保留期限和命中身份。</li>
      </ol>
      <div className="pd-paths">
        <figure className="pd-figure">
          <figcaption>首 token 先由 P 对外发送</figcaption>
          <p>P 采样并交给客户端 y₁，D 接收历史状态后发送 y₂。交接等待主要落在首二 token 间隔上，单看 TTFT 会漏掉它。P/D-Serve 在引言说明首 token 立即返回，并在 §3.5 描述后续 token 的流式传回。</p>
        </figure>
        <figure className="pd-figure">
          <figcaption>代理等 D 开始流式输出</figcaption>
          <p>例如 llm-d 的 vLLM 两阶段路径，代理先以 max_tokens=1 发 P 请求，使用 P 返回的传输元数据，转发 D 的流式响应。P 的内部首轮输出和用户看到首 token 是两个事件，交接等待可以进入客户端 TTFT。</p>
        </figure>
      </div>
      <ul className="pd-evidence-links" aria-label="交接协议来源">
        <li><Link to={topicLink("capacity", "paper-pd-serve")}>P/D-Serve §1 · 首 token 与后续生成</Link></li>
        <li><a href="https://llm-d.ai/docs/dev/architecture/disaggregation/pd-disaggregation" target="_blank" rel="noreferrer">llm-d · 路由与传输协议</a></li>
        <li><a href="https://docs.nvidia.com/dynamo/v1.5.0/knowledge-base/modular-components/backends/sg-lang/disaggregation" target="_blank" rel="noreferrer">SGLang 在 Dynamo 中的接收页预分配</a></li>
        <li><Link to={topicLink("handoff")}>阅读交接协议与布局映射</Link></li>
      </ul>
    </section>
    <section>
      <h2>怎样把理论传输时间和用户等待分开？</h2>
      <TransferCalculator />
      <figure className="pd-figure">
        <figcaption>同样的计算与传输量，改变何时开始搬</figcaption>
        <div className="pd-timelines">
          {stages.map(stage => <div key={stage.label}>
            <strong>{stage.label}</strong>
            <div className="pd-track" aria-label={stage.label === "整段交接"
              ? "P 计算结束后传输，传输后生成"
              : "先传输已完成的 KV，与后续 P 计算重叠，必要 KV 就绪后生成"}>
              <span className="pd-prefill" style={{ gridColumn: stage.prefill }}>P 计算</span>
              <span className="pd-transfer" style={{ gridColumn: stage.transfer }}>KV 传输</span>
              <span className="pd-decode" style={{ gridColumn: stage.decode }}>D 生成</span>
            </div>
          </div>)}
        </div>
        <p>示意图中两案的计算、传输、生成条长度分别相等。提前传输 P 已完成的层，少等的是两条时间区间重叠的部分。最后一批 KV 的完成仍在依赖链上。接收页要先就绪，源页要保持有效，计算和传输也可能争用设备资源。</p>
      </figure>
      <p>定位慢点时，记录 P 入队与计算完成、D 接收页就绪、首个传输提交与最后一次完成、D 首次执行、客户端首二 token。先看关键路径，再下钻各段。传输开始前等地址或分配页，搬运中等网卡服务，搬完后等 Decode 批次，三者都可能增长。异步操作跨主机测量时，需要同步时钟，或使用同端耗时与带请求标识的事件关联。<Link to={topicLink("network-tail")}>查看端侧与网络瓶颈</Link></p>
    </section>
    <section>
      <h2>应该比较什么，才能决定是否分离？</h2>
      <dl className="pd-metrics">
        <div><dt>TTFT · 首 token 延迟</dt><dd>客户端发出请求至收到首 token 的时间。对照时保持同一测量点，并单列首二 token 间隔。</dd></div>
        <div><dt>ITL / TPOT · 生成阶段延迟</dt><dd>ITL 是相邻输出 token 的间隔。每请求 TPOT 可用（末 token 时间 − 首 token 时间）÷（输出 token 数 − 1），只适用于至少两个输出 token。均值可能遮住单次停顿，流式缓冲也会改变客户端观察结果。</dd></div>
        <div><dt>吞吐量 / Goodput</dt><dd>吞吐量可按完成请求或 token 计。若每秒完成 100 个请求，其中 70 个同时满足服务级目标（SLO），达标吞吐为 70 请求/秒。另一配置每秒完成 90 个且 81 个达标，吞吐较低但达标吞吐更高。若服务要求至少 95% 到达请求达标，两组都需重新找工作点。比较时应说明是否计入拒绝、超时和每卡归一。</dd></div>
        <div><dt>硬件占用与调整成本</dt><dd>观察 P/D 各自队列、忙闲、显存和网卡，两组会分别占用模型权重。扩容或切角色可能带来权重加载、图预热、缓存局部性变化及流量排空。</dd></div>
      </dl>
      <p>分离后的稳定承载率取决于 P、D 和交接路径中最先吃满的一环。同样是每秒十条请求，输入翻倍通常先增加 P 的工作和交接字节，输出翻倍则延长 D 的驻留。资源配比需要按业务观测重新选择。</p>
      <p>长输入频繁干扰流式生成、设备可分阶段配置且链路有余量时，严格分离更可能获益。低负载、短输入且输出主导、互连受限或预算只能维持少量模型副本时，共置更有机会获益。按同一模型、总设备预算、请求轨迹和 SLO 对照调优后的共置与分离，扫描到达率，并同时报告达标吞吐和尾延迟。<Link to={topicLink("capacity")}>阅读阶段配比和共置对照</Link></p>
    </section>
    <section>
      <h2>什么时候应该允许 D 做 Prefill？</h2>
      <p>多轮工具调用后，D 可能已经保有长历史，只收到一小段新输入。继续使用专用 P 时，可在满足缓存身份和租约条件时把历史 KV 从 D 拉回 P，补算后再把新 KV 交给 D。让 D 就地补算可以避开往返，但会占用已有生成批次的时间。另一种需求是突发长队列，即使没有可复用历史，也可能把部分新请求转给 D，并按可接受的生成间隔限制每轮 Prefill 的工作量。</p>
      <p>这类<strong>灵活分离</strong>保有专用 P 池，同时允许部分请求使用兼顾 Prefill 的 D。调整每条请求的执行位置、改变单条请求使用的设备数、改变整个集群的 P/D 配比，是不同时间尺度上的决策。判断本地路径能否采用，要同时看新请求节省的等待和既有请求承担的生成时延。<Link to={topicLink("flexible-execution")}>阅读多轮路由与突发分流</Link></p>
      <h3>已在 D₀ 算了几个 chunk，接下来谁算？</h3>
      <p>设 D₀ 保存着一条会话的历史。工具返回一段长文本，D₀ 已为前两个输入块写好 KV。这时它的解码负载升高，而 D₁ 刚结束一批请求。后面的块既要访问历史，也要访问刚写好的前两个块。比较四条路径时，先查接收方<strong>实际缺失的有效块</strong>，再看由谁执行下一步 Decode。</p>
      <dl className="pd-metrics">
        <div><dt>D₀ 继续</dt><dd>复用已在本地的页。可缩小 chunk 或暂缓输入，为正在生成的其他请求留出步时延。剩余输入很短时，这条路径最省交接。</dd></div>
        <div><dt>专用 P 代算，回 D₀ 生成</dt><dd>P 取得它缺的历史与本轮前缀，完成后缀。若 D₀ 保留原页，只需让它读到新生成的 KV。Memory Plane 同样可能加快这条路径。</dd></div>
        <div><dt>D₁ 代算，回 D₀ 生成</dt><dd>D₁ 取得缺页，算完把新增 KV 交回。适合 D₀ 短时拥塞且会话仍应留在原处的情形。回传等待可能落在首、次 token 之间。</dd></div>
        <div><dt>D₁ 接管后续生成</dt><dd>D₁ 取得缺页后完成 Prefill 并开始 Decode，省去本轮回传。还需预留输出增长的显存，并把下一轮路由到持有有效状态的位置。</dd></div>
      </dl>
      <p><strong>盈亏算例。</strong> 假设 D₁ 接管后续生成，可比留在 D₀ 少等和少算 25 ms。若固定交接耗时 5 ms，还剩 20 ms 搬数据。单向复制、无计算重叠时，缺 2 GB 的有效带宽须超过 100 GB/s 才能更快，若只缺 0.2 GB，则须超过 10 GB/s。这里用十进制 GB，均为教学假设。实测应取排队或计算掩盖后仍落在关键路径上的时间，并和同条件下的专用 P 比较。</p>
      <p><strong>昇腾 Memory Plane 的条件。</strong> CloudMatrix384 的公开实现用 UB 访问共享 DRAM 中的历史 KV，活跃 P→D 交接则走独立 RDMA 平面。要让 D₁ 轮中续算，还需验证当前 chunk 各层均已写完、页在交接时保持有效、两端分片可用、同一进度只有一个写入者。分别测本地 HBM 命中、从池拉入 HBM，以及算子支持时直接读远端页。最后一种路径还可能在后续 chunk 或 Decode 中重复读。用正常解码和并发搬运下从 D₀ 提交到 D₁ 真正开算的 P99，判断空档能否利用。</p>
      <ul className="pd-evidence-links" aria-label="轮中交接的调研与平台依据">
        <li><Link to={topicLink("multiturn-handoff")}>比较已有切点策略、实验规模和轮中改派的验证方法</Link></li>
        <li><a href="https://arxiv.org/html/2506.12708v3#S4.SS3.SSS3" target="_blank" rel="noreferrer">CloudMatrix-Infer §4.3.3 · 活跃 KV 交接</a></li>
        <li><a href="https://arxiv.org/html/2506.12708v3#S4.SS4.SSS2" target="_blank" rel="noreferrer">CloudMatrix-Infer §4.4.2 · 历史 KV 池</a></li>
        <li><a href="https://github.com/Ascend/memfabric_hybrid/blob/004d9317289fe99bd6bf13def0500b3fa3795ccc/README.md" target="_blank" rel="noreferrer">昇腾 MemFabric · 可用的传输方向与基准设置</a></li>
      </ul>
    </section>
  </article>;
}
