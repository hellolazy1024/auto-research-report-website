import type { AclGraphPrCard } from "./aclgraph-analysis";

const vllm = "vllm-project/vllm";
const ascend = "vllm-project/vllm-ascend";
const sglang = "sgl-project/sglang";

function mergedPr(
  repository: string, number: number, mergedAt: string, commit: string,
  detail: Pick<AclGraphPrCard, "title" | "displayTitle" | "hardwareDependency" | "ascendApplicability" |
    "ascendEvidence" | "summaryLine" | "problem" | "optimization" | "effectsAndLimits">,
  patch: { section: string; summary: string; sourcePath: string },
  releaseTag?: string,
): AclGraphPrCard {
  const repoUrl = `https://github.com/${repository}`;
  const url = `${repoUrl}/pull/${number}`;
  return {
    id: `pr-${repository.split("/")[1]}-${number}`, kind: "pr", prId: `github:${repository}#${number}`,
    repository, number, url, state: "merged", mergedAt, vllmStatus: "merged_core", ...detail,
    evidenceRefs: [
      { refId: "patch", section: patch.section, quoteExcerpt: `补丁要点（摘要）｜${patch.summary}`, metrics: [], sourceUrl: `${url}/files` },
      { refId: "implementation", section: "合入时的实现文件", quoteExcerpt: patch.sourcePath,
        metrics: [], sourceUrl: `${repoUrl}/blob/${commit}/${patch.sourcePath}` },
      { refId: "validation", section: "PR 正文验证记录与讨论", quoteExcerpt: `验证口径｜${detail.effectsAndLimits.experimentalConditions}`, metrics: [], sourceUrl: url },
      { refId: "merge", section: "主干合入提交", quoteExcerpt: releaseTag
        ? `已确认发布标签 ${releaseTag} 包含此提交。`
        : "已核实进入主干。此处用合入提交定位版本，发行版包含情况待验证。",
      metrics: [commit], sourceUrl: `${repoUrl}/commit/${commit}` },
      ...(releaseTag ? [{ refId: "release", section: "合入提交到发行标签的提交关系",
        quoteExcerpt: `版本核对｜${releaseTag}`, metrics: [], sourceUrl: `${repoUrl}/compare/${commit}...${releaseTag}` }] : []),
    ],
  };
}

export const nixlPush = mergedPr(vllm, 35264, "2026-06-12T10:38:41Z", "88ed63621866d1e4bdaacc560c911f7b8859c53d", {
  title: "[KV Connector]: Support KV push from Prefill to Decode node using Nixl KV Connector",
  displayTitle: "由 P 端主动将已完成的 KV 推给 D",
  hardwareDependency: "原 PR 的 GPU 实验使用 AWS P5en，后端依赖 NIXL 的注册与传输能力。",
  ascendApplicability: "unverified",
  ascendEvidence: "该补丁属于 vLLM 上游 NIXL 路径。昇腾的 Mooncake Push 支持范围应从对应插件证据核对。",
  summaryLine: "D 尽早准备接收地址，P 端在请求 KV 就绪后发起 WRITE，覆盖元数据先到和 KV 先就绪两种顺序。",
  problem: "旧 NIXL Pull 路径通常由代理先等 P 完成，再让 D 分配缓存并发起 READ，连接与接收准备处在交接关键路径。",
  optimization: "在独立的 Push 路径中安排并发请求，通过通知匹配 D 的块注册与 P 端计算完成。有了源和目标后提交 WRITE，并以通知推进行为和资源释放。该版按请求交接，逐层推送是独立的优化。",
  effectsAndLimits: {
    resultSummary: "作者测试了 1P1D 的推送与正确性，并报告了 Sonnet 工作负载的性能对照。",
    experimentalConditions: "PR 正文的 1P1D、AWS P5en 和 vllm bench serve Sonnet 实验，以及补丁中的先后到达处理。",
    limitations: "收益受两端提交顺序、互连和调度器影响；初版合入能力需和后续实现对照，不从旧描述推断当前异构块大小支持。",
  },
}, { sourcePath: "examples/disaggregated/disaggregated_serving/disagg_proxy_pushconnector_demo.py", section: "Files changed：NIXL Push 连接器与代理示例", summary: "检查注册队列、匹配已完成请求和目标块、WRITE 完成通知与并发代理调用。" }, "v0.25.0");

