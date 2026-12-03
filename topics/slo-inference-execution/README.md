# 面向 SLO 的推理执行优化

专题从请求进入执行路径讲起。导引用同一条请求的客户端时间和设备时间解释 TTFT、ITL、TPOT 与整答时限。剖析涵盖八个子题：长输入 Prefill、混批停顿、图填充与专家等待、批内上下文差异、Decode 访存、KV 复用与恢复、跨卡传输与重叠、主机下发。导引提供按题组织的论文索引，收录 17 篇正式会议论文和 2 篇 arXiv 预印本。会议论文核对正式出版记录；预印本标明发表状态、arXiv 版本和证据位置。博士学位论文不纳入本专题。六张工程卡保留合入版本与验证边界。[专题登记 #134](https://github.com/intellistream/auto-research-report-website/issues/134)

## 阅读与维护

- 导引入口为 `#/topics/slo-inference-execution`，剖析入口为 `#/topics/slo-inference-execution?view=analysis`。
- 在剖析内选择问题或打开卡片后，复制地址栏即可分享。例如 `#/topics/slo-inference-execution?view=analysis&problem=graph-padding&card=pr-20242`。后续修订应保留已发布的问题和卡片 ID。
- [问题与卡片](problems.json)共用 ACL Graph 的数据校验、筛选、导航和详情机制。论文卡引用出版方或作者全文，PR 卡引用合入提交、补丁位置及原作者的验证。发布分支回移保存在原卡的证据中，不另计一条 PR。
- 专题索引的 PR 数与日期覆盖按独立工程卡及合入日（北京时间）统计。检索语料使用同一数据文件，其中的论文及证据内提及的其他 PR 不计入专题工程卡。
- 在仓库根目录运行 `npm test` 与 `npm run build`。专题回归用例覆盖入口、数据校验、卡片深链接和索引计数。浏览器中可切换时间线、按编号筛选 PR、刷新卡片、关闭详情后回到问题。
