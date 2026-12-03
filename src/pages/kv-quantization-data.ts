import type { AclGraphEvidenceRef, AclGraphProblem } from "./aclgraph-analysis";

const kivi = "https://proceedings.mlr.press/v235/liu24bz.html";
const kiviPdf = "https://raw.githubusercontent.com/mlresearch/v235/main/assets/liu24bz/liu24bz.pdf";
const kvquant = "https://proceedings.neurips.cc/paper_files/paper/2024/hash/028fcbcf85435d39a40c4d61b42c99a4-Abstract-Conference.html";
const kvquantPdf = "https://proceedings.neurips.cc/paper_files/paper/2024/file/028fcbcf85435d39a40c4d61b42c99a4-Paper-Conference.pdf";
const kitty = "https://proceedings.mlsys.org/paper_files/paper/2026/hash/e4d8d1b5120be349d3fff8878650cf45-Abstract-Conference.html";
const kittyPdf = "https://proceedings.mlsys.org/paper_files/paper/2026/file/e4d8d1b5120be349d3fff8878650cf45-Paper-Conference.pdf";
const bitdecoding = "https://ieeexplore.ieee.org/document/11408481/";
const bitdecodingPdf = "https://arxiv.org/pdf/2503.18773v3";
const rethink = "https://proceedings.mlsys.org/paper_files/paper/2025/hash/26289c647c6828e862e271ca3c490486-Abstract-Conference.html";
const rethinkPdf = "https://proceedings.mlsys.org/paper_files/paper/2025/file/26289c647c6828e862e271ca3c490486-Paper-Conference.pdf";
const perHeadPr = "https://github.com/vllm-project/vllm/pull/30141";
const sparseC8Pr = "https://github.com/vllm-project/vllm-ascend/pull/11228";
const mxfp8WorkerPr = "https://github.com/vllm-project/vllm-ascend/pull/18485";
const queryFusionPr = "https://github.com/vllm-project/vllm/pull/24914";
const skipLayersPr = "https://github.com/vllm-project/vllm/pull/33695";

export const kvFp8Benchmark = {
  url: "https://vllm.ai/blog/2026-04-22-fp8-kvcache#single-request-benchmarking",
  conditions: "Llama-3.1-8B · 单张 H100 · vLLM v0.19.1 / FlashAttention-3 · 并发 1 · 输出 128 tokens",
  breakEvenTokens: 7_010,
  // Figure 2 reports these rounded coefficients. Slope is in milliseconds per input token.
  fits: [
    { format: "BF16", intercept: 6.44, slope: 4.37e-5 },
    { format: "FP8", intercept: 6.58, slope: 2.37e-5 },
  ],
} as const;

function evidence(refId: string, section: string, sourceUrl: string, summary: string, ...metrics: string[]): AclGraphEvidenceRef {
  return { refId, section, sourceUrl, quoteExcerpt: `摘要｜${summary}`, metrics };
}

