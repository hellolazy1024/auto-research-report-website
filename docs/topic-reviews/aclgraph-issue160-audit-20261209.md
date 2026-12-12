# Issue #160 PR1：六题定义与证据边界纠偏

审计日期：2026-12-09。网站基线为 `ec7b4b0fd995d70aa57d952c442381033ed3ef4a`。本记录承接当天的《Issue #160：ACL Graph 专题资源盘点与修改方案》及 resource-appendix；只处理主线内容、最小兼容展示与校验，不移植 #161 的机制图/逐题阅读，不改写 `aclgraph-chain-audit-20261118.md`。

## 判断口径与资料缺口

| 层级 | 允许的结论 | 不允许的外推 |
| --- | --- | --- |
| A | 在固定源码、PR 正文或论文版本里存在机制，或作者在指定环境报告了结果 | PR 合并不等于当前修订已完成性能验证；作者报告不等于本站复现 |
| B | 编辑基于多份材料提出比较、适配或候选问题 | 材料没测过不等于领域未解决，也不证明新颖性 |
| C | 指定软硬件下仍需验证的正确性、容量、性能和组合收益 | GPU 数字不能换算成 Ascend 实测收益；不同实验加速比不能相乘 |

A/B/C 对具体主张分类，不给整篇论文或整个问题盖统一可信章。页面将 A 观察、B 推理、C 待测和停止条件分别展示；来源版本、核验日期与适用条件保留在证据详情。未重新复核的旧卡明确显示版本/日期未登记，不冒充全部旧材料于本轮重审。

