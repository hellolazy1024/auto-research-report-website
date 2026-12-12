import type { AclGraphPaperCard } from "./aclgraph-analysis";

const vibeServePdf = "https://arxiv.org/pdf/2605.06068v3";
const weaveLayerPdf = "https://arxiv.org/pdf/2612.03253v1";
const a2OptimizerPdf = "https://arxiv.org/pdf/2611.36831v1";
const arborPdf = "https://arxiv.org/pdf/2606.12563v2";
const simthesizerPdf = "https://arxiv.org/pdf/2608.24650v2";
const roofLangPdf = "https://arxiv.org/pdf/2609.12551v2";
const sweServePdf = "https://arxiv.org/pdf/2609.26777v1";

export const sweServe: AclGraphPaperCard = {
  id: "swe-serve",
  kind: "paper",
  paperId: "arxiv:2609.26777",
  arxivId: "2609.26777v1",
  title: "SWE-Serve: Benchmarking Agentic Engineering For Production Inference Serving",
  authors: ["Jennifer Williams", "Dave Farris", "Jeff Farris", "Jiantao Jiao"],
  url: sweServePdf,
  venueOrYear: "2026", venueName: "", venueTier: "preprint", publicationStatus: "preprint", readDepth: "fulltext",
  summaryLine: "用生产仓库任务比较组件通过与真实服务通过，检验 Agent 补丁是否能进入运行路径。",
  problem: {
    scenario: "推理补丁可能同时修改模型加载、路由、内存和公开服务 API。",
    existingGap: "基于组件和集成的测试可接受能够编译、单独运行的实现，真实模型和服务过程仍可能失败。",
    impact: "如果只跑局部测试，估算的 Agent 产出会高于可以进入生产路径的结果。",
  },
  method: {
    keyIdea: "从 SGLang 的真实变更构建 53 道任务，用隐藏功能、回归及适用时的性能门槛核验，用已知参考和空补丁检查任务。",
    designPoints: [
      { title: "运行公开服务路径", challengeAddressed: "查出局部检查遗漏的行为", mechanism: "在适用任务里实际拉起服务、加载模型，经公开请求或评测接口测行为。" },
      { title: "对同一批补丁做测试消融", challengeAddressed: "量化服务验收的额外筛选", mechanism: "固定 Agent 补丁与其他用例，比较移除服务级测试前后的通过率。另对部分任务作匹配的非服务测试移除对照。" },
    ],
  },
  effectsAndLimits: {
    performanceSummary: "19 道有模型服务验收的任务、627 个补丁在完整验证下通过率为 45.9%，从同批评分中移除服务测试后为 69.4%，差约 23.4 个百分点。",
    experimentalConditions: "53 个仓库级任务覆盖六类推理工程。使用 CPU 或单张 H100，整体结果按论文的 Agent 配置与任务集统计。",
    limitations: "研究测生产推理工程任务的功能可用性及适用情形下的性能门槛。多卡、长期服务和 RSI 继承的收益需要另外测量。",
    engineeringApplicability: "可以用真实模型加载、公开服务 API、隐藏回归及接受和拒绝样本共同训练和维护独立验收。",
  },
  evidenceRefs: [
    { refId: "SW1", section: "§3–4，生产任务来源和验证器", quoteExcerpt: "原文转述。包含面向 SGLang 的推理功能、运行时和接口任务，并用已知补丁检查评测判据。", metrics: ["53 个任务，CPU 或单 H100"], sourceUrl: `${sweServePdf}#page=3` },
    { refId: "SW2", section: "§5.2、图 2，服务测试消融", quoteExcerpt: "原文转述。保持候选不变，只移除模型服务测试的计分，比较通过率。", metrics: ["19 题，627 个补丁，45.9% vs. 69.4%"], sourceUrl: `${sweServePdf}#page=8` },
  ],
};

