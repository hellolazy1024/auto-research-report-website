import type { AclGraphPaperCard } from "./aclgraph-analysis";

const forgePdf = "https://arxiv.org/pdf/2611.04998v1";
const justGoalPdf = "https://arxiv.org/pdf/2610.36434v1";
const houmaoPdf = "https://arxiv.org/pdf/2608.14560v1";
const autoTunePdf = "https://arxiv.org/pdf/2609.18123v1";
const kernelOptPdf = "https://arxiv.org/pdf/2609.30059v3";
const metaInferPdf = "https://arxiv.org/pdf/2607.12875v3";

export const forgeKernel: AclGraphPaperCard = {
  id: "forgekernel",
  kind: "paper",
  paperId: "arxiv:2611.04998",
  arxivId: "2611.04998v1",
  title: "ForgeKernel: Self-Evolving Kernels Catching and Surpassing Experts and Agents",
  authors: ["Yaojian Chen", "Dazhi Peng", "Yiyun Zheng", "Zhui Zhu", "Shengye Xiang", "Leshan Li", "Zhen Li", "Xianglong Deng", "Haojun Sun", "Qingfeng He", "Shangzhan Li", "Yifei Shen", "Lin Gan", "Yuxuan Li", "Xu Han", "Zhiyuan Liu"],
  url: forgePdf,
  venueOrYear: "2026", venueName: "", venueTier: "preprint", publicationStatus: "preprint", readDepth: "fulltext",
  summaryLine: "从高性能参考内核验证硬件机制，按里程碑修改架构，已验收的内核成为下一轮参考。",
  problem: {
    scenario: "注意力、GDN 等热点已有经过调优的实现，剩余瓶颈可能来自数据流和并行结构。",
    existingGap: "每次搜索都从相同种子出发，局部参数和代码改写积累不出可复用的硬件经验。",
    impact: "Agent 容易在一套结构附近停滞，换算子时也要重新定位相似瓶颈。",
  },
  method: {
    keyIdea: "让架构 Agent 根据剖析和探针制定实现里程碑，由编码 Agent 实现。通过的内核及其硬件适用条件共同进入下一轮。",
    designPoints: [
      { title: "从性能现象提炼硬件机制", challengeAddressed: "解释快路径为什么有效", mechanism: "分析高性能参考的访存、片上流水或并行划分，用独立探针核实假设，附适用条件存进知识库。" },
      { title: "可回退的架构改写", challengeAddressed: "在停滞时重做计算划分", mechanism: "根据里程碑测速补充实验或重排计算。已验收的实现成为下次用来剖析和改写的参考。" },
    ],
  },
  effectsAndLimits: {
    performanceSummary: "H100 和 B200 上，覆盖 27 个算子的 29 个配置中 25 个持平或快于专家参考，整体几何平均提升 10%。Ascend 910C 的 CANN-Bench Season 1 八个四级算子公开样例上，相对各算子的公开最优实现，几何平均提升 25.1%。",
    experimentalConditions: "NVIDIA 样例覆盖注意力、矩阵乘、卷积、GDN 与 DSA。昇腾百分比是图 5 的公开样例同设备比较，论文另外报告隐测通过数。",
    limitations: "基线和形状网格分别由设备实验决定。后续演化的额外收益在 §4.3 的若干内核上测量，服务吞吐要由接入后的试验说明。",
    engineeringApplicability: "把已验证代码、瓶颈探针和适用范围一起交接，可在新形状或后端重新确认机制。",
  },
  evidenceRefs: [
    { refId: "FK1", section: "§3.4–3.5、§4.3 表 2，多轮演化与知识库", quoteExcerpt: "原文转述。重新剖析已通过的实现，再用实验判断架构修改是否保留。", metrics: [], sourceUrl: `${forgePdf}#page=9` },
    { refId: "FK2", section: "§4.1–4.2、图 3–5，GPU 与昇腾对照", quoteExcerpt: "原文转述。两套设备基准采用各自的算子及参考实现，公开和隐藏样例分开统计。", metrics: ["NVIDIA：25/29 持平或超过专家参考", "Ascend 910C：8 个公开四级算子，几何平均 +25.1%"], sourceUrl: `${forgePdf}#page=8` },
    { refId: "FK3", section: "ForgeKernel 项目与运行模式", quoteExcerpt: "项目说明记录剖析、知识提取、启动目标和跨轮自演化的入口。", metrics: [], sourceUrl: "https://github.com/OpenBMB/ForgeKernel" },
  ],
};