[#160](https://github.com/intellistream/auto-research-report-website/issues/160) 要求遵循开发指南，但已取得的 [#132](https://github.com/intellistream/auto-research-report-website/issues/132) 没有附完整七问法权威原文。当前七字段是**实施建议口径**：场景、触发条件、作用对象、当前行为、影响、约束、已有方案与本题边界；不能宣称已逐字符合尚未取得的指南题单。该缺口属于规范资料缺口，不是 C 类硬件缺口。

## 六题结论

| 题 | 本轮边界 | 状态与下一步 |
| --- | --- | --- |
| P1 图、专家、KV 预算 | 固定 HBM、A5 单进程、原始路由与固定精度；虚拟地址、物理驻留、图池共享及活跃块分开计量 | 已有强工程方案；只有强基线之后仍有净服务损失才重开候选 |
| P2 本轮数据与完成关系 | 地址、当前内容、有效范围与事件分别检查；区分 V1 wrapper 与 V2 runner | 自动约束提取只是 B 类候选，新增检错能力与长跑开销仍待验证 |
| P3 本地优化组合 | 通信协议已合法固定，关注本地算力、带宽、工作区与图/即时执行边界 | Ascend 组合模型尚未验证；静态小表或有限图族足够则停止 |
| P4 跨卡通信 | 真实行、参与者、布局和完成顺序；TP/EP collective 与 PP 点对点分开 | 先应用已有修复，再测残余协调损失，不从 PP 自由推到任意 collective |
| P5 生命周期 | 图对象与库工作区分别释放；原址恢复、准备成本和计时边界分开 | 提前捕获回本点是 C；drain 是缺直接本题材料的通用正确性约束 |
| P6 编排 | 设备图 ≠ 程序图；外部工具提交、幂等、补偿与事务语义单列 | 暂无明确独立图候选，允许空研究机会；先用已有控制器与有限图族 |

`priorityBadge` 只表示阅读主题，不再标成已确立的科研 P0/P1。保留 p1–p6、所有旧 card ID 与原始英文标题；跨题来源引用不复制卡片骗统计。题数与卡数均由数据派生，不设永久配额。

## 固定源码依据

本轮继承盘点于 12 月 9 日固定的两份源码，未声称它们是经验证的兼容组合：Ascend `df7c76b42125eee4e5fa8fc3b1f2a87b05a47fab`；vLLM `a74a87aa08358ff48041ddff92945d3821399fab`。

- [CUDAGraphMode](https://github.com/vllm-project/vllm/blob/a74a87aa08358ff48041ddff92945d3821399fab/vllm/config/compilation.py#L163)：五种配置枚举含两个复合项；具体运行模式只有 NONE、PIECEWISE、FULL。FULL_DECODE_ONLY 不表示所有请求整图。
- [platform.py](https://github.com/vllm-project/vllm-ascend/blob/df7c76b42125eee4e5fa8fc3b1f2a87b05a47fab/vllm_ascend/platform.py)：encoder-decoder、xlite 与布局影响模式/捕获尺寸，不能用旧文档统一概括所有路径。
- [ACLGraphWrapper](https://github.com/vllm-project/vllm-ascend/blob/df7c76b42125eee4e5fa8fc3b1f2a87b05a47fab/vllm_ascend/compilation/acl_graph.py)：按 descriptor 缓存、首次捕获与后续 replay；无 context/NONE/模式不匹配走原 runnable；捕获失败可抛错，不承诺所有异常自动回退。DEBUG 地址检查不覆盖所有状态。
- [UpdatableGraph](https://github.com/vllm-project/vllm-ascend/blob/df7c76b42125eee4e5fa8fc3b1f2a87b05a47fab/vllm_ascend/compilation/updatable_graph.py)：task group、ExternalEvent 和更新 begin/end；wrapper 同步依模式及 draft/enpu 分支而定，不是每次全设备同步。
- [V2 aclgraph_utils.py](https://github.com/vllm-project/vllm-ascend/blob/df7c76b42125eee4e5fa8fc3b1f2a87b05a47fab/vllm_ascend/worker/v2/aclgraph_utils.py)：继承 ModelCudaGraphManager；捕获 token 尺寸可向上取整，update stream 与 finish_replay 钩子不能套成 V1 唯一时间线。
- [expert_offload_config.py](https://github.com/vllm-project/vllm-ascend/blob/df7c76b42125eee4e5fa8fc3b1f2a87b05a47fab/vllm_ascend/distributed/expert_transfer/expert_offload_config.py)：A5；非 eager 要求 CompilationMode.NONE 加 FULL_DECODE_ONLY 或 NONE；拒绝 compiled/piecewise/mixed、sleep、多并行尺寸、EP/EPLB/DBO、LoRA/PD、通用权重卸载等组合。编译模式 NONE 不表示必须关闭图。

## 首批新增与更新来源

| 来源 | 固定版本 / 状态（截至 2026-12-09） | 本轮采用与边界 |
| --- | --- | --- |
| [Ascend #18604](https://github.com/vllm-project/vllm-ascend/pull/18604) | MERGED；`f687e5ba2d672a9f10eebc6b516ddcc160060f05` | 更新稳定槽/映射、旧 n*k≤S 与当前支持域；不是完整最新方案 |
| [Ascend #22737](https://github.com/vllm-project/vllm-ascend/pull/22737) | MERGED；`8214a600ff359a4b160e23dee533c0fbe1509edf` | 新增双完整层池、预取与 resident 复用；正文明确当前修订 NPU 验证未完成 |
| [Ascend #23481](https://github.com/vllm-project/vllm-ascend/pull/23481) | OPEN；`669f0805307ff48d0b1c64cc97fb291276352744` | 真实路由分组、条件 BF16 图、2S 缓冲、ceil(n/2)*k≤S；依赖 #23804 旧提交 `0a7b5a3716f952c9f92e52f8c598a59d2ea4be99`；历史 r148 性能与 stacked head 正确性分开 |
| [Ascend #23804](https://github.com/vllm-project/vllm-ascend/pull/23804) | OPEN；`376e99b7ef6f0a73951eeb411e28059b05af69e0` | LRC 强基线；策略收益与图计划收益分开 |
| [vLLM #63155](https://github.com/vllm-project/vllm/pull/63155) | MERGED；`c91b1d28cf7272cf8943b4796abb46cf5a837a42` | 新增 GB200/DeepSeek-V4.1-Flash 图池共享；作者 v0.32.0 基础构建、每臂两次启动；活跃 auxiliary state 例外 |
| [vLLM #66523](https://github.com/vllm-project/vllm/pull/66523) | MERGED；`19dcc38f6befa839e955717d9dd24af6021a4c21` | 更新保留 VA、捕获前归还 warmup 物理块；只修启动，不代表在线活跃 KV 回收 |
| [Ascend #20427](https://github.com/vllm-project/vllm-ascend/pull/20427) | OPEN；`575000fda83cf9c261aceeeecef589bf33b7cbf7` | 新增 A5 MRV2/CaMem 原址恢复；950DT、Qwen2.5-0.5B BF16 TP1、L1/L2 各十周期为 main 同步前历史测试；不与专家卸载混称支持 |
| [vLLM #67279](https://github.com/vllm-project/vllm/pull/67279) | MERGED；`5ce48661190f5af01d734dda28fcd8059b328f74` | 更新图对象与 cuBLAS workspace 的不同持有者；GB200/torch 2.14/Qwen3.5-0.8B，不外推 Ascend 同类泄漏 |
| [WiSP](https://arxiv.org/abs/2606.21868v2) | 2606.21868v2；章节核读 | 新增专家/KV 联合分配、KV floor、滞回与 drained barrier；eager、不支持 CUDA Graph |
| [FreeToken](https://arxiv.org/abs/2608.16157v1) | 2608.16157v1；章节核读 | 新增图兼容 LRU、跨层共享槽与安全点重建；GPU 方法不代表 Ascend 实测 |
| [xLLM](https://arxiv.org/html/2510.14686v2) | 2510.14686v2 §4.2–4.3 | 更新分段/适应图、固定偏移池、xTensor；910B/910C 不能外推 A5 |
| [vAttention](https://arxiv.org/html/2405.04437v2) | 2405.04437v2 §5.4.2/§6 | 改用本轮核验 v2 机制，去掉原卡 v3 数值混用；稳定 VA 不证明 NPU 专家搬运完全隐藏 |

P4 只交叉引用 [#21256](https://github.com/vllm-project/vllm-ascend/pull/21256)（`d5867c0c8d929bc7174b661d7556e60542082258`），保留 eager、双节点 A5、P/D 各 TP8 集成边界。P6 只交叉引用 [#21680](https://github.com/vllm-project/vllm-ascend/pull/21680)（`4a7e0cd6ac1ebff7798c3095159a58c4203c0f81`）的改变路由边界。没有给新增外部来源伪造历史日报章节，也没有把所有近邻论文一次性铺成配额卡。

## 兼容与冻结链路

新增字段为可选；旧专题仍可使用原有 gap、copy 和卡片数据。公开选文保留 `AnalysisSelection`、`graphSections`、`analysisPointer`；原有组指针顺序保留，新边界附加到后面，新版本追加新 hash。新增可见正文与规范文本逐项对照测试；旧版本笔记仍能通过旧快照读取，不将旧锚点偷偷指向新文字。卡片摘要收紧，原始英文标题和完整条件留在详情。

先红新增检查为 5 失败 / 83 通过；相关回归扩展到 25 个文件、354 项通过。完整 `npm test -- --maxWorkers=2` 的脚本测试 104 项通过，Vitest 为 2707 通过、35 失败、21 跳过：失败位于未修改的 Workbench 报告预览与本机 Python/启动器用例，其中一个报告预览代表用例在精确 BASE 上复现；没有将全量测试宣称为全绿。完整前端构建通过，最终日志见 Worker 交付报告。

Windows 全局 `core.autocrlf=true` 使开工检出的 75 个受保护文件与 Git blob 仅有换行差异，导致原工作区的 bundle 校验失败。为保持旧文件只读，正式门禁及最终 `npm run prepare:feedback` 在“BASE 原始 Git 字节＋本轮补丁”的独立验证副本执行，校验代码未变；仅带回官方生成的新 hash 文件和当前指针。最终发布索引覆盖 1217 个视图、18 张图，保留 BASE 全部 1210 个旧入口；原工作区的公开页面校验亦通过。中间因原工作区 bundle 失败而漏入口的冻结结果已弃用，未作为交付。

6 MOD bundle、68 日报版本、8 学术稿、3 工程稿、旧 analysis-text、旧 feedback 文档/图片与 11 月 18 日审计共 1759 个受保护文件，工作区 SHA256 相对开工清单零漂移，Git 内容相对 BASE 零变更。新增文件与正式生成的当前指针允许更新，所有旧 hash 文件保持不变。

本轮没有执行 NPU/GPU 实验、生产连接、模型 API、远程推送或 GitHub PR 操作。C 类真机问题和 #161 的机制图整合留待后续独立任务。