export const engineArchitecturePapers: readonly AclGraphPaperCard[] = [
  {
    id: "vibeserve",
    kind: "paper",
    paperId: "arxiv:2605.06068",
    arxivId: "2605.06068v3",
    title: "VibeServe: Can AI Agents Build Bespoke LLM Serving Systems?",
    authors: ["Keisuke Kamahori", "Shihang Li", "Simon Peter", "Baris Kasikci"],
    url: vibeServePdf,
    venueOrYear: "2026",
    venueName: "",
    venueTier: "preprint",
    publicationStatus: "preprint",
    readDepth: "fulltext",
    summaryLine: "外层保留系统设计，内层实现、剖析与验证，为特定模型、硬件和请求负载合成服务引擎。",
    problem: {
      scenario: "新模型上线时，模型结构、设备通信和请求形态可能都超出通用引擎的默认配置。",
      existingGap: "调单个内核或配置无法同时搜索缓存布局、调度、执行图和跨卡协作。",
      impact: "卸载、缓存和并行方式的交互可能掩盖局部收益，所需的软件栈也可能尚未支持目标硬件。",
    },
    method: {
      keyIdea: "面向真实服务目标做两层迭代。外层选择有前景的系统设计，内层用代码实现设计并经过正确性和服务测速。",
      designPoints: [
        { title: "跨轮保存设计和实现", challengeAddressed: "让后续搜索利用已有发现", mechanism: "依据系统测量和过往设计提出新方案，内层跑诊断和实现，保存设计、代码与结果供后续轮次选择。" },
        { title: "用请求行为评估系统", challengeAddressed: "量化多处改动的组合效果", mechanism: "在选定工作负载下核验模型输出并提高请求压力，测量该目标所需的吞吐、延迟或满足 SLO 的有效吞吐。" },
      ],
    },
    effectsAndLimits: {
      performanceSummary: "4×MI300A 的多轮聊天实验中，Qwen3.5-397B-A17B-MXFP4 达到 2,242 tok/s 峰值 Goodput，对移植并调优的 SGLang（961 tok/s）为 2.33×。双方均由 Agent 优化且墙钟预算同为 105 小时时，峰值 Goodput 比为 1.37×。",
      experimentalConditions: "Goodput 在此指满足 p95 TTFT ≤ 10 s、p95 TPOT ≤ 250 ms 的响应的 token 吞吐。比较各系统随负载提升得到的峰值，双方启用 MTP 且 k=3。§4.2 另报告 H100 上 Llama-3.1-8B 常规服务的性能与通用引擎接近。",
      limitations: "原版 SGLang 无法在这套 MI300A 配置服务该模型，表中基线先经兼容修复。等墙钟预算比较的实际成本还有差别，结果对应指定负载。",
      engineeringApplicability: "适合研究缓存与调度、通信和执行图如何联合优化。部署时应使用同模型、同 SLO 的独立流量复核。",
    },
    evidenceRefs: [
      { refId: "VS1", section: "§3 系统设计与实现的两层搜索", quoteExcerpt: "原文转述。系统设计及实现跨轮积累，代码通过正确性检查后测量运行效果。", metrics: [], sourceUrl: `${vibeServePdf}#page=4` },
      { refId: "VS2", section: "§4.2 图 4、附录 B 图 8", quoteExcerpt: "原文转述。作者分别给出对照调优基线和相同墙钟预算下从已有引擎出发的试验。", metrics: ["4×MI300A，2,242 vs. 961 tok/s 峰值 Goodput", "105 小时对照，1.37×"], sourceUrl: `${vibeServePdf}#page=7` },
      { refId: "VS3", section: "VibeSys 论文配套仓库", quoteExcerpt: "作者公开多 Agent 系统生成框架和可复现的场景入口。", metrics: [], sourceUrl: "https://github.com/uw-syfi/vibesys" },
    ],
  },
  {
    id: "weavelayer",
    kind: "paper",
    paperId: "arxiv:2612.03253",
    arxivId: "2612.03253v1",
    title: "WeaveLayer: A General-Purpose Inference Framework Designed to Be Built by Coding Agents",
    authors: ["Weiliang Liu"],
    url: weaveLayerPdf,
    venueOrYear: "2026",
    venueName: "",
    venueTier: "preprint",
    publicationStatus: "preprint",
    readDepth: "fulltext",
    summaryLine: "在可复用的通用推理框架里，让 Agent 用局部代码实现、审核和优化模型，由人决定方向与架构。",
    problem: {
      scenario: "一个推理框架要接入不同架构的模型，也要允许 Agent 独立修改各自的执行路径。",
      existingGap: "模型细节若渗入调度、缓存和运行器，局部需求会扩展成跨框架修改，后续 Agent 难以审查所有影响。",
      impact: "新模型接入成本变高，反复生成的补丁和文档会增加同行审查与测试负担。",
    },
    method: {
      keyIdea: "将计算和模型相关细节封装为自包含的 Op，让共享运行器依照统一接口组织执行。人设定目标和架构，Agent 承担实现、独立审查、调试与重构。",
      designPoints: [
        { title: "将模型约束留在局部路径", challengeAddressed: "减少新增模型的跨模块改动", mechanism: "模型由 Op 组合，Op 声明与运行相关的需求，运行器管理公共执行、批处理及设备资源。" },
        { title: "用盲回放检验可复用经验", challengeAddressed: "避免把单次故障的表面症状写成规则", mechanism: "让未见过原修复的 Agent 按提炼的技能重做原任务，核对可归因的成功。文中也记录了无效测试如何被审计发现。" },
      ],
    },
    effectsAndLimits: {
      performanceSummary: "在 DeepSeek-V4.1-Flash、GB300 和 AgentX 的等交互速率前沿对照中，作者报告聚合部署的每 GPU 吞吐中位领先幅度为 vLLM +144%、SGLang +70%，分离部署为 +15% 和 +21%。",
      experimentalConditions: "比较截至 2026-11-09 的 InferenceX 官方结果。交互速率以每用户输出 tok/s 衡量，表 3 有同布局实测，表 4 报前沿插值。",
      limitations: "表 4 的分离前沿由两个 WeaveLayer 测点插值，领先幅度与等布局差异的口径不同。研究保留人工方向与架构决策，服务结果无法单独归因到 Agent 或框架结构。",
      engineeringApplicability: "适用于需要共享通用运行器、以模型局部代码扩展的框架。跨模型复用可用扩展范围、盲回放和独立服务测量一起验证。",
    },
    evidenceRefs: [
      { refId: "WL1", section: "§3 架构、§4.6 技能与盲回放", quoteExcerpt: "原文转述。共享运行器按 Op 的接口工作，复用技能要由独立 Agent 在旧任务上回放。", metrics: [], sourceUrl: `${weaveLayerPdf}#page=6` },
      { refId: "WL2", section: "§5.1–5.2、表 3–4 与附录 C", quoteExcerpt: "原文转述。同布局对照与等交互速率前沿是两种比较。后者包含插值。", metrics: ["4 个中位领先幅度来自表 4", "GB300，DeepSeek-V4.1-Flash，InferenceX AgentX"], sourceUrl: `${weaveLayerPdf}#page=10` },
    ],
  },
  {
    id: "rooflang",
    kind: "paper",
    paperId: "arxiv:2609.12551",
    arxivId: "2609.12551v2",
    title: "RoofLang: Enabling AI-Driven Architecting of LLM Inference Systems",
    authors: ["Ziyue Yang", "Yuting Jiang", "Lei Qu", "Peng Cheng"],
    url: roofLangPdf,
    venueOrYear: "2026", venueName: "", venueTier: "preprint", publicationStatus: "preprint", readDepth: "fulltext",
    summaryLine: "用可验证的图变换与硬件性能模型搜索并行、算子和通信架构，生成值得上机实现的方案。",
    problem: {
      scenario: "想改变专家分布或流水划分时，必须先决定设计，再承担写代码和部署的成本。",
      existingGap: "基于现成引擎的剖析适合看当前瓶颈，候选空间有时受现有的数据布局和执行路径约束。",
      impact: "需要多次深度改写才能比较新设计，难以在实现前筛除不合理的内存和通信代价。",
    },
    method: {
      keyIdea: "在 RoofLang 领域特定语言中表示工作负载。Agent 应用保语义的图变换，再用以硬件和网络参数为输入的分析模型评估。",
      designPoints: [
        { title: "用图表示可搜索的设计", challengeAddressed: "让设计变更可以校验和回退", mechanism: "在图上表达算子、设备划分与通信，对并行拆分和消除冗余通信等操作提供带前提的改写原语。" },
        { title: "按硬件约束筛选候选", challengeAddressed: "量化改变分布策略的代价", mechanism: "估算分片、带宽、数据搬运与设备容量的影响，跨多个输入长度和批量条件比较解。" },
      ],
    },
    effectsAndLimits: {
      performanceSummary: "作者的 B300 分析模型中，DeepSeek V4 Pro 在 8 卡、8K Prefill 的专家分片方案预测吞吐与交互速率提升 6.23%。16 卡、1M Prefill 的节点内专家复制方案预测两项提升 50.1%。",
      experimentalConditions: "两个例子分别在 batch 512 与 batch 1，图变换保留专家语义。数字来自 RoofLang 的架构性能模型。",
      limitations: "实际端到端收益受内核效率、排队、通信实现与运行时开销影响，架构预测需要落地测量。",
      engineeringApplicability: "可在动引擎代码前发现有潜力的跨层设计，再由真机结果校准性能模型。",
    },
    evidenceRefs: [
      { refId: "RL1", section: "表 2，保语义的图变换", quoteExcerpt: "原文转述。通过显式的变换及适用条件搜索算子与跨设备执行安排。", metrics: [], sourceUrl: `${roofLangPdf}#page=4` },
      { refId: "RL2", section: "§3.2，持续优化 Agent 的推理架构案例", quoteExcerpt: "原文转述。节点内部处理路由可以减少跨节点通信，同时增加部分权重流量。", metrics: ["B300 分析模型，例子预测 +6.23% 与 +50.1%"], sourceUrl: `${roofLangPdf}#page=10` },
      { refId: "RL3", section: "RoofLang 开源实现", quoteExcerpt: "作者提供语言和分析工具的运行说明。", metrics: [], sourceUrl: "https://github.com/yzygitzh/rooflang" },
    ],
  },
];

