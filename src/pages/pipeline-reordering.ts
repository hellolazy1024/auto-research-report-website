import data from "./pipeline-reordering-data.json";
import { findAclGraphCardById, getAclGraphAnalysisStats, type AclGraphProblem } from "./aclgraph-analysis";

export const PIPELINE_PATH = "/topics/pipeline-reordering";
export const PIPELINE_TITLE = "流水线优化";
export const PIPELINE_DESCRIPTION = "在既定请求、并行方案和算子实现下，优化跨设备、主机与设备、算子之间的交接与重叠，减少等待和流水空泡。";
export type PipelineProblem = AclGraphProblem & {
  relations: { cardIds: string[]; summary: string }[];
};
// Preserve stable source/card identities, including previously shared deep links.
export const PIPELINE_SOURCE_PROBLEMS = data.problems as PipelineProblem[];
export const PIPELINE_REFERENCES = [
  { cardId: "paper-agrawal2024sarathi", problemId: "stage-bubbles", categoryId: "cross-device", topic: "请求调度", reason: "混合组批与词元预算决定哪些请求进入本轮；用于理解空泡背景，不列为本专题的方法。" },
  { cardId: "paper-hwang2026pipeline", problemId: "stage-bubbles", categoryId: "cross-device", topic: "请求调度 / 面向 SLO 的推理执行优化", reason: "当前卡片重点包含延迟预算驱动的选块与 Decode 请求暂缓；保留背景阅读，不计入流水线主材料。" },
  { cardId: "pr-vllm-ascend-22200", problemId: "distributed", categoryId: "cross-device", topic: "分布式推理控制面", reason: "主要补齐空闲参与方的集合通信，解决推进协议的正确性；没有提供新的执行重叠方法。" },
  { cardId: "pr-vllm-ascend-20242", problemId: "distributed", categoryId: "cross-device", topic: "MoE 推理的专家并行与负载均衡", reason: "主要屏蔽填充行造成的专家通信热点；不是算子或阶段之间的流水重排。" },
];
// Display order follows the user's selected original problems: 3, 2, 4, 6.
export const PIPELINE_ANALYSIS_PROBLEM_IDS = ["resource-order", "microbatch", "distributed", "operator-state"] as const;
export const PIPELINE_GUIDE_CASES = [
  { problemId: "host-device", cardId: "pr-vllm-64145" },
  { problemId: "host-buffer", cardId: "pr-vllm-66052" },
];
const referenceIds = new Set(PIPELINE_REFERENCES.map(reference => reference.cardId));
const availableProblems: PipelineProblem[] = PIPELINE_SOURCE_PROBLEMS.flatMap(problem => {
  const papers = problem.papers.filter(card => !referenceIds.has(card.id));
  const prs = problem.prs.filter(card => !referenceIds.has(card.id));
  if (!papers.length && !prs.length) return [];
  const ids = new Set([...papers, ...prs].map(card => card.id));
  const relations = problem.relations.flatMap(relation => {
    const cardIds = relation.cardIds.filter(id => ids.has(id));
    if (!cardIds.length) return [];
    return [{ cardIds, summary: cardIds.length === relation.cardIds.length ? relation.summary : "该 PR 在既定 PP 方案下，分离真实传输行与本地图容量，保证相邻阶段的输入交接；不改变并行策略。" }];
  });
  if (problem.id !== "distributed") return [{ ...problem, papers, prs, relations }];
  return [{ ...problem, papers, prs, relations,
    title: "结果就绪与传输边界不匹配，打断跨设备流水",
    shortTitle: "跨设备执行衔接",
    gap: {
      background: "分析对象是并行方案已确定的多设备执行链。上游结果须按微批、有效行和必要的数据依赖交给下游；等待完整算子或整批传输完成，会推迟已就绪工作的执行，PP 图填充与传输范围不一致也会造成交接问题。本专题关注结果交接与计算通信重叠，不选择 TP/PP/EP 方案、P/D 部署或专家布局。",
      existingLimitations: "FlashOverlap 用分组就绪信号和数据重排衔接计算与通信；StreamEP 在共享、非均匀互连的 MoE 解码中，让各 GPU 独立处理已就绪词元，并利用计算期间的自然排队成批，减少整批同步等待。CloudMatrix384 的静态缓冲、完成信号与双流流水提供系统案例；vLLM #66465 将 PP 传输的真实行与本地图容量分离。StreamEP 的 GPU 证据采用占位 KV 与真实路由回放，收益受并发和逐层开销约束。各卡片保留完整条件，本页只提取执行衔接机制，不将核内实现、资源池部署或专家分配扩为本专题方向。",
      researchOpportunity: "待验证设想：固定并行方案、算子实现与输入工作量，对照完整结果就绪后传输和已有分组交接方案，记录阶段等待、通信启动位置、端到端耗时与缓冲占用。对真实行和不同阶段图桶做正确性回归；对基于队列的独立推进，同时记录实际批大小、调度和重组开销及词元间隔，避免只以峰值吞吐判断收益。这些是待验证方向，不据此提出新的请求准入或并行策略。",
      keyTakeaway: "在既定并行方案下，让已就绪工作及时推进；减少等待仍须保持每个词元的数据依赖与缓冲寿命。",
    },
  }];
});
export const PIPELINE_PROBLEMS: PipelineProblem[] = PIPELINE_ANALYSIS_PROBLEM_IDS.flatMap(id => availableProblems.filter(problem => problem.id === id));
export const PIPELINE_SCOPE = {
  summary: "在已选定请求、并行方案和既有算子实现下，研究执行环节的交接、重叠与推进，减少串行等待和流水空泡。",
  selection: "导引按跨设备执行流水、主机与设备协同流水、设备内算子间流水，从宏观到微观讲解；专题剖析直接按材料关注的客观问题组织。计算通信重叠、微批、异步与多缓冲作为跨层方法；材料按相关性补充，不设固定数量。",
  boundary: "请求准入、优先级和组批归请求调度；并行策略、P/D 部署与专家布局归对应专题；单个算子内部的分块、双缓冲及线程分工归算子优化，合并算子归算子融合，图捕获与重放机制归 ACL Graph。",
};
export const PIPELINE_PROVENANCE = data.provenance;
export const PIPELINE_UPDATED_AT = "2026-12-05";
export const PIPELINE_CATEGORIES = [
  {
    id: "cross-device", level: "宏观",
    title: "跨设备执行流水",
    summary: "在既定并行方案下，衔接阶段传输与计算，减少等待和空泡。",
    question: "上游结果怎样及时交给下游，让多个设备持续推进？",
    introduction: "模型切分与并行方式已经确定。上游设备产生结果，按微批和有效数据范围交给下游；不同微批可在相邻阶段同时推进。本类只优化交接和重叠，不重新选择并行策略、P/D 部署或专家分配。",
    methods: ["保持既定阶段依赖，提前交接已经就绪的数据。", "核对传输与计算的衔接，比较阶段等待和缓冲占用。"],
    boundary: "阶段传输与集合通信分别保持既有匹配约束；不把请求选批、延迟调度或并行方案选择纳入本类。",
    coverage: "主材料覆盖分组就绪与数据交接、逐层异步推进与自然聚批、完成信号与双流流水、PP 真实行传输。组批、请求延迟与通信参与方修复移为相邻专题参考。",
    problemIds: ["distributed"],
  },
  {
    id: "host-device", level: "中观",
    title: "主机与设备协同流水",
    summary: "让输入准备、传输和结果回收与设备执行交叠。",
    question: "设备执行当前工作时，主机怎样准备后续输入并回收已完成结果？",
    introduction: "请求已由请求调度确定。主机准备这些请求的输入与元数据，异步提交设备执行，再读取完成结果。当前步骤执行期间，可提前完成后续步骤中不依赖当前结果的准备工作。",
    methods: ["根据主机往返与设备步长安排已确定工作的在途深度。", "提前准备后续输入，同时保留本步仍在上传的源缓冲。"],
    boundary: "不决定请求优先级或选批策略；未生成的采样结果不能提前消费，源缓冲保留到异步拷贝完成。",
    coverage: "当前材料覆盖运行器的可配置在途深度，以及异步索引上传的源缓冲寿命；二者均在已确定工作上优化执行衔接。",
    problemIds: ["host-device", "host-buffer"],
  },
  {
    id: "operator", level: "微观",
    title: "设备内算子间流水",
    summary: "交错执行既有算子与通信操作，保持依赖并减少并发争用。",
    question: "现有算子和通信操作怎样交错，既覆盖等待又不互相拖慢？",
    introduction: "以已有算子和通信操作为执行单元，在输入就绪后将独立工作放入不同流，安排发射顺序、同步位置与操作之间的资源约束。计算通信重叠属于这里的方法之一；单个算子内部的分块、双缓冲和线程分工归算子优化。",
    methods: ["将既定批次拆成可独立推进的微批，以另一微批的计算覆盖通信等待。", "保持算子之间的数据和事件依赖，比较发射顺序与并发干扰。"],
    boundary: "只调整现有操作之间的衔接与并发约束；不改写算子内部调度，不合并算子，也不研究图捕获与重放机制本身。",
    coverage: "按多份材料共同关注的串行等待、并发争用和交错执行中的缓冲复用组织三个问题；2 篇论文、6 条 PR 保留各自具体场景、实现差异和证据条件。",
    problemIds: ["microbatch", "resource-order", "operator-state"],
  },
];
export type PipelineCategory = typeof PIPELINE_CATEGORIES[number];
export function getPipelineCategoryForProblem(problemId: string) {
  return PIPELINE_CATEGORIES.find(category => category.problemIds.includes(problemId))
    ?? PIPELINE_CATEGORIES.find(category => PIPELINE_REFERENCES.some(reference => reference.problemId === problemId && reference.categoryId === category.id));
}
export function getPipelineCategoryProblems(category: PipelineCategory) {
  return PIPELINE_PROBLEMS.filter(problem => category.problemIds.includes(problem.id));
}
export function getPipelineCategoryReferences(category: PipelineCategory) {
  return PIPELINE_REFERENCES.filter(reference => reference.categoryId === category.id).map(reference => {
    const problem = PIPELINE_SOURCE_PROBLEMS.find(problem => problem.id === reference.problemId)!;
    const card = [...problem.papers, ...problem.prs].find(card => card.id === reference.cardId)!;
    return { ...reference, card };
  });
}
export function pipelineCategoryHref(categoryId: string, section: "guide" | "analysis") {
  const params = new URLSearchParams();
  if (section === "analysis") params.set("view", "analysis");
  else params.set("category", categoryId === "compute-communication" ? "operator" : categoryId);
  return PIPELINE_PATH + "?" + params.toString();
}
export function pipelineCardHref(problemId: string, cardId: string) {
  const entry = findAclGraphCardById(cardId, PIPELINE_SOURCE_PROBLEMS);
  const params = new URLSearchParams({ view: "analysis", problem: entry?.problem.id ?? problemId, card: cardId });
  return PIPELINE_PATH + "?" + params.toString();
}
export const pipelineStats = getAclGraphAnalysisStats(PIPELINE_PROBLEMS);
export const pipelineSections = [
  { id: "guide", label: "导引", search: "" },
  { id: "analysis", label: "专题剖析", search: "view=analysis" },
] as const;