export const ascendDcp = mergedPr(ascend, 21622, "2026-11-16T13:23:13Z", "72dfe368648345af6e480f575a4afe04ee425ad2", {
  title: "[Feature] Support bilateral DCP in MooncakePushConnector",
  displayTitle: "让 Ascend Mooncake Push 适配 P/D 两端不同 DCP",
  hardwareDependency: "Ascend NPU 路径，作者用 16 张 A3 卡验证 DeepSeek-V3.1 的一种配置。",
  ascendApplicability: "ascend_native",
  ascendEvidence: "vLLM Ascend 补丁、配置说明与 A3 NPU 正确性记录。",
  summaryLine: "把 P/D 的 DCP token 条带取交后映射到本地块表，允许两端使用不同 DCP 度。",
  problem: "原 MooncakePushConnector 拒绝 DCP 大于一。为 Decode 独立选择上下文切分时，两端一块 KV 所负责的逻辑 token 区间可能不同。",
  optimization: "逐层将 ready 区间与两端的 DCP 条带相交，再转换两端的 block table。为目标挑一组完整 P 副本，分别处理末尾非满块、空条带进度、DONE 计数与索引缓存复制。",
  effectsAndLimits: {
    resultSummary: "作者报告 CPU 单测和 A3 上短请求、跨 Prefill chunk 的长请求正确性验证。无独立吞吐评估。",
    experimentalConditions: "DeepSeek-V3.1-Terminus-w4a8-mtp-QuaRot，16 张 A3；验证包括 9,027 token 输入超过 8,192 token 的 P 端 chunk 预算。",
    limitations: "对应 MLA 路径，要求 PCP=1、各自 DCP 整除 TP、块大小和交织参数兼容。非 MLA 全注意力、带 DCP 的 Mamba 与 KVPP 超出该补丁范围。",
  },
}, { sourcePath: "vllm_ascend/distributed/kv_transfer/kv_p2p/mooncake/push_worker.py", section: "Files changed：Mooncake Push 规划与 DCP 测试", summary: "查 DCP 条带交集、两端 block table、选源副本与发送完成分支。" });

export const nixlReshard = mergedPr(vllm, 64475, "2026-11-02T20:31:23Z", "ca66f0906ffa7a9ffcbddcaa5f6ab919332a3bcb", {
  title: "[MiniMax-M3.1][P/D] NIXL KV-head re-sharding for per-head-contiguous NVFP4 pages",
  displayTitle: "按 KV 头重切 NVFP4 缓存页完成异构 TP 交接",
  hardwareDependency: "MiniMax-M3.1 的 MSA NVFP4 CUDA 路径，验证涉及 GB200、GB300。",
  ascendApplicability: "cuda_specific_needs_port",
  ascendEvidence: "补丁依赖 NVFP4 页内布局和该模型的 MSA CUDA 写入实现，缺少 Ascend 对应验证。",
  summaryLine: "只在页声明按头连续时建立头切分偏移，保持不满足布局要求的 NVFP4 后端被拒绝。",
  problem: "不同 TP 度导致同一 token 的所有 KV 头分布不同。原路径无法假设 NVFP4 页中各头是连续字节，因此拒绝异构 TP。",
  optimization: "由 AttentionSpec 声明 head-major 物理槽位，NIXL 用布局计算每个目标 rank 的起止字节并重切分。验证用真实插入内核产生的 TP1 页，对照子头页的字节。",
  effectsAndLimits: {
    resultSummary: "作者报告连接器的单测和跨 TP 的字节校验，支持典型 TP1 到 TP4 的映射。",
    experimentalConditions: "GB200 上运行 NIXL/几何及 KV 单测；PR 记录首修订在 GB300 跑过真实内核的逐字节测试。",
    limitations: "仅按头连续的 NVFP4 页启用；FlashInfer NVFP4 的页内排布仍不支持这条异构 TP 路径。未报告服务 goodput 增益。",
  },
}, { sourcePath: "vllm/models/minimax_m3/nvidia/sparse_attention_msa.py", section: "Files changed：AttentionSpec、NIXL 页偏移、NVFP4 写入测试",
  summary: "核对 kv_head_major_slots 门控以及真实写入产生的每头字节排列。" }, "v0.34.0");

