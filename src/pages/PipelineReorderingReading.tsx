import { Link } from "react-router-dom";
import { PIPELINE_CATEGORIES, pipelineCardHref, getPipelineCategoryProblems, pipelineCategoryHref, getPipelineCategoryReferences, type PipelineCategory } from "./pipeline-reordering";

const reading: Record<string, { terms: [string, string][]; observe: string; baseline: string; metrics: string }> = {
  "host-device": {
    terms: [["在途批次", "主机已准备、尚未全部完成的工作批次。深度增加也会延长输入与暂存的存活时间。"], ["异步拷贝", "发起拷贝后主机可继续工作，但源数据仍需保留到拷贝完成。"]],
    observe: "先固定请求选择结果，再看设备空闲是否在等主机准备或输入上传，再区分吞吐瓶颈与数据覆盖错误。",
    baseline: "固定模型、输入轨迹和异步模式，比较原有深度与调整后的深度；正确性修复单独做跨步回归。",
    metrics: "主机往返、设备步长、输入就绪等待、主机暂存峰值，以及端到端和尾部延迟。",
  },
  "compute-communication": {
    terms: [["微批", "从一批输入中取出、可独立推进的一部分。不同请求或不同微批的独立性必须先确认。"], ["重叠", "一类资源工作时推进另一项独立工作；它不解除同一微批内部的结果依赖。"]],
    observe: "确认通信期间计算是否空闲、另一微批的输入是否已经就绪，再看重叠时算子是否被争用拖慢。",
    baseline: "比较不拆批、只拆批、拆批并重叠；同时固定词元量、精度、KV 预算和图执行模式。",
    metrics: "整步耗时、计算与通信的重叠区间、拆批开销、服务吞吐、TTFT 与生成间隔。",
  },
  operator: {
    terms: [["微批", "将既定批次拆成可独立推进的小批；不决定请求优先级或选批策略。"], ["发射顺序", "运行时把就绪算子提交到设备的先后次序；多条流也要保留数据和事件依赖。"], ["资源预算", "限制并发任务占用的执行单元或其他资源，避免它们相互拖慢。"]],
    observe: "先确认微批和算子之间的依赖，再区分通信等待与并发争用；不分析单个算子的内部调度。",
    baseline: "比较原有串行顺序、静态交错顺序和资源限额；先做成对并发剖析，再测完整请求。",
    metrics: "单独与并发算子耗时、关键路径、带宽与执行资源占用，以及端到端回退场景。",
  },
  "cross-device": {
    terms: [["阶段交接", "在已确定的并行方案下，将当前微批的有效输出交给下游；不重新选择模型切分方式。"], ["就绪信号", "上游在数据写入完成后发布完成状态，下游确认后才能消费。"], ["流水空泡", "阶段因上游结果未到、工作量不均或启动排空而等待的区间。"], ["TTFT / TPOT / TBT", "TTFT 是首词元延迟；TPOT 常为请求的平均输出词元耗时，TBT 为相邻生成词元间隔。平均值与分位数、请求级与词元级口径不能混用。"]],
    observe: "固定请求与并行配置，查看上下游之间的等待，核对结果就绪、消息顺序和有效数据范围。",
    baseline: "比较相同工作量和并行配置下的串行交接与执行重叠；固定算子实现、传输内容和精度。",
    metrics: "阶段等待、通信启动与完成时间、整步耗时、缓冲占用，以及端到端和尾部延迟。",
  },
};