export function resolvePipelineSearch(query: URLSearchParams) {
  const rawCard = query.get("card");
  const entry = rawCard ? findAclGraphCardById(rawCard, PIPELINE_SOURCE_PROBLEMS) : undefined;
  const rawProblem = query.get("problem");
  const canonicalProblem = rawProblem === "operator-lifetime" ? "operator-state" : rawProblem;
  const problemId = entry?.problem.id ?? PIPELINE_SOURCE_PROBLEMS.find(problem => problem.id === canonicalProblem)?.id;
  const section: "guide" | "analysis" = query.get("view") === "analysis" || entry || problemId ? "analysis" : "guide";
  const categoryId = query.get("category") === "compute-communication" ? "operator" : query.get("category");
  const requestedCategory = PIPELINE_CATEGORIES.find(category => category.id === categoryId);
  const category = (problemId ? getPipelineCategoryForProblem(problemId) : undefined) ?? (section === "guide" ? requestedCategory : undefined) ?? PIPELINE_CATEGORIES[0];
  const references = PIPELINE_REFERENCES.filter(reference => entry ? reference.cardId === entry.card.id : reference.problemId === problemId);
  const referenceSource = references.length && (entry || !PIPELINE_PROBLEMS.some(problem => problem.id === problemId))
    ? PIPELINE_SOURCE_PROBLEMS.find(problem => problem.id === problemId) : undefined;
  const boundaryReference = referenceSource ? {
    kind: "boundary" as const,
    topics: [...new Set(references.map(reference => reference.topic))],
    reasons: references.map(reference => reference.reason),
    problem: { ...referenceSource,
      papers: referenceSource.papers.filter(card => references.some(reference => reference.cardId === card.id)),
      prs: referenceSource.prs.filter(card => references.some(reference => reference.cardId === card.id)),
      relations: [],
      gap: {
        background: "这些材料原先收录于流水线专题，现按主要改动归入相邻专题参考。主要归属：" + [...new Set(references.map(reference => reference.topic))].join("；") + "。卡片原文、证据与状态保持原有记录，不计入本专题问题与材料统计。",
        existingLimitations: references.map(reference => reference.reason).join(" "),
        researchOpportunity: "本页不从这些参考材料新增流水线研究方向；相关请求调度、控制面或专家负载问题按对应专题处理。",
        keyTakeaway: "保留原始来源与旧链接，明确区分专题主材料和相邻背景。",
      },
    } as PipelineProblem,
  } : undefined;
  const guideCase = PIPELINE_GUIDE_CASES.some(item => item.problemId === problemId)
    ? PIPELINE_SOURCE_PROBLEMS.find(problem => problem.id === problemId) : undefined;
  const reference = boundaryReference ?? (guideCase ? {
    kind: "guide-case" as const,
    topics: ["主机与设备协同流水"],
    reasons: ["保留导引中的工程案例与原始详情，不计入本轮四个剖析问题及材料统计。"],
    problem: guideCase,
  } : undefined);
  const params = new URLSearchParams();
  for (const [key, value] of query) if (/^utm_/i.test(key)) params.append(key, value);
  if (section === "guide" && ["overview", "combination", "materials"].includes(query.get("section") ?? "")) params.set("section", query.get("section")!);
  if (section === "analysis") {
    params.set("view", "analysis");
    if (problemId) params.set("problem", problemId);
    if (entry) params.set("card", entry.card.id);
  }
  if (section === "guide" && requestedCategory) params.set("category", category.id);
  return { section, category, reference, params, needsNormalize: params.toString() !== query.toString(), hasTarget: Boolean(entry || problemId) };
}

