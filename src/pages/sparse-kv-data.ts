import { getAclGraphAnalysisStats, type AclGraphProblem } from "./aclgraph-analysis";

const v32 = "https://arxiv.org/html/2512.02556v1";
const v4 = "https://arxiv.org/html/2606.19348v1";
const hisparse = "https://arxiv.org/html/2608.07009v1";
const leanSparse = "https://arxiv.org/html/2611.04671v1";
const echoPdf = "https://www.usenix.org/system/files/osdi26-liu-guangda.pdf";
const sglMapping = "https://github.com/sgl-project/sglang/pull/54088";
const sglCapacity = "https://github.com/sgl-project/sglang/pull/54974";
const sglSharedIndex = "https://github.com/sgl-project/sglang/pull/47455";
const ascendFusion = "https://github.com/vllm-project/vllm-ascend/pull/23795";

export const sparseKvProblems: readonly AclGraphProblem[] = [
  {
    id: "native-selection", slug: "native-selection", index: 1,
    title: "索引器选出的逻辑位置，怎样读到正确的 KV？", shortTitle: "原生选集与地址映射", priorityBadge: "模型与缓存布局",
    gap: {
      background: "长上下文生成时，索引器用当前 Query 和可见的历史索引键输出每层的逻辑 Top-k。引擎拿到模型选集、压缩单元和页表后，要返回当前请求对应的物理 KV 行。约束包括因果可见性、压缩状态和请求间隔离。把逻辑编号直接当设备地址，会在槽位复用后读错行或越界。",
      existingLimitations: "DeepSeek-V3.2 在 token 级潜在 KV 上选取，V4-Flash 的 CSA 则对压缩后的 C4 单元做 Top-k，并并行保留近期滑窗。HCA 会读遍因果可见的 C128 单元。SGLang #54088 针对 V4 两条稀疏 Prefill 路径补入 C4 地址翻译，作者报告了槽位复用前后的固定问答回归。",
      researchOpportunity: "为固定的 Flash 版本同时导出原生 ID、压缩器依赖区间、可读时间和物理槽位。用跨压缩窗口、前缀编辑及槽位复用检查映射，逐层比对原生选集和实际读取的 KV。",
    },
    papers: [
      {
        id: "paper-deepseek-v32", paperId: "deepseek-v32", arxivId: "2512.02556", kind: "paper", url: v32,
        title: "DeepSeek-V3.2: Pushing the Frontier of Open Large Language Models",
        authors: ["DeepSeek-AI", "Aixin Liu", "Aoxue Mei", "Bangcai Lin"], venueOrYear: "2025", venueName: "arXiv",
        venueTier: "preprint", publicationStatus: "preprint", readDepth: "sections",
        summaryLine: "Lightning Indexer 从历史 token 中选出相关条目，主注意力只消费选中的 MLA 潜在 KV。",
        problem: { question: "长序列上，怎样缩小主注意力实际读取的历史范围，降低 Prefill 和 Decode 的处理成本？", inputs: "当前 Query、可见历史的索引键与 MLA 潜在 KV。", output: "每个 Query 的逻辑 Top-k 位置及其对应的主注意力结果。", constraints: "候选须满足因果可见性，模型经过稀疏续训以适应该选取规则。" },
        method: { keyIdea: "将历史打分与主注意力分成两步，让较轻的索引器先做筛选。", designPoints: [
          { title: "索引键与 MLA 缓存", challengeAddressed: "候选打分和注意力用的数据用途不同", mechanism: "索引器给历史索引键打分，Top-k 返回逻辑 token 位置，再从 MLA 缓存取相应潜在向量供主注意力读取。" },
        ] },
        effectsAndLimits: { performanceSummary: "主注意力复杂度由 O(L²) 降至 O(Lk)。续训稀疏阶段每个 Query 选择 2,048 个 KV token。", experimentalConditions: "§2.1–2.3 使用 DeepSeek-V3.2 系列。图 3 的服务成本来自 H800 实际部署。", limitations: "按论文描述，索引器在全序列上仍为 O(L²)。2,048 是该模型配置，V4 的压缩模型有不同的选择单位与 k。", engineeringApplicability: "模型报告说明逻辑选集的来源。设备驻留、地址翻译和回载由服务实现另行处理。" },
        evidenceRefs: [{ refId: "DS32", section: "§2.1、§2.1.1、§2.3，图 2–3", sourceUrl: `${v32}#S2`, quoteExcerpt: "摘要：索引器先从可见历史选取 token 位置，稀疏 MLA 再消费对应的潜在 KV。", metrics: ["续训稀疏阶段 k = 2,048", "成本测量平台为 NVIDIA H800"] }],
      },
      {
        id: "paper-deepseek-v4", paperId: "deepseek-v4", arxivId: "2606.19348", kind: "paper", url: v4,
        title: "DeepSeek-V4: Towards Highly Efficient Million-Token Context Intelligence",
        authors: ["DeepSeek-AI"], venueOrYear: "2026", venueName: "arXiv", venueTier: "preprint", publicationStatus: "preprint", readDepth: "sections",
        summaryLine: "V4-Flash 在压缩单元上做稀疏选择，近期滑窗与 HCA 仍需单独核算。",
        problem: { question: "在百万 token 级上下文中，怎样同时缩减长期历史的 KV、索引开销与注意力读取量？", inputs: "当前 Query、各层历史 KV、索引键及压缩器状态。", output: "按层生成并消费压缩历史与近期窗口，得到当前 Query 的注意力结果。", constraints: "遵守因果掩码与压缩依赖，保留对近期未压缩 KV 的读取。" },
        method: { keyIdea: "用不同压缩率服务远端历史和近期细节。", designPoints: [
          { title: "CSA", challengeAddressed: "缩短长历史的可选序列", mechanism: "沿序列压缩 KV 与索引键，再用 Lightning Indexer 选压缩后的 Top-k。重叠压缩需要核对相邻组的输入依赖。" },
          { title: "HCA 与滑窗", challengeAddressed: "保留长距离摘要与近期上下文", mechanism: "HCA 对更强压缩后的历史做密集注意力。CSA 和 HCA 都结合近期未压缩滑窗。Flash 前两层使用纯滑窗。" },
        ] },
        effectsAndLimits: { performanceSummary: "Flash 的 CSA 使用 m=4、k=512，HCA 压缩率为 128，滑窗为 128 个 token。Pro 的 CSA k 为 1,024。", experimentalConditions: "技术报告 §2.3 的注意力定义和 §4.2 的 Flash／Pro 配置。", limitations: "压缩单元数、实际 HBM 字节数和 H2D 搬运字节属于不同口径。固定引擎的打包、对齐与压缩器实现决定地址和单位大小。", engineeringApplicability: "只承担 C4 的卸载路径应单列 SWA、HCA、索引键和压缩器状态，按实际后端核算。" },
        evidenceRefs: [{ refId: "DS4", section: "§2.3 混合注意力与 §4.2 模型超参数", sourceUrl: v4, quoteExcerpt: "摘要：Flash 交替使用 CSA 与 HCA，CSA 的选择单位是压缩条目，近期上下文另走滑窗分支。", metrics: ["Flash CSA m=4、k=512，HCA m′=128，滑窗 128 token"] }],
      },
    ],
    prs: [
      {
        id: "pr-sglang-54088", prId: "sglang-54088", kind: "pr", repository: "sgl-project/sglang", number: 54088,
        title: "[Fix] hisparse: Translate DeepSeek-V4 C4 sparse-prefill token ids to device slot ids", displayTitle: "在 V4 稀疏 Prefill 中翻译 C4 逻辑地址",
        url: sglMapping, state: "open", vllmStatus: "open_pr", ascendApplicability: "unverified", hardwareDependency: "NVIDIA B300 验证",
        ascendEvidence: "PR 作者报告的测试平台为 NVIDIA B300。昇腾适用性待核查。",
        summaryLine: "为 V4 两条稀疏 Prefill 路径补上 C4 逻辑 ID 到设备槽位的映射，避免槽位复用后读错 KV。",
        problem: "HiSparse 的逻辑 C4 池与设备 C4 池分开，槽位复用后两种编号会分离。稀疏 Prefill 若用逻辑 ID 索引物理池，可能读到错误 KV 行或因越界中止。",
        optimization: "仅在压缩率为 4 且启用 HiSparse C4 设备池时，将两条稀疏 Prefill 路径的逻辑 ID 翻译成设备槽位，再交给读取核。",
        effectsAndLimits: { resultSummary: "作者报告的探针在改动前经并发压力后生成结果不一致，改动后该探针的前后生成结果一致。", experimentalConditions: "V4-Flash、2×B300、TP2，24,576 token 输入，贪心生成，对照 16 个并发请求带来的槽位周转。", limitations: "截至 2026-12-08 核查为开放 PR。该探针覆盖 C4 稀疏 Prefill 的地址翻译，通用等价性和其他硬件需独立验证。" },
        evidenceRefs: [{ refId: "S54088", section: "PR 的 Motivation、Modifications 和 Accuracy Tests", sourceUrl: sglMapping, quoteExcerpt: "摘要：两条 C4 路径在 gather 之前改用物理槽位。C128 和 SWA 保持现有读取路径。", metrics: ["V4-Flash，2×B300；24,576 token；16 个并发周转请求"] }],
      },
    ],
  },
  {
    id: "residency-budget", slug: "residency-budget", index: 2,
    title: "主机保存全量历史后，设备还能容纳多少并发？", shortTitle: "设备驻留与容量", priorityBadge: "主机与设备分层",
    gap: {
      background: "长请求每步只读少量原生 KV，但后续查询可能访问任意有效历史。给定上下文长度、缓存布局与 Host/HBM 容量，服务系统要为设备热集、主机历史、索引键及其他 KV 池分别定预算，判断可接纳的并发和每步回载量。约束是保留所有可选历史及原生取数语义。",
      existingLimitations: "HiSparse 将完整历史放在主机，为 Decode 保留有上限的设备热集。主 KV 池变小后，索引键、滑窗或逻辑池仍可能先耗尽。LeanSparse 用近似候选筛选压缩索引键预算，再精排候选。SGLang #54974 将 V4 已预留的 C4 池和 Decode 追加时真正需要的池分开检查。",
      researchOpportunity: "按组件记录每请求常驻与峰值字节，同时固定请求到达速率和延迟目标测可承载并发。若压缩索引表示参与候选剪枝，另报告对精确索引器的选集重合率和输出核验。",
    },
    papers: [
      {
        id: "paper-hisparse", paperId: "hisparse", arxivId: "2608.07009", kind: "paper", url: hisparse,
        title: "HiSparse: Scaling Sparse-Attention Decoding with Hierarchical KV Cache Management",
        authors: ["Zhiqiang Xie", "Zhangheng Huang", "Tingwei Huang", "Ziyi Xu", "Ruiyang Ma", "Christos Kozyrakis"],
        venueOrYear: "2026", venueName: "arXiv", venueTier: "preprint", publicationStatus: "preprint", readDepth: "sections",
        summaryLine: "保留主机历史及有界设备热集，用融合 CUDA 核在 Decode 图内解析命中、淘汰和回载。",
        problem: { question: "设备容量限制长请求并发时，怎样降低 Decode 驻留成本并保留每个 Query 的原生 KV 读取？", inputs: "每层原生选集、完整主 KV 历史、设备热集及其槽位映射。", output: "可供注意力读取的物理槽位，缺失项在读取前补齐。", constraints: "设备热集容量固定，全部可选历史仍然可达，注意力读取的逻辑位置保持一致。" },
        method: { keyIdea: "将主 KV 的逻辑可达性与设备驻留解耦。", designPoints: [
          { title: "图内缺失处理", challengeAddressed: "缓存元数据管理和搬运位于 Decode 热路径", mechanism: "在融合核内检查设备命中，按 LRU 处理缺失并从 Host 回载。共享选集的层可以用已知索引提前取各层自己的 KV。" },
        ] },
        effectsAndLimits: { performanceSummary: "论文中 GH200 的 Qwen3 + Quest 在 200K 输入下，峰值生成吞吐从 111 到 520 token/s，约 4.7 倍。GLM-5.1 + DSA 在 160K 的对应对照约 2.9 倍。", experimentalConditions: "§4.3 图 5，Qwen3-30B-A3B + Quest 用 GH200，GLM-5.1-FP8 + DSA 用 8×H200。两例 k=2,048，各取可承载的峰值。", limitations: "峰值差异包含可承载批量变化。主机链路竞争仍可能增加每 token 延迟，层间预取依赖前置层已给出共享选集。", engineeringApplicability: "论文附录记录了 SGLang 接入。论文 CUDA 路径的结论以对应模型和 GPU 实验为准。" },
        evidenceRefs: [{ refId: "HISPARSE", section: "§3.4–3.5、§4.3 图 5，以及附录 A", sourceUrl: hisparse, quoteExcerpt: "摘要：固定设备热集提高了长上下文下可达到的批量。只有共享 Top-k 的层能提前知道具体需要回载的逻辑位置。", metrics: ["GH200，Qwen3 + Quest，200K 输入，111 → 520 token/s", "8×H200，GLM-5.1，160K 输入，232 → 680 token/s"] }],
      },
      {
        id: "paper-leansparse", paperId: "leansparse", arxivId: "2611.04671", kind: "paper", url: leanSparse,
        title: "LeanSparse: Memory-Efficient Serving for Native Sparse-Attention LLMs",
        authors: ["Zaifeng Pan", "Chris Wu", "Xinwei Qiang", "Zhengding Hu", "Zhongkai Yu", "Yufei Ding"],
        venueOrYear: "2026", venueName: "arXiv", venueTier: "preprint", publicationStatus: "preprint", readDepth: "sections",
        summaryLine: "分离索引键与主 KV 缓存，并结合 Prefill 双缓冲和 Decode 粗筛精排降低设备占用。",
        problem: { question: "主 KV 卸载后，怎样继续减少长上下文的 Decode 索引驻留与多轮 Prefill 的容量峰值？", inputs: "主 KV 历史、原始索引键、压缩索引表示和已缓存的长前缀。", output: "分层 Prefill 数据与 Decode 的精排结果，以及可接纳的并发。", constraints: "遵守设备内存预算，粗筛召回和输出质量需依据目标模型衡量。" },
        method: { keyIdea: "按阶段优化历史数据的驻留方式。", designPoints: [
          { title: "分层加载与粗筛精排", challengeAddressed: "减少索引和 Prefill 的设备峰值", mechanism: "Prefill 按层在两个复用缓冲间交替加载。Decode 先用紧凑 PQ 编码粗筛，再调取入围条目的原始索引键重新打分。" },
        ] },
        effectsAndLimits: { performanceSummary: "950K 长度下，论文相对 HiSparse 报告 2.95 倍最大并发和 2.14 倍稳态 Decode 吞吐。", experimentalConditions: "4×H100、SGLang、DeepSeek-V4-Flash，LongSWE-Bench 构造的 950K 上下文。关闭前缀复用，在各自最大并发下采样稳态生成。", limitations: "候选粗筛可能漏掉全量精确 Top-k 的条目，需要逐层测一致性。论文在 200K 的等并发对照中报告步时增加 3.8%。", engineeringApplicability: "该结果来自论文的 SGLang 实现与 GPU 环境。可用于容量对照，严格保持原生选集的预取实验应单独核验选择路径。" },
        evidenceRefs: [
          { refId: "LEAN-DECODE", section: "§5.1 实验设置与 §5.3 图 11–12", sourceUrl: `${leanSparse}#S5.SS3`, quoteExcerpt: "摘要：32 字节 PQ 编码粗筛后，从 2K 候选中精排选 512 条目。吞吐受并发和每步时长共同影响。", metrics: ["950K、4×H100、V4-Flash，2.95 倍并发、2.14 倍稳态吞吐"] },
          { refId: "LEAN-AGENT", section: "§5.2 图 9–10，Open-SWE 多轮会话回放", sourceUrl: `${leanSparse}#S5.SS2`, quoteExcerpt: "摘要：回放按报告和估算的时间重构工具等待。相较论文作者的 ECHO 实现，会话中位完成时间缩短，生成阶段每 token 中位耗时增加。", metrics: ["4×H100、V4-Flash，128 个会话，每个回放 20 次调用", "中位会话完成时间 −17.7%，中位 TPOT 66.4 → 81.7 ms"] },
        ],
      },
    ],
    prs: [
      {
        id: "pr-sglang-54974", prId: "sglang-54974", kind: "pr", repository: "sgl-project/sglang", number: 54974,
        title: "[Fix] hisparse: Check logical and SWA capacity for DeepSeek-V4 decode", displayTitle: "用实际分配所需的池检查 V4 Decode 余量",
        url: sglCapacity, state: "open", vllmStatus: "open_pr", ascendApplicability: "unverified", hardwareDependency: "CPU 回归 / NVIDIA H100",
        ascendEvidence: "PR 报告 CPU 与 H100 验证。昇腾适用性待核查。",
        summaryLine: "已为请求预留 C4 热缓冲时，按逻辑池与滑窗池检查下一页的可分配容量。",
        problem: "运行中的 V4 请求已持有 C4 热缓冲，跨页时仍被共享容量检查当成需要新增 C4 槽位，可能被错误抢占。",
        optimization: "在 V4 HiSparse 子类中由执行 Decode 分配的逻辑分配器检查容量。分页 SWA 情况同时检查逻辑池和 SWA 池。",
        effectsAndLimits: { resultSummary: "作者报告 H100 上合成序列从 256 跨到 257 个 token 时，修复后的检查允许追加，所用额外 C4 槽位为 0。", experimentalConditions: "上游 c36527af 上做修复前后对照。H100 上 C4 空闲为 0，逻辑池和 SWA 池各有 33,024 空闲槽。", limitations: "截至 2026-12-08 核查为开放 PR。回归验证的是容量判断，其他会动态扩展设备缓冲的 HiSparse 路径保留原逻辑。" },
        evidenceRefs: [{ refId: "S54974", section: "PR 的 Modifications 和 Tests", sourceUrl: sglCapacity, quoteExcerpt: "摘要：V4 入场预留 C4 热缓冲，因而跨页时应以执行分配的逻辑与滑窗池判断是否能够追加。", metrics: ["H100 合成跨页测试 256 → 257 token，额外 C4 槽位为 0"] }],
      },
    ],
  },
  {
    id: "lossless-prefetch", slug: "lossless-prefetch", index: 3,
    title: "如何把回载移出关键路径，同时保持原生选集？", shortTitle: "无损预取与回载", priorityBadge: "推理关键路径",
    gap: {
      background: "给定原生索引器、已驻留 KV 和搬运预算，服务系统要使更多被选中的条目在注意力读取前到达。候选预测失误时仍需补齐精确选集。回载过晚会阻塞算子，错误预取还会浪费带宽或淘汰热条目。",
      existingLimitations: "ECHO 在 Decode 利用同一查询的部分索引分数，在 Prefill 利用相邻查询，以提前启动回载。HiSparse 在共享索引的层间使用已经确定的位置。Ascend #23795 则在符合条件的 C8 Decode 路径将缺失回填与注意力融合，其披露的 A3 原型对照中移除了独立 Gather 启动，平均 TPOT 略升。",
      researchOpportunity: "在相同模型选集、KV 精度、缓存预算与并发下，对比仅按需、索引分数预取和历史策略。分开统计搬运完成时间、同步回载字节与实际等待时间，并对照输出 token。",
    },
    papers: [
      {
        id: "paper-echo", paperId: "echo-osdi26", kind: "paper",
        title: "ECHO: Efficient KV Cache Offloading with Lossless Prefetching for Serving Native Sparse Attention LLMs",
        authors: ["Guangda Liu", "Wenhao Chen", "Chengwei Li", "Zhenyu Ning", "Jing Lin", "Yiwu Yao", "Quan Chen", "Shixuan Sun", "Jieru Zhao", "Minyi Guo"],
        url: "https://www.usenix.org/conference/osdi26/presentation/liu-guangda", venueOrYear: "2026", venueName: "OSDI ’26", venueTier: "ccf_a", publicationStatus: "accepted", readDepth: "sections",
        summaryLine: "利用索引分数和相邻查询提前搬运 KV，索引器确认后补齐缺失，保留原生注意力语义。",
        problem: { question: "在索引器完成前，怎样提前搬运后续注意力需要的 KV，减少 Prefill 和 Decode 的等待？", inputs: "部分索引分数或相邻查询信息、Host KV、当前设备热集。", output: "提前就绪的候选 KV，以及最终 Top-k 的精确补齐结果。", constraints: "保留原生选集和 KV 数值，控制缓存驻留与额外传输。" },
        method: { keyIdea: "提前搬候选并与索引计算重叠，最终交给注意力的逻辑集合仍由原索引器决定。", designPoints: [
          { title: "Decode 查询内预取", challengeAddressed: "完整分数尚未生成", mechanism: "用部分索引分数估计候选，和后续索引计算流水执行。从最终 Top-k 补齐遗漏。" },
          { title: "Prefill 查询间预取", challengeAddressed: "相邻查询的索引和搬运顺序串行", mechanism: "为后续查询利用相邻查询的选集规律，融合核用分块流水重叠打分和搬运。" },
        ] },
        effectsAndLimits: { performanceSummary: "论文图 12(a) 显示，长输入高负载下，ECHO 的峰值吞吐约为 SGLang 的 2.1 倍。低请求率下，两者吞吐接近。", experimentalConditions: "8×H20，4-bit DeepSeek-V3.2-Exp；Decode 节点与预计算 Prefill KV，InfiniteBench 80K–100K 输入，固定 256 输出 token。基线为 SGLang v0.5.4 与 vLLM v0.11.1。", limitations: "峰值对照包含卸载后批量增大的收益。该结果适用于论文设备和模型，Agent 工具窗口与 V4-Flash W8A8 的原生路径还需独立验证。", engineeringApplicability: "部分分数预测与精确回退可作策略基线，CUDA 图和融合算子的调度假设需要按目标平台复核。" },
        evidenceRefs: [
          { refId: "ECHO-METHOD", section: "§4–5，无损预取与融合核", sourceUrl: `${echoPdf}#page=7`, quoteExcerpt: "摘要：在索引仍在计算时搬运候选。最终索引确认所需位置后回载遗漏项。", metrics: [] },
          { refId: "ECHO-EVAL", section: "§6.1–6.2，图 12(a)", sourceUrl: `${echoPdf}#page=11`, quoteExcerpt: "摘要：8×H20 的 Decode 压测在高请求率下由更大有效批量提供吞吐收益。", metrics: ["InfiniteBench 80K–100K 输入、256 输出 token；ECHO 的峰值吞吐约为 SGLang 的 2.1 倍"] },
        ],
      },
    ],
    prs: [
      {
        id: "pr-ascend-23795", prId: "ascend-23795", kind: "pr", repository: "vllm-project/vllm-ascend", number: 23795,
        title: "[Feature][HiSparse] Fuse Ascend HiSparse C8 swap-in and attention", displayTitle: "融合 Ascend C8 HiSparse 回载与稀疏注意力",
        url: ascendFusion, state: "open", vllmStatus: "rfc_or_draft", ascendApplicability: "ascend_pr_available", hardwareDependency: "Ascend A3 / packed INT8 C8",
        ascendEvidence: "PR 声明 Ascend A3 的 opt-in 纯 Decode 路径，并附 GLM-5.3 W8A8/C8 原型对照。",
        summaryLine: "在 C8 算子内加载 Host 冷行并算注意力。作者披露的 A3 原型移除了独立 Gather，TPOT 略升。",
        problem: "映射 Host 池的冷行在 C8 稀疏注意力前先经独立 Gather。搬运依赖和算子启动会占据 Decode 路径。",
        optimization: "保留 Lightning Indexer 的逻辑 Top-k，由组首解析驻留并发布 Host 读取计划。分块流水按计划加载冷行并计算注意力。符合条件时通过默认关闭的配置启用。",
        effectsAndLimits: { resultSummary: "作者的 A3 原型对照移除了独立 Gather，Gather/SFA 设备时间 9.987 → 10.500 ms/rank-step，服务平均 TPOT 54.39 → 55.64 ms/token。", experimentalConditions: "GLM-5.3 W8A8/C8，单节点 16 设备、TP16+EP、MTP4、同置 P/D。每臂两轮冷启动，38,912 输入 / 1,024 输出、并发 4。移植记录止于 91ace97。", limitations: "截至 2026-12-08 核查为草案 PR。A3 分支覆盖 packed C8、Prefill CP=1 和受支持的纯 Decode 形状。对照数值来自原型，移植版本设备 CI 在描述中待完成。" },
        evidenceRefs: [{ refId: "ASC23795", section: "PR 的配置说明和 How was this patch tested?", sourceUrl: ascendFusion, quoteExcerpt: "摘要：通过有符号 Host 计划区分设备行、首次冷读和重复冷读。记录的原型测试观察到少一次启动，同时 TPOT 从 54.39 到 55.64 ms/token。", metrics: ["16 设备，GLM-5.3 W8A8/C8，38,912/1,024 token，C4 并发"] }],
      },
    ],
  },
  {
    id: "agent-window", slug: "agent-window", index: 4,
    title: "Agent 等待工具时，能提前搬完多少下一轮所需的 KV？", shortTitle: "Agent 工具窗口", priorityBadge: "多轮工作负载",
    gap: {
      background: "调用工具后，当前 Agent 会话有一段等待时间，返回后的新一轮可能关注不同历史。在工具发出时，输入只有当时可见的请求、事件和历史访问。系统要输出预计能在各层读取前完成的候选，同时约束缓存容量、主机提交开销、带宽和原生选集不变。",
      existingLimitations: "LeanSparse 在 Open-SWE 回放中按记录和估算重构工具等待，报告了会话完成时间和逐 token 时延的不同变化。SGLang #47455 在 GLM-5.2 的 AgentX 负载上报告更高并发和吞吐，同时 TPOT 上升。这两项优化都涉及缓存容量，事件信号是否有增量收益仍需同预算的对照。",
      researchOpportunity: "按任务留出，在固定字节、提交批数、原生选集和延迟目标下对比历史策略、历史加事件、完美预测上限。用同一条时间线记录事件可见、预测完成、每批数据就绪、各层首次消费与整请求完成，分别报告期限前的额外命中、错误搬运、同步字节和实际等待。",
    },
    papers: [],
    prs: [
      {
        id: "pr-sglang-47455", prId: "sglang-47455", kind: "pr", repository: "sgl-project/sglang", number: 47455,
        title: "[Perf] HiSparse: Reduce redundant DSA index-K memory to increase decode capacity", displayTitle: "跳过共享索引层冗余的 index-K 分配",
        url: sglSharedIndex, state: "merged", mergedAt: "2026-12-03T00:34:49Z", vllmStatus: "merged_core", ascendApplicability: "unverified", hardwareDependency: "NVIDIA RTX PRO 6000",
        ascendEvidence: "公开的 AgentX 对照使用 NVIDIA RTX PRO 6000，昇腾适用性待核查。",
        summaryLine: "减少重复索引键缓存。AgentX 压测中更高并发提高了解码吞吐，TPOT 也上升。",
        problem: "DSA 的部分层已复用另一层的 Top-k，HiSparse 仍为它们预留索引键空间。长 Agent 会话因上下文不断增长，更容易受设备容量限制。",
        optimization: "非推测 HiSparse 跳过共享选集层的 index-K 分配，并让容量估计采用同一口径。GLM-5.2 需要存储 index-K 的层从 78 降到 21。各层仍有自己的 MLA KV。",
        effectsAndLimits: { resultSummary: "作者报告 AgentX 根并发 80 → 136，Decode 输出 322.08 → 543.29 token/s，p50 TPOT 215.57 → 235.05 ms。torch Top-k 参考后端的 20 个配对请求输出一致。", experimentalConditions: "GLM-5.2 NVFP4，RTX PRO 6000，P/D 各 PP8，Decode 的 HiSparse R32/B4096，无 MTP/DCP，900 秒测量窗。合入提交 019002c47bfcf1422c42f8c029be8595e2f9e535。", limitations: "两臂并发不同，体现容量与延迟的权衡。精度对照覆盖固定样本与参考后端。该改动没有测量工具事件驱动的预取。" },
        evidenceRefs: [{ refId: "S47455", section: "PR 的 Modifications、Accuracy Tests 和 Speed Tests and Profiling", sourceUrl: sglSharedIndex, quoteExcerpt: "摘要：共享索引层跳过冗余 index-K 分配，作者用 AgentX 分别测了吞吐与 TPOT。", metrics: ["根并发 80 → 136，Decode 322.08 → 543.29 token/s，p50 TPOT 215.57 → 235.05 ms", "torch Top-k 参考后端，20/20 配对请求输出一致"] }],
      },
    ],
  },
];

export const sparseKvStats = getAclGraphAnalysisStats(sparseKvProblems);