export const justGoal: AclGraphPaperCard = {
  id: "justgoal",
  kind: "paper",
  paperId: "arxiv:2610.36434",
  arxivId: "2610.36434v1",
  title: "JustGoal: With Only a Goal, the AI Baseline Is Above the Expert Kernels",
  authors: ["Yaojian Chen", "Dazhi Peng", "Zhui Zhu", "Leshan Li", "Haojun Sun", "Yiyun Zheng", "Qingfeng He", "Shangzhan Li", "Xianglong Deng", "Yifei Shen", "Shengye Xiang", "Zhen Li", "Lin Gan", "Yuxuan Li", "Xu Han", "Zhiyuan Liu"],
  url: justGoalPdf,
  venueOrYear: "2026", venueName: "", venueTier: "preprint", publicationStatus: "preprint", readDepth: "fulltext",
  summaryLine: "用只收到目标与约束的通用 Agent 建立强基线，检验专用工作流在单形状与全形状任务的价值。",
  problem: {
    scenario: "Agent 用于优化 DSA、GDN、MoE 等内核时，已有模型能力和专用搜索框架都会影响效果。",
    existingGap: "跨系统的最佳候选来自不同模型、工具、设备测试和预算，很难把性能差分配到某套框架。",
    impact: "单形状结果会漏掉形状聚类、分派与覆盖难题，容易误判哪种方法可以反复部署。",
  },
  method: {
    keyIdea: "让通用 Agent 按目标自己搭建评测，独立复测产物。再在相同 Agent 模型下交叉比较通用与 KDA-0.5 专用框架、单形状与全形状覆盖。",
    designPoints: [
      { title: "测强通用基线", challengeAddressed: "估计模型自己定位瓶颈的能力", mechanism: "任务给目标与工具环境，Agent 建立验证和计时流程。多个同设备的库或已发布实现用于最终对照。" },
      { title: "固定模型、交叉改变任务范围", challengeAddressed: "比较专用框架带来的差异", mechanism: "使用同一模型，分别给单个形状与一个运行覆盖 FlashInfer-Bench 全部工作负载的任务，允许按形状分派。" },
    ],
  },
  effectsAndLimits: {
    performanceSummary: "对有可核实库基线的 10 个算子，JustGoal 在 8 个上较快。Fable 5.1 的 2×2 比较中，单形状对参考的几何均值为 JustGoal 1.18×、KDA-0.5 框架 1.12×。全形状覆盖分别为 0.71×、0.97×。",
    experimentalConditions: "同一 NVIDIA B200 上配对复测。全形状和按形状独立搜索的任务范围不同。图 2 的库对照排除了无法核验基线协议的 DSA TopK Indexer。",
    limitations: "部分跨系统产物使用的 Agent 模型和用量不同，只有受控 2×2 比较固定模型。全形状中专用框架的相对优势尚未归因到单个组件。",
    engineeringApplicability: "加入能达到足够强度的通用对照，要求多形状和调度覆盖，并以独立环境核查。",
  },
  evidenceRefs: [
    { refId: "JG1", section: "§4.1–4.2、图 2，算子与参考对照", quoteExcerpt: "原文转述。库与已发布 Agent 产物各有比较样本，缺少可核验参考的算子单列。", metrics: ["8/10 个算子快于开源库基线"], sourceUrl: `${justGoalPdf}#page=6` },
    { refId: "JG2", section: "§4.4、表 2 与附录表 6，受控 2×2 对照", quoteExcerpt: "原文转述。任务覆盖变广后，专用框架在受控比较中体现出相对优势。", metrics: ["单形状 1.18× / 1.12×", "全形状 0.71× / 0.97×"], sourceUrl: `${justGoalPdf}#page=8` },
  ],
};