export type PipelineScenario = "balanced" | "communication" | "contention";
export const pipelineScenarios = {
  balanced: { label: "资源互补", compute: 4, communication: 3, penalty: 0 },
  communication: { label: "通信占优", compute: 3, communication: 6, penalty: 0 },
  contention: { label: "资源争用", compute: 4, communication: 3, penalty: 5 },
} as const;
export type PipelineTask = { id: "compute-a" | "comm-a" | "compute-b" | "comm-b"; lane: "compute" | "communication"; batch: "A" | "B"; start: number; end: number };

/** Two independent microbatches, one compute engine and one communication engine.
 * Each batch's communication waits for its own compute. B can compute during A's communication.
 * penalty illustrates B's slowdown during overlap; it is not a measured backend model.
 */
export function buildPipelineSchedule(compute: number, communication: number, overlap: boolean, penalty = 0) {
  if (![compute, communication].every(n => Number.isFinite(n) && n > 0) || !Number.isFinite(penalty) || penalty < 0) {
    throw new RangeError("Pipeline durations must be positive and the overlap penalty nonnegative.");
  }
  const bStart = overlap ? compute : compute + communication;
  const bEnd = bStart + compute + (overlap ? penalty : 0);
  const commBStart = Math.max(compute + communication, bEnd);
  const tasks: PipelineTask[] = [
    { id: "compute-a", lane: "compute", batch: "A", start: 0, end: compute },
    { id: "comm-a", lane: "communication", batch: "A", start: compute, end: compute + communication },
    { id: "compute-b", lane: "compute", batch: "B", start: bStart, end: bEnd },
    { id: "comm-b", lane: "communication", batch: "B", start: commBStart, end: commBStart + communication },
  ];
  return { tasks, total: commBStart + communication };
}


