# ACL Graph 内容维护

## 当前公开六题与历史归档（2026-12-09）

当前页面只有“导引 / 专题剖析”两栏。六题正文的真正维护源是 `src/pages/aclgraph-data/problems-1-2.json`、`problems-3-4.json`、`problems-5-6.json`；`AclGraphAnalysis`、`AclGraphCardModal` 与 `aclgraph-analysis.ts` 负责展示、搜索、统计和校验。下文的 `survey.json` 是**旧精简综述导读**维护源，不是当前六题的正文源；历史论文、工程报告和日报仍按原版本冻结。

```text
三份 aclgraph-data JSON → loadProblems / validateAclGraphProblems
                      → 专题剖析、卡片详情、动态统计与搜索
                      → graphSections / analysisPointer → 新 analysis-text 内容 hash
                      → prepare:feedback → 新公开反馈快照及当前指针
```

保留 `p1–p6`、已有 card ID、原始英文标题和旧查询参数；数量按实际内容派生，不设六题或每题四论文/四 PR 的永久配额。跨题引用同一工作时引用既有身份，不重复建卡。新增的 `definition`、`assessment` 和证据元数据均为共享类型的可选字段，其他专题不必迁移。

每题的七字段是**实施建议口径，不是缺失的指南七问法原文**：场景、触发条件、作用对象、当前行为、影响、约束、已有方案与本题边界。`assessment` 允许“已有方案 / 待验证 / 暂无明确候选”，研究机会可为空。A 为固定来源事实或作者报告，B 为编辑综合推理，C 为待真机验证；来源存在、合并、作者测量和本项目复现分开记录。新增或复核证据登记 `level / sourceRevision / checkedAt / applicability / sourceUrl`，旧卡未登记的版本或日期在详情明确显示未知，不能冒充本轮重审。

正文更改后运行 `npm run freeze:analysis`、`npm run prepare:feedback` 以及测试/构建门禁。必须追加新 hash 并更新生成指针；旧 analysis-text、feedback documents/media、6 份 MOD bundle、68 版日报、8 版学术稿、3 版工程稿的所有旧文件不得覆写或删除。首页继续通过 #204 的统计虚拟模块取得计数，不重新加载完整 ACL 数据。

三步已分别处理证据纠偏、逐题阅读与机制图、候选索引对账。#248 的六题共 55 张卡（26 论文、29 PR），#250 已整合逐题阅读与机制图；数量只描述本次快照，不是后续配额。问题与结论仍来自三份 JSON，`aclgraph-readings/*` 维护对象、坐标、关系与阅读位置，不能另写一套结论。详见 [`aclgraph-issue160-audit-20261209.md`](../../docs/topic-reviews/aclgraph-issue160-audit-20261209.md) 和 [`aclgraph-pr2-integration-20261209.md`](../../docs/topic-reviews/aclgraph-pr2-integration-20261209.md)；11 月 18 日审计保留原文。

## 候选证据索引对账（2026-12-09）

`public/word-reports/topics.json` 的 ACL Graph `entries` 是可追溯到真实日报的发现线索；`candidates.json` 明确选择 11 月 12 日以后新增的 23 条候选及理由。生成器保留原 11 条，共 34 个 repo＋PR 去重候选（19 Ascend、15 vLLM）。这些候选尚待一手复核，不代表 34 个已确认研究问题，也不是穷尽全部图相关日报条目。

`coverage` 描述核对过的当前日报归档：2026-10-22 至 12-06，44 个实际归档日、46 个日历日，1,151 条流程记录、1,119 个独立 PR。12 月 3、4 日不在该目录中，不算已覆盖日报；覆盖条数与选入的 34 条候选是两个口径。`counts` 只统计 `entries`。

`evidenceIndex` 将当前 55 张卡逐一关联身份，29 个 PR 中 20 个有真实日报主条目、3 个仅有外部一手证据、6 个仅有尚未登记固定版本的专题卡。8 个 PR 继承 PR1 的固定版本核验记录（可同时有日报入口），其余不冒充本轮已核验。`primaryEvidence` 保留固定 head、核验日期、条件与原链接；本次只做索引对账，没有重新读取上游最新状态。