export const ascendAddresses = mergedPr(ascend, 22661, "2026-11-27T07:30:19Z", "442b803def7c5f36c8b8392e44e01816acf03a33", {
  title: "[Performance][KV Transfer] Optimize Mooncake V2 addresses and SWA metadata",
  displayTitle: "压低 Ascend Mooncake 的描述符成本并裁剪滑窗元数据",
  hardwareDependency: "vLLM Ascend Mooncake V2，提交者报告 A3 和 A5 的 Pull 服务对照。",
  ascendApplicability: "ascend_native",
  ascendEvidence: "Ascend 插件的 Pull/Push worker、scheduler、滑窗测试与发行说明片段。",
  summaryLine: "用 NumPy 向量化地址计算和复用偏移，按滑窗保留范围减少 Pull 元数据。",
  problem: "长上下文交接时，Python 逐块造对象并重复算多层地址。部分滑动窗口以外的块还写入 Pull 元数据。",
  optimization: "用数组表示连续与离散范围，在同一请求且布局匹配时复用地址和长度。保留跨度和块序，按有效滑窗后缀裁剪元数据，并恢复逻辑起点再比对目标缺失块。",
  effectsAndLimits: {
    resultSummary: "原作者报告单测和 Pull 服务对照，验证裁剪与描述符顺序。历史基线的端到端差异难单独归因于地址计算。",
    experimentalConditions: "Pull/Push 单测及最终滑窗边界测试；A3/A5 的 Pull 服务实验用各自历史基线，排除预热窗口。",
    limitations: "保持 Mooncake READ/WRITE 接口不变，网络竞争或 Push 服务性能的收益需要另行测量。Mamba 保留独立寻址路径。",
  },
}, { sourcePath: "vllm_ascend/distributed/kv_transfer/kv_p2p/mooncake/pull_worker.py", section: "Files changed：pull_worker.py、push_worker.py、pull_scheduler.py",
  summary: "对照 NumPy 范围规划与请求内地址复用，滑窗后缀裁剪保留 extra_retained_tokens 和未对齐边界页。" });

export const hostPool = mergedPr(vllm, 66502, "2026-11-27T03:33:00Z", "86b6d3adc9c3c59d9421f90b8c65d8e4193a7282", {
  title: "[Feature][KV Connector][Mooncake] Support HiSparse host-pool imports",
  displayTitle: "在异构布局下只导入 D 端缺失的 HiSparse KV",
  hardwareDependency: "vLLM Mooncake Sparse MLA/HiSparse 主机池与 GPU indexer 路径。",
  ascendApplicability: "unverified",
  ascendEvidence: "vLLM 上游改动。昇腾是否支持同一 HiSparse 内存布局需另查下游实现。",
  summaryLine: "按 layer 映射两端缓存组，让共享主机池只由一个 TP rank 请求写入，各 rank 各自完成 indexer 交接。",
  problem: "P 可能把历史 KV 和 indexer KV 放在同组，HiSparse D 将历史 KV 放主机、indexer 留在 GPU。旧路径按组同构匹配会拒绝交接。",
  optimization: "以各端组标识和 layer 建立区域映射，按各 D 组独立命中长度只映射缺失后缀。共享主机池在 D 端由 TP rank 0 注册写入，其余 rank 继续各自的 GPU indexer 收取和完成计数。",
  effectsAndLimits: {
    resultSummary: "作者报告当前修订 HiSparse 单测覆盖多种 TP 组合与主机池模式，按实际字节和 padding 核对。",
    experimentalConditions: "上游 PR 的 HiSparse 专项单测，覆盖 TP1/2/4 的 P、TP1/2/4/8 的 D、共享与私有主机池；没有在线负载加速数字。",
    limitations: "Sparse MLA、PP=1、相等 token block 大小、页不再拆分。D 缺页必须是连续逻辑后缀，不覆盖任意内部空洞。",
  },
}, { sourcePath: "vllm/distributed/kv_transfer/kv_connector/v1/mooncake/mooncake_connector.py", section: "Files changed：Mooncake 区域规划、HiSparse 文档与单测",
  summary: "检查按 layer 连接 P/D 缓存组、各组缺失后缀、共享主机池的写 owner 与 padding 校验。" });