export type StageTask = { stage: number; batch: number; start: number; end: number };
/** One forward pass of independent microbatches, fixed stage times, no transfer or autoregressive feedback cost. */
export function buildStageSchedule(durations: readonly number[], batches: number) {
  if (!durations.length || durations.length > 8 || durations.some(n => !Number.isFinite(n) || n <= 0)
    || !Number.isSafeInteger(batches) || batches < 1 || batches > 32) throw new RangeError("Invalid pipeline stage configuration.");
  const ends = durations.map(() => 0);
  const tasks: StageTask[] = [];
  for (let batch = 0; batch < batches; batch++) {
    let ready = 0;
    durations.forEach((duration, stage) => {
      const start = Math.max(ready, ends[stage]);
      const end = start + duration;
      tasks.push({ stage, batch, start, end });
      ends[stage] = end;
      ready = end;
    });
  }
  const total = Math.max(...ends);
  const work = batches * durations.reduce((sum, n) => sum + n, 0);
  return { tasks, total, serialTotal: work, idle: durations.length * total - work, utilization: work / (durations.length * total) };
}

export type OperatorPipelineTask = {
  id: string; batch: "A" | "B"; operation: "C1" | "K" | "C2";
  lane: "compute" | "communication"; start: number; end: number;
};
/** Fixed two-microbatch graph, existing kernels: C1 -> K -> C2 per batch.
 * The compute stream in the overlap plan runs C1(A), C1(B), C2(A), C2(B).
 * The communication stream preserves K(A), K(B). No kernel internals are modeled.
 */