export const kvQuantizationProblems: readonly AclGraphProblem[] = [
  {
    id: "quantization-granularity", index: 1, slug: "quantization-granularity",
    title: "同一位宽下，K 和 V 应沿哪个维度量化？", shortTitle: "量化粒度", priorityBadge: "数值表示",
    gap: {
      background: "对象是长上下文注意力层保存的历史 K/V。给定模型、历史激活、缓存预算和任务质量门槛，需为 K、V 各选位宽和共享缩放系数的范围，产出可被后端消费且满足质量门槛的缓存表示。共享范围过大时，异常值会拉大步长，使普通值的量化误差增大。",
      existingLimitations: "KIVI 按 K 和 V 的分布差异选择不同量化轴。KVQuant 进一步调整 Key 的 RoPE 位置，并用码本和异常值分离降低误差。vLLM 的按头校准 PR 展示 FP8 缩放如何接入缓存写入与 Attention。它和两篇论文解决相邻的粒度问题，所用格式和分组轴各有不同。",
      researchOpportunity: "固定模型、后端与有效字节预算，比较按张量、按头及后端支持的更细粒度，同时记录长上下文逐样本质量、缩放元数据与写入代价。结果可用于判断更细粒度在哪些层值得启用。",
    },
    papers: [
      {
        id: "paper-kivi", kind: "paper", paperId: "kivi", arxivId: "2402.02750",
        title: "KIVI: A Tuning-Free Asymmetric 2bit Quantization for KV Cache",
        url: kivi, authors: ["Zirui Liu", "Jiayi Yuan", "Hongye Jin", "Shaochen Zhong", "Zhaozhuo Xu", "Vladimir Braverman", "Beidi Chen", "Xia Hu"],
        venueOrYear: "ICML 2024", venueName: "ICML", venueTier: "peer_reviewed", publicationStatus: "accepted", readDepth: "fulltext",
        summaryLine: "按通道量化 Key，按 token 量化 Value，将分布差异转成两种不同的缓存布局。",
        problem: {
          question: "自回归模型每生成一步都会新增 K 和 V。怎样分别给 K 和 V 选量化分组，把大部分历史缓存压到 2 位，同时支持持续写入和读取？",
          inputs: "给定预训练模型、历史 K/V 张量，以及每个生成步新产生的一组 K/V。",
          output: "可在线追加、可供 Attention 读取的低位 KV 缓存，以及使用该缓存得到的生成结果。",
          constraints: "模型权重固定，量化方案无需预先调参。生成仍需访问历史 K/V，任务质量以原 FP16 缓存为参照。",
        },
        method: {
          keyIdea: "Key 的大值集中在部分通道，Value 的误差更适合按 token 控制。作者分别为 K、V 选分组轴，并为流式追加保留高精度尾部。",
          designPoints: [
            { title: "两套分组", challengeAddressed: "避免少数大值扩大无关元素的步长", mechanism: "K 按固定通道沿 token 维分组，V 按 token 在通道维分组。" },
            { title: "近期缓存", challengeAddressed: "生成时逐 token 写入而分组需要累积", mechanism: "保留浮点残留部分，达到分组条件后量化，并把量化部分与残留部分共同用于注意力。" },
          ],
        },
        effectsAndLimits: {
          performanceSummary: "作者报告相近显存占用下批大小最多为 FP16 的 4 倍，吞吐为 2.35–3.47 倍。",
          experimentalConditions: "第 4.2.4 节、图 4。单张 A100 80 GB，Llama-2-7B，KIVI 残留长度 32 或 128，逐步升批直到显存不足。",
          limitations: "吞吐对照随批大小变化。按可容纳的最大批大小比较，回答的是显存有约束时的处理能力。",
          engineeringApplicability: "论文给出 GPU 实现。若接到分页引擎，需要核验分组与页边界、追加及读取的支持。",
        },
        evidenceRefs: [
          evidence("KIVI-method", "§3.2–3.3 · 量化轴与流式缓存", kiviPdf, "K 的通道异常值和 V 的 token 误差分别驱动两种分组。"),
          evidence("KIVI-batch", "§4.2.4 · 图 4", kiviPdf, "相近显存下允许更大的批，作者按批大小扫吞吐。", "A100 80 GB · Llama-2-7B · FP16 对照 · 2.35–3.47× 吞吐"),
        ],
      },
      {
        id: "paper-kvquant", kind: "paper", paperId: "kvquant", arxivId: "2401.18079",
        title: "KVQuant: Towards 10 Million Context Length LLM Inference with KV Cache Quantization",
        url: kvquant, authors: ["Coleman Hooper", "Sehoon Kim", "Hiva Mohammadzadeh", "Michael W. Mahoney", "Yakun Sophia Shao", "Kurt Keutzer", "Amir Gholami"],
        venueOrYear: "NeurIPS 2024", venueName: "NeurIPS", venueTier: "peer_reviewed", publicationStatus: "accepted", readDepth: "fulltext",
        summaryLine: "将 Key 量化放在 RoPE 之前，并配合非均匀码本和稀疏异常值，减小 3 位表示的误差。",
        problem: {
          question: "固定显存预算下，怎样把历史 K/V 压到 3 位等低位宽，从而保存更长的上下文，同时尽量保留语言建模和长文检索能力？",
          inputs: "给定带 RoPE 的预训练模型、各层历史 K/V、目标位宽及用于离线校准的样本。",
          output: "可供注意力消费的低位 KV 表示及必要的辅助数据，使给定显存能保存更长的历史。",
          constraints: "保持注意力所需的位置关系，容量按数据与辅助信息合计，质量以原 FP16 缓存为参照。",
        },
        method: {
          keyIdea: "共同设计 Key 的量化位置、数值表示与异常值存储。",
          designPoints: [
            { title: "先量化 Key，再恢复位置旋转", challengeAddressed: "利用旋转前较稳定的通道分布", mechanism: "缓存 RoPE 前按通道量化的 Key，消费时恢复 Key 并执行旋转。" },
            { title: "将常见值和异常值分别编码", challengeAddressed: "让低位密集部分保留足够分辨率", mechanism: "用逐层校准的非均匀码本表示密集部分，逐向量选出的异常值用稀疏结构保存。" },
          ],
        },
        effectsAndLimits: {
          performanceSummary: "表 1 的 LLaMA-7B 在 WikiText-2 上，基线困惑度为 5.68，3 位加 1% 异常值为 5.75。同表的 KV 体积估算从 64.0 GB 到 13.3 GB。",
          experimentalConditions: "困惑度采用论文的语言建模评估。表中的容量统一按 128K 长度估算，并按表注忽略各模型原生上下文长度限制。",
          limitations: "稀疏异常值和码本需要存储与读取，校准流程随模型调整。容量估算和该任务的困惑度分别对应不同指标。",
          engineeringApplicability: "论文 §3.7、§4.4 给出专用 GPU 内核。迁移需匹配 RoPE 位置、码本和稀疏数据的消费路径。",
        },
        evidenceRefs: [
          evidence("KVQuant-method", "§3.1–3.4 · 表示方法", kvquantPdf, "将粒度、RoPE 位置、权重敏感度码本和异常值存储一起设计。"),
          evidence("KVQuant-size", "表 1 · 困惑度与缓存估算", kvquantPdf, "LLaMA-7B 的两行对照。", "WikiText-2 PPL：5.68 → 5.75", "128K 估算缓存：64.0 → 13.3 GB"),
        ],
      },
    ],
    prs: [
      {
        id: "pr-vllm-30141", kind: "pr", prId: "vllm-30141", repository: "vllm-project/vllm", number: 30141,
        title: "Add llmcompressor fp8 kv-cache quant (per-tensor and per-attn_head)", displayTitle: "在 vLLM 接入按张量与按注意力头的 FP8 校准缩放",
        url: perHeadPr, state: "merged", mergedAt: "2026-01-22T20:29:58Z", vllmStatus: "merged_core",
        ascendApplicability: "cuda_specific_needs_port", hardwareDependency: "FlashAttention-3",
        ascendEvidence: "按头路径使用 FlashAttention-3 与 CUDA 缓存写入内核。适用性以该后端的扩展与测试为据。",
        summaryLine: "贯通校准系数的加载、Q 量化和 K/V 缓存写入，让兼容后端按注意力头选用不同范围。",
        problem: "原有服务路径使用张量级系数。FA3 能接收按头的系数，但缓存写入和部分量化内核原先按标量系数处理。",
        optimization: "接入 llm-compressor 的静态系数。Q 的静态计算支持扩展后的 scale 数组，K/V 写入在 NHD 和 HND 两种布局读取相应头的系数。",
        effectsAndLimits: {
          resultSummary: "PR 扩充内核测试，并报告 Llama-2-7B、Llama-3.1-8B 和 Qwen3-8B 的既有路径 GSM8K 回归结果与改动前一致。",
          experimentalConditions: "PR 正文 Summary、Tests。主干合入提交 44f08af3a75edcd64e525ac619ebb3b52b99a9c5。",
          limitations: "测试支持兼容性和功能判断。按头校准的质量收益需要按模型、校准样本与任务另行对照。",
        },
        evidenceRefs: [
          evidence("vLLM-30141", "PR · Summary / Tests", perHeadPr, "按头系数需贯通 Q 量化、缓存写入和 FA3 的调用。", "NHD、HND · GSM8K 回归"),
        ],
      },
    ],
  },
  {
    id: "paged-layout", index: 2, slug: "paged-layout",
    title: "低比特数据和量化系数怎样放进可回收的缓存页？", shortTitle: "分页布局", priorityBadge: "缓存管理",
    gap: {
      background: "给定引擎的块表、缓存格式和读取内核，物理页要存放 K/V 数据及其对应的 scale 或索引。页重新分给另一请求时，内核仍需按正确地址读取数据及元信息。布局不匹配会增加重排成本，页生命周期处理有误会导致错误恢复。",
      existingLimitations: "Kitty 将混合位宽 Key 页拆成规则的 2 位张量。vLLM Ascend 的 A3 稀疏 C8 布局 PR 展示合并缓存的容量变化，MXFP8 v2 worker PR 展示页视图重建与静态 V scale 的维护。三者对应不同格式，分别说明布局与页生命周期怎样影响代价和正确性。",
      researchOpportunity: "在同一后端、同一格式及页大小下，按每有效 token 的总字节核算数据、元信息、填充和页内空槽，并量化追加、复用和回收时的转换成本。",
    },
    papers: [
      {
        id: "paper-kitty", kind: "paper", paperId: "kitty",
        title: "Kitty: Accurate and Efficient 2-bit KV Cache Quantization with Dynamic Channel-wise Precision Boost",
        url: kitty, authors: ["Haojun Xia", "Xiaoxia Wu", "Jisen Li", "Tsai-chuan Wu", "Junxiong Wang", "Jue Wang", "Chenxi Li", "Aman Singhal", "Alay Dilipbhai Shah", "Alpay Ariyak", "Donglin Zhuang", "Zhongzhu Zhou", "Ben Athiwaratkun", "Zhen Zheng", "Shuaiwen Song"],
        venueOrYear: "MLSys 2026", venueName: "MLSys", venueTier: "peer_reviewed", publicationStatus: "accepted", readDepth: "fulltext",
        summaryLine: "把 2/4 位 Key 页拆成统一 2 位宽度的密集低位与稀疏高位，让分块读取和反量化更规则。",
        problem: {
          question: "怎样让大部分 K/V 用 2 位存储，同时为少数敏感 Key 通道保留更高精度，使分页 Decode 仍能高效读缓存？",
          inputs: "给定长上下文模型、持续追加的历史 K/V、可用的 2 位与 4 位格式，以及 Attention 的分页读入方式。",
          output: "Key 通道的精度分配、可由 Attention 消费的混合精度缓存页，以及使用该缓存生成的结果。",
          constraints: "目标是接近 2 位缓存的空间开销，同时控制长文任务质量损失。索引、解包与反量化都计入运行成本。",
        },
        method: {
          keyIdea: "按页统一基本编码宽度，在 Attention 内按块恢复混合精度数据。",
          designPoints: [
            { title: "分离高低位", challengeAddressed: "规则读取并只保存敏感通道的高位", mechanism: "所有通道保存低两位，只为提升到 4 位的通道保存高两位，通过通道索引定位。" },
            { title: "周期更新与分块恢复", challengeAddressed: "摊销选择和缓存写入的开销", mechanism: "周期性更新敏感度并批量量化。在读取时由 Triton 内核恢复当页所需的数据。" },
          ],
        },
        effectsAndLimits: {
          performanceSummary: "作者报告固定显存预算下与 FP16 对比，批大小最高约 8 倍、吞吐约 2.1–4.1 倍。",
          experimentalConditions: "§5 与图 5。吞吐图使用单张 A100 80 GB、Qwen3-8B、约百 token 输入及 8192 token 输出，随批大小扫描直至显存不足。",
          limitations: "图 5 属于长输出、以 decode 为主的工况，收益包含可容纳更大批带来的影响。",
          engineeringApplicability: "论文使用 Triton 及专用页协议。接入其他引擎时需对应物理页、索引元数据和内核布局。",
        },
        evidenceRefs: [
          evidence("Kitty-layout", "§4.1–4.3 · 图 3、图 4", kittyPdf, "页内低位密集存储，敏感通道高位紧凑存储，读取时按索引恢复。", "论文示例分组 128 tokens"),
          evidence("Kitty-throughput", "摘要与 §5 · 图 5", kittyPdf, "作者演示相同显存预算下压缩允许更大的批，继而提高吞吐。", "A100 80 GB · Qwen3-8B · 8192 输出 tokens"),
        ],
      },
    ],
    prs: [
      {
        id: "pr-ascend-11228", kind: "pr", prId: "ascend-11228", repository: "vllm-project/vllm-ascend", number: 11228,
        title: "[Feature][Refactor] Support SFA C8 on A3 with unified packed KV cache layout", displayTitle: "为昇腾 A3 稀疏注意力接入打包的 C8 KV 布局",
        url: sparseC8Pr, state: "merged", mergedAt: "2026-07-11T06:20:06Z", vllmStatus: "merged_core",
        ascendApplicability: "ascend_pr_available", hardwareDependency: "Ascend A3 · SFA",
        ascendEvidence: "PR 描述明确以 A3 稀疏注意力支持为目标，并附单节点 A3 的 GLM-5 W8A8 记录。",
        summaryLine: "统一稀疏 C8 的打包布局，并避免给无 indexer 的层分配无用缓存。",
        problem: "SFA 路径使用独立的量化开关和若干 K/V、indexer 张量。无 indexer 层的额外分配和不同平台的布局差异增加了复杂度。",
        optimization: "将 K/V 转成统一的打包 CKV 表示，带 indexer 的层保留 indexer K 与 scale。无 indexer 的层只分配实际所需的缓存。",
        effectsAndLimits: {
          resultSummary: "PR 对比表记录 C16 为 75,600，C8 为 122,309，作者报告容量约 1.62 倍。原表未注明数值单位。",
          experimentalConditions: "单节点 Ascend A3、GLM-5 W8A8、vLLM v0.23.0。PR 合入提交 587ac6aa8920881a4276ee6cea30c33392424e9e。",
          limitations: "表中指标是该部署报告的缓存大小。延迟和吞吐需另行测量，适用范围为所列稀疏 C8 路径。",
        },
        evidenceRefs: [
          evidence("Ascend-11228", "PR · 改动概述与 KV Cache Size 表", sparseC8Pr, "统一稀疏 C8 分配后给出 A3 上 C16/C8 的容量对照。", "75,600 → 122,309（原表未注明单位）"),
          evidence("Ascend-11228-diff", "Files changed · KV cache interface 与 SFA", `${sparseC8Pr}/files`, "布局改动覆盖缓存规范、SFA 和 worker 的缓存构造。"),
        ],
      },
      {
        id: "pr-ascend-18485", kind: "pr", prId: "ascend-18485", repository: "vllm-project/vllm-ascend", number: 18485,
        title: "[Attention][Feature] Support C8 MXFP8 KV cache quantization in Ascend v2 worker", displayTitle: "让 Ascend v2 worker 管理 MXFP8 KV 页及其缩放系数",
        url: mxfp8WorkerPr, state: "merged", mergedAt: "2026-10-16T01:36:05Z", vllmStatus: "merged_core",
        ascendApplicability: "ascend_pr_available", hardwareDependency: "Ascend v2 worker · MXFP8 C8",
        ascendEvidence: "依据为 vLLM Ascend v2 worker 的代码和新增单元测试。具体 NPU 型号仍按目标部署的算子与版本核对。",
        summaryLine: "接入 MXFP8 页规格和视图，并在重分配或清零时处理静态 V scale。",
        problem: "v2 worker 清空旧请求的 KV 页时，旧 K/V 数据需要清除，静态 V 缩放系数仍是后续读取 V 所需的参数。页重新分给新请求时，也要确保该页具备这个系数，注意力计算才能按 MXFP8 格式解释新写入的 V。",
        optimization: "启用 MXFP8 时改写缓存规格，按布局重塑视图，并在页重新分配时恢复静态 V scale。使用专用页清零逻辑保留应保留的 scale。",
        effectsAndLimits: {
          resultSummary: "PR 增加缓存规格改写、缓存重塑、V scale 填充与清零的单元测试。",
          experimentalConditions: "测试文件 test_attn_utils_v2.py 与 test_model_runner_v2.py。合入提交 fe686bc79a81bcc2cbcff5b1717b07ed67a66404。",
          limitations: "验证口径为 worker 功能。性能与各芯片、各模型的支持矩阵需要按实际部署证据确认。",
        },
        evidenceRefs: [
          evidence("Ascend-18485", "PR · 改动概述与测试计划", mxfp8WorkerPr, "改写全注意力缓存规格并处理页重新分配与清零时的 V scale。"),
          evidence("Ascend-18485-diff", "Files changed · worker/v2 和单元测试", `${mxfp8WorkerPr}/files`, "缓存形状、scale 和页清理均有对应变更。"),
        ],
      },
    ],
  },
  {
    id: "attention-consumption", index: 3, slug: "attention-consumption",
    title: "Attention 何时应分块反量化，何时能用低精度直接算？", shortTitle: "注意力计算", priorityBadge: "执行路径",
    gap: {
      background: "生成每个 token 都要读取历史 K/V。如果先把整段 KV 转成 BF16 并写进显存临时区，计算前还要把它再读一遍。某些 FP8 路径还要单独调用算子量化当前 Query，给每步生成增加一笔基本不随上下文长度变化的开销。缓存虽然变小了，这两类开销仍会拖慢生成。问题是如何在满足质量要求的前提下，减少转换和额外读写的时间。",
      existingLimitations: "BitDecoding 在部分 GPU 上融合分块反量化与 Tensor Core 计算，并在 Blackwell 上利用原生 FP4 格式。vLLM 的 Query 量化融合 PR 处理另一处开销，把 FP8 Q 的量化改成编译器可融合的操作。两项证据各自说明读取侧和 Query 准备侧的优化机制。",
      researchOpportunity: "固定模型权重、质量门槛、输入形状与后端，在可用路径之间比较实际 QK/PV 精度、量化或还原成本、临时显存和端到端时延，分别观察继续 Prefill 和单 token Decode。",
    },
    papers: [
      {
        id: "paper-bitdecoding", kind: "paper", paperId: "bitdecoding", arxivId: "2503.18773",
        title: "BitDecoding: Unlocking Tensor Cores for Long-Context LLMs with Low-Bit KV Cache",
        url: bitdecoding, authors: ["Dayou Du", "Shijie Cao", "Jianyi Cheng", "Luo Mai", "Ting Cao", "Mao Yang"],
        venueOrYear: "HPCA 2026", venueName: "HPCA", venueTier: "peer_reviewed", publicationStatus: "accepted", readDepth: "fulltext",
        summaryLine: "在 GPU 内核中流水化反量化并把乘法交给 Tensor Core，另用 Blackwell 原生 FP4 路径展示不同算术选择。",
        problem: {
          question: "长上下文解码中，如果先把整段低比特 KV 转成乘法能用的格式，计算就得等转换结束，还要把转换后的数据写入显存再读出。怎样继续用低比特存储 KV，同时减少这些等待和读写，算出当前步的注意力结果？",
          inputs: "当前解码步的 Query、历史 2 位或 4 位 K/V 及其量化参数，以及目标 GPU 支持的矩阵乘格式。",
          output: "当前步的 Attention 输出，并缩短读取、转换和计算合计的时间。",
          constraints: "按模型给定的因果关系和注意力头映射计算。低比特缓存继续留在显存，格式转换和临时写回计入耗时。",
        },
        method: {
          keyIdea: "按硬件可用计算格式安排缓存布局、转换与乘加。",
          designPoints: [
            { title: "协同转换与乘加", challengeAddressed: "减少格式恢复等待与全量中间物化", mechanism: "构造适合 Tensor Core 的布局，warp 并行恢复低比特数据，利用流水衔接转换和矩阵计算。" },
            { title: "按架构特性调整算术", challengeAddressed: "利用各代 GPU 不同的低精度支持", mechanism: "Hopper 使用异步矩阵指令，Blackwell 可采用 NVFP4 或 MXFP4 对应的原生低精度路径。" },
          ],
        },
        effectsAndLimits: {
          performanceSummary: "作者报告单卡 A100、LLaMA-3.1-8B、128K 上下文时，单批 decode 对非融合注意力基线最高约 3.3 倍。",
          experimentalConditions: "第 VI-B 节与图 12，采用通道级量化变体。Blackwell 的原生 FP4 内核测试属另一组实验。",
          limitations: "结果随缓存长度、批大小、基线与 GPU 变化。此处的指标是 decode，继续 Prefill 的收益需单独核对。",
          engineeringApplicability: "GPU 原型对布局和 Tensor Core 指令有具体假设，设备与后端选路以实验口径为准。",
        },
        evidenceRefs: [
          evidence("BitDecoding-mechanism", "§III–V · 架构与硬件优化", bitdecodingPdf, "通过布局与流水把低比特缓存解码接到矩阵乘，Blackwell 的原生 FP4 是独立路径。"),
          evidence("BitDecoding-e2e", "§VI-B · 图 12 · 单批延迟", bitdecodingPdf, "作者对照非融合注意力基线，长上下文单批 decode 加速随缓存长度变化。", "A100 · LLaMA-3.1-8B · 128K · 最高约 3.3×"),
        ],
      },
    ],
    prs: [
      {
        id: "pr-vllm-24914", kind: "pr", prId: "vllm-24914", repository: "vllm-project/vllm", number: 24914,
        title: "[torch.compile] Make Query Quantization Fusable", displayTitle: "把 FP8 Query 量化变成可被 torch.compile 融合的操作",
        url: queryFusionPr, state: "merged", mergedAt: "2025-09-25T13:25:12Z", vllmStatus: "merged_core",
        ascendApplicability: "unverified", hardwareDependency: "vLLM FlashAttention · torch.compile",
        ascendEvidence: "PR 首次接入的路径为 FlashAttention，目标 Ascend 后端是否使用等价融合需要单独核对。",
        summaryLine: "将 Q 量化从后端自定义算子移到可编译的 Attention 层，降低每步的固定调用开销。",
        problem: "FP8 注意力需要准备低精度 Q。后端内的自定义量化操作挡住了编译器与周边操作的融合，形成基本不随上下文长度增长的开销。",
        optimization: "将量化移到 Attention 层并用编译器支持的 PyTorch 运算表达，让 torch.compile 可以将其与前后操作融合。",
        effectsAndLimits: {
          resultSummary: "PR 的服务样例中，FP8 默认路径中位 ITL 从 6.74 ms 到 6.66 ms。中位 TTFT 从 30.26 ms 到 31.82 ms，两个阶段变化方向不同。",
          experimentalConditions: "Llama-3.1-8B-Instruct，sonnet 数据，配置输入 1,000、输出 200 tokens，20 个请求，最大并发 1，关闭前缀缓存。合入提交 69a8c8e99ab9e16028453efd5e7860063f002bf8。",
          limitations: "PR 的小样本说明该路径可以做融合。测试表给出样例统计，缺少可用来判断小幅变化是否稳定的重复实验。",
        },
        evidenceRefs: [
          evidence("vLLM-24914", "PR · Purpose / Test Plan / Test Result", queryFusionPr, "保持 FP8 缓存配置，对比 Q 量化变得可融合前后的服务观测。", "中位 ITL：6.74 → 6.66 ms", "中位 TTFT：30.26 → 31.82 ms"),
        ],
      },
    ],
  },
  {
    id: "serving-benefit", index: 4, slug: "serving-benefit",
    title: "少占显存什么时候会变成请求更快或吞吐更高？", shortTitle: "服务收益", priorityBadge: "线上负载",
    gap: {
      background: "长文摘要服务可能因缓存页不够而接不进更多请求，也可能已成功接纳请求，但 Decode 的 token 间隔偏长。给定模型、后端、请求到达过程、显存预算和质量门槛，要判断低精度缓存能增加多少可用并发，或在同一负载下缩短多少延迟。",
      existingLimitations: "vLLM 在单张 H100 上测得 Llama-3.1-8B 的 BF16／FP8 单请求 ITL 拟合交点约为 7,000 个输入 token。短输入处两者接近，输入继续变长时 FP8 的 ITL 增长较慢。滑窗层 PR 给出另一种模型的按层启用对照。Rethinking 的实验还观察到一些压缩样本输出变长，完成时间需要结合实际生成长度评估。",
      researchOpportunity: "如果服务接不进请求，固定显存预算，检查页池占用、抢占和满足延迟目标的吞吐。如果生成偏慢，固定模型、输入、并发和生成长度，确认实际 Attention 路径后对比 TTFT 与 ITL。再允许自然停止，记录输出长度、质量和请求完成时延。",
    },
    papers: [
      {
        id: "paper-rethinking", kind: "paper", paperId: "rethink-kv-compression", arxivId: "2503.24000",
        title: "Rethinking Key-Value Cache Compression Techniques for Large Language Model Serving",
        url: rethink, authors: ["Wei Gao", "Xinyu Zhou", "Peng Sun", "Tianwei Zhang", "Yonggang Wen"],
        venueOrYear: "MLSys 2025", venueName: "MLSys", venueTier: "peer_reviewed", publicationStatus: "accepted", readDepth: "fulltext",
        summaryLine: "在带分页和优化 Attention 的框架下比较压缩，发现吞吐变化和输出长度都影响服务耗时。",
        problem: {
          question: "在已有高效 Attention 的推理服务中，怎样判断一种 KV 压缩方案能否节省请求耗时，同时维持输出质量？",
          inputs: "给定模型、推理框架、候选 KV 压缩方案、未压缩基线，以及请求长度、批大小和任务样本。",
          output: "按工况报告 Prefill 与 Decode 吞吐、实际输出长度和逐样本质量，据此判断压缩收益与代价。",
          constraints: "同一工况采用可比基线，分开计量输入处理和生成阶段，并保留压缩引起的输出长度变化。",
        },
        method: {
          keyIdea: "以较强的框架基线重新评估代表方法，并分别统计首段、生成与样本级指标。",
          designPoints: [
            { title: "按阶段与框架对照", challengeAddressed: "识别压缩结果对批、并行度和实现的依赖", mechanism: "结合 TRL、PagedAttention 与 LMDeploy 比较，在多个批、长度和张量并行度下记录 Prefill、Decode 吞吐。" },
            { title: "核查生成长度和坏样本", challengeAddressed: "识别平均吞吐和平均质量掩盖的代价", mechanism: "使用 ShareGPT 检查生成长度分布，并用 LongBench 查找受到影响的样本。" },
          ],
        },
        effectsAndLimits: {
          performanceSummary: "表 3 中 KIVI-4 在 TP=1 时，Prefill 吞吐为 FP16 的 1.06 倍，Decode 为 0.98 倍。作者还观察到部分样本经压缩后输出变长。",
          experimentalConditions: "第 4 节与附录 B–C。主实验使用 A6000 等 GPU 和 LLaMA/Mistral 系列模型。表 3 的倍率按对应 TP 下的 FP16 基线计算。",
          limitations: "阶段吞吐、长度分布与质量属于不同实验口径。结论覆盖论文当时的实现、方法和工作负载。",
          engineeringApplicability: "评价流程可用于其他服务框架。迁移时保留目标设备上的优化基线和负载分布。",
        },
        evidenceRefs: [
          evidence("Rethinking-throughput", "§4.1–4.2 · 图 1、表 3", rethinkPdf, "同一压缩方法相对优化基线的收益随阶段与并行度变化。", "KIVI-4、TP=1：Prefill 1.06×，Decode 0.98×"),
          evidence("Rethinking-length", "§4.3 · 输出长度分布", rethinkPdf, "部分输入生成更长的回复，因此需要用真实输出长度核算请求完成时间。"),
        ],
      },
    ],
    prs: [
      {
        id: "pr-vllm-33695", kind: "pr", prId: "vllm-33695", repository: "vllm-project/vllm", number: 33695,
        title: "enable skipping of SW attention layers when using FP8 KV cache", displayTitle: "允许 FP8 KV 量化跳过滑动窗口层",
        url: skipLayersPr, state: "merged", mergedAt: "2026-03-27T13:25:02Z", vllmStatus: "merged_core",
        ascendApplicability: "unverified", hardwareDependency: "NVIDIA H100 · 混合注意力",
        ascendEvidence: "该 PR 在 H100 上报告测试。混合缓存配置在 Ascend 上是否可用，需要按目标版本和后端确认。",
        summaryLine: "把 FP8 用在全注意力层，短滑窗层保留 BF16，从而减少短窗口的量化开销。",
        problem: "全注意力层访问的缓存随上下文增长，短滑窗层访问范围有上限。统一启用量化时，两类层都要承担转换。",
        optimization: "允许按层类型跳过 KV 量化。测试配置保留滑动窗口层的 BF16，并继续对全注意力层使用 FP8。",
        effectsAndLimits: {
          resultSummary: "gpt-oss-20b 长输入中位 ITL 随 BF16、全 FP8、跳过滑窗三种配置分别为 4.56、4.30、4.19 ms。全 FP8 与跳过滑窗的中位 TTFT 分别约 5.26 与 5.30 s。",
          experimentalConditions: "单张 H100，gpt-oss-20b，配置输入 130,000 tokens、输出 512 tokens，10 请求，最大并发 1，关闭前缀缓存。合入提交 98e7f223b9fb03537adc856e594a34a3cd018536。",
          limitations: "数据来自低并发指定负载。滑窗大小、层型比例和 Attention 后端变化时，量化所节省的流量和转换代价会变化。",
        },
        evidenceRefs: [
          evidence("vLLM-33695", "PR · Test Plan 与 gpt-oss-20b 中位数表", skipLayersPr, "短窗口保留 BF16 后，在该长输入场景降低了 token 间隔。", "ITL：4.56 / 4.30 / 4.19 ms", "130,000 输入、512 输出 tokens · 单 H100"),
        ],
      },
    ],
  },
];