const comparisons = [
  ["pr-vllm-64145", "可配置在途深度", "用更多在途工作覆盖主机往返", "Runner V2；收益取决于主机/设备耗时差"],
  ["pr-vllm-66052", "每步独立暂存", "修复跨步索引覆盖竞态", "正确性修复；不能直接推定吞吐收益"],
  ["paper-zhu2025nanoflow", "细粒度拆批与流水搜索", "联合安排计算、访存、通信及资源份额", "拆批成本和并发干扰都要计入"],
  ["pr-vllm-63483", "纯 TP 双批次重叠", "在具体 Runner 路径交替推进两个微批", "图模式和并发不同可出现回退"],
  ["paper-chen2025opara", "干扰感知的发射顺序", "利用独立算子与资源互补", "实证为单设备 DNN；大模型服务需另验"],
  ["pr-vllm-ascend-19716", "WKV 与专家分发重叠", "提供重叠收益与投影变慢的工程现象", "开放提案；最终同源码基线仍波动"],
  ["pr-vllm-ascend-19909", "按图容量限制重叠资源", "减少小形状任务对注意力的争用", "关闭未合入；只有算子组合验证"],
  ["pr-vllm-60734", "按微批隔离跨层状态", "避免后批覆盖前批尚需读取的索引", "开放修复；额外显存挤占 KV 预算"],
  ["pr-vllm-60735", "记录跨流消费者", "让分配器等读取完成再复用内存", "已合入；不代替数据就绪同步"],
  ["paper-liang2026streamep", "逐层就绪队列与异步推进", "用就绪词元计算与后续自然聚批衔接传输", "吞吐优先 GPU 原型；占位 KV 与路由回放；端到端时间为推算"],
  ["paper-hong2026flashoverlap", "分组就绪信号与数据重排", "让计算通信按可用数据细粒度衔接", "保持跨卡数据对应；硬件条件独立核对"],
  ["paper-zuo2025cloudmatrix384", "缓冲、完成信号与双流流水", "给出超节点专家通信的系统组织", "超节点部署条件不能直接外推"],
  ["pr-vllm-ascend-22200", "补齐空闲参与方通信", "避免参与缺失导致集合通信挂起", "同组通信规则；给定 A3 配置验证"],
  ["pr-vllm-66465", "分离真实行与本地图容量", "支持相邻 PP 阶段使用不同图桶", "阶段间尺寸约定；不等于集合通信可任意重排"],
  ["pr-vllm-ascend-20242", "屏蔽图填充行", "降低无效行引起的专家通信热点", "无填充配置仍有回退边界"],
  ["paper-agrawal2024sarathi", "固定预算的分块与混合批", "减少微批计算量差异和生成停顿", "预算权衡开销与延迟；历史部署基线"],
  ["paper-hwang2026pipeline", "动态分块与 Decode 再平衡", "随在线负载调整微批工作量", "强静态基线；部分请求尾延迟可能恶化"],
];


const tutorials: Record<string, { title: string; url: string; detail: string }[]> = {
  "cross-device": [
    { title: "The Ultra-Scale Playbook · Pipeline Parallelism", url: "https://huggingface.co/spaces/nanotron/ultrascale-playbook", detail: "入门：用阶段、微批和空泡图建立执行过程认识；主体为训练场景，只作为流水背景。" },
    { title: "Pipeline Parallelism in SGLang", url: "https://www.lmsys.org/blog/2026-01-15-chunked-pipeline/", detail: "推理案例：重点阅读 Chunked Pipeline Parallelism 与 Better Overlapping，理解阶段衔接及异步 P2P。" },
  ],
  "host-device": [
    { title: "PyTorch · non_blocking 与 pin_memory", url: "https://docs.pytorch.org/tutorials/intermediate/pinmem_nonblock.html", detail: "入门：通过代码与剖析区分主机非阻塞提交和实际的搬运计算重叠。" },
    { title: "NVIDIA · How to Overlap Data Transfers in CUDA C/C++", url: "https://developer.nvidia.com/blog/how-overlap-data-transfers-cuda-cc/", detail: "C++ 示例：分块传入、设备执行和结果传出如何通过多流衔接；较早的文章用于学习基本机制。" },
  ],
  operator: [
    { title: "CUDA Programming Guide · Asynchronous Execution", url: "https://docs.nvidia.com/cuda/cuda-programming-guide/02-basics/asynchronous-execution.html", detail: "基础：重点读 Streams、Events、显式同步和隐式同步，理解既有算子之间的依赖与并发。" },
    { title: "vLLM · Dual Batch Overlap", url: "https://docs.vllm.ai/en/stable/design/dbo/", detail: "工程案例：两组微批的计算与通信操作交错执行；针对 MoE 特定部署，作为进阶设计说明。" },
  ],
};

export function PipelineTutorials({ category }: { category: PipelineCategory }) {
  return <details className="pipeline-reading-detail pipeline-tutorials">
    <summary>本类教程与实现案例</summary>
    <ul>{tutorials[category.id].map(tutorial => <li key={tutorial.url}>
      <a href={tutorial.url} target="_blank" rel="noopener noreferrer">{tutorial.title}</a><p>{tutorial.detail}</p>
    </li>)}</ul>
  </details>;
}