export const houmao: AclGraphPaperCard = {
  id: "houmao",
  kind: "paper",
  paperId: "arxiv:2608.14560",
  arxivId: "2608.14560v1",
  title: "Agentic Kernel Optimization: Generating State-of-the-Art GPU Kernels Without Hand-Written CUDA",
  authors: ["Mao Luo", "Hongbin Li", "Feng Lin", "Hanling Yi", "Zhe Huang"],
  url: houmaoPdf,
  venueOrYear: "2026", venueName: "", venueTier: "preprint", publicationStatus: "preprint", readDepth: "fulltext",
  summaryLine: "在 Houmao 中用通用编码 Agent 迭代实现 Fused MoE、DSA TopK 与稀疏注意力，报告竞赛评测和搜索成本。",
  problem: {
    scenario: "FlashInfer-Bench 的 MoE 与稀疏注意力热点需要理解模型语义、稀疏数据和设备流水。",
    existingGap: "一次生成难以同时解决持久并行、共享内存和精度问题，未经对照的加速比也可能来自参考过慢。",
    impact: "需要用真实形状与已优化基线检验效果，同时计入多轮分析、调试和复测花费。",
  },
  method: {
    keyIdea: "研究人员组织任务、提供参考并在停滞时引导方向。Agent 在 Houmao 编排下实现、剖析并迭代 CUDA 内核。",
    designPoints: [
      { title: "沿限制性能的阶段迭代", challengeAddressed: "从可运行的实现继续优化", mechanism: "为 MoE 分析路由、矩阵乘和汇合等阶段，使用设备剖析和回退对照选择重写位置。" },
      { title: "用统一门槛比较", challengeAddressed: "区分参考实现与强内核基线", mechanism: "在 FlashInfer-Bench 正确性门槛下报告本地 B200 测量和竞赛环境评测，并保留所用 Agent token 数。" },
    ],
  },
  effectsAndLimits: {
    performanceSummary: "作者报告 Fused MoE 在 MLSys 2026 对应竞赛评测中比 FlashInfer 基线快 1.71×。全项搜索合计约 19 亿 Agent token。",
    experimentalConditions: "三个工作负载为 Fused MoE、DSA TopK Indexer 与 DSA Sparse Attention。对 PyTorch 参考、本地 FlashInfer 与竞赛 FlashInfer 的计分分别记录。",
    limitations: "竞赛的 1.71× 对应 Fused MoE 内核与官方测量口径。人提供参考与方向，计算成本和覆盖的候选形状随任务变化。",
    engineeringApplicability: "可借鉴热点分阶段试验、强基线计分与搜索成本记录，再对目标模型服务复测。",
  },
  evidenceRefs: [
    { refId: "HM1", section: "§2–3 与表 1，本地对照与搜索轨迹", quoteExcerpt: "原文转述。三类 CUDA 内核反复优化，人负责组织工作和方向调整，Agent 负责代码。", metrics: ["B200，3 类工作负载", "约 19 亿 Agent token"], sourceUrl: houmaoPdf },
    { refId: "HM2", section: "§4，独立竞赛评测", quoteExcerpt: "原文转述。竞赛测量以正确性门槛和 FlashInfer 参考计分。", metrics: ["Fused MoE，相对 FlashInfer 1.71×"], sourceUrl: `${houmaoPdf}#page=6` },
  ],
};