export const nixlLease = mergedPr(vllm, 66011, "2026-11-18T18:54:04Z", "067624f48776455e57d3bbaf1418575be84d3e44", {
  title: "[Bugfix][NIXL] Decline remote prefill reads after the producer's KV lease expired",
  displayTitle: "拒绝读取租约已过期的 Prefill KV",
  hardwareDependency: "上游 NIXL Pull，需使用对应的时钟与租约握手。",
  ascendApplicability: "unverified",
  ascendEvidence: "证据来自上游 NIXL。Ascend 的 Mooncake 租约有独立实现。",
  summaryLine: "D 在提交 READ 前校验预计租约截止。被判为过期的读取走失败策略，降低读到已再分配页的风险。",
  problem: "D 端阻塞或排队后仍可能用旧地址启动传输，但 P 已在租约到期后回收 KV。传输层成功也不能证明缓存仍属于原请求。",
  optimization: "P 导出到期信息，D 用握手时钟偏移估计有效期，并据自己发送的心跳更新估算。提交 READ 前扣除安全余量，判定过期就报告 failed_recving。配置为 fail 时结束请求，配置 recompute 时走补算路径。",
  effectsAndLimits: {
    resultSummary: "PR 提供截止计算、心跳与拒绝路径的单测及实验室验证，增加 declined_expired_reads 计数。",
    experimentalConditions: "上游 NIXL Pull 的单测与实验室复核，包含等待后读取、过期拒绝和失败处理。",
    limitations: "依赖时钟偏差、心跳到达和安全余量等假设。该修复明确定义过期读取行为，重试与恢复时延仍受部署策略制约。",
  },
}, { sourcePath: "vllm/distributed/kv_transfer/kv_connector/v1/nixl/pull_worker.py", section: "Files changed：NIXL worker 与租约测试",
  summary: "检查 READ 提交前的截止检查、心跳更新、拒绝计数及 failed_recving 状态。" });

export const mooncakeLostPeer = mergedPr(vllm, 65575, "2026-11-16T19:17:30Z", "17fcc9da8d44befffc3b39f5685e3b76f6866249", {
  title: "[KV Connector][Mooncake] Fail pulls from a lost prefill worker",
  displayTitle: "P worker 失联时中止 Mooncake 拉取并重新查址",
  hardwareDependency: "vLLM 上游的 Mooncake 控制面与 ZMQ 连接。",
  ascendApplicability: "unverified",
  ascendEvidence: "名称相同不代表 Ascend 插件具备该失联处理，证据来自上游仓库。",
  summaryLine: "同时等待读取结果和对端丢失事件，失联后清除旧地址，避免后续请求持续挂在同一死节点。",
  problem: "P worker 退出后，ZMQ 可能静默重连，已有请求等到长超时仍持有 D 的块；排队请求继续使用缓存的地址。",
  optimization: "在等待 response 时监听对端丢失，退出发送或等待路径并使缓存地址失效。冻住与未监听分别由心跳或已有超时边界处理，失败沿已定义的加载策略回传。",
  effectsAndLimits: {
    resultSummary: "作者报告 subprocess kill、暂停、端口未监听三类单测及服务故障观测，失联请求可脱离只等超时的路径。",
    experimentalConditions: "Mooncake 单测使用真实 ZMQ ROUTER 子进程和受控连接状态，服务场景见 PR 正文。",
    limitations: "过程丢失、无进展和网络分区有不同检测时间。此 PR 不承诺续传已经发给客户端的输出。",
  },
}, { sourcePath: "vllm/distributed/kv_transfer/kv_connector/v1/mooncake/mooncake_connector.py", section: "Files changed：mooncake_connector.py，_recv_unless_lost 与故障测试",
  summary: "检查监视器事件与接收结果的竞争处理、地址失效及对未监听节点的验证。" });