export function buildOperatorPipelineSchedule(compute: number, communication: number, overlap: boolean, penalty = 0, consume = 1) {
  if (![compute, communication, consume].every(value => Number.isFinite(value) && value > 0)
    || !Number.isFinite(penalty) || penalty < 0) throw new RangeError("Invalid operator pipeline durations.");
  const tasks: OperatorPipelineTask[] = [];
  const add = (batch: "A" | "B", operation: "C1" | "K" | "C2", start: number, duration: number) => {
    const task: OperatorPipelineTask = { id: operation.toLowerCase() + "-" + batch.toLowerCase(), batch, operation,
      lane: operation === "K" ? "communication" : "compute", start, end: start + duration };
    tasks.push(task);
    return task.end;
  };
  const aCompute = add("A", "C1", 0, compute);
  const aComm = add("A", "K", aCompute, communication);
  if (!overlap) {
    const aConsume = add("A", "C2", aComm, consume);
    const bCompute = add("B", "C1", aConsume, compute);
    const bComm = add("B", "K", bCompute, communication);
    const end = add("B", "C2", bComm, consume);
    return { tasks, total: end };
  }
  // C1(B) starts while K(A) is running. Only this modeled overlap incurs the preset penalty.
  const bCompute = add("B", "C1", aCompute, compute + penalty);
  const aConsume = add("A", "C2", Math.max(bCompute, aComm), consume);
  const bComm = add("B", "K", Math.max(bCompute, aComm), communication);
  const end = add("B", "C2", Math.max(aConsume, bComm), consume);
  return { tasks, total: end };
}

export function buildStageTransferComparison(secondStageDuration = 3) {
  const durations = [3, 1, secondStageDuration];
  const pipeline = buildStageSchedule(durations, 2);
  const serialTasks: StageTask[] = [];
  let time = 0;
  for (let batch = 0; batch < 2; batch++) durations.forEach((duration, stage) => {
    serialTasks.push({ batch, stage, start: time, end: time + duration });
    time += duration;
  });
  return { durations, pipeline, serial: { tasks: serialTasks, total: time } };
}
