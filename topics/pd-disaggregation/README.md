# PD 分离专题维护

首版见 [Issue #145](https://github.com/intellistream/auto-research-report-website/issues/145)。多轮增量 Prefill 调研见 [Issue #196](https://github.com/intellistream/auto-research-report-website/issues/196)，新增材料核查于 2026-12-07（北京时间）。

- 导引地址 `/#/topics/pd-disaggregation`。剖析地址追加 `?view=analysis`，问题链接再追加 `&problem=<问题 ID>`，卡片追加 `&card=<卡片 ID>`。
- 导引与算例位于 `src/pages/PdDisaggregationGuide.tsx`。问题与卡片关联位于 `src/pages/pd-disaggregation-data.ts`。论文、PR 与证据分开维护于同目录的 `pd-disaggregation-papers.ts`、`pd-disaggregation-prs.ts`。
- 目录从 `public/word-reports/topics.json` 注册。PD 目录和剖析的计数直接取已编入页面的卡片。发布校验要求覆盖起止日期均有效，因此索引的两个日期字段填写证据核查日。日报索引条目为空，覆盖期数和收录 PR 数均为 0。
- 仓库的量化专题测试提供现成的问题定义示例，使用「问题、输入、输出、约束」。PD 论文详情沿用该格式，问题正文补充触发条件、当前行为、影响和决策约束。详解保留来源摘要、实验设置和核查边界。

## 材料索引

| 一级范围 | 问题 ID | 论文 | 工程证据 |
| --- | --- | --- | --- |
| 部署与调度 | `capacity` | DistServe、Splitwise、P/D-Serve、Pragmatic Exploration | |
| 部署与调度 | `routing` | Kairos | vLLM #44560 |
| KV 交接与复用 | `handoff` | | vLLM #35264、vLLM Ascend #21622、vLLM #64475、vLLM #66502 |
| KV 交接与复用 | `network-tail` | FlowKV、NetKV、TENT | vLLM Ascend #22661、vLLM #58874 |
| KV 交接与复用 | `cache-reuse` | Mooncake、MemServe | vLLM #32553 |
| 执行边界与可靠性 | `flexible-execution` | AMPD、Prefill Deflection、TaiChi、LoongServe | |
| 执行边界与可靠性 | `failure-recovery` | | vLLM #66011、vLLM #65575、SGLang #54554 |
| 执行边界与可靠性 | `multiturn-handoff` | PPD、FluidPD、Libra、Cronus、STAR | |

论文的题录、已核读位置、证据与实验边界写在卡片数据里。阅读深度记录为「正文重点核读」。PR 核对原始提交说明、合入状态、补丁与测试记录，并保留合入时文件链接，发行标签仅在确认包含合入提交时标注。实机及仿真数值均归属原作者，本地验收覆盖专题网站而非推理实验。

日报使用 `catalog.json` 确认日期和当前版本，由 `flow-index.json` 筛选 `pd_transfer` 和稳定来源 ID，再回到固定版本的 `report.json` 查看条目与链接。例如 [11 月 27 日日报 A7](https://lab.sage.org.ai/auto-research-report-website/#/reports/2026-11-27?version=80a7b8894bccdf0dad2600e6898bedcbd525420b712a8b5344ceb9f2255b63a6&section=A7) 提供 Mooncake 地址规划线索，实际机制按 [vLLM Ascend #22661](https://github.com/vllm-project/vllm-ascend/pull/22661/files) 核查。候选项应按论文 ID 或 `github:<owner>/<repo>#<number>` 判重，跳转沿用已发布的问题和卡片 ID。

## 第二轮技术复核

| 发现 | 页面修订依据 |
| --- | --- |
| 计算 y₁ 和客户端收到 y₁ 曾混在一起。重叠图也改变了搬运条长度。 | 对照 P/D-Serve 的首 token 返回与 llm-d 的代理路径。改为同量计算和搬运的重叠图，增加两条请求争用图及客户端首二 token 观测。 |
| 「配对、准入、队内调度」是三层决策。旧稿缺少等待接收页导致互等的实例。 | 以 DistServe 的按需 Pull 和 vLLM #44560 的剩余页预算补齐。#65285 作为准入记账的后续优化线索。 |
| 端侧开销、选端点、固定端点下选传输路径，证据不能互相替代。 | 对照 FlowKV 与 #22661 的端侧机制、NetKV 的模拟及 TENT 的实机回填。以 #58874 的 gauge 辅助定位，并单列其测量局限。 |
| 原稿把选择性 Prefill 加动态 chunk 当作尚待开展的方向。 | 加入 Arun 等的 Prefill Deflection、TaiChi，与 AMPD 分别比较新请求转派、会话增量、活跃 Decode 迁移。两个名为 Kairos 的工作按作者和题名区分。 |
| HiSparse 卡片主要是布局交接，旧分类会让人当成缓存放置策略。 | 卡片 ID 保留，移至交接问题，旧直达链接由现有解析器归一。以 NIXL #32553 的会话回读补齐跨请求复用。 |
| 局部补丁的成功与双方页安全及流式恢复是不同结论。 | 保留失联通知、读租约、显式取消三类卡片，补上 #66795 在途 WRITE 对照。PR 详情提供固定提交的源码入口，已合入与发行标签分别记录。 |

七个问题以发生场景、触发、已有路径、影响、输入、待做决策和约束逐题检查。论文重点章节、图表及验证环境记录在各卡片；图例和度量说明与方法卡片互相引用。来源结论、综合判断及待验证实验在正文中分别标明。

## 多轮增量 Prefill 的轮中交接

新问题从一个具体时点开始。会话历史在 D₀，本轮已有几个输入块写完，此时出现新的解码负载。各工作可以按**何时还能改变执行安排**归为三类。

| 决策时机 | 代表工作 | 共同思路 | 已验证的边界 |
| --- | --- | --- | --- |
| 新一轮输入开始时 | AMPD、PPD | 在持有会话的 D 和专用 P 之间权衡缓存命中、排队与生成干扰 | 一次选择覆盖本段新增输入 |
| 同一 Prefill 开算前选切点 | Libra、Cronus、FluidPD、DepthPivot | 前三者按 token 切，DepthPivot 按模型层切，两端依次完成同一输入 | 到达、派发或还在队列中时确定分工。FluidPD、DepthPivot 的 D 可逐步调整块大小 |
| 已有工作执行期间 | FlowPrefill、TaiChi、STAR | 在新负载或运行进度可见后，抢占或迁移活跃任务 | FlowPrefill 在同一 P 上恢复，TaiChi 和 STAR 迁移的任务已进入 Decode |

五张新增论文卡保留各自的机器数、设备角色和测量口径。PPD 的慢互连和 STAR 的大规模集群属于模拟。FluidPD 的完整系统还会调整 P/D 角色数，其整体达标率不能直接归因于单次后缀交接。FlowPrefill 作为相邻问题的原文入口，AMPD 和 TaiChi 复用原有卡片。[FlowPrefill §4](https://arxiv.org/html/2602.16603v1#S4)

DepthPivot（2026 年 12 月预印本）在请求派发时固定分层位置。D 收到分层边界的隐藏状态即可计算剩余层，P 先前各层的 KV 可以在这段计算中异步送达，到 Decode 前才必须就绪。若按 token 把后续 chunk 改派到 D₁，D₁ 在每层计算注意力时就要能读到该层的历史 KV。两者的传输关键路径不同。DepthPivot 的实机包括一台四卡 A100（1P1D、2P2D），以及四台各一张 A30、经 200 Gb/s RoCEv2 互联的服务器（2P2D）。[DepthPivot §3.3–3.5](https://arxiv.org/html/2612.07221v1#S3.SS3) · [§6.1](https://arxiv.org/html/2612.07221v1#S6.SS1)

导引列出 D₀ 继续、P 或 D₁ 代算后交回、D₁ 接管后续生成四条路径。昇腾的公开依据分别对应历史 KV 池和活跃 KV 传输。轮中 D₀→D₁ 的性能仍待实机测量。建议在同一 1P+2D 配置与轨迹上先比较轮首固定和允许轮中改派，再区分无交接开销的理想上界与真实交接开销。记录客户端首二 token 间隔、两端已有流 P99 ITL、缺失字节及联合 SLO 达标吞吐。[CloudMatrix-Infer §4.3.3](https://arxiv.org/html/2506.12708v3#S4.SS3.SSS3) · [§4.4.2](https://arxiv.org/html/2506.12708v3#S4.SS4.SSS2) · [MemFabric 实现与传输基准](https://github.com/Ascend/memfabric_hybrid/blob/004d9317289fe99bd6bf13def0500b3fa3795ccc/README.md)

## 证据边界

- 共置调度、缓存压缩、投机解码与算子优化仅在改变分离后的阶段权衡时讨论。
- NetKV 的网络结果来自仿真。D 端选择性 Prefill 的结果对应 AMPD 的多轮轨迹。Ascend 适用性随模型、连接器、布局和版本变化。
- 已考察 DOPD 的动态副本、ARK 的路径预约和 Dynamo 的副本快速重启。它们分别邻近已有容量、网络与可靠性议题，本轮将卡片集中在阶段容量对照、传输路径及请求页生命周期。真实跨机背景流量的 P99 与端到端 SLO、跨引擎流式失败恢复仍待实机对照。

## 检查与预览

使用 Node.js 22，在仓库根目录执行：

```bash
npm ci
npm run check:topic-survey
npm test
npm run build
npm run preview
python3 -X utf8 -m unittest discover -s scripts
```

生产预览地址为 `http://localhost:5173/#/topics/pd-disaggregation`。专题专项测试检查公共数据结构、每张卡片的原始证据与直达链接、论文/PR 搜索，以及导引的字节和带宽算例。

首版验收使用 Node 22。全量前端及集成测试 2,151 项、Node 脚本测试 91 项、归档 Python 测试 63 项通过，生产构建及专题校验通过。用生产构建在 Chromium 检查了 1,440、390、320 CSS 像素宽度的两板块、交接算例、问题跳转、搜索、筛选、证据链接和刷新后定位。专题正文和详情没有横向溢出。共享页头在 1,440 像素下的溢出可在目录和 ACL Graph 重现，构建也仍报告现有的分块体积提示。

第二轮同样用 Node 22 复验。相关专项测试 93 项、全量 Vitest 2,152 项、Node 脚本 91 项、Python 归档测试 63 项通过。生产预览逐一打开审查前的 18 张和审查后的 25 张详情，并确认旧 HiSparse 直达链接归一到交接问题。桌面及 390、320 像素宽度重复验证导航、搜索、筛选、算例和详情。逐条核验了新增的 11 个合入提交源码入口。
