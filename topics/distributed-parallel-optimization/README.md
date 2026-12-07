# 分布式并行计算优化：维护说明

关联 [Issue #138](https://github.com/intellistream/auto-research-report-website/issues/138)。首期聚焦大模型推理跨卡、跨节点的计算切分、通信与负载协同；以 DP 说明副本分工，以 AlpaServe 说明配置选择中的统计复用边界，不重做控制面机制。专题名称保持「分布式并行计算优化」。本轮按 [最新 Issue 快照](issue-snapshot.md)（更新标记 2026-12-02T12:15:28Z）补齐 DP、EP、AlpaServe 与专家热点。

页面入口：`/#/topics/distributed-parallel-optimization`。采用导引与专题剖析双入口；借鉴 ACL Graph 的阅读层次与交互，使用独立问题、案例和图示。不要以 README 中旧综述结构替代当前组件。

## 五个问题与材料矩阵

| 稳定问题 ID / slug | 主问题 | 直接材料 | 交叉材料与边界 |
| --- | --- | --- | --- |
| p1 / layout-and-topology | 固定模型、负载和设备预算，怎样选择并行方式及拓扑映射 | paper-alpaserve；固定提交的 vLLM 部署文档 | AlpaServe 非自回归实验只支持配置方法与统计复用条件，不外推 Decode；另关联 p2–p4，不复制卡片 |
| p2 / collectives-and-overlap | 集合通信、编解码成本及数据依赖如何决定净收益 | paper-compression；paper-flashoverlap | 算子峰值、跨任务端到端范围、特定推理结果分开；不把加速比相乘 |
| p3 / pipeline-imbalance | 层划分和在线微批负载为何形成慢阶段与气泡 | paper-serving-pp | 本题解释阶段耗时与扩展边界；具体执行重排和缓冲寿命回链 #99，SLO策略回链 #134 |
| p4 / context-shards-and-correctness | 查询/KV分片如何处理长上下文、尾块与空查询 | paper-loongserve；pr-vllm-66027；pr-ascend-22983；pr-ascend-23597 | ESP、稀疏MLA、Ascend PCP是不同系统路径；图执行的跨rank协议回链ACL Graph p4 |
| p5 / expert-hotspots | 有效路由偏斜如何映射为设备负载，怎样区分填充、计算、通信和等待 | pr-sglang-47574 | 真实热点统计、迁移正确性和净收益分开；完整 EPLB 策略回链 #96/#120，不把组合性能归因于单个补丁 |

论文与 PR 各自仅归属一个问题，跨问题的配置综合使用关联材料链接。工程正确性问题可收录；问题与卡片数量不作为研究价值判断。

## 维护文件与生成流程

- `src/pages/distributed-parallel-data/questions.json`：问题定义、三个总结段及材料ID归属。
- `src/pages/distributed-parallel-data/papers.json`：论文卡片维护源。核读登记见 [paper-sources.md](paper-sources.md)。
- `src/pages/distributed-parallel-data/prs.json`：PR卡片维护源，保留head、merge、测试提交、检查日期和验证边界。
- `src/pages/distributed-parallel-data/problems.json`：生成结果，不能只编辑此文件。
- `scripts/build-distributed-parallel.mjs`：检查材料存在且只分配一次，并生成问题数据。
- `src/pages/distributed-parallel.ts`：运行时复用 `validateAclGraphProblems` 校验；保存官方文档固定提交和专题路径。
- `DistributedParallelGuide.tsx` 与 `distributed-parallel.css`：原创切分图、拓扑图、PP时间线和教学交互；`DistributedParallelTopic.tsx` 注入独立数据，复用 `TopicDetailLayout`、`TopicDirectoryCard`、`AclGraphAnalysis` 及卡片弹窗。

修改来源后执行：

```sh
node scripts/build-distributed-parallel.mjs
node scripts/build-distributed-parallel.mjs --check
npm run check:topic-survey
npx vitest run src/pages/distributed-parallel.test.tsx
npm run build
```

`check:topic-survey` 已接入生成结果一致性检查。新增/删除卡片时同步核对全局搜索与社区内容索引；修改稳定ID须评估旧链接兼容，不能只改显示标题。问题示例为 `?view=analysis&problem=p2`，卡片示例为 `?view=analysis&card=paper-compression`。检查桌面/窄屏、筛选检索、空结果、弹窗键盘操作、深链接刷新与前后导航。实际执行结果另记验证报告；本说明不是测试通过声明。

## 来源登记及层级

1. **官方接口与术语**：2026-12-02核查vLLM提交 `7cc0ac0135df0ec20c72bbc1819e8c8e8bcb9480` 的 [parallelism_scaling.md](https://github.com/vllm-project/vllm/blob/7cc0ac0135df0ec20c72bbc1819e8c8e8bcb9480/docs/serving/parallelism_scaling.md) 和 [context_parallel_deployment.md](https://github.com/vllm-project/vllm/blob/7cc0ac0135df0ec20c72bbc1819e8c8e8bcb9480/docs/serving/context_parallel_deployment.md)。前者用于容量、节点内TP/节点间PP和无NVLink的例外；后者用于PCP查询/上下文方案及DCP在TP组内进一步切KV的接口含义。部署起点不是性能最优性证明。
2. **原始论文**：五张卡均为正文重点核读 `sections`，按固定版本与章节登记；不将先前摘要阅读升级成全文精读。AlpaServe 的模拟结果、单独集群实测与推理模型类别分别登记。
3. **原始工程记录**：PR补丁、测试、审查与合入状态分开；合入不代表任何拓扑/后端均已验证。作者报告的CPU布局、planner估计、设备正确性和服务性能分别标记。
4. **专题综合判断**：跨论文关系、可比较的实验条件和待验证方向明确标为综合判断，不虚构论文与PR的承接关系。
5. **教学假设**：导引所有时间数字是假设。两卡公式仅讨论理想均分计算与一段通信，不预测真实TP部署。EP 示例固定8个token、两专家、top-1、相同计算能力与共同时间刻度，暂不计通信和迁移，不是实际 MoE 加速比。无GPU/NPU本地性能复验。

术语补充来源：[Reducing Activation Recomputation in Large Transformer Models, arXiv:2205.05198v1](https://arxiv.org/html/2205.05198v1#S4.SS2.SSS2)，2022-05-10；2026-12-02仅核读 §4.2.2，用来区分训练里的sequence parallel。它按序列维切分LayerNorm、Dropout等非TP区域激活，不据其训练实验推断推理KV分片性能；不另外建立性能卡片。

## 术语和正确性约束

- TP切同层张量，PP切模型层/阶段；CP在本文是上下文维的查询计算或KV状态划分概念，具体布局以实现为准。
- DP把独立请求交给模型副本，不要求推理副本之间做训练梯度同步；一个逻辑副本内部仍可使用TP/PP/CP。EP按路由分派token给分布在不同设备的专家，返回时恢复原顺序并按需合并。
- Megatron训练的sequence parallel、LoongServe的ESP、各后端PCP/DCP不是可直接替换的接口。
- vLLM的DCP在所核版本指 **decode context parallel**，复用TP组设备；在线PP论文的DCP指 **dynamic chunked prefill**。避免仅写缩写。
- PCP可能聚合完整KV后分片查询，也可能逐块交换KV；不能统一说所有PCP都复制/不复制完整上下文。
- 空本地查询不等于可以跳过必要KV更新和全局通信；`#23597`没有独立性能结论。
- 通信压缩的压缩率、GEMM重叠的局部时延、TTFT及服务吞吐是不同指标。GPU结果不外推Ascend，文档HCCL/HCCS背景不构成实测证明。

## 与相邻专题的分工

以下边界承接 #138 的任务约定；参考issue用于边界与验收，不改变专题名称。

| 参考 | 本题保留 | 相邻专题负责 |
| --- | --- | --- |
| ACL Graph | 复用阅读结构、卡片交互；p4交叉引用 | 图捕获/重放及通信一致性主线 |
| #119 | 跨设备分片和数据交换 | 单卡算子优化 |
| #96 / #120 | EP分派/返回、热点识别、计算与通信等待、迁移成本边界 | 完整MoE专家重排与EPLB算法比较 |
| #99 | PP阶段负载、传输和扩展效率 | 具体流水执行重排、缓冲寿命 |
| #132 | 固定请求分布和批量作为比较条件 | 准入、公平性和请求调度 |
| #128 / #130 | KV切分与交换接口约束 | 缓存命中/淘汰/复用、KV量化方法 |
| #118 / PR #115 | 复用问题证据口径、独立数据注入方式 | 推理瓶颈定位流程 |
| #134 | 并行布局、通信代价和可扩展性 | 面向SLO的执行优化 |
| #123 | 交付和证据组织参考 | SwarmEvolve潜空间分支和MOD专项评测 |
| 分布式推理控制面 | 一次执行内部的协同；必要的状态交接接口 | 跨实例路由、KV驻留、实例池调整 |

## 待对齐项

《技术专题开发指引》要求问题定义严格遵循“七问法”，但所提供文件没有列出该方法的完整定义。本期已交代场景、触发条件、现有行为、影响、目标和约束；保留方法定义待对齐项，不宣称已经完整符合“七问法”，也不自行发明七项定义。该待对齐项不阻碍已有证据支持的内容交付。

## 本地交付说明

[PR_DESCRIPTION.md](PR_DESCRIPTION.md) 按附件要求列出专题名称、修改板块、主要内容和本地检查结果，并关联 #138、注明目标仓库与 main。附件未提供固定逐行模板，因此按这些字段组织。本轮仅更新本地文件；推送和创建 PR 等待用户明确同意，附件中的流程描述不单独构成发布授权。检查与实际限制见 [verification.md](verification.md)。

用户要求的独立提交前检查见 [preflight-review.md](preflight-review.md)，按内容、代码模板、提交格式和本地验证逐项记录，列明已修复问题及尚不能认证的验收项。