export const sglangAbort = mergedPr(sglang, 54554, "2026-12-03T03:20:04Z", "ca66677ccbbf751188bd8161ed3accb0db9ee78d", {
  title: "[Fix] disaggregation: Notify decode when prefill aborts a request",
  displayTitle: "P 取消请求时通知 D 退出等待并安全释放",
  hardwareDependency: "SGLang PD 通用连接层的非 deferred-bootstrap 路径。",
  ascendApplicability: "unverified",
  ascendEvidence: "SGLang 补丁为共享控制路径，PR 未提供 Ascend 数据面同配置验证。",
  summaryLine: "非延迟 bootstrap 的 P 端取消会显式发 Failed，D 再沿已有 abort/drain 协议退出。",
  problem: "D 已为请求保留页时，若 P 在外部缓存读取失败后取消，原分支只标记本地状态并清掉目标列表，D 收不到失败通知。",
  optimization: "CommonKVSender.abort 在清理目标前给已知 D 发送 KVPoll.Failed 和原因。补丁只新增发送通知的分支。D 收到后沿已有 abort/drain 路径取消，写入仍在飞行时等对端确认，再释放目标页。",
  effectsAndLimits: {
    resultSummary: "补丁将缺失的远端通知接到已有取消协议。作者报告现有 disaggregation 单测结果一致。",
    experimentalConditions: "PR 正文提供一次 PD 故障观察和现有 test/registered/unit/disaggregation 回归说明，未提交独立的性能对照。",
    limitations: "deferred-bootstrap 已有通知，本改动针对另一分支。两端同时失联、信号丢失和在途 DMA 仍要依靠其余协议和超时兜底。",
  },
}, { sourcePath: "python/sglang/srt/disaggregation/common/conn.py", section: "Files changed：disaggregation/common/conn.py，CommonKVSender.abort",
  summary: "核对发送失败通知的前置条件和仍然由后续清理处理的延迟 bootstrap 分支。" });

export const asyncReservation = mergedPr(vllm, 44560, "2026-06-06T23:05:48Z", "3b3d5287faee2d4cf84a93419fe28a1f65c93749", {
  title: "[BugFix] Resolve multiple async kv load deadlock",
  displayTitle: "为仍需继续分配的请求预留页预算，再接收异步 KV 加载",
  hardwareDependency: "vLLM V1 调度器与 KV cache manager 的通用异步加载路径。",
  ascendApplicability: "unverified",
  ascendEvidence: "预算逻辑位于上游调度器，PR 无 Ascend 的连接器或部署验证。",
  summaryLine: "临时接收页占满时，仍在 Prefill 或异步加载的请求可能无法继续。准入扣除它们完成输入所需的剩余页。",
  problem: "异步加载占住目标块，在传输完成前不能像普通运行请求一样释放这些块。若只看当前空闲页，新加载可以吃掉在途分块 Prefill 才能完成输入所需的页。",
  optimization: "调度器维护仍在处理输入的请求集合，按各请求完整输入计算尚需分配的块数。新异步加载须在预留量之外还能分到块。后续完成、抢占和释放路径同步清理集合。该约束施加在异步加载准入处。",
  effectsAndLimits: {
    resultSummary: "补丁含块池不足时阻止第二次加载、有余量时允许两条加载及端到端调度场景的回归。",
    experimentalConditions: "Files changed 中 test_scheduler.py 与 test_remote_prefill_lifecycle.py 使用小块池和 mock connector 区分两类情况，PR 没有公布吞吐对照。",
    limitations: "保护的是当前仍在处理的输入块，生成阶段长期空间、请求之间公平性和跨实例选址仍要由其他机制处理。随后 #65285 又优化了重复扫描预留量的 CPU 开销。",
  },
}, { sourcePath: "vllm/v1/core/sched/scheduler.py", section: "scheduler.py · _inflight_prefill_reserved_blocks，kv_cache_manager.py · allocate_slots",
  summary: "检查异步准入时的剩余块求和与分配检查，以及加压时拒绝和容量足够时接纳的两组测试。" });