export const optimizationBudgetPapers: readonly AclGraphPaperCard[] = [
  {
    id: "a2optimizer",
    kind: "paper",
    paperId: "arxiv:2611.36831",
    arxivId: "2611.36831v1",
    title: "A2Optimizer: Accelerating Time-to-Efficiency of LLM Serving with Agents",
    authors: ["Taekwon Lee", "Kyoungho Jeun", "Hyeseong Kim", "Jiin Kim", "Gunho Park", "Byeongjun Shin", "Seungjun Lee", "Wontak Ryu", "Seunghyun Lee", "Deukwoong Woo", "Woong Park", "Minyoung Kim", "Baeseong Park", "Dongsoo Lee", "Minsoo Rhu"],
    url: a2OptimizerPdf,
    venueOrYear: "2026",
    venueName: "",
    venueTier: "preprint",
    publicationStatus: "preprint",
    readDepth: "fulltext",
    summaryLine: "CPU 上的 A2Sim 筛掉低潜力候选，批量安排真机验证，衡量达到已实测性能目标所用时间。",
    problem: {
      scenario: "多个 Agent 并行修改引擎和配置时，设备预热和并发负载扫描让候选长时间等待。",
      existingGap: "所有候选都串行占用同一套卡进行全量服务压测。影响范围很小的变更也要承担相近的测量成本。",
      impact: "优化速度受真机队列限制，给 Agent 增加并行槽位的收益打折。",
    },
    method: {
      keyIdea: "让 A2Sim 在 CPU 上提供吞吐与交互速率反馈。对无法可信模拟的变更升级到真机，并把优先候选成批测量。",
      designPoints: [
        { title: "按候选类型建模", challengeAddressed: "让修改配置、调度和内核的候选得到可比反馈", mechanism: "用目标设备校准和请求轨迹重放供仿真查询，必要时接入调度代码或测量模型缺失的路径。" },
        { title: "仿真结果指导排队", challengeAddressed: "缩短真机空转和候选等待", mechanism: "多个试验槽异步工作，使用仿真排序。以目标服务器实测更新已证实的进度，仿真预测先用于筛选。" },
      ],
    },
    effectsAndLimits: {
      performanceSummary: "四个模型中，达到各自已实测吞吐目标所需时间为基线的 1/1.1 至 1/15.1，时间加速比的几何平均为 3.9×。GLM-5.3-Flash 为 12.8 → 4.3 小时，DeepSeek-V4.1-Flash 为 23.3 → 5.2 小时。",
      experimentalConditions: "双方使用同一初始配置、Agent、目标服务器与 24 小时墙钟预算。图 10 的目标通常取基线在 24 小时内达到的最高每 GPU 吞吐，按各模型指定并发计算。",
      limitations: "最快达到目标的 Qwen3.8-Flash-Next 对照目标只比初始配置高约 5%。节约的时间受仿真校准质量、批量排程和目标性能门槛影响。",
      engineeringApplicability: "适合真机资源紧张且要试验大量候选的场景。记录预测与实测的差值及需要升级上机的变更，才能判断筛选价值。",
    },
    evidenceRefs: [
      { refId: "A21", section: "§3.2–3.4、表 1 仿真覆盖与上机策略", quoteExcerpt: "原文转述。模拟器覆盖多类变更，无法由现有模型判断的候选交给目标服务器。", metrics: [], sourceUrl: `${a2OptimizerPdf}#page=8` },
      { refId: "A22", section: "§4–5.1、表 2 与图 10", quoteExcerpt: "原文转述。吞吐目标以真机为判据，图中记录首次达到目标的时间。", metrics: ["24 小时墙钟预算，4 个模型", "达到目标时间加速比的几何平均 3.9×"], sourceUrl: `${a2OptimizerPdf}#page=12` },
    ],
  },
  {
    id: "arbor",
    kind: "paper",
    paperId: "arxiv:2606.12563",
    arxivId: "2606.12563v2",
    title: "Arbor: How Search Policy Shapes Agent Behavior in System Optimization",
    authors: ["Neha Prakriya", "Chaojun Hou", "Zheng Gong", "Huasha Zhao", "Yanyuan Qin", "Chris Cai", "Xi Zhao", "Zhenyu Gu", "Emad Barsoum"],
    url: arborPdf,
    venueOrYear: "2026",
    venueName: "",
    venueTier: "preprint",
    publicationStatus: "preprint",
    readDepth: "fulltext",
    summaryLine: "把推理热点组织成优化树，在相同 Agent、工具和验收条件下比较三种搜索策略与自主选择。",
    problem: {
      scenario: "引擎同时有框架调度、通信、KV 管理和算子等多类可优化的热点。",
      existingGap: "Agent 拿到同样的 profiler 输出，可能反复尝试单一方向，也可能太快放弃可继续深入的路径。",
      impact: "最终收益受搜索顺序影响，要在相同预算下区分探索广度、深度与组合收益。",
    },
    method: {
      keyIdea: "用包含当前测量和结果的优化树表示搜索空间，将目标分配策略与实现、回滚和评估的执行环境分开。",
      designPoints: [
        { title: "比较分配策略", challengeAddressed: "控制工程工具与信息输入", mechanism: "bandit 依据已有反馈分配尝试，sweep 连续深挖一个分支，swarm 并行探索并择优继承，基线由 Agent 自行选择目标。" },
        { title: "用同一验收决定继承", challengeAddressed: "比较可累计的服务收益", mechanism: "每次变更在隔离环境运行，以正确性和端到端测速决定是否保留，失败回退到此前基线。" },
      ],
    },
    effectsAndLimits: {
      performanceSummary: "图 3 的 12 小时消融中，bandit、sweep、swarm 平均最佳吞吐增益分别为 +30.1%、+26.4%、+33.4%，自主选择目标的对照为 +14.0%。",
      experimentalConditions: "DSv4.1-Flash，4×AMD MI355X、TP4，AgentX 600 秒代理轨迹，并发 32。每策略四次，Agent、执行环境和验证一致，另有完整轨迹的生产模型结果。",
      limitations: "按模型、瓶颈和负载划分的优化树会影响结论。延长预算后该对照也达到了约 +30%，文中现象主要衡量预算约束下的搜索效率。",
      engineeringApplicability: "可比较已有设备台账和失败档案能否帮助分配下一轮任务。报告预算、端到端收益及采用与拒绝的候选数。",
    },
    evidenceRefs: [
      { refId: "AB1", section: "§3 优化树、验证和候选分配", quoteExcerpt: "原文转述。树记录优化类别与运行进度，执行层负责隔离、试验、保留和回退。", metrics: [], sourceUrl: `${arborPdf}#page=4` },
      { refId: "AB2", section: "§4.2 图 3、附录表 2", quoteExcerpt: "原文转述。用同 Agent 和工具比较结构化分配与自主选择，另观察继续运行的对照。", metrics: ["DSv4.1-Flash，12 小时，4 次/策略", "+30.1% / +26.4% / +33.4% / +14.0%"], sourceUrl: `${arborPdf}#page=7` },
    ],
  },
  {
    id: "simthesizer",
    kind: "paper",
    paperId: "arxiv:2608.24650",
    arxivId: "2608.24650v2",
    title: "Simthesizer: An Agent-Driven Simulation Framework for LLM Serving Systems",
    authors: ["Wonung Kim", "Hyunmin Choi", "Minsu Kim", "Jaehong Cho", "Yeongwook Kim", "Jongse Park"],
    url: simthesizerPdf,
    venueOrYear: "2026",
    venueName: "",
    venueTier: "preprint",
    publicationStatus: "preprint",
    readDepth: "fulltext",
    summaryLine: "用 Agent 扩展可组合的服务仿真图，测量新增推理机制的预测与真机执行之间的差距。",
    problem: {
      scenario: "引擎加入推测解码、KV 量化或混合模型时，用于筛选优化的仿真器也要理解这种变化。",
      existingGap: "固定仿真组件之间关系紧密，单个新机制可能同时改变执行顺序、资源模型与调度。",
      impact: "仿真更新慢或预测偏差过大时，开发环节难以信任模拟结果。",
    },
    method: {
      keyIdea: "用动态有向无环图组合服务与控制流程。Agent 根据功能规格、剖析数据和测试迭代扩展。",
      designPoints: [
        { title: "让调度和执行共同进入仿真图", challengeAddressed: "对新系统机制做局部建模", mechanism: "以统一的模块接口描述调度决策、计算、通信及依赖，动态构造实际工作流。" },
        { title: "记录扩展的预测误差", challengeAddressed: "发现模拟器对新机制的偏差", mechanism: "向多个仿真器提供相同 Agent、规格与设备数据，以真实引擎运行结果核对吞吐和延迟。" },
      ],
    },
    effectsAndLimits: {
      performanceSummary: "KV 量化、推测解码和混合 Mamba 三个功能扩展任务中，平均吞吐预测误差为 2.51%，用现有两套仿真器扩展的对照平均为 6.03%。",
      experimentalConditions: "作者使用相同 Agent 和工具扩展 Simthesizer、LLMServingSim2.0 与 Vidur，并对照 vLLM 真机服务。延迟误差按指标另报。",
      limitations: "2.51% 是三项扩展的平均吞吐误差，覆盖指定工作负载。延迟、不同到达过程和新硬件需要另行校准。",
      engineeringApplicability: "可用于扩展和校准服务仿真器，辅助筛选引擎候选，同时保留真机正确性和发布验收。",
    },
    evidenceRefs: [
      { refId: "SI1", section: "§III–V 模块化仿真及 Agent 扩展方法", quoteExcerpt: "原文转述。工作流的控制决策和设备执行可通过可组合节点表达。", metrics: [], sourceUrl: `${simthesizerPdf}#page=4` },
      { refId: "SI2", section: "§VII Q2 与图 10", quoteExcerpt: "原文转述。三套仿真器以相同试验条件扩展，对照真机的生成吞吐和延迟。", metrics: ["3 项扩展任务，吞吐预测平均误差 2.51% vs. 6.03%"], sourceUrl: `${simthesizerPdf}#page=11` },
      { refId: "SI3", section: "作者公开的仿真器与扩展工作流", quoteExcerpt: "项目仓库提供模拟器、依赖与实验说明。", metrics: [], sourceUrl: "https://github.com/casys-kaist/Simthesizer" },
    ],
  },
];