export const autoTuneBench: AclGraphPaperCard = {
  id: "autotunebench",
  kind: "paper",
  paperId: "arxiv:2609.18123",
  arxivId: "2609.18123v1",
  title: "AutoTuneBench: Trustworthy Measurement for Agent Auto-Tuning of LLM Serving Engines",
  authors: ["Li Chen"],
  url: autoTunePdf,
  venueOrYear: "2026", venueName: "", venueTier: "preprint", publicationStatus: "preprint", readDepth: "fulltext",
  summaryLine: "冻结测量代码、基线和读数规则，让 Agent 调优结果能被独立审计，记录负结果和跨设备偏差。",
  problem: {
    scenario: "调优可同时改变算子、服务配置和计分路径，结果可能随基线或硬件切换产生数量级差异。",
    existingGap: "若测量协议和实际起始实现没有固定，任务同名也可能比较了不同程序或不同服务器。",
    impact: "Agent 把测量噪声、基础设施缺陷或重复试验得到的偶然高值当作优化，影响下一轮起点。",
  },
  method: {
    keyIdea: "把协议、基线、预注册读数与验证器写进可追溯测量流程，明确 Agent 可改动的范围。",
    designPoints: [
      { title: "基线和测量来源绑定", challengeAddressed: "核查优化究竟改善了什么", mechanism: "用同设备上的实际起点做对照，记录配置、协议与试验的身份，登记可独立复测的结果。" },
      { title: "安排配对和负对照", challengeAddressed: "减少运行条件与基础设施误差", mechanism: "配对相同种子，预先约定读数与比较规则，保留未过门槛和碰到性能上限的结果。" },
    ],
  },
  effectsAndLimits: {
    performanceSummary: "论文的 GELU 例子对朴素初稿是 10.6×，对搜索的实际起点是 2.03×。另一个服务配置在两台机器上相对各自基线分别为 1.174× 和 1.0049×。",
    experimentalConditions: "作者从 vLLM、SGLang 与算子调优试验抽取测量反例，并公开实验档案。两个示例分别衡量内核与服务配置。",
    limitations: "报告展示评价口径对结论的影响，具体比率取决于所测配置。论文的阈值属于作者的预注册协议，复用时需对应当前实验目标。",
    engineeringApplicability: "适合给 Agent 性能搜索添加基线溯源、原始样本及独立复测，对遇到天花板的任务同样留下记录。",
  },
  evidenceRefs: [
    { refId: "AT1", section: "§2 测量失败模式", quoteExcerpt: "原文转述。对比同一内核的两个参考实现，并测同一服务配置在两台机器上的收益。", metrics: ["GELU：朴素初稿 10.6×，实际起点 2.03×", "服务配置：1.174× 和 1.0049×"], sourceUrl: `${autoTunePdf}#page=3` },
    { refId: "AT2", section: "作者公开的协议、验证器和测量语料", quoteExcerpt: "项目说明提供试验与数据回查入口。", metrics: [], sourceUrl: "https://github.com/li-ch/autotunebench" },
  ],
};

export const kernelOpt: AclGraphPaperCard = {
  id: "kernelopt",
  kind: "paper",
  paperId: "arxiv:2609.30059",
  arxivId: "2609.30059v3",
  title: "KernelOPT: Dispatch-Aware Agentic Search for GPU Kernel Optimization",
  authors: ["Aheli Poddar", "Sanskar Prasad", "Arindam Samanta", "Subha Chakraborty", "Vishal Goyal", "Rohit Singh Rathaur"],
  url: kernelOptPdf,
  venueOrYear: "2026", venueName: "", venueTier: "preprint", publicationStatus: "preprint", readDepth: "fulltext",
  summaryLine: "利用编译后的实际分派和 profiler 选择改写目标，再把内核拼回模型，核对完整路径的输出与时间。",
  problem: {
    scenario: "PyTorch 编译后的一次模型执行由生成内核和厂商库调用组成，单看源码很难知道优化目标的实际耗时。",
    existingGap: "孤立内核的时间不包含拼接额外开销，也无法检验优化后的模型是否仍走对的调用路径。",
    impact: "对基准形状局部提速很多，最终组装路径仍可能因开销或其他热点没有净收益。",
  },
  method: {
    keyIdea: "剖析 torch.compile 产生的分派，选可改写的热点后搜索 Triton 版本，保留快的库路径并重装完整模型。",
    designPoints: [
      { title: "按分派目标选择候选", challengeAddressed: "识别可优化的实际执行路径", mechanism: "结合编译产物和设备测量，从现成 Triton 内核与调度信息生成精修版本，分级筛选正确且更快的候选。" },
      { title: "模型级验证与回退", challengeAddressed: "记录集成的真实收益", mechanism: "重组候选后核对数值，运行完整 PyTorch 模块。作者将退回 torch.compile 的任务按 1×计入总体。" },
    ],
  },
  effectsAndLimits: {
    performanceSummary: "H200 上 250 个 KernelBench 任务中，超过 1.03× 的有 70 个，85 个回退。对开启 max-autotune 的 torch.compile，总体几何平均 1.23×，L1/L2/L3 分别为 1.40×、1.15×、1.07×。",
    experimentalConditions: "完整模型路径通过有限数值测试后计时，所有题包括回退。例 L2-034 的独立内核为 30.75×，组装后为 0.994×。",
    limitations: "部分较大加速混有降精度或代数化简。论文虽测组装模块，线上请求调度、缓存和服务 SLO 另需复核。",
    engineeringApplicability: "可把候选生成、模块重新拼接与服务集成拆成可验证的连续步骤，保留调用和回退行为。",
  },
  evidenceRefs: [
    { refId: "KO1", section: "§4.3–4.4，基于剖析的搜索与验证", quoteExcerpt: "原文转述。对分派目标做局部搜索，组装后调用模型级验证与计时。", metrics: [], sourceUrl: `${kernelOptPdf}#page=6` },
    { refId: "KO2", section: "§6 表 1–2、附录表 7，H200 与集成反例", quoteExcerpt: "原文转述。总体比较把回退当 1×。高的单内核倍率有时无法传到完整路径。", metrics: ["250 题，70 更快、95 接近、85 回退", "L2-034：30.75× 局部，0.994× 组装后"], sourceUrl: `${kernelOptPdf}#page=8` },
  ],
};