export const nixlBidirectional = mergedPr(vllm, 32553, "2026-04-30T10:14:20Z", "3179e53135dbc0bbb9d845fb56e5380a6b88157e", {
  title: "[P/D] Prefill compute optimizations with bi-directional KV cache transfers between P and D nodes",
  displayTitle: "让下一轮 Prefill 从上一轮 Decode 拉回仍然有效的 KV",
  hardwareDependency: "vLLM NIXL 拉取路径与可保存会话元数据的代理。",
  ascendApplicability: "unverified",
  ascendEvidence: "上游 NIXL 的双向拉取和会话元数据并不等价于 Ascend 插件支持。",
  summaryLine: "代理在下一轮把 D 返回的块位置交给 P，P 比较本地命中和远端可复用长度，再决定是否拉取。",
  problem: "严格分离中，上一轮生成的 KV 通常保留在 D；仅检查 P 端本地前缀会重复计算已经存在的历史。",
  optimization: "D 完成时返回可供拉取的块与 token 覆盖范围，代理按会话传给下一轮 P。P 侧已命中的块可继续用，远端超出的可用范围达到阈值才发 READ，之后只算剩余输入。D 仍可复用自己已有的历史并拉取新增 KV。双向指两轮之间存在双向数据流，单次读取仍由消费方发起。",
  effectsAndLimits: {
    resultSummary: "补丁含下一轮回读、部分页、缓存未命中和达不到拉取阈值时本地算的测试，以及作者多轮对照。",
    experimentalConditions: "PR 公开的 test_bidirectional_kv_transfer.py 与多轮代理示例验证元数据和连接器路径。当前使用条件查 NIXL 使用文档中的 Bidirectional KV Transfer。",
    limitations: "代理必须把对应的前缀与会话元数据送到 P，源页可用性受保留策略约束。该 Pull 路径与 Push 支持条件应分开核对，块数阈值只能近似成本。",
  },
}, { sourcePath: "vllm/distributed/kv_transfer/kv_connector/v1/nixl/scheduler.py", section: "NIXL scheduler · get_num_new_matched_tokens，multiturn proxy 与双向测试",
  summary: "确认远端 token 计数、本地缺失后缀、kv_recompute_threshold 和第二轮 P pull 的分支。" });

export const kvFetchMetrics = mergedPr(vllm, 58874, "2026-10-02T01:24:34Z", "d58da79de76d2c3dfd6799f3355dec9eb8af9b19", {
  title: "[Metrics][P/D] Add KV-fetch stage gauges for async KV loads",
  displayTitle: "把 KV 未启动、加载中和加载完成待执行分别计数",
  hardwareDependency: "vLLM 引擎调度器，需配置异步 KV 连接器。",
  ascendApplicability: "unverified",
  ascendEvidence: "指标在上游调度器产生，Ascend 插件是否暴露当地版本的同名指标需查实际部署。",
  summaryLine: "为调度器的异步 KV 加载生命周期加三个阶段计数，定位等待落在哪一段。",
  problem: "以前等待远端 KV 的请求与其他 deferred 请求混在总计数里。TTFT 上升时，无法从总队列看出是未启动、正在收取，还是收完没被排上。",
  optimization: "在接入、分配后开始等待、连接器上报结束和请求退出时更新阶段。按引擎或 DP rank 导出 waiting_to_start、in_progress、completed_waiting。失败转重算也会离开加载阶段。",
  effectsAndLimits: {
    resultSummary: "作者报告在 Decode 饱和的两组 1P1D 配置中，各阶段计数变化可见，全部请求结束后回归到零。",
    experimentalConditions: "PR 正文为 Qwen3-0.6B、NixlConnector、D max-num-seqs=2、长请求后发突发，另测 D 数据并行度 2；补丁含加载失败与清理测试。",
    limitations: "Gauge 是某时刻请求数。它无法直接给出某次 RDMA 耗时或 P99，也不能单靠 in_progress 判定链路拥塞。仍需请求级时间戳和传输端观测。",
  },
}, { sourcePath: "vllm/v1/core/sched/scheduler.py", section: "v1/core/sched/scheduler.py 与 v1/metrics/loggers.py，remote lifecycle 测试",
  summary: "查三个阶段的计数转换、连接器开启条件、异常策略以及流量结束后的归零。" });