Ascend #22737、#23481、#23804 只登记为 `external_primary`，没有 `day/version/stage/number` 日报定位，`dailyOccurrences` 为空；不得伪造日报章节或 `flow-index.json` 行。该索引不反写旧 `survey`、工程报告或论文。需要真正重写旧导读时，仍走下文的原子导入流程。

```powershell
python -X utf8 scripts/aclgraph_curation.py
python -X utf8 scripts/aclgraph_curation.py --check
python -X utf8 -m unittest discover -s scripts -p "test_aclgraph_curation.py"
npm run check:topic-survey
npm run prepare:feedback
```

生成器先重建并核对真实日报流程，再投影候选、统计和当前卡片来源；`--check` 已纳入专题门禁。新日报或卡片变化后重新对账，新增候选须明确编辑 `candidates.json`，不能靠改覆盖日期伪装更新。官方反馈发布只追加新 hash，保留所有旧入口。

首页统计继续由 `vite.config.ts` 的 `virtual:aclgraph-summary` 从当前三份 JSON 派生，不把 34 条线索当作 29 张 PR 卡。社区语料白名单继续以三份分析 JSON 为 ACL 来源，排除 `topics.json` 中的 ACL 发现台账和冻结稿，避免重复身份或把未审线索当成当前证据；没有新增运行时 JSON 内容源，无须扩大白名单或修改 `community-corpus.mjs` 的抽取行为。

## 旧精简导读维护与 v5 CSUR 冻结资源

本目录的 `survey.json` 是旧精简导读的维护源，导入后成为 `public/word-reports/topics.json` 中 ACL Graph 的 `survey` 字段。它组织历史核心问题、机制、证据判断、局限、研究反馈和候选问题；完整学术稿与工程报告仍由各自的冻结资产提供。上游研究仓库同名的 `topics/aclgraph/survey.json` 是完整工程研究稿，二者职责不同。

## 数据到页面

```text
日报归档 → 上游分类/研究/冻结导出 → topics.json 的 entries/report/academicPaper
本目录 survey.json → 校验与原子导入 → topics.json 的 survey
                                       ↓
                     综述路线图、动态报告证据判断与候选问题
```

```powershell
python -X utf8 scripts/import-topic-survey.py
python -X utf8 scripts/import-topic-survey.py --check
python -m unittest discover -s scripts -p "test_*.py"
npm run check:topic-survey
npx vitest run src/pages/topic-survey.test.tsx src/pages/academic-paper.test.tsx
npm run build
```

导入会验证报告与论文版本、来源/证据/研究问题/路线引用、真实正文锚点和日期。路线 ID 统一使用小写字母、数字和连字符。错误输入不会替换可用索引。`predev`、`pretest`、`prebuild` 均检查维护源与展示数据一致；CI 的 Python 检查同时验证它们。导入只替换目标专题的 `survey`，保留报告、论文、其他专题和冻结文件。

前端还会校验绑定。缺少导读、版本变化或引用损坏时，从当前报告的 `taxonomy/evidenceDetails/gaps/references` 生成路线与证据入口，不沿用旧判断；未经匹配的论文锚点不提供章节跳转。维护者随后应重新综合新证据、更新导读并导入，而不是只改版本号。上游本地研究流水线也须在同版重建时保留导读，并在报告或论文版本变化时移除旧绑定。

`--check` 对新版本允许一个明确的待复核状态：索引中完全没有 `survey` 字段，且维护源绑定的报告或论文版本确实不同于当前版本。检查仍对维护源原来绑定的冻结资产核验引用和锚点，随后输出 `synthesis pending review; using current report structure`，正常完成构建。相同版本却漏做导入、索引仍带旧版本导读、历史引用损坏均会失败。普通导入命令始终要求匹配当前版本，不能将旧判断直接导入新报告。

## 阅读与证据口径

