import type { AclGraphEvidenceRef, AclGraphPaperCard } from "./aclgraph-analysis";

function paper(
  id: string, name: string, source: string, title: string, authors: string[], venue: string,
  content: Pick<AclGraphPaperCard, "url" | "summaryLine" | "problem" | "method" | "effectsAndLimits">
    & Partial<Pick<AclGraphPaperCard, "venueTier">>,
  evidenceRefs: AclGraphEvidenceRef[],
): AclGraphPaperCard {
  const preprint = venue.startsWith("arXiv");
  const arxivVersion = source.startsWith("https://") ? undefined : source;
  return {
    id: `paper-${id}`, kind: "paper", paperId: name, arxivId: arxivVersion?.replace(/v\d+$/, ""),
    title, authors, url: arxivVersion ? `https://arxiv.org/abs/${arxivVersion}` : source, venueName: venue.split(" ")[0],
    venueOrYear: venue, venueTier: preprint ? "preprint" : "top_venue",
    publicationStatus: preprint ? "preprint" : "accepted", readDepth: "sections",
    ...content,
    evidenceRefs: evidenceRefs.map(ref => ({
      ...ref, sourceUrl: ref.sourceUrl ?? (arxivVersion ? `https://arxiv.org/pdf/${arxivVersion}` : source),
    })),
  };
}

function evidence(refId: string, section: string, summary: string, metrics: string[] = [], sourceUrl?: string): AclGraphEvidenceRef {
  return { refId, section, quoteExcerpt: `原文要点（摘要）｜${summary}`, metrics, sourceUrl };
}

