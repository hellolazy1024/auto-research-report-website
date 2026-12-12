# ACL Graph PR2 整合记录（2026-12-09）

基线为 PR1 `07355cfb5f232a4ba37ab3bfe9ac858398211f4b`。布局、逐题阅读与机制对照交互参考 PR #161 `2cb66e9fb8acb5d3aad0085e24086da58ec02863`；没有合并其旧版问题结论。

三份 `src/pages/aclgraph-data/problems-*.json` 继续是问题定义、状态、材料事实、结果和证据边界的唯一内容源。`aclgraph-readings/p*.ts` 与 `*-works.ts` 只维护对象、坐标、关系和阅读位置；`createReadingModel` 从当前 JSON 派生阅读内容，新卡片无需满足固定数量。无图关系映射的新材料仍出现在证据卡与单项模型中，不自动给系统箭头补证据。

每个关系记录真实卡片与证据引用，没有直接材料的关系标为约束，其 `future` / `experiment` 为空。研究候选只来自 JSON 的 `needs_validation` 判断，并校验引用；`existing_solution` 和 `no_candidate` 可以有零个研究机会。P5 的排空仅是通用正确性约束，不由材料缺失推出领域未解决。

机制对照明确标注“机制示意（非同条件实验快照）”。结果、适用条件和边界来自各自卡片，没有合成跨硬件性能测量，也没有保留旧版 TS 中独立维护的性能数字。研究定位表示阅读入口，不能当成完整系统闭环证明。

共享分析组件保留 `AnalysisSelection`、`graphSections`、`analysisPointer`、调用方自定义文案及页脚。ACL Graph 新增逐题目录、相邻题、材料搜索与历史返回；其他专题默认继续使用原阅读方式。规范问题正文与投影未改写，原 analysis-text hash 继续适用；交互图和新页面结构由官方反馈归档生成新内容 hash。旧笔记仍定位原固定正文，图示与正文之间保留选区边界。

`public-page-dom.ts` 为 ACL Graph 保留问题参数，使各题的公开反馈快照不再合并为同一个目录入口。旧查询兼容与全部旧快照保留。发布脚本与校验脚本均未修改；Windows 检出导致的冻结字节差异按 PR1 的规范 LF 副本流程验证，不重写历史资产。