| 数据 | 页面用途 | 更新依据 |
| --- | --- | --- |
| `thesis` | 冻结论文的章节组织摘要 | 同版论文 |
| `scenarios` | 网页前置负载表：四个研究方向、24 项相关工作；负载、动态来源、图影响、适配需求、主讲边界与证据角色 | 原论文及冻结稿的引用编号；分组独立于原稿小节标题 |
| `routes`、`subcategories` | 第 4 章四大通用执行图核心机制、10 组 33 项独立文献；判断与局限 | 同版论文第 4.3–4.6 节；工程记录仍绑定原冻结报告 |
| `update` | 学术稿版本摘要与历史工程报告变化 | 摘要对应 v5 CSUR 六章双视角综述；分项仍为报告修订 2 → 3 的实际对照，不等于今日重测 |
| `researchAssessment` | 待验证问题的研究资格、重开条件 | 2026-11-17 共享研究反馈，范围为第二项工作的纯推理论文选题 |
| `pendingQuestions` | 待综合 PR 影响什么问题、缺哪些证据 | `pendingEvidence` 里的实际候选；仅说明核验任务 |

当前静态工程报告仍为冻结修订 3，版本 `6dd5554a521e6faeb3477353dd6258a54089733402109dec9c3555eb67ba1d66`，资料截至 2026-11-14，来源复核/报告修订于 11 月 15 日；既有研究选题反馈为 11 月 17 日。学术稿资料截至 2026-11-24，版本标记为 `v5-csur-20261124`，冻结 SHA-256 为 `62dba962fda5240ee8b37bdac3d8c877245daabcdab03265e7ef7ead46d0fd86`。

v5 遵循 ACM CSUR 多视角系统综述框架，共六章：第 1 章引言，第 2 章软硬件技术基础，第 3 章典型大模型推理场景，第 4 章通用执行图系统架构与核心机制，第 5 章多维实证归因与昇腾 ACLGraph 工程落地，第 6 章五项可检验研究机遇。第 3、4 章构成并列技术视角；全篇收录 74 项文献与规范来源、147 条社区 PR，其中场景 24 项与机制 33 项共 57 项不重复引用。

网页前置负载表于 2026-11-26 按主要图适配问题归并为四个研究方向，沿“负载变化 → 执行图影响 → 图适配需求”展开。四个方向是问题分区，不是互斥的图属性或系统类别；`boundary` 明确主讲边界，`requirement` 是综述归纳的能力需求，`works[].context` 标明实际研究对象，`works[].role` 标明本表采用的主要证据角色。`works[].graphEvidence` 单独记录所引论文版本的图重放证据状态与适用条件；使用或集成图重放，不等于提出动态适配方法。

原稿正文、PDF、Word 和机制视角保持冻结版本；`paperSections` 指向相关的原稿小节，并不表示正文已经采用新目录。第三章目录草案见文末，本轮不修改冻结正文的目录、锚点与下载文件。

| 主要图适配问题 | 相关原稿锚点 | 相关工作数 |
| --- | --- | --- |
| 请求集合与运行时状态变化 | `section-3-1`、`section-3-4` | 6 |
| 计算阶段、张量形状与注意力访问结构变化 | `section-3-1`、`section-3-2`、`section-3-3` | 7 |
| 控制流与条件计算路径变化 | `section-3-3` | 5 |
| 分布式执行依赖与跨设备协同变化 | `section-3-1`、`section-3-2`、`section-3-4` | 6 |

本次归类核验依据：