export const metaInfer: AclGraphPaperCard = {
  id: "metainfer",
  kind: "paper",
  paperId: "arxiv:2607.12875",
  arxivId: "2607.12875v3",
  title: "Automatic Model-Hardware Co-Adaptation for Heterogeneous AI Accelerators",
  authors: ["Tian Chen", "Mingheng Mi", "Pu Wang", "Chen Hu", "Hai Zhang"],
  url: metaInferPdf,
  venueOrYear: "2026", venueName: "", venueTier: "preprint", publicationStatus: "preprint", readDepth: "fulltext",
  summaryLine: "MetaInfer 把模型语义、算子分派、设备能力与验证证据连起来，先恢复可服务路径，再按目标实测优化。",
  problem: {
    scenario: "新模型需要移植到不同 GPU 世代或非 CUDA 设备，原来依赖的量化编码、注意力路径、框架分支可能不同。",
    existingGap: "用设备名或精度位数匹配替代内核容易丢失数据布局、形状条件和回退路径。",
    impact: "迁移可能在某一环节编译成功却无法启动，或上线后才暴露错误分派和很慢的回退。",
  },
  method: {
    keyIdea: "维护模型、框架、内核、设备与负载相关的适配图。Agent 在执行与验证的反馈下逐步修复并优化。",
    designPoints: [
      { title: "用适配图定位断点", challengeAddressed: "从依赖和分派条件追到设备限制", mechanism: "记录设备是否支持具体指令、算子的量化语义与形状条件，定位阻断服务的边，并选择可运行的回退实现。" },
      { title: "继承条件和对应验证", challengeAddressed: "复用有证据的适配知识", mechanism: "把能力保护、数据类型转换、局部测试和回退与对应设备及模型连接。下一目标从已知信息出发分级复核。" },
    ],
  },
  effectsAndLimits: {
    performanceSummary: "DeepSeek V4 Flash 在海光 K100AI DCU 上相对首次正确服务版本，128K 上下文、并发 1 的 TPOT 由 112.70 ms 降到 42.57 ms。32K、并发 8 由 195.96 ms 降到 108.56 ms。",
    experimentalConditions: "个案覆盖 DeepSeek V4 Flash 与 GLM 5.3 Flash 在 NVIDIA A800 的部署与迁移，以及 DeepSeek V4 Flash 在 K100AI DCU 的适配。",
    limitations: "两个 DCU 测点以移植后的首个正确版本为基线，工作量与实现先验随设备和厂商分支变化。平台通用性仍需更多目标验证。",
    engineeringApplicability: "可把模型的语义、精度和分派合同变成迁移清单，在目标加速卡依次验证内核、模型与服务。",
  },
  evidenceRefs: [
    { refId: "MI1", section: "§5–6.2、表 3，适配图与知识迁移分解", quoteExcerpt: "原文转述。A800 的两个模型任务共享设备侧经验，同时各自调整稀疏注意力条件。", metrics: [], sourceUrl: `${metaInferPdf}#page=9` },
    { refId: "MI2", section: "§6.3、表 4，海光 DCU 实测", quoteExcerpt: "原文转述。目标端分别测迁移成功后的首版与逐步优化版，按上下文和并发报告。", metrics: ["128K × 并发 1，TPOT 112.70 → 42.57 ms", "32K × 并发 8，TPOT 195.96 → 108.56 ms"], sourceUrl: `${metaInferPdf}#page=9` },
    { refId: "MI3", section: "MetaInfer 代码与适配指南", quoteExcerpt: "作者仓库提供适配过程、工具和示例。", metrics: [], sourceUrl: "https://github.com/HuangPuStar/MetaInfer" },
  ],
};