export function PipelineRelatedMaterials({ category }: { category: PipelineCategory }) {
  const references = getPipelineCategoryReferences(category);
  if (!references.length) return null;
  return <details className="pipeline-reading-detail pipeline-related-materials">
    <summary>边界参考 · {references.length} 份，不计入本专题</summary>
    <p>以下材料保留原卡片与来源，只引用相关背景与边界，不计入主统计，也不表示已被其他专题收录。</p>
    <ul>{references.map(reference => <li key={reference.cardId}>
      <Link to={pipelineCardHref(reference.problemId, reference.cardId)}>{reference.card.title}</Link>
      <p><strong>{reference.topic}</strong> · {reference.reason}</p>
    </li>)}</ul>
  </details>;
}

export function PipelineGlossary({ category }: { category: PipelineCategory }) {
  return <details className="pipeline-reading-detail">
    <summary>本类术语与阅读顺序</summary>
    <p>先确认等待发生在哪里，再读图理解执行安排，最后进入具体问题核对已有证据和适用条件。</p>
    <dl className="pipeline-glossary">{reading[category.id].terms.map(([term, meaning]) => <div key={term}><dt>{term}</dt><dd>{meaning}</dd></div>)}</dl>
  </details>;
}

export function PipelineEvaluationNotes({ category }: { category: PipelineCategory }) {
  const profile = reading[category.id];
  return <section className="pipeline-evaluation" aria-labelledby="pipeline-evaluation-title">
    <header className="pipeline-section-heading"><div><p className="pipeline-eyebrow">本页归纳 · 验证思路</p><h3 id="pipeline-evaluation-title">怎样判断这类优化是否有效？</h3></div></header>
    <div className="pipeline-evaluation-grid">{[
      ["观察等待位置", profile.observe], ["设置合理对照", profile.baseline], ["同时记录结果与代价", profile.metrics],
    ].map(([title, detail]) => <article key={title}><h4>{title}</h4><p>{detail}</p></article>)}</div>
  </section>;
}

export function PipelineMethodComparison({ category }: { category: PipelineCategory }) {
  const problems = getPipelineCategoryProblems(category);
  const cards = problems.flatMap(problem => [...problem.papers, ...problem.prs].map(card => ({ problem, card })));
  const rows = comparisons.flatMap(([id, method, progress, boundary]) => {
    const entry = cards.find(row => row.card.id === id);
    return entry ? [{ ...entry, method, progress, boundary }] : [];
  });
  return <details className="pipeline-reading-detail pipeline-comparison">
    <summary>本类方法对照 · {rows.length} 份材料</summary>
    <p>本页归纳，只对照机制与适用条件。不同年份、硬件、引擎和负载下的性能数字不直接排名；完整条件在材料详情中。</p>
    <div className="pipeline-comparison-scroll" role="region" tabIndex={0} aria-label="本类方法对照表，可横向滚动">
      <table><thead><tr><th scope="col">材料</th><th scope="col">怎样处理</th><th scope="col">已有进展</th><th scope="col">采用前核对</th></tr></thead>
        <tbody>{rows.map(({ problem, card, method, progress, boundary }) => <tr key={card.id}>
          <th scope="row"><Link to={pipelineCardHref(problem.id, card.id)} title={card.title}>{card.kind === "paper" ? card.title : card.repository + " #" + card.number}</Link></th>
          <td>{method}</td><td>{progress}</td><td>{boundary}</td>
        </tr>)}</tbody>
      </table>
    </div>
  </details>;
}

export function PipelineReadingPagination({ category, section }: { category: PipelineCategory; section: "guide" | "analysis" }) {
  const index = PIPELINE_CATEGORIES.findIndex(item => item.id === category.id);
  const previous = PIPELINE_CATEGORIES[index - 1], next = PIPELINE_CATEGORIES[index + 1];
  return <nav className="pipeline-reading-pagination" aria-label="按分类继续阅读">
    {previous && <Link to={pipelineCategoryHref(previous.id, section)}><span>上一类</span><strong>{previous.title}</strong></Link>}
    {next && <Link to={pipelineCategoryHref(next.id, section)}><span>下一类</span><strong>{next.title}</strong></Link>}
  </nav>;
}
