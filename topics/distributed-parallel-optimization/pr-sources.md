# 分布式并行计算优化：工程 PR 来源登记

核查日期：2026-12-02。范围：问题 p4「长上下文分片与正确性」与 p5「专家热点和设备等待」；PR 机制也为通信与拓扑问题提供交叉证据。卡片数据为 `src/pages/distributed-parallel-data/prs.json`，引用稳定 ID 不随标题改动。

## 阅读与证据口径

通过 GitHub 连接器读取 PR 元数据、最终文件补丁、作者验证记录和评审讨论。下面的结果均为**原始来源报告**，不是本专题的 GPU/NPU 本地复现。CPU 布局、资源规划估计、正确性、服务性能分开登记；CI 状态不替代性能实验。未下载每项 CI 原始工件或重新运行其命令。PR 合入不代表评审提出的每个适用性风险已消除。

| 稳定卡片 ID | 原始来源与状态 | 固定版本 | 阅读深度 |
| --- | --- | --- | --- |
| pr-vllm-66027 | [vLLM #66027](https://github.com/vllm-project/vllm/pull/66027)，2026-11-23 09:05:50 UTC 合入 | head `a0e2cf4be3ad500d62cf32bff0c112f8e8614bff`；merge `b26e0840134ea4b4c87c34bd5a0e0aa61397c638` | 28 文件补丁中重点核读 planner / KV 聚合、资格门控、MLA forward、A2A 选择及缓存/层测试；核读完整 PR 验证记录和合入后审查。未宣称 28 文件逐行全面审计。 |
| pr-ascend-22983 | [vLLM-Ascend #22983](https://github.com/vllm-project/vllm-ascend/pull/22983)，2026-11-27 07:42:16 UTC 合入 | head `eccac8454d244e870029ee348674ca4491769aff`；merge `3b66dc3d3fd338ba6cf2254a3feeb59238486e48` | 全部六文件补丁、PR 分阶段验证记录及 A3/A5 评审回复核读。 |
| pr-ascend-23597 | [vLLM-Ascend #23597](https://github.com/vllm-project/vllm-ascend/pull/23597)，2026-11-30 15:08:01 UTC 合入 | head `b2c00a8284640713e585068fe975a43a97b26704`；merge `34874a4c874008c66990a4b9fe4fc3fc891d881e` | 完整两文件补丁、验证记录、guard 移动的评审及最终 CI gate 状态核读。 |

## #66027：DCP ShardQ 与稀疏 MLA 通信

### 机制定位

- [context.py，固定 head](https://github.com/vllm-project/vllm/blob/a0e2cf4be3ad500d62cf32bff0c112f8e8614bff/vllm/v1/attention/ops/dcp_shardq/context.py)：`workspace_pages`、`reserve_dcp_shardq`、`DcpShardQContext.gather`、`build_dcp_shardq_context`、`make_dcp_shardq_planner`。每层把 Prefill 请求的 MLA / indexer context 重建到各 rank 工作区；gather 前后 barrier 保证前层读完、当前分片写完。容量为 max_model_len token 加每请求一页；超容量返回 None，保留原 DCP 路径。启动 profile 还预热 DCP fallback 的 gather/combine，避免第一次回退时才额外分配 NCCL 空间。
- [sparse_mla_attention.py](https://github.com/vllm-project/vllm/blob/a0e2cf4be3ad500d62cf32bff0c112f8e8614bff/vllm/model_executor/layers/attention/sparse_mla_attention.py)：`SparseMLACommonImpl.__init__` 的 use_shardq 门控，以及 builder 中工作区失败时取消 shardq split。门控含 SM100、DCP=TP、interleave=1、PCP=1、无 ubatching、非 kv_consumer、非 FULL mixed graph；不能只写「支持 DCP」。
- [mla_attention.py](https://github.com/vllm-project/vllm/blob/a0e2cf4be3ad500d62cf32bff0c112f8e8614bff/vllm/model_executor/layers/attention/mla_attention.py)：`forward_impl`、`_prepare_mqa_query` 与 gathered_context 处理；Prefill 查询分片和 Decode 保留 DCP 分开走。
- [dcp.py](https://github.com/vllm-project/vllm/blob/a0e2cf4be3ad500d62cf32bff0c112f8e8614bff/vllm/v1/attention/ops/dcp.py)：`_use_cutedsl_direct_a2a` 要求 BF16、1<W≤8、0<heads_per_rank≤64、head_dim=512、CUDA SM100 与 CuTe DSL。两次 launch 是其实现特征，不是独立端到端收益证明。
- [test_dcp_shardq.py](https://github.com/vllm-project/vllm/blob/a0e2cf4be3ad500d62cf32bff0c112f8e8614bff/tests/v1/attention/test_dcp_shardq.py)：`test_push_rebuilds_the_replicated_cache`、`test_plan_bounds_and_capacity`、`_layer_worker` / `test_dsa_layer_runs_dcp_prefill_as_shardq`。测试有缓存字节重建、容量回退、短请求/Decode 保留原路、interleave 与 decode-only 实例排除；层测试的 top-k recall>0.99、相对输出范数误差<3e-2 等容差，不可表述为整个模型浮点逐位一致。

### 验证记录

优先采用 PR 中后续补充的同节点 108k TTFT 比较：

| 项目 | 条件或结果 |
| --- | --- |
| 模型 / 硬件 | moonshotai/Kimi-K3.1-Pro；权重 revision `d9e99b0792a5e93b78ea9bea62a68167e36ddd9e`；同八张 B300 |
| 并行与缓存 | TP8/DCP8，FlashInfer sparse MLA，FP8 KV，A2A backend，interleave 1；无 prefix cache；最大长度 262144 |
| 负载 / 口径 | 串行单流式请求；一次预热；三条约 108k prompt 各三次；temperature 0，输出上限 128；TTFT 为提交至首条 streamed choice |
| 基线 / 候选 | main `418af60730`：6.805 s；同 PR head ShardQ off：6.782 s；on：4.913 s；总体为九请求中位数 |
| 正确性范围 | 三种配置均检索预期 code 9/9；只是指定检索任务检查 |
| 单测记录 | 作者报告 2×B300 上八个相关测试文件；本专题没有执行这些 GPU 测试 |

较早 `acd6b8af23` 的 on/off 使用不同节点，每点一次，GSM8K 1319 题 0.9500/0.9507、8k/512 并发8吞吐 373.4/340.6 output tok/s 等**不与同节点复测混合**，不把它们作为可移植的性能结论。

### 未消除的适用性风险

同一 head 合入后出现自动审查意见，属于「审查提出、未在本专题复现」，不是已证明的新 benchmark：

- [无共享 NVLink fabric 的组门控](https://github.com/vllm-project/vllm/pull/66027#discussion_r4663801978)：模块可导入不等于组可进行 symmetric-memory rendezvous；需要核查实际拓扑。
- [DeepSeek V3.2 fused forward 兼容](https://github.com/vllm-project/vllm/pull/66027#discussion_r4663801970)：已 gather 的 query 与 rank-local workspace 的形状假设可能冲突。
- [SM100 CI 执行路径](https://github.com/vllm-project/vllm/pull/66027#discussion_r4663801988)、[固定 sleep 的测试同步](https://github.com/vllm-project/vllm/pull/66027#discussion_r4663801993) 和 [测试构造方式](https://github.com/vllm-project/vllm/pull/66027#discussion_r4663802001) 也有审查意见。

因此本专题呈现「限定实现的通信置换与工作区权衡」，不称其为任意跨节点 DCP 的安全默认项；没有 Ascend 支持证据。

## #22983：尾块布局与预算

### 补丁定位及不变量

固定 head 的 [pcp_manager.py](https://github.com/vllm-project/vllm-ascend/blob/eccac8454d244e870029ee348674ca4491769aff/vllm_ascend/worker/v2/pcp_manager.py) 新增 `replicated_requests`、`_iter_rank_chunks` 覆盖；[utils.py](https://github.com/vllm-project/vllm-ascend/blob/eccac8454d244e870029ee348674ca4491769aff/vllm_ascend/utils.py) 的 `get_max_replicated_pcp_prefill` 与 `get_pcp_profile_num_tokens` 同步预算。

全补丁另外四个测试文件：
`tests/ut/worker/test_pcp_manager_v2.py`、`tests/ut/worker/test_pcp_profile_budget.py`、`tests/ut/test_ascend_forward_context.py`、`tests/e2e/pull_request/four_card/context_parallel/test_accuracy_v2.py`。

PCP8、225 token 的旧固定宽度布局最后尾块为空，触发整请求复制。新布局保留每 rank 长15的头，120个头 token之外的105个 token分配为一个14与七个13的尾。因此每 rank 28/29个 token，但两块的最大宽度相同、Indexer planning charge均为30。不能把「各 rank token数完全相同」误写为成立。

短 Prefill 的复制上界为3P−1；长度2P是可正常分块的特例。单测覆盖16/17/23/24/225/226等边界，并检查混合batch的原始位置、hidden-state restore、KV canonical write恰好一次。此内容属于分片及正确性；MegaMoE只是缓冲使用者，未重新研究专家负载均衡或EPLB。

### 四种证据分层

1. **CPU布局/预算**：相对Ascend main `a3020ab6149f`，单225 token最大rank225→29；64个225 token请求14,400→1,856；极端混合63×23+14,935最大rank3,317→3,317。16,384全局预算、64 seq、3 DSpark tokens、eager、PCP8/DCP8/TP1的目标profile/prefill MC2预算14,776→3,464。DSpark全局context仍16,384。不是NPU延迟结果。
2. **planner估计**：全局预算24,576时prefill MegaMoE容量15,800→4,488行/rank；CANN9.3 A5估计通信预留少1.29GiB、workspace少6.40GiB，合计7.68GiB，各子项独立舍入。不是HBM采样峰值。
3. **正确性**：2026-11-26 `c8c30d2` 四张A3的两版本测试文件各9 passed，固定9个未缓存token确保触发不等尾块；保留原golden。[官方运行报告回复](https://github.com/vllm-project/vllm-ascend/pull/22983#issuecomment-7194283717)。四张A5上15个生成token前后一致，但两臂均产生 `abra` 而A3 golden为 `挂`，所以只证明A5前后一致，不通过该A3 golden。[A5记录](https://github.com/vllm-project/vllm-ascend/pull/22983#issuecomment-7192933891)。64NPU全模型GPQA一次184/198与较早185/198比较有随机采样/配置差异，不能隔离本PR精度效应。
4. **后续NPU服务实测**：PR正文2026-11-26受控A/B，Kimi K3.1 Pro W4A8 MXFP，4台A5主机/32NPU的prefill-only实例；两臂同部署栈#22181/#22333/#22656，仅#22983 runtime不同。DP1/TP1/PP4/PCP8/DCP8，eager、MegaMoE mode2、3 draft token、64 seq、每stage246 KV blocks、24,576预算；120请求、并发20、目标输入131,072、输出1，三次冷启动。均值TTFT22.8890→8.6523秒；steady-state0.8394→2.2861 req/s；客户端全程0.8206→2.1575 req/s。steady-state为10%至90%完成区间内最长持续积压时段；每臂每次同为1,717,068 scheduled tokens。PP3 allocator retries约192–194→0；PP0 rank0采样HBM85.00/85.00→76.32/76.33GiB（mean/peak，20秒窗口）。planner与HBM不是同一个量；具体重试分配点仍未确认。

CPU完整套件记录随着提交/上游版本变化，不能混用：`192fa3a49` 的22,344/22,254与`c8c30d2` 的23,770/23,765是不同版本测试计数。最终head `eccac84` 的 [CI gate记录](https://github.com/vllm-project/vllm-ascend/pull/22983#issuecomment-7110029862) 显示问题已解决并通过。

部署snapshot `192fa3a4` 与 `c8c30d2b` 的生产逻辑一致性是作者核查说明；之后 `eef7df15` 被报告为文档/注释变化；最终head还经过rebase等更新。不能把所有历史测试都写成在最终head直接运行。

较低16,384预算、固定KV池的独立1P1D实验无同等收益；增大KV池到1,129块又出现192次重试。因此收益边界是指定prefill-only大预算配置，不能说「短Prefill切分普遍提升172%」。

## #23597：空查询分派修复

固定head [attention_v1.py](https://github.com/vllm-project/vllm-ascend/blob/b2c00a8284640713e585068fe975a43a97b26704/vllm_ascend/attention/attention_v1.py#L1342) 的 `forward_impl` 在共同PA/FIA选择前判断 `num_actual_tokens == 0`，清零并返回。最终代码没有采用早期review示例中的额外capturing/uses_pcp条件；描述以最终补丁为准。PCP gather/cache update在进入该位置前完成。

[test_attention_v1.py](https://github.com/vllm-project/vllm-ascend/blob/b2c00a8284640713e585068fe975a43a97b26704/tests/ut/attention/test_attention_v1.py) 新增 `test_forward_empty_pcp_rank_updates_cache_without_calling_eager_fia`，一行padded query、零实际token；断言cache一次、FIA未调用、输出清零。该单测mock了PA判定为false，因此不声称它独立覆盖PA。共同入口的代码位置支持PA/FIA都受到guard。

作者设备验证为baseline `60c122636` vs candidate `46db530de`：同四张A3、Qwen3-8B、TP2/PCP2、VLLM_BATCH_INVARIANT=1、greedy、每请求16 output token。candidate在eager/FULL_DECODE_ONLY下均完成batch1–4和一token prompt；与baseline完成的graph用例160个位置精确一致；candidate两模式含短prompt共176个位置也一致、logprob最大差0。**验证提交不同于最终head**，不抹平版本差异。

最终head的 [CI gate记录](https://github.com/vllm-project/vllm-ascend/pull/23597#issuecomment-7277498813) 表示经过失败后重跑通过。仅说明来源CI状态。性能复选项未勾选，未提供独立吞吐/延迟对比；卡片只给正确性结论。

## 问题总结建议与后续维护

这些PR已经解决各自明确边界中的工程问题，不人为把它们重新包装为尚无解的研究缺口。可继续验证的具体事项是：真实拓扑的对称内存资格门控、CP配置/短请求/空分片/图模式的组合回归、资源预留与真实峰值的差距，以及同负载下查询分片和KV聚合的盈亏边界。以上属于可测的适用性与工程维护机会，不代表原作者未考虑，也不是已证实的新方法。

后续更新先固定新head与测试revision，重新核对未解决审查项；不得只改merge状态或宣传数字。


## #47574：SGLang 的真实专家热点统计与迁移边界（p5）

补充核查日期：2026-12-02。稳定卡片 ID：`pr-sglang-47574`；来源标识：`github:sgl-project/sglang#47574`。本卡只解释专家热点的识别、跨设备参与和迁移成本，不重写完整 EPLB 专题，不建立未经证实的论文到 PR 承接关系。

- 原始 [SGLang PR #47574](https://github.com/sgl-project/sglang/pull/47574) 已于 **2026-11-02 08:15:53 UTC** 合入。
- 固定 head：`9f4ee2cc165b2072890fac5c90afa2a4550fefce`；merge：`d74749b0b63ed3373a0a34205ec635437d05ffc5`。
- 阅读深度：完整四文件补丁、PR 正文及评审；读取三份固定提交公开 JSON 的配置、逐 rank / 逐题结果，并核对汇总字段。没有运行 NPU 实验、没有下载原始私有评测工件，没有把先前测试提交当作最终 head 的全量复验。
- 平台：**SGLang 原生 Ascend 路径有直接 910C 来源依据**，不是由 GPU 结果推断；也不表示 vLLM / vLLM-Ascend 已有相同实现。数据结构沿用通用卡片字段 `vllmStatus`，其值仅表示此 PR 合入状态，实际仓库以 `repository` 为准。

### 研究问题与补丁定位

图填充行虽可具有零路由权重，仍保留用于 dispatch 的 expert IDs。接收端计数包含它们，因而可能把有效专家热点误读为均衡。**专题综合解释**：有效 token 的偏斜可能使慢 rank 限制后续归并；但这条 PR 没有独立给出每 rank GEMM / 等待时间的降低曲线，所以不能写成它已证明消除了同步等待。padding 行仍可能占用执行/通信资源，有效计数也不是设备耗时的完整代理。

全部四文件：

1. [expert_distribution.py](https://github.com/sgl-project/sglang/blob/9f4ee2cc165b2072890fac5c90afa2a4550fefce/python/sglang/srt/eplb/expert_distribution.py)，`init_new` gatherer 工厂：在 NPU DeepEP normal/low_latency/auto 模式使用既有 TopK gatherer，读取独立 recorder view，其中 padding IDs 为 −1；不改变 DeepEP 通信模式。utilization broadcast 张量改用运行时设备。GPU 原选择规则保持不变。
2. [expert_location_updater.py](https://github.com/sgl-project/sglang/blob/9f4ee2cc165b2072890fac5c90afa2a4550fefce/python/sglang/srt/eplb/expert_location_updater.py)，`_update_expert_weights_raw`：增加 NPU staging helper 分支，仍调用既有 `update_expert_weights_single_layer`。
3. [hardware_backend/npu/eplb.py](https://github.com/sgl-project/sglang/blob/9f4ee2cc165b2072890fac5c90afa2a4550fefce/python/sglang/srt/hardware_backend/npu/eplb.py)，223 行新增文件：`update_expert_weights_with_staging`、`_validate_migration_topology`、`_select_expert_weight_updates`、`_rank_may_send_experts`、`_validate_migration_weights`、`_ExpertWeightStaging.load/store`。迁移前要求 TP=EP=WORLD；NZ 或非连续权重变为连续 ND；原格式写回原存储地址以保护图引用；本地 slot 没变但仍要发出专家的 rank 不能跳过通信。globally unchanged 层及确实不参与的 rank 可跳过；接收缓冲按 chunk 复用，completion event 队列限制暂存排队。本 PR 通信用默认 WORLD，TP 通信组复用属于另一个改动。
4. `test/registered/unit/mem_cache/test_hicache_sidecar_restore.py`：给测试对象加 `host_only_checkpoint=False`，是本补丁中的附带测试适配，**不是 EPLB 回归测试**。下面的 EPLB 证据来自公开记录，不冒称这些测试均作为此 PR 的新 CI 测例合入。

### 已读取的验证记录

| 原始记录 | 固定版本与条件 | 可支持的结论 |
| --- | --- | --- |
| [deepep_counts.json](https://github.com/AkiYangDev/sglang/blob/b091064f791ab77afd47b9ffb2e8f49b58dd4c67/eplb-micro-20261031/deepep_counts.json) | 测试 head `950433a6fdb7c378c132f6cf38fba95d47e3f30e`，2026-10-31，910C 两 rank，hidden=7168、top-k=8、64 experts、每 rank 分配8行，DeepEP 1.0.0+00db6cd6.cann.9.1.0.b243；未加载模型 | 生产统计直方图捕获并重放 NPU graph；实际 low_latency dispatch/combine 以 eager 执行。valid rows 8/4/0/2 时全局有效路由128/64/0/32，而接收合计一直128。skew场景4行有效时，接收rank分布64/64，有效分布64/0；两rank各case的combine精确检查通过。不是端到端吞吐测量，也不是完整dispatch/combine图重放。 |
| [hccl_migration.json](https://github.com/AkiYangDev/sglang/blob/b091064f791ab77afd47b9ffb2e8f49b58dd4c67/eplb-micro-20261031/hccl_migration.json) | 测试 `f5f46fb1a6832490273307da5f9d670219d996df`；记录声明其完整Git tree与初始PR `950433a6` 相同；910C、16 rank、default WORLD/HCCL、5层、32物理slot/30逻辑expert；未加载模型 | ND/NZ BF16矩阵与strided FP32辅助权重的数值（rtol=atol=0）及原存储地址检查，各16rank记录均passed；这证明指定迁移fixture，不证明任意模型/拓扑。 |
| [public_results.json](https://github.com/AkiYangDev/sglang/blob/91e56e8ada29d7af82ae55c949726f6ffe5492ed/eplb-gsm8k-20261031/public_results.json) | `2baffe85ad96b54c45fb0b3cfca0969c87c82b83`，2026-10-31；sgl-eval0.1.3、GSM8K test 1319题、0-shot、单次；910C单节点 DeepSeek-V4-Flash-0731-w8a8、TP16/EP16/attention-DP16、16冗余专家、DSpark gamma5/verify6、并发16 | OFF/ON均1285/1319，0请求错误、0截断，1319个最终答案相同；ON每rank完成3次重平衡，安装布局符合planner目标。只证明该评测的最终答案一致，不能称逐token/logprob完全一致或一般精度等价。 |

GSM8K 其余条件：temperature0、top-p1、seed0、thinking关闭、输出上限4096，KV容量131072、context8192、static fraction0.7、radix cache关闭；ON更新间隔/统计窗均1000，两臂相同初始布局、两轮预热，启动参数仅 `--enable-eplb` 不同，生效配置还因此开启 `stat` recorder。原稿默认 WORLD 通信和包含 speculative draft 的 recorder lifecycle 均保留。评测墙钟376.355/398.134秒属于这次正确性运行，不能包装成标准吞吐A/B。

公开 GSM8K migration 记录的 rank0 整轮计时为7.595、0.698、0.701秒；第一次可能含额外初始化等，但来源未在此分解，故不替它归因。首次更新后开始的910题、第三次后开始的124题是相互包含的子集，不累加成新样本量。它们支持在更新后继续进行正确推理，不能单凭这些数值证明热点减少。

PR正文另报告400种CPU迁移配置、24种staging/生命周期情况与144项factory选择比较（含72项GPU路径），这里只记录作者说明，未取得其全部原始CPU工件。正文CI摘要仍有失败标记；读取的最终评审有批准，元数据确认合入，但不声称已逐个核对所有最终CI。

### 为什么不把 +4.72% 归因于这张卡

PR正文 PD 性能来自 **组合提交 `f6ad2f4f922d0df111dc66153f543a453267455c`**，同时含 NPU接入、TP通信组复用及draft统计隔离，后两者已拆出。来源条件为DeepSeek-V4-Flash-0731 W8A8；P、D各910C 8卡/16芯片；每侧TP16/EP16/attention-DP16，DSpark gamma5/verify6、16冗余expert，P/D KV分别369024/524288；synthetic copying输入16388/输出12288，1536请求、并发256，512同长预热、temperature0、ignoreEOS、禁prefix cache；CANN9.1.0、torch-npu2.10.0.post6、ais_bench3.1.0。

只有一次OFF/ON配对，native stable stage各1280请求，来源报告输出吞吐14620.99→15311.06 token/s（+4.72%），重平衡成本包括在内。但P99 TTFT45.96→53.05秒、TPOT22.88→23.96ms、端到端299.85→314.34秒反而增加。不能把平均收益写成尾延迟也改善，更不能把组合结果当作本PR单变量因果结论。性能数字仅用于说明证据归属/边界；卡片主体不宣传独立加速比。

### p5 内容组织建议

以“实际路由 → rank工作量/通信参与 → 同步与迁移成本 → 净服务收益”的因果链组织。#47574提供真实路由统计和跨设备迁移的具体工程证据；专家复制/重排的完整策略继续交叉引用MoE专题。来源没有测出的每rank等待变化应留为后续验证项，不能补造研究缺口或收益。