- [Cortex](https://proceedings.mlsys.org/paper_files/paper/2021/hash/eca986d585a03890a412587a2f5ccb43-Abstract.html) 的 §2 P.1 假设控制流由输入数据结构决定，而非运行中计算值；仅列作输入结构驱动的递归编译对照，不能用来证明结果驱动分支的适配。[ACRoBat](https://proceedings.mlsys.org/paper_files/paper/2024/hash/096b1019463f34eb241e87cfce8dfe16-Abstract-Conference.html) 是一般动态控制流自动批处理；[CoRa](https://www.pdl.cmu.edu/PDL-FTP/BigLearning/MLSys-2022-the-cora-tensor-compiler.pdf) 处理不规则张量与填充。后两者仍是关联技术，不标为图重放实现。
- [Hydragen](https://arxiv.org/abs/2402.05099v2) 主讲移至第二类，突出共享前缀注意力的计算与访问组织；§3.5 明确后缀内核兼容解码步间长度变化与 CUDA Graph，限定于该实现。[Llumnix](https://www.usenix.org/conference/osdi24/presentation/sun-biao) 主讲移至第四类，突出跨实例重调度与状态迁移；不据此声称捕获图可跨实例复用。
- [Sequoia](https://proceedings.neurips.cc/paper_files/paper/2024/file/ea1f5f0878d43ff4fb8bf64ef4a2326c-Paper-Conference.pdf) §4 明确在预先确定树结构后使用 PyTorch CUDA Graph；不与 EAGLE-2 的动态树混写，也不声称动态树可直接复用同一图。
- [FlexAttention](https://proceedings.mlsys.org/paper_files/paper/2025/file/61a9278dfef5f871b5e472389f8d6fa1-Paper-Conference.pdf) 与 [FlashMask](https://arxiv.org/html/2410.01359v2) 对应注意力访问和稀疏掩码，在第二个方向中与形状问题分别讨论。FlexAttention §6.3 也提供图集成证据；网页以算子与编译关联技术为主要角色，并在工作说明中保留图集成信息。
- [PLA-Serve / LAPS](https://proceedings.mlsys.org/paper_files/paper/2026/hash/bbb7506579431a85861a05fff048d3e1-Abstract-Conference.html) 明确对短预填充使用 CUDA Graph 聚类，因此在该行直接署名；不将其归为离线批处理。
- [COMET](https://arxiv.org/html/2502.19811v3) 支撑 MoE 通信计算重叠，列入第四个方向，不作为动态专家路由图适配的直接证据；Triton-Distributed、FlashOverlap 和 CloudMatrix384 分别作为通信机制或部署架构参照。多模态作为目录后续的覆盖候选，本轮不新增缺少对应文献的网页标签。

2026-11-26 已逐项核对这 24 篇所选版本的摘要、相关方法与实现/实验段落，并检索全文图相关术语。图证据为：适配/兼容 2 项（PLA-Serve、Hydragen）、明确使用 1 项（Sequoia）、集成支持 1 项（FlexAttention）、静态图描述 1 项（CloudMatrix384）、未见直接证据 19 项。CloudMatrix384 §4.2.1–4.2.2 提及静态图执行与泛化捕获，未据此确认具体 ACL Graph API 或重放协议。“未见直接证据”仅针对所核原文，不否定后续软件版本或代码支持，也不否定这些工作的负载/关联技术价值。

| 核心机制路由 | 正文锚点 | 细粒度机制分组 | 代表工作数 |
| --- | --- | --- | --- |
| `capture`：图捕获、合法性改造与图粒度控制 | `section-4-3` | 符号形状编译与跨层静态化降阶；捕获合法性改造、分段切分与混合模式 | 7 |
| `replay-state`：动态参数更新、显存与地址稳定性管理 | `section-4-4` | 虚拟内存映射与稳定地址解耦；图外计划缓冲、原地更新与事件张量同步 | 5 |
| `scheduling`：并发执行、多流与设备侧任务调度 | `section-4-5` | 主机侧多流并发图调度与自动优化；设备侧持久化内核与无主机任务图；服务微批流水与大规模分布式重叠 | 12 |
| `lifecycle`：图生命周期管理、缓存与跨进程恢复 | `section-4-6` | 冷启动阶段剖析与快速权重/实例加载；操作系统与运行时 GPU 检查点恢复；执行图离线物化与增量检查点恢复 | 9 |

稿件 PDF 为 59 页，含 5 幅图（硬件执行栈、执行图生命周期、推理场景、图表示模型、系统机制演进）及表 1–7，使用 XeLaTeX 排版。Word 作为同版可编辑资产冻结，不据此声称两种排版页数相同。部署时完整复制 v5 试导入包，保留 `origin/main` 的全部历史论文目录，仅清理已被替代的未发布版本。

代表工作编号直接取自作者稿 `draft/publication-reference-map.json`，并核对同版 `paper.html` 的 `data-source-key` 与 `ref-1` 至 `ref-74`。动态编译系统 Nimble（2021）归属第 4.3 节，GPU 调度系统 Nimble（2020）归属第 4.5 节。前端在组件内校验 `scenarios` 的字段、章节锚点与引用编号；数据缺失或无效时隐藏该视角，机制细分缺失时保留原有示例导读。论文更新不改变工程报告、来源 ID 或研究反馈的历史日期；本次没有新增 NPU 实验。

研究反馈的维护依据是既有 `feedback-pilot/gap-feedback.json`（topicId=aclgraph、reportRevision=3、researchCheckpoint=0030）。此处将其中五个既有问题的决定、理由与重开条件摘要纳入导读，保留原始公开来源链接。四项为证据不足，一项为评测要求，不能当作五个已确认 Research Gap；工程修复和负结果仍有证据价值。冻结稿保留历史表述，页面用单独日期和范围的反馈说明后续判断。

## 持续更新规则

1. 新 PR 先作为候选，关联路线，写清技术问题和待核条件；数量增加本身不改变结论。
2. 新判断保留版本、模型/设备、负载、计数单位、基线、失败与未覆盖范围。后端切换、图开关、计划共享使用各自对照。
3. 研究稿更新后，重新核对导读的判断、局限、候选队列和研究反馈；不得仅替换版本号。
4. GPU 论文作为设计比较。Ascend 能力、服务收益和跨进程恢复须有对应证据。
5. 普通修复足够或未观察到可重复服务影响时，关闭或保留为证据缺口；达到重开条件后再升级研究候选。
6. 论文冻结后同步更新 `paperVersion`、分类标题与每项代表工作的参考文献编号，再运行导入与构建；只改版本号不能保证编号仍指向同一论文。
7. 更新历史导读/稿件时，检查对应归档的来源跳转、旧深链、完整正文与 Word/PDF 下载；下列数量仅描述该冻结版本，不约束当前六题选文。核对场景与机制两个视角、8 个章节锚点、24 + 33 项不重复引用、10 组机制、5 幅图、表 1–7、公式及 ref-1 至 ref-74。新稿必须新增版本与 manifest，不覆盖旧文件。

当前入口：`#/topics/aclgraph` 为导引，`?view=analysis` 为专题剖析。旧 `?view=paper` 归一化到导引，`?view=report` / `?view=evidence` 归一化到剖析；`problem`、`card` 和 `utm_*` 参数继续兼容，不恢复旧三栏。

逐节写作先形成对应的证据与论证，再合并完整正文。公开源包包含当前Word、MD、TeX、BibTeX、图片、构建脚本及来源登记；来源登记保存正文引用位置、原始URL、PDF版本和哈希，第三方论文全文不随网站源包公开。

## 第三章目录草案（2026-11-26，未写入正文）

**第三章：推理负载变化及其对执行图的适配需求**

本章按负载提出的主要适配问题组织；每节保留原生计算过程、变化来源、图执行影响、场景专用优化和权衡。总览表概括需要什么能力，第四章集中介绍跨场景复用的实现机制。第三章仍是完整的技术支柱，不能只剩需求清单，也不将所有负载变化解释为捕获图拓扑变化。

### 3.1 请求集合与运行时状态变化

- 3.1.1 动态请求调度与连续批处理
- 3.1.2 KV Cache 生命周期与前缀复用
- 3.1.3 请求迁移与多租户参数状态

主讲问题：谁参与本轮执行，各请求对应什么状态、KV 索引和参数绑定。序列长度作为有效长度元数据时在这里讨论；实际张量规格变化在 3.2 讨论。请求迁移只在这里说明身份、状态归属与绑定的变化，传递协议及跨设备协同转到 3.4。

主讲工作：Orca [51]、vLLM [52]、SGLang [54]、ChunkAttention [56]、Punica [68]、S-LoRA [69]。这些工作提供负载、状态管理或专用优化证据，不统一宣称实现图重放。Hydragen 的注意力计算组织主讲见 3.2；Llumnix 的跨实例迁移主讲见 3.4。

### 3.2 计算阶段、张量形状与注意力访问结构变化

- 3.2.1 Prefill–Decode 异构与分块执行
- 3.2.2 变长序列与不规则张量
- 3.2.3 动态注意力掩码与稀疏访问结构

主讲问题：计算规模和数据访问集合怎样变化。形状与访问语义是两个子方向，不能混称同一种图属性。固定容量内有效长度更新不等于实际张量尺寸改变；固定算子骨架中的掩码改变也不自动改变图拓扑。P/D 混批的计算异构在本节，分离部署的状态传递在 3.4。

主讲工作：Sarathi-Serve [59]、POD-Attention [61]、PLA-Serve / LAPS [11]、CoRa [63]、Hydragen [55]、FlexAttention [57]、FlashMask [58]。PLA-Serve 提供短预填充分桶图复用证据，Hydragen 提供特定后缀内核的图兼容证据；FlexAttention 保留其图集成讨论。其余工作按实际负载或算子、编译贡献解释。

### 3.3 控制流与条件计算路径变化

- 3.3.1 递归模型与数据依赖控制流
- 3.3.2 投机解码与动态验证结构
- 3.3.3 MoE 动态路由与条件专家执行

主讲问题：输入结构或运行结果怎样决定执行路径、验证和状态提交。区分输入结构预先决定的控制流程与结果驱动的分支，并区分任务结构实际变化及固定任务结构中的元数据更新。草稿树、掩码、专家选择不能直接等同于捕获图 DAG。

现有主讲工作：Cortex [62]、ACRoBat [64]、SpecInfer [65]、Sequoia [66]、EAGLE-2 [67]。Cortex 仅作输入结构驱动的递归编译对照，ACRoBat 是通用动态模型的编译对照，二者均不归为投机解码方法。Sequoia 明确在预定树结构下使用 CUDA Graph，不作为运行时动态树重放的证据。3.3.3 是待证据落实的目录项：不增加论文，也不用 COMET 的通信重叠贡献替代专家路由图适配证据；正式改正文前再核对其适用实现和来源。

### 3.4 分布式执行依赖与跨设备协同变化

- 3.4.1 Prefill–Decode 分离与跨设备状态传递
- 3.4.2 并行推理中的通信依赖与同步
- 3.4.3 微批流水与计算通信重叠

主讲问题：多个设备或流怎样满足数据就绪、生产—消费顺序和缓冲所有权约束。固定并行部署不是动态性的充分条件；须明确是数据就绪波动、部署或绑定变化，还是依赖关系实际变化。仅完成时间不同，不表示需要改变图结构。通用事件、调度与重叠机制回指第四章。

主讲工作：Llumnix [53]、DistServe [60]、COMET [70]、Triton-Distributed [71]、FlashOverlap [31]、CloudMatrix384 [30]。它们分别支持跨实例迁移、分离服务、MoE 重叠、分布式编译、通信重叠和部署架构，不统一标为 Graph Replay 系统；CloudMatrix384 的静态图描述也不等于明确的 ACL Graph 重放实现证据。

### 与三层方案的区别及归属规则

此前的三层方案按计算组织范围划分：一次前向、单请求生成、多请求服务，适合解释推理系统的层次。当前四方向方案按主要图适配问题组织，更直接衔接执行图机制与评测，但不是严格互斥的图属性分类。

同一系统可能产生多种影响。每项工作在本表按主要研究问题列一次；正文可交叉引用相关影响，不重复主讲同一机制。LoRA 的请求参数状态放 3.1；其 rank 带来的形状影响引用 3.2。MoE 的选择与条件执行放 3.3；通信与重叠放 3.4。跨方向联合优化需要解释耦合，不能通过单一归属隐藏问题。

现有六个网页分组的内容按上述四个方向重组：请求与 KV → 3.1；阶段与规模、掩码与稀疏访问 → 3.2；控制流与验证 → 3.3；适配器与专家拆为 LoRA 状态 → 3.1、专家选择 → 3.3；跨设备协同 → 3.4。由于原“适配器与专家”分组被拆开，不再宣称新结构仍是六个互斥变化维度。

本轮已按逐篇核对结果更新网页总览表的主讲归属和证据标注；未扩充文献，未修改冻结正文、PDF 或 Word。正文中的具体论断仍待后续单独修订。