export const distServe = paper("distserve", "DistServe", "2401.09670v3",
  "DistServe: Disaggregating Prefill and Decoding for Goodput-optimized Large Language Model Serving",
  ["Yinmin Zhong", "Shengyu Liu", "Junda Chen", "Jianbo Hu", "Yibo Zhu", "Xuanzhe Liu", "Xin Jin", "Hao Zhang"], "OSDI 2024", {
    summaryLine: "用阶段独立的并行和放置搜索提升单位 GPU 可承载的双 SLO 请求率，并考虑跨节点带宽。",
    problem: {
      question: "在线共置引擎将新输入和正在生成的 token 放在同一批次或同一设备上。长 Prefill 拉长已有 Decode 的一步，Decode 也占用 Prefill 计算时间。同一并行度还要兼顾两类 SLO。为了维持 TTFT 与 TPOT，服务可能降低限流阈值或过量配置 GPU。\n\n怎样为 Prefill 与 Decode 分别选择并行和放置，使相同硬件预算下达标请求率更高？",
      inputs: "模型、请求长度分布、两端阶段画像及集群互连。",
      output: "P/D 实例并行度、数量、对应层放置和路由。",
      constraints: "TTFT/TPOT 目标、显存容量及 KV 传输能力。",
    },
    method: { keyIdea: "将 Prefill 和 Decode 放到不同 GPU 组，按各阶段服务曲线优化部署。",
      designPoints: [
        { title: "阶段单独选并行度与实例数", challengeAddressed: "同一 TP/PP 难同时适配两阶段",
          mechanism: "基于阶段画像和 SLO 估计单 GPU goodput，搜索算子内并行、跨层并行和复制配置。" },
        { title: "拓扑决定放置约束", challengeAddressed: "阶段拆分带来 KV 传输",
          mechanism: "带宽充足时两组可相对独立放置。跨节点带宽受限时，将对应层的 P/D 放在同节点内，减少 KV 经过低速链路。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "作者报告 ShareGPT 的可承载请求率按 GPU 归一后，相对其共置 vLLM 基线为 2.0–4.6 倍。以同时达到 TTFT 与 TPOT 的请求比例来定可承载点。",
      experimentalConditions: "4 节点共 32 张 A100 SXM 80 GB，节点内 NVLink、跨节点 25 Gb/s。OPT-13B/66B/175B FP16，ShareGPT 以泊松生成到达时间，三模型使用表 1 中各自的 TTFT/TPOT 阈值，目标达标率 90%。",
      limitations: "比较对象为当时的引擎和配置。低负载、采用 GQA 的模型及当前共置优化要重新画像，受限链路放置在拓扑改变后也要重算。",
      engineeringApplicability: "用同一模型与业务轨迹画两端服务曲线，再检查共同达到 SLO 的系统工作点。",
    },
  }, [
    evidence("distserve-placement", "§3–4，图 3–6", "解释两阶段批大小、并行和通信的权衡，并给出两种拓扑下的放置方法。§4 的按需 pull 用 P 显存暂存待取 KV，缓和 D 侧突发，仍需管理源页持有时间。", [], "https://arxiv.org/html/2401.09670v3#S4"),
    evidence("distserve-goodput", "§6.1–6.2，表 1、图 8", "ShareGPT 各 OPT 模型对照，以每 GPU 到达率和双 SLO 达标比例作图。", ["DistServe / vLLM：2.0–4.6× 可承载请求率"]),
  ]);

export const splitwise = paper("splitwise", "Splitwise", "2311.18677v2",
  "Splitwise: Efficient Generative LLM Inference Using Phase Splitting",
  ["Pratyush Patel", "Esha Choukse", "Chaojie Zhang", "Aashaka Shah", "Íñigo Goiri", "Saeed Maleki", "Ricardo Bianchini"], "ISCA 2024", {
    summaryLine: "实测两阶段对计算、显存带宽和功率的需求差异，再据此比较异构设备与集群配比。",
    problem: {
      question: "集群长期用相同机器承接提示处理和生成，且需管理功率和部署成本。单步生成常用不满高端 GPU 的算力，共置会把两个阶段绑到同一机器类型和功率配置。集群可能为利用不足的算力付费，同时无法分别扩展两个阶段。\n\n怎样按生成阶段的资源特征选设备，改善集群吞吐、功率或成本？",
      inputs: "提示处理与生成的硬件画像、请求轨迹与机型成本。",
      output: "两组候选硬件类型、规模与状态交接策略。",
      constraints: "端到端 SLO、总功率与设备成本，P/D 间要转移状态。",
    },
    method: { keyIdea: "以每阶段的真实服务曲线选择设备，再按成本、功率、延迟目标配置机器池。",
      designPoints: [
        { title: "阶段画像与集群模拟", challengeAddressed: "仅比峰值 FLOPS 不能估算服务成本",
          mechanism: "在 A100 和 H100 上测 Prefill 与生成性能和功率，用轨迹驱动模拟比较不同池组合、机器数量和请求路由。" },
        { title: "分层状态交接", challengeAddressed: "远端生成需要保留输入状态",
          mechanism: "利用集群高速互连逐层搬运状态，与提示计算重叠，将接收完成放进生成前的依赖链。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "阶段画像显示两类 GPU 对提示计算和生成的收益不同。集群模拟中，面向吞吐、成本或功率的目标会选出不同的 P/D 组合。",
      experimentalConditions: "作者用 Azure A100/H100 实机和 NVIDIA InfiniBand 测阶段性能与交接，模型包括 Llama2-70B 和 BLOOM-176B。集群级结果来自以生产聊天、代码请求分布校准的模拟。",
      limitations: "集群功耗和成本依赖设备报价、功率上限和业务负载。实验条件不能给出一条跨平台适用的机器配比。",
      engineeringApplicability: "适合对有多档 GPU、每阶段可独立部署的资源池开展容量与功率预算。",
    },
  }, [
    evidence("splitwise-study", "§III–V，表 I–III", "阶段测量驱动设备选择、状态迁移和集群模拟。", [], "https://www.microsoft.com/en-us/research/wp-content/uploads/2023/12/Splitwise_ISCA24.pdf"),
    evidence("splitwise-scaling", "§VI，图 14 及后续集群对照", "先报告状态交接开销，再按吞吐、成本与功率约束比较集群设计。"),
  ]);

export const pdServe = paper("pd-serve", "P/D-Serve", "2408.08147",
  "P/D-Serve: Serving Disaggregated Large Language Model at Scale",
  ["Yibo Jin", "Tao Wang", "Huimin Lin", "Mingyang Song", "Peiyang Li", "Yipeng Ma", "Yicheng Shan", "Zhengfan Yuan", "Cailong Li", "Yajing Sun", "Tiandeng Wu", "Xing Chu", "Ruizhi Huan", "Li Ma", "Xiao You", "Wenting Zhou", "Yunpeng Ye", "Wen Liu", "Xiangkun Xu", "Yongsheng Zhang", "Tiantian Dong", "Jiawei Zhu", "Zhe Wang", "Xijian Ju", "Jianxun Song", "Haoliang Cheng", "Xiaojing Li", "Jiandong Ding", "Hefei Guo", "Zhengyong Zhang"], "arXiv 2024", {
    summaryLine: "在 Ascend/MindSpore 的生产环境中按业务组织 P/D，动态调整比例，并让空闲 P 端接住忙实例拒绝的请求。",
    problem: {
      question: "大规模服务同时运行不同业务和输入输出分布，设备及连接分布在多机架。一个混合池和静态配比无法同时照顾差异很大的请求，且周期性上报的队列状态不能及时反映 P 端阻塞。阶段容量失配、重试和跨网传输都会使端到端吞吐受限。\n\n大规模生产集群如何减少阶段失配、选址滞后和传输等待？",
      inputs: "业务标签、请求分布、P/D 行为画像及 RoCE 拓扑。",
      output: "P/D 资源组织与调整规则、转发结果和设备直传计划。",
      constraints: "可用设备、连接、HBM 和算力随场景变化，变更要维持服务可用。",
    },
    method: { keyIdea: "按业务和网络粒度划分资源单元，用运行指标调整 P/D，用本地拒绝反馈驱动请求转发。",
      designPoints: [
        { title: "细粒度 P/D 组织与调整", challengeAddressed: "提示长度和生成长度的组合随业务变动",
          mechanism: "按场景和模型画像分组，测算两端处理能力，再由部署控制面调整 P/D 实例比例与连接。" },
        { title: "拒绝后转给可接纳的 P", challengeAddressed: "中心视图滞后造成长队列",
          mechanism: "将 P 端当前可接纳性作为反馈，触发按需转发。D2D 访问可以按实际空槽与块状态进行调度。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "作者以既有分离部署为基线，在镜像与生产环境报告了配比、转发、传输与恢复上的改善。正文同时讨论可用性与资源浪费。",
      experimentalConditions: "Pangu 系列，Ascend 和 MindSpore，节点内 HCCS、跨节点 RoCE v2。按业务使用不同模型和场景标签，性能数据按原文口径归一化。",
      limitations: "使用内部业务标签、模型与运行数据。模型编译、连接管理和资源交接开销依赖其平台与控制面。",
      engineeringApplicability: "为 Ascend 集群按场景分组和观测 P/D 失配提供案例，可结合自身平台重建控制器与恢复流程。",
    },
  }, [
    evidence("pdserve-organization", "§3.2–3.5，图 6–9", "按 RoCE 拓扑组织、调整 P/D 比例，使用 P 端拒绝处理负载视图滞后。"),
    evidence("pdserve-testbed", "§3.7、§4.1–4.2，图 12", "说明 Atlas/Ascend、Pangu 与场景标签条件，讨论阶段失配与生产验证。"),
  ]);

export const kairos = paper("kairos", "Kairos", "2605.02329v3",
  "Taming Request Imbalance: SLO-Aware Scheduling for Disaggregated LLM Inference",
  ["Qipeng Wang"], "arXiv 2026", {
    summaryLine: "P 端按首 token 期限与预测完工时间选队列，D 端按生成余量平衡短请求填充和长请求推进。",
    problem: {
      question: "固定 P/D 资源下，业务请求长度长尾，阶段各自维护队列。先到先服务让短输入等在长输入后。D 端不同长度的请求同时活跃，按简单连续批处理不能体现各请求剩余的 TPOT 预算。P 端短请求错过 TTFT，D 端吞吐和 TPOT 达标率受少数慢序列牵制。\n\n在已有 P/D 布局里，怎样按 SLO 调度长短不一的在线请求？",
      inputs: "等待请求、长度、预计执行时间、TTFT 与 TPOT 预算。",
      output: "每轮 P 端候选顺序与 D 端批次。",
      constraints: "请求长度和完成时间存在预测误差，两端还要满足批次容量。",
    },
    method: { keyIdea: "两端保持分离，把延迟目标转成每轮调度可用的紧迫度。",
      designPoints: [
        { title: "P 端计算剩余时间", challengeAddressed: "按到达时间无法表达紧迫度",
          mechanism: "基于输入、缓存等信息预测 Prefill 完成时间，按截止时间的余量选择任务，并遵守批次 token 上限。" },
        { title: "D 端用余量选择批次", challengeAddressed: "少数高开销序列影响批次效率",
          mechanism: "用离线画像估计不同批量与上下文长度的步时长。按活跃请求中最紧的 TPOT 余量做上限，优先组装短请求以提高本轮吞吐，暂缓较慢的请求。余量不足时推进原来的全批次。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "作者在 MiniMax-M2.5、3.0 QPS 的对照中报告双 SLO 达标率 89.6%，同布局的 DistServe 基线 55.8%。",
      experimentalConditions: "单台 8×H200 SXM，NVLink/NVSwitch，M2.5 FP8，P、D 各 4 卡 TP4。1000 请求内部轨迹，TTFT 8 s、TPOT 50 ms。报告的 NVLink 900 GB/s 是互连规格。",
      limitations: "实验没有独立测量跨节点或拥塞条件下的 KV 传输时延。预测误差、不同长度分布和不同 SLO 都会影响优先级效果。",
      engineeringApplicability: "适合固定实例配比后检查同一阶段的队内调度，迁移时需重新画像并衡量长请求公平性。",
    },
  }, [
    evidence("kairos-policy", "§3.1–3.2，算法 1–3", "P 端使用 TTFT 紧迫度，D 端根据 TPOT 余量调节请求选择。"),
    evidence("kairos-testbed", "§4.1–4.2，图 3a", "同机部署、同配比的调度对照。", ["3.0 QPS：89.6% vs 55.8% 双 SLO 达标率"]),
  ]);

export const flowKv = paper("flowkv", "FlowKV", "2504.03775v1",
  "FlowKV: A Disaggregated Inference Framework with Low-Latency KV Cache Transfer and Load-Aware Scheduling",
  ["Weiqing Li", "Guochao Jiang", "Xiangyong Ding", "Zhangcheng Tao", "Chuzhan Hao", "Chenfeng Xu", "Yuewei Zhang", "Hao Wang"], "arXiv 2025", {
    summaryLine: "将分散小页聚合到连续缓冲区，批量提交，降低 NCCL 调用次数；适合分析连接器路径的固定开销。",
    problem: {
      question: "分页 KV 被映射到不连续的物理块，传输后端需要成段处理地址。按块或按层发起小传输会增加 Python 或运行时调度、内核启动与数据搬运准备开销。应用看到的交接时间可能远高于按链路线速估算的时间。\n\n怎样减少碎片化 KV 传输的提交开销，并在阶段负载不均时重分配请求？",
      inputs: "逻辑 KV 页、源和目标地址、传输后端与 P/D 负载。",
      output: "聚合传输及布局恢复方案、相应调度决策。",
      constraints: "必须保持 KV 顺序和正确性，额外拷贝与缓冲占用资源。",
    },
    method: { keyIdea: "聚合离散页的有效内容，再安排集中通信并在接收侧散布回目标位置。",
      designPoints: [
        { title: "连续缓冲和批量调用", challengeAddressed: "大量离散传输请求",
          mechanism: "用并行 copy 汇集 KV，再调用通信后端传连续缓冲，减少启动与同步次数，接收侧按页表恢复位置。" },
        { title: "按布署条件选择传输方式", challengeAddressed: "同机和跨机路径约束不同",
          mechanism: "提供 IPC、NCCL、RDMA 等路径，论文的表 3 单独比较 NCCL pipeline 与逐层基线。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "表 3 的单机 4,000 输入、100 输出条件下，FlowKV 传输项为 23.6 ms，FlowKV Layerwise 为 533.8 ms，vLLM-Disagg 为 667.0 ms。",
      experimentalConditions: "作者报告，Llama-3.1-8B-Instruct，1P1D，单 L20 服务器，合成请求，指标为 Appendix 表 3 的 KV 传输时延。",
      limitations: "基线后端和提交粒度不同，数字反映整条路径的差异。聚合需要额外缓冲与拷贝，不能据此换算链路带宽或断言在高峰能降低 p99。",
      engineeringApplicability: "可先测描述符生成、内核调用次数、设备间传输与引擎等待，确认固定成本占比后再选择聚合粒度。",
    },
  }, [
    evidence("flowkv-mechanism", "§3.3、附录 A，图 5", "对照按块搬运与使用连续缓冲聚合后的传输流程。"),
    evidence("flowkv-transfer", "§4.4、附录表 3", "同模型和输入输出长度的单 L20 机内传输对照。表中时延包括各后端的传输路径，并非链路空载下的带宽测试。", ["23.6 / 533.8 / 667.0 ms"]),
  ]);

export const netKv = paper("netkv", "NetKV", "2606.03910v1",
  "NetKV: Network-Aware Decode Instance Selection for Disaggregated LLM Inference",
  ["Mubarak Adetunji Ojewale"], "arXiv 2026", {
    summaryLine: "在 D 端选择中显式估计路径层级、拥塞和自身在途传输，同时考虑 D 端排队与前缀命中。",
    problem: {
      question: "路由器在多层网络中已经选定 P，必须在若干 D 中安排请求。只按剩余计算和前缀命中选址，可能把多个大 KV 块连续压向同一上行链路。网络开始主导交接等待，较热的缓存实例未必更快进入生成。\n\nP 已经确定，怎样把请求送到端到端预计等待最小的 D？",
      inputs: "候选 D、前缀缺失字节、套用的网络代价、负载与在途传输。",
      output: "一个 D 选址和更新后的在途计数。",
      constraints: "遥测低频且可能滞后，需处理共享路径与网络层级。",
    },
    method: { keyIdea: "将网络估算加入解码端决策，按候选 D 的总预计代价选址。",
      designPoints: [
        { title: "按链路层级查询代价", challengeAddressed: "每个连接读取实时交换机状态的成本很高",
          mechanism: "用近似带宽、延迟和拥塞信息估计每层传输开销。按 D 端缺失字节，而非整段输入长度估算每个候选。" },
        { title: "记录自身在途传输", challengeAddressed: "近路集中后也会产生排队",
          mechanism: "派发时更新活跃计数，连接器完成后扣减，将路由器自己的选择反馈到下一次代价估计。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "论文的消融显示，Chatbot 主要收益来自拓扑分层，长上下文负载中静态带宽和自身在途竞争的估计更重要。长上下文进入过载后，路由改进无法阻止达标率下降。",
      experimentalConditions: "Llama-3-70B TP4 的时延模型，64 H100 等规模的 Fat-tree 模拟基线，面向多层拓扑、不同背景负载与上报滞后。§VI 主实验使用流级模型，同节实验 7 另给 64/128 GPU 的包级对照和较大规模的流级结果，两种模型的差值不应混在一起。",
      limitations: "无物理集群端到端对照，模型对传输与首步关系做了门控假设。结果适用于论文定义的拓扑、竞争与模拟口径。",
      engineeringApplicability: "可把网络层级和在途字节纳入路由原型，用真实入口、完成事件及交换机计数器标定。",
    },
  }, [
    evidence("netkv-routing", "§III–V，式 4–5、算法 1", "按缓存缺失、路径分层、拥塞与队列时间估计候选代价。"),
    evidence("netkv-evidence", "§VI，图 3–5", "以模拟器比较路由，区分端到端指标、背景流量与可扩展性配置。"),
  ]);

export const mooncake = paper("mooncake", "Mooncake", "2407.00079v5",
  "Mooncake: A KVCache-centric Disaggregated Architecture for LLM Serving",
  ["Ruoyu Qin", "Zheming Li", "Weiran He", "Mingxing Zhang", "Yongwei Wu", "Weimin Zheng", "Xinran Xu"], "FAST 2025", {
    summaryLine: "用分布式前缀目录和分层缓存扩大复用范围，并在 P 端排队、远端读取、补算之间取舍。",
    problem: {
      question: "长文和多轮请求可复用大量前缀，同一前缀可能驻留在多个 P/D 实例的内存层级。总选最近空闲实例会失去命中，总选最长命中又可能排队或读取过多远端 KV。大前缀回填和新增 KV 交接争用相同链路时，复用收益可能被排队抵消。\n\n当前请求命中的前缀散在集群中，怎样让命中转化成 TTFT 收益？",
      inputs: "前缀块目录、实例队列、缓存长度和回填估计。",
      output: "P 选址与加载、计算和复制计划。",
      constraints: "缓存位置与队列会变，受内存、网络和双 SLO 限制。",
    },
    method: { keyIdea: "让缓存位置、预期命中收益和实例状态一起决定请求路径。",
      designPoints: [
        { title: "按块建立目录", challengeAddressed: "本地缓存容量和跨实例可见性有限",
          mechanism: "结合前序块建立前缀身份，Conductor 跟踪缓存位置，从集群 CPU DRAM 等资源调取仍有效的块。" },
        { title: "代价感知的 Prefill 选址", challengeAddressed: "命中长度不等价于低 TTFT",
          mechanism: "估计排队、缺失前缀回填和余下输入计算三部分；结合副本和负载平衡避免持续把热点请求送往同一路径。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "作者报告 Mooncake 3P+1D 相对 4 个共置 vLLM 实例，在 ArXiv Summarization 与 L-Eval 达到 SLO 时的请求率分别提升 20% 和 40%。2P+2D 在同组工作负载更容易受 P 端限制。",
      experimentalConditions: "arXiv v5 §8.1.1、图 11，按 LLaMA2-70B 结构的 dummy 模型，每节点 8×A800 80 GB、节点间最高 800 Gb/s RDMA，合成泊松到达，比较归一化 P90 TTFT/TBT。",
      limitations: "数据集前缀分布、SLO、节点网络与模型实现都会改变结果。这一组对照同时改变阶段组织和缓存策略，无法单独归因网络。",
      engineeringApplicability: "适合重复前缀与长请求混合的服务。部署时应按路径记录命中率、远端读取时间、首二 token 间隔、两端排队和吞吐。",
    },
  }, [
    evidence("mooncake-architecture", "§3、§6.1–6.2，图 3 与 Prefill 选址代价模型", "缓存块目录和代价模型把排队、前缀搬运与增量计算接入 P 端放置。", [], "https://arxiv.org/html/2407.00079v5#S6"),
    evidence("mooncake-experiment", "§8.1.1、表 2、图 11（arXiv v5）", "对照 3P+1D、2P+2D 与 4 个共置实例，反映负载及配比差异。", ["ArXiv Summarization +20%；L-Eval +40% 达标请求率"]),
    evidence("mooncake-venue", "FAST 2025 会议页面", "正式发表信息；实验解读引用上方标明的 arXiv 版本。", [], "https://www.usenix.org/conference/fast25/presentation/qin"),
  ]);

export const memServe = paper("memserve", "MemServe", "2406.17565v3",
  "MemServe: Context Caching for Disaggregated LLM Serving with Elastic Memory Pool",
  ["Cunchen Hu", "Heyang Huang", "Junhao Hu", "Jiang Xu", "Xusheng Chen", "Tao Xie", "Chenxi Wang", "Sa Wang", "Yungang Bao", "Ninghui Sun", "Yizhou Shan"], "arXiv 2024", {
    summaryLine: "统一索引、分配与迁移，让下一轮复用上一轮生成阶段留下的 KV。题录采用 arXiv v3 标题，PDF 首页采用 Flexible Mem Pool 表述。",
    problem: {
      question: "P 处理输入，D 生成新位置。下一轮输入包含前一轮对话和生成内容。只在 P 端保留输入前缀，会漏掉 D 新生成的 KV。只把缓存保留在本实例，又限制下一轮选址。系统重复计算旧上下文，或者为了追求命中付出大额远端读取与显存驻留成本。\n\n怎样让分离部署复用跨请求上下文，同时让跨池搬运可控？",
      inputs: "当前请求、上一轮输入和生成 KV、内存层级及通信代价。",
      output: "前缀匹配结果、缓存保留/迁移和请求放置。",
      constraints: "活跃与缓存对象的生命周期不同，跨池格式与成本受平台约束。",
    },
    method: { keyIdea: "把请求内转交和请求间前缀复用放入统一 MemPool 和全局调度。",
      designPoints: [
        { title: "共享前缀索引与块生命周期", challengeAddressed: "本地页表无法直接作为跨请求、跨实例目录",
          mechanism: "使用树结构做上下文匹配，区分活跃 KV 与可命中的缓存。生成结束时可以把包含新输出的前缀纳入缓存，结合内存分配与回收管理。" },
        { title: "将传输代价与局部性联立", challengeAddressed: "跨池最长前缀可能比重算更贵",
          mechanism: "通过跨设备传输接口和布局聚合加载有效块，调度时比较可用命中、排队及搬运代价，并允许选择不同类型实例。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "作者在 LooGLE 回放下报告在同类分离方案上加 context caching 后，平均/P99 TTFT 分别降低 56.2%/45.2%。",
      experimentalConditions: "Llama2-13B TP2，单台 8×H800 80 GB，vLLM 0.4.0 衍生实现，LooGLE 只取文档前 1K token 与前五题，基线为同研究中的无上下文缓存分离路径。",
      limitations: "原型用 NCCL 和 socket，实验没有实现基于 RDMA 的传输，也没有测多节点带宽竞争。真实跨节点部署要重新测回填成本。",
      engineeringApplicability: "缓存目录与选择代价可复用为设计参考，具体内存布局、通信后端和缓存生命周期需适配。",
    },
  }, [
    evidence("memserve-pool", "§4.1–4.3、§5.1–5.3，图 2、4、5", "统一上下文索引和跨设备搬运，在请求内和请求间维护不同缓存状态。"),
    evidence("memserve-results", "§7、§8.1–8.3，图 8", "LooGLE 回放中对比共置、分离与分离加上下文缓存。", ["加缓存后平均/P99 TTFT：−56.2% / −45.2%"]),
  ]);

export const ampd = paper("ampd", "AMPD", "2602.14516v2",
  "Efficient Multi-round LLM Inference over Disaggregated Serving",
  ["Wenhao He", "Youhe Jiang", "Penghao Zhao", "Quanqing Xu", "Eiko Yoneki", "Bin Cui", "Fangcheng Fu"], "ICML 2026", {
    summaryLine: "多轮请求的增量 Prefill 可选在负责会话的 D 端执行，并通过分阶段队列信号与重排限制 Decode 干扰。",
    problem: {
      question: "工具调用或检索返回后，会话在 D 上已有历史 KV，只增加一段新输入。若选择远端增量计算，P 缺失的历史 KV 可以从会话所在的 D 拉回，再把新增 KV 传回 D。也可在 P 重算缺失历史。D 本地做 Prefill 则可能拖慢正在生成的其他请求。不同负载下首 token 等待和生成间隔的瓶颈会切换，固定策略难稳定达标。\n\n多轮会话的新输入出现后，在哪执行 Prefill 并怎样排队才能让更多请求达标？",
      inputs: "历史 KV 所在的 D、增量 token、两端负载和 SLO。",
      output: "本地或远端路线、增量任务的执行顺序。",
      constraints: "保留会话状态，控制 D 上已有请求的 ITL，跨端有传输成本。",
    },
    method: { keyIdea: "为初始或增量 Prefill 任务选择本地执行或远端交接，再在各工作器的队头窗口内调度。",
      designPoints: [
        { title: "本地/远端自适应路由", challengeAddressed: "增量长度与拥塞状态共同决定代价",
          mechanism: "在固定会话 D 端和独立 P 端间，优先尝试有 TTFT 余量的 P。若 P 都拥塞且会话 D 有 ITL 余量，就地执行；否则比较预计的排队、计算与往返 KV 成本。远端先传元数据，执行前惰性读取历史 KV。" },
        { title: "队列重排与离线配置", challengeAddressed: "短增量可能被长 Prefill 阻塞",
          mechanism: "查看队头的有限窗口，枚举在延期计数约束内的顺序，选择预计满足最多 TTFT 截止的排列。部署时用优化模型选择两组实例数与 TP 度。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "作者图 7 显示 Llama3.1-70B、2 请求/秒时，四条轨迹各有 13.9%–31.7% 的 Prefill 任务在 D 端本地执行。",
      experimentalConditions: "NVIDIA Dynamo/NIXL，上限 4 台 8×H20 96 GB，图 7 涉及 DuReader、GAIA、HotpotQA 和 ToolBench，不同轨迹用 16、32 或 8 卡。服务器之间用 InfiniBand，输出为自适应路由启用时的任务占比。",
      limitations: "图 7 的比例来自特定多轮轨迹，不代表一般流量的阈值；论文将本地 Chunked Prefill 列为后续方向。",
      engineeringApplicability: "适合先保持会话粘性和低成本读队列状态的系统。用当前生成批量与 ITL 预算限制 D 端接单。",
    },
  }, [
    evidence("ampd-venue", "ICML 2026 正式论文页", "确认作者、发表信息和围绕多轮推理的范围。", [], "https://proceedings.mlr.press/v306/he26r.html"),
    evidence("ampd-adaptive", "§4.1–4.2、图 2–4", "说明增量任务何时在 D 上执行、何时经 P，并如何根据窗口重排。"),
    evidence("ampd-ablation", "§6–8、表 1、图 7", "本地与远端的实测占比来自四条轨迹，并记录实验资源与后续边界。", ["本地执行 13.9%–31.7%"]),
  ]);

export const loongServe = paper("loongserve", "LoongServe", "2404.09526v2",
  "LoongServe: Efficiently Serving Long-Context Large Language Models with Elastic Sequence Parallelism",
  ["Bingyang Wu", "Shengyu Liu", "Yinmin Zhong", "Peng Sun", "Xuanzhe Liu", "Xin Jin"], "SOSP 2024", {
    summaryLine: "对长上下文按迭代调整序列并行组，就地改变 KV 分片布局与计算占卡数量。",
    problem: {
      question: "长输入在 Prefill 能利用多卡并行，后续 Decode 可能只需其中一部分设备。固定设备组会长期占用空闲设备，固定切换到另一组则需迁移较大的 KV。HBM 碎片、空闲卡和迁移成本会限制可接纳的请求数。\n\n怎样调整一条请求的序列并行组，兼顾长输入效率和生成阶段资源占用？",
      inputs: "上下文长度、执行阶段、设备可用量、KV 分布和性能画像。",
      output: "每轮的设备组、KV 保留位置和必要的迁移安排。",
      constraints: "保持序列注意力语义，考虑通信与 KV 迁移的实际成本。",
    },
    method: { keyIdea: "将并行度作为每个请求可随阶段变化的变量，让资源组能够伸缩。",
      designPoints: [
        { title: "Elastic Sequence Parallelism", challengeAddressed: "固定序列分片无法随阶段收缩",
          mechanism: "按请求把序列划给可变化的设备组。Prefill 时确定哪些设备最终保留 KV，尽可能在计算中就地生成对应布局。" },
        { title: "选择何时迁移与收缩", challengeAddressed: "减少生成占卡数的收益可能低于搬运成本",
          mechanism: "调度器按画像估计迁移成本和释放的并行容量，必要时搬部分分片，支持请求在运行期间变化并行度。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "作者的消融区分弹性并行与固定设备组，长短请求混合时灵活选择分组提高了资源可用性。论文还单独评估多节点配置。",
      experimentalConditions: "LWM-1M-Text（Llama-2-7B 架构），每节点 8×A800 80 GB 与 4×200 Gb/s InfiniBand。泊松到达，按真实数据集采样输入、输出长度，对照包括 vLLM 和 LightLLM/SplitFuse。",
      limitations: "需要弹性序列并行的注意力实现与通信调度，不能通过独立 P/D 实例上的路由开关得到同样效果。",
      engineeringApplicability: "可作为长上下文阶段弹性与 KV 分片放置的参考，与在固定 D 组上执行增量 Prefill 的 AMPD 对应不同控制变量。",
    },
  }, [
    evidence("loongserve-esp", "§3–5，图 5–7", "弹性设备组、请求生命周期、Prefill 写入布局与缩容时的 KV 迁移。"),
    evidence("loongserve-results", "§7.1–7.4，图 10 起", "用长上下文模型和多个工作负载对照容量、时延、资源利用及多节点表现。"),
  ]);

const pragmaticPdf = "https://proceedings.mlsys.org/paper_files/paper/2026/file/d49cee5f3a79d97d719df255689d83d7-Paper-Conference.pdf";

export const pragmatic = paper("pragmatic-disaggregation", "Pragmatic Exploration", "2506.05508",
  "A Pragmatic Exploration of Prefill-Decode Disaggregation in Large Scale Inference",
  ["Tiyasa Mitra", "Ritika Borkar", "Nidhi Bhatia", "Shivam Raj", "Hongkuan Zhou", "Yan Ru Pei", "Vishwanath Venkatesan", "Kyle Kranen", "Ramon Matas", "Dheevatsa Mudigere", "Ritchie Zhao", "Maximilian Golub", "Arpan Dutta", "Suresh Nambi", "Sailaja Madduri", "Dharmesh Jani", "Brian Pharris", "Itay Neeman", "Bita Darvish Rouhani"], "MLSys 2026 · Industry Track", {
    url: pragmaticPdf,
    summaryLine: "扫描调优后的共置与分离配置，比较适用区间，并用 Dynamo 原型验证阶段速率匹配。",
    problem: {
      question: "选定模型与服务目标后，哪种部署能在相同交互要求下承载更多负载？如果请求形态随时间变，两端要怎样重新匹配容量？",
      inputs: "输入输出长度、模型注意力和并行方式、设备互连、首 token 与每步生成时限。",
      output: "不同部署的吞吐—交互性曲线，以及需要的 P/D 规模。",
      constraints: "并行模式可用性、卡数、尾部延迟目标、扩缩容的提前量。",
    },
    method: { keyIdea: "分别估计各方案的性能前沿，避免拿调优后的分离配置比较一组缺乏优化的共置配置。",
      designPoints: [
        { title: "相同条件下各自调优", challengeAddressed: "某一 TP 或 chunk 值不能代表整种架构",
          mechanism: "在模拟器中搜索并行、批量和共置批次中 P/D token 配比。分离端先筛出满足首 token 约束的 P 配置，再对候选 D 用整数搜索匹配处理速率和卡数。" },
        { title: "实机画像支撑动态匹配", challengeAddressed: "Decode 可承载请求率取决于活跃 KV",
          mechanism: "用输入长度给 P 构建性能表，用活跃 KV 与每请求上下文给 D 画像，运行时预测输入、输出及到达率，提前触发副本调整。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "图 1/8 的模拟对照显示，Prefill 占重、交互约束较紧时分离更容易占优，生成占重且要求宽松时共置可以占优。图 12 的实机原型报告相对最佳静态 1∶1、两端 TP1 配置约 2 倍的达标吞吐。",
      experimentalConditions: "图 12：DeepSeek-R1 Distilled Llama 8B、H200、3K 输入与 300 输出 token，合成到达率 5–45 请求/秒。按论文的生成时延口径，首 token 生成时延（FTL）门限为 200 ms，后续 token 的逐步生成时延（TTL）门限为 10 ms。图 1/8 的 DeepSeek-R1 对照来自模拟，非同一次实测。",
      limitations: "模拟包含厂商画像和配置信息，假设有足够设备及请求充分利用已匹配配置。未测通用网络尾部、跨平台迁移或低负载的每卡经济性。",
      engineeringApplicability: "用针对本模型的共置最优工作点和分离最优工作点对照，再按生产分布重测资源调整。",
    },
  }, [
    evidence("pragmatic-frontier", "MLSys 会刊 PDF §3–4.2，图 1/8", "分别搜索共置和分离的模型分片及批量，共置含 context chunking。", [], pragmaticPdf),
    evidence("pragmatic-rate", "同版 §4.3，图 9–12", "区分模拟配比曲线和 H200 上动态匹配的合成负载原型。", ["图 12：相对最佳静态配置约 2× goodput"], pragmaticPdf),
    evidence("pragmatic-venue", "MLSys 2026 会刊条目", "条目沿用 Beyond the Buzz 标题，解读按链接 PDF 的 A Pragmatic Exploration 版本定位。", [],
      "https://proceedings.mlsys.org/paper_files/paper/2026/hash/d49cee5f3a79d97d719df255689d83d7-Abstract-Conference.html"),
  ]);

export const tent = paper("tent", "TENT", "2604.00368v2",
  "TENT: A Declarative Slice Spraying Engine for Performant and Resilient Data Movement in Disaggregated LLM Serving",
  ["Feng Ren", "Ruoyu Qin", "Teng Ma", "Shangming Cai", "Zheng Liu", "Chao Lei", "Dejiang Zhu", "Ke Yang", "Zheming Li", "Jialei Cui", "Weixiao Huang", "Yikai Zhao", "Yineng Zhang", "Hao Wu", "Xiang Gao", "Yuhao Fu", "Jinlei Jiang", "Yongwei Wu", "Mingxing Zhang"], "arXiv 2026", {
    summaryLine: "端点确定后再按切片选择可用路径，用队列深度、拓扑和链路健康度减轻慢 rail 拖累整次搬运。",
    problem: {
      question: "源与目标已选定，多条链路的空闲和健康度却在变化。怎样避免静态条带把大 KV 传输的完成时间绑到落后的一条 rail？",
      inputs: "源和目标内存区间、切片、拓扑及各传输路径的负载和健康信号。",
      output: "每个切片的提交路径和完成状态，应用仍观察批量完成。",
      constraints: "正确写到目标偏移，同一批要等所有必要切片，异步恢复不能重复提交应用完成。",
    },
    method: { keyIdea: "调用方声明搬运目标，传输引擎在切片派发时才绑定路径。",
      designPoints: [
        { title: "按预计完成时间分发切片", challengeAddressed: "条带均分会把队尾落在慢 rail",
          mechanism: "以切片字节、估计服务速率、当前队列和拓扑代价给路径排序。工作线程再合并同一传输上下文的小提交，避免切得细就产生同等数量的高开销提交。" },
        { title: "绕过降级或失联路径", challengeAddressed: "灰故障时路径仍可用但性能骤降",
          mechanism: "监控本地与远端路径，将异常路径降权或暂停。允许符合语义的失败切片改走可用路径，用批级计数聚合完成事件。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "同缓存策略的 SGLang HiCache 对照中，作者报告用 TENT 替换 Mooncake TE 后，P90 TTFT 由 0.90 秒降至 0.67 秒。另外，图 13 的 QoS 微基准中，优先级调度改善了小消息的中位时延，P99 维持稳定。这个结果不能作为 P/D 双 SLO 的证据。",
      experimentalConditions: "v2 §5.1.1 表 2，H800、Qwen3-235B-A22B-Instruct-2507、8 GPU 节点内 TP8，60 客户端、10 轮会话，每次 2048 输入 token，两缓存方案均 600 GB 预算。",
      limitations: "表 2 测的是 HiCache 跨节点回填，未独立消融严格 P→D 交接。端点固定时可调度的路径取决于物理拓扑，无法靠切片改变只有一条共享瓶颈链路的上限。",
      engineeringApplicability: "适用于多 rail、多个可用传输资源、且传输引擎获准独立调度的部署。选端点、应用准入和网络流类别还要分别处理。",
    },
  }, [
    evidence("tent-dispatch", "§4.2–4.4，图 7", "主题为切片粒度、rail 估计、路径健康与异步完成聚合。"),
    evidence("tent-hicache", "§5.1.1 表 2、§5.4 图 14", "回填负载的端到端对照与 rail 失效/降级实验属于不同证据。", ["HiCache P90 TTFT：0.90 → 0.67 s"]),
    evidence("tent-qos", "§5.2.3，图 13", "H20 上并发 64 KB 元数据与 64 MB KV 迁移，评估传输优先级和主动限速。该实验观测传输时延。"),
  ]);

export const prefillDeflection = paper("prefill-deflection", "Prefill Deflection（Arun 等）", "2607.02043v1",
  "Towards Load-Aware Prefill Deflection for Disaggregated LLM Serving",
  ["Shrikara Arun", "Anjaly Parayil", "Srikant Bharadwaj", "Renee St. Amant", "Victor Rühle"], "arXiv 2026", {
    summaryLine: "在突发排队时，把部分新请求的 Prefill 转给 D，并估计每块怎样插入才能约束已有 Decode 的步时延。",
    problem: {
      question: "专用 P 已排长队，但部分 D 还有生成余量。在需求动态变化时，哪些新请求可在 D 做分块 Prefill，且接收端的已有请求仍满足生成时限？",
      inputs: "未执行的输入、P 端排队预测、各 D 当前批量和缓存长度、首 token 及生成步时延目标。",
      output: "保留 P 路径或选择一个 D 与每轮的 chunk 计划。",
      constraints: "D 同时服务活跃 Decode，转派需要留安全边际，状态采样可能滞后。",
    },
    method: { keyIdea: "对候选 D 逐步构造满足 TBT 估计约束的 chunk 序列，再和专用 P 路径作比较。",
      designPoints: [
        { title: "把步时延预算变成可转派容量", challengeAddressed: "GPU 利用率低不等于能任意加 Prefill",
          mechanism: "根据 D 的活跃批量与上下文估计混合批次步时延，逐步选可容纳的最大 chunk。预测中把刚完成的 chunk 计入后续历史，无法构造完整计划就不转派。" },
        { title: "转派门限与调度执行", challengeAddressed: "转给 D 会拖慢已有请求，也可能损害新请求",
          mechanism: "在候选 D 上筛出满足估计时限的计划，按 TTFT 估计和边际比较是否转派。把计划传给 vLLM 的 Chunked Prefill 调度器，在 D 生成整段 KV，省去该请求的 P→D 交接。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "图 4 中，作者报告 Bursty 轨迹下，传统 PD 分离与 TaiChi 同时满足两项延迟门限的最高测点均为 7 请求/秒，本文的 Kairos 为 9 请求/秒。图 6 还显示，负载升高时 D 端的批量和缓存长度增长，转派的余量随之减少。",
      experimentalConditions: "§6 Azure A100-SXM4-80GB 节点、跨节点 InfiniBand，DeepSeek-V2-Lite，2P2D，生产形状归一后的 Bursty 轨迹，P95 TTFT ≤4 秒与 P95 TBT ≤70 毫秒。基线为传统 PD 分离（全部 Prefill 在 P 端完成）和 TaiChi。",
      limitations: "预测误差或陈旧的批次状态可造成超时，论文 §7 明确讨论这一点。论文原型也叫 Kairos，与 Qipeng Wang 的同名阶段内调度是不同工作。",
      engineeringApplicability: "适合存在短时 P 拥塞且部分 D 未饱和的系统，可用实测生成尾部和实际接收页预算校正转派决策。",
    },
  }, [
    evidence("deflection-steps", "§4.2–4.4，式 5–7；§5.4", "在 D 上拼出可行 chunk 序列并通过 TTFT 边际选择路径，再让运行时执行。"),
    evidence("deflection-results", "§6.1–6.4，图 4/6；§7", "图 4 给出 2P2D Bursty 的 P95 TTFT 与 P95 TBT 曲线。图 6 给出联合达标比例和转派数。", ["双门限最高测点：传统 PD 分离和 TaiChi 均为 7 请求/秒，本文 Kairos 为 9 请求/秒"]),
  ]);

export const taiChi = paper("taichi", "TaiChi", "2508.01989v1",
  "Prefill-Decode Aggregation or Disaggregation? Unifying Both for Goodput-Optimized LLM Serving",
  ["Chao Wang", "Pengfei Zuo", "Zhangyu Chen", "Yunkai Liang", "Zhou Yu", "Ming-Chang Yang"], "SC 2026", {
    summaryLine: "让两类实例都能混批，但为 P-heavy 和 D-heavy 设置不同分块预算，通过迁移活跃 Decode 调节干扰。",
    problem: {
      question: "混合负载下，一部分请求急需首 token，另一部分急需稳定生成。严格分离资源不易互借，而统一共置时所有请求会一起承受干扰。哪些请求可以让出低干扰资源？",
      inputs: "P-heavy/D-heavy 的 chunk 配置、请求当前输出长度和 TPOT、两类设备的显存水位。",
      output: "Prefill 初始选址、Decode 初始选址及后续迁移。",
      constraints: "未来输出长度未知，迁移需要复制 KV，对短输出和接近 TPOT 上限的请求要保持足够余量。",
    },
    method: { keyIdea: "两类实例都能执行 Prefill 和 Decode，用不同 token 预算产生可选的干扰水平。",
      designPoints: [
        { title: "不同 chunk 预算", challengeAddressed: "同时分配低 TTFT 和低干扰 Decode 容量",
          mechanism: "P-heavy 更多处理输入，D-heavy 给生成更多时间。请求在 D-heavy 做完 Prefill 时可就地继续生成；在 P-heavy 做完的请求先迁到 D-heavy 启动生成。" },
        { title: "按当前生成进度迁移", challengeAddressed: "不知道一个请求还会生成多少 token",
          mechanism: "D-heavy 显存高水位时，优先把已生成较多 token 的请求转到 P-heavy。已积累的快速步数给平均 TPOT 留余量。余量耗尽前可迁回，迁移依赖 KV 异步传输。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "实机对照显示，在论文测试的部分 SLO 配对下，以混合配置承载达标请求可超过纯共置与纯分离。论文消融单独展示 flowing decode 和 Prefill 策略的作用。",
      experimentalConditions: "详细机制和实验取自 arXiv v1 §3–4：8 张 A100 SXM 80 GB、节点内 NVLink，Qwen2.5-14B/32B FP16，聊天与摘要负载，对照 chunked 共置及纯分离，按 90% 达标率比较。",
      limitations: "以平均 TPOT 余量安排迁移，单步 ITL 尾部仍应另测。单节点 NVLink 下的迁移成本不代表跨机 RDMA；重新寻优的时间尺度也不同于逐请求转派。",
      engineeringApplicability: "适合能在实例间迁移活跃 Decode、测量显存水位与每请求进度，并允许细粒度调节两类实例 token 预算的系统。",
    },
  }, [
    evidence("taichi-flow", "arXiv v1 §3.1–3.4，图 12", "说明两类实例、何时就地 Decode、显存高水位触发的迁出及余量控制。"),
    evidence("taichi-experiments", "arXiv v1 §4，图 15–18", "单节点实机的 SLO 对照、消融和延迟分布，分别核算两个阶段。"),
    evidence("taichi-venue", "SC26 论文集条目", "核实正式发表信息；正文技术细节以单列的 arXiv v1 为依据。", [],
      "https://sc26.supercomputing.org/proceedings/papers/paper_pages/pap819.html"),
  ]);

export const ppd = paper("ppd", "PPD", "2603.13358v2",
  "Not All Prefills Are Equal: PPD Disaggregation for Multi-turn LLM Serving",
  ["Zongze Li", "Jingyu Liu", "Zach Xu", "Yineng Zhang", "Tahseen Rabbani", "Ce Zhang"], "ICML 2026", {
    url: "https://proceedings.mlr.press/v306/li26dq.html",
    summaryLine: "后续轮次可在已有历史的 D 上只算新增输入，路由器按请求选择本地 D 或专用 P。",
    problem: { question: "下一轮可能只新增长历史后的一小段输入。哪些轮次值得留在原 D，省下再次交接的时间？",
      inputs: "累计上下文、输入输出比例、系统请求率、初始 P/D 配置及服务目标。",
      output: "对本轮增量 Prefill 选择本地 D 或经 P 的路径。", constraints: "本地计算占用已有解码流的时间，最优选择随工作点变化。" },
    method: { keyIdea: "区分第一轮完整 Prefill 与后续轮次的增量 Prefill，分别安排执行位置。",
      designPoints: [
        { title: "量化增量输入的干扰", challengeAddressed: "历史长度本身不能代表待算工作量",
          mechanism: "复用 D 的历史 KV，只对新增位置做前向。用相同解码批次分别加入完整或增量 Prefill，测量 TPOT 变化。" },
        { title: "在本轮开始时查表", challengeAddressed: "不同流量下 TTFT 和 TPOT 的权衡会变化",
          mechanism: "离线测量两种路线，按运营目标给结果加权。在线把每条后续请求映射到相近的负载区间，选择这一轮的路径。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "作者在单张 H100、解码批量 200 的微基准中测得，加入完整 Prefill 时 TPOT 约增 48%，加入增量 Prefill 时约增 2%。",
      experimentalConditions: "主实验为单机 4×H100 80 GB、NVLink，含 1P3D、2P2D、3P1D 和共置对照。主模型 Llama-3.1-8B，多轮数据含 ShareGPT 和 WildChat。较慢跨机链路采用带宽模拟。",
      limitations: "差值取决于新增输入、解码批量和缓存命中。论文的路由粒度是一轮请求，未测运行中的增量任务跨 D 续算。",
      engineeringApplicability: "适合作为轮首路由对照，尤其应按实际新增 token 数和已有解码流延迟分组。",
    },
  }, [
    evidence("ppd-policy", "§3、§5，算法 1", "第一轮走 P，后续轮次对本地和远端作二选一。", [], "https://arxiv.org/html/2603.13358v2#S5"),
    evidence("ppd-evaluation", "§4.1–4.2、图 2，§6.4", "单卡微基准测干扰，四卡实机扫配置，带宽敏感性实验另列。", ["4 张 H100，单节点"], "https://arxiv.org/html/2603.13358v2#S4"),
  ]);

export const fluidPd = paper("fluidpd", "FluidPD", "2610.06917v2",
  "FluidPD: In-Place Elasticity for SLO-Aware Prefill-Decode Disaggregated LLM Serving",
  ["Kartik Ramesh", "Kaidi Fu", "Zihan Zheng", "Yi Zhao", "Jiahuan Yu", "Fabio Oliveira", "Carlos H. A. Costa", "Minjia Zhang"], "arXiv 2026", {
    summaryLine: "FluidToken 从 P 的等待队列选请求，交给配对 D 续算后缀。D 按解码步的时延余量控制后缀进度。",
    problem: { question: "P 短时积压、D 仍有余量时，哪些请求可以让出一段 Prefill，给队列里的后续请求腾出时间？",
      inputs: "P 队首请求、预计首 token 时限、配对 D 的活跃批次和已接收的后缀。",
      output: "每条候选请求留在 P 的前缀与送到 D 的后缀。", constraints: "D 需要已有前缀 KV，每次额外前向会延后该 D 的下一步生成。" },
    method: { keyIdea: "在既有 P→D 交接路径上提前交接前缀 KV，让 D 分块算完后缀后直接生成。",
      designPoints: [
        { title: "对等待请求选择切点", challengeAddressed: "让一条请求少占用 P，还要照顾它自己的首 token 时限",
          mechanism: "算法 1 在 P 等待队列的窗口内选择让出的后缀长度。已经部分完成的 Prefill 计入 P 的剩余工作估计，论文没有把它列入该窗口重新选切点。" },
        { title: "限制每步额外工作", challengeAddressed: "一次执行长后缀会让整批解码流停顿",
          mechanism: "配对 D 复用传入的前缀，按本步预测余量安排后缀 token，和解码步交替执行。持续失衡由另一机制 FluidRole 调整实例角色。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "分阶段 Azure 轨迹、Llama-3.1-8B、45 请求/秒时，完整系统联合 SLO 达标率为 73.7%，作者在该负载测得的最佳静态配比为 40.5%。",
      experimentalConditions: "单次使用一台 8×A100 80 GB、NVLink 服务器，另有相同机型复测。主图从 4P4D 起步，通常 TP=1，32B 实验 TP=2。SGLang 0.5.4，主对照关闭前缀缓存。",
      limitations: "完整系统结果同时包含后缀分流和角色调整。缓存命中低的负载无法验证持有长历史的 D 在本轮中途移交的收益。",
      engineeringApplicability: "适合作为开算前定切点的强对照，可保持同一条 KV 传输路径并单测执行中新负载带来的增益。",
    },
  }, [
    evidence("fluidpd-selection", "v2 §4.2–4.3，式 2、算法 1", "区分部分完成的请求与等待队列，给出前缀 KV 和后缀 token 在两端的执行顺序。", [], "https://arxiv.org/html/2610.06917v2#S4.SS3"),
    evidence("fluidpd-evaluation", "v2 §5.1，图 8", "按模型和到达率比较相同构建上的静态与弹性路径，文中另列机制消融。", ["45 请求/秒，达标率相差 33.2 个百分点"], "https://arxiv.org/html/2610.06917v2#S5.SS1"),
  ]);

const libraPdf = "https://www.usenix.org/system/files/nsdi26-ruan-libra.pdf";
export const libra = paper("libra", "Libra", "https://www.usenix.org/conference/nsdi26/presentation/ruan-libra",
  "Libra: Flexible Request Partitioning and Scheduling for Serving Unbalanced and Dynamic LLM Workloads",
  ["Chaoyi Ruan", "Yinhe Chen", "Dongqi Tian", "Yandong Shi", "Yongji Wu", "Jialin Li", "Cheng Li"], "NSDI 2026", {
    summaryLine: "请求到达时选择 token 切点和执行引擎对。切点可落在 Prefill 内部，第二个引擎复用前缀继续计算。",
    problem: { question: "到达流量的输入和输出长度不均衡时，固定按阶段交界切开会让一侧排队。能否把同一请求的预计工作分配得更均匀？",
      inputs: "输入长度、预测输出长度、引擎负载、当前吞吐与延迟目标。",
      output: "切分比例、执行两段的引擎，以及本地批次选择。", constraints: "后段依赖前段状态，切点影响 KV 搬运量和本地批处理开销。" },
    method: { keyIdea: "用同一组引擎承接按 token 划分的微请求，全局分配工作，本地调度批次。",
      designPoints: [
        { title: "在派发前决定两段的分工", challengeAddressed: "阶段边界不能匹配不均衡的工作量",
          mechanism: "前端收到请求后预测长度，选择切分比例并派发给一对 GPU 引擎。切点位于输入时，两端依次为同一条 prompt 计算 KV。" },
        { title: "分块交接与本地合批", challengeAddressed: "后段等待前缀状态会损失时间",
          mechanism: "分块传送 KV，并在各引擎按 SLO 组织本地微请求，使其他可运行请求能够推进。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "作者在输入输出失衡和负载变化的轨迹上报告了达标吞吐改善。该结果同时包含切分、两级调度与 KV 传输。",
      experimentalConditions: "主要平台为 2 台服务器，每台 4×A100 80 GB、4×200 Gb/s RoCE。Qwen2.5 14B、32B、72B 分别用 2、4、8 张卡，两段各用 1、2、4 张卡。论文以相同卡数的共置和严格分离作对照，另在 H100 上验证。",
      limitations: "实现附录给出的切点在请求到达时产生。实际交接发生在 Prefill 中间，仍可沿用该初始计划。",
      engineeringApplicability: "对照轮中重调度时，可给轮首策略同等选址和切分能力，再单独开放 chunk 边界的改派。",
    },
  }, [
    evidence("libra-dispatch", "附录 Implementation，第 17 页", "前端在请求到达时预测长度、选择切分比例，随后派发两段微请求。", [], libraPdf + "#page=17"),
    evidence("libra-evaluation", "§6 Evaluation，第 10 页", "列出主服务器与互连，以及三种模型在共置、分离和 Libra 下的卡数与分组。", ["主平台 2 台、每台 4 张 A100"], libraPdf + "#page=10"),
  ]);

export const cronus = paper("cronus", "Cronus", "2509.17357v1",
  "Cronus: Efficient LLM inference on Heterogeneous GPU Clusters via Partially Disaggregated Prefill",
  ["Yunzhao Liu", "Qiang Xu", "Y. Charlie Hu"], "arXiv 2025", {
    summaryLine: "派发前读取高端 GPU 的负载，决定在低端 GPU 算多长的前缀。高端 GPU 接着算后缀并生成。",
    problem: { question: "一张低端卡与一张高端卡协作时，怎样避免低端卡独担长 Prefill，又能把 Decode 放在高端卡？",
      inputs: "输入长度、高端卡当前的解码负载、两端的执行时间模型。",
      output: "低端卡执行的前缀长度及交给高端卡的剩余输入。", constraints: "两端依赖同一条前缀，跨机传输和后端混批均耗时。" },
    method: { keyIdea: "把一条请求的 Prefill 分配给异构设备，由高端卡承担全部 Decode。",
      designPoints: [
        { title: "派发前取最新负载", challengeAddressed: "高端卡承担旧请求的解码，剩余算力随时间变",
          mechanism: "前端等低端实例等待队列清空后，查询高端实例状态，估计两边用时，选好前缀长度再向低端卡派发。" },
        { title: "从已完成的位置续算", challengeAddressed: "高端卡需要正确的上下文",
          mechanism: "低端卡缓存前缀 KV 并报告完成位置，高端卡取回该前缀，把后续输入块与已有请求的 Decode 一起调度。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "相对论文调优的 DP 对照，A100+A10 与 A100+A30 上的 P99 TTFT 最大降幅分别为 55% 和 26%。",
      experimentalConditions: "两台机器各用一张卡，A100 80 GB 搭配 A10 或 A30 24 GB，跨机 100 Gb/s InfiniBand。模型为 Llama 3 8B 和 Qwen2 7B，一端处理前缀，另一端做剩余 Prefill 与 Decode。",
      limitations: "结果反映一对异构卡的分工。论文在前缀执行前确定长度，原型未给出同类 D 实例之间的轮中改派数据。",
      engineeringApplicability: "用于估计提前选切点已能兑现多少收益，尤其适用于执行两段的设备速度差别较大的部署。",
    },
  }, [
    evidence("cronus-split", "§4.2–4.3，图 1–2", "派发前采样负载，后端按已处理的前缀长度接续。", [], "https://arxiv.org/html/2509.17357v1#S4.SS2"),
    evidence("cronus-platform", "§5.1–5.3", "说明异构双机、互连、模型和 DP 等对照的 P99 结果。", ["两节点，每节点一张 GPU"], "https://arxiv.org/html/2509.17357v1#S5"),
  ]);

export const star = paper("star", "STAR", "2510.13668v2", "STAR: Decode-Phase Rescheduling for LLM Inference",
  ["Zhibin Wang", "Zetao Hong", "Xue Li", "Zibo Wang", "Shipeng Li", "Qingkai Meng", "Qing Wang", "Chengying Huan", "Rong Gu", "Sheng Zhong", "Chen Tian"], "HPDC 2026", {
    url: "https://doi.org/10.1145/3806645.3807813", venueTier: "peer_reviewed",
    summaryLine: "首 token 产生后，利用已生成的进度预测剩余长度，在 D 实例间迁移活跃的生成请求。",
    problem: { question: "起初均衡的一组 D 可能因少数请求生成很长而出现显存和延迟热点。什么时候值得把一条生成流移给另一台 D？",
      inputs: "各 D 的当前工作量、已生成长度、剩余输出预测和缓存规模。",
      output: "需要迁移的活跃 Decode 请求及接收实例。", constraints: "预测有误差，KV 搬运会与生成竞争，目标端仍需有显存。" },
    method: { keyIdea: "在生成过程中更新负载预测，重新平衡多个 D 的当前与未来工作量。",
      designPoints: [
        { title: "随解码更新输出长度预测", challengeAddressed: "请求到达时难以预见长尾输出",
          mechanism: "使用模型的隐藏状态预测剩余生成长度，随着输出推进更新估计，帮助选择何时迁移哪条生成流。" },
        { title: "把迁移开销纳入 D 间再平衡", challengeAddressed: "迁移本身占用链路并打断请求推进",
          mechanism: "调度器暂停选中的请求，通过 NIXL 异步传送 KV。同批的其他请求可继续生成，代理保持客户端的流连接。" },
      ] },
    effectsAndLimits: {
      performanceSummary: "论文八卡实机、到达率 0.20 请求/秒的测点中，达标吞吐从 vLLM 的 0.102 提升至仅重调度的 0.142，加入预测后为 0.157 请求/秒。",
      experimentalConditions: "两个独立单机配置，4×RTX 4090D 为 1P3D，8×H800 为 2P6D。模型含 DeepSeek-R1-Distill-Qwen-7B、Qwen3-14B。8–256 实例的扩展性结果来自模拟。",
      limitations: "迁移利用已经生成的输出，解决的是 Decode 长度不均。增量 Prefill 尚未产生本轮首 token，其剩余输入长度已经可知。",
      engineeringApplicability: "可与移走长 Prefill 对照，检查转移一条 KV 较小的解码流能否同样解除 D₀ 拥塞。",
    },
  }, [
    evidence("star-migrate", "v2 §5，特别是 §5.1、§5.4", "从初始 P→D 分配扩展到生成过程中的 D→D 重调度及传输重叠。", [], "https://arxiv.org/html/2510.13668v2#S5"),
    evidence("star-hardware", "v2 §6.1–6.3，图 10、13", "小规模和大规模单机实测分别列出，论文另给出多实例离散事件模拟。", ["实机 1P3D、2P6D"], "https://arxiv.org/html/2510.13668v2#S6"),
  ]);
