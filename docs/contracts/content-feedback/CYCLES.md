# 周/双周反馈采集：本地候选

本算子只把审核员已采纳、已归入正文改进类别、原文仍有效的反馈冻结成已有批次。它不替代未审核反馈的合理性判断，不调用模型、不修改审核决定、不发布内容。AI分析、候选生成、独立评测及审批发布仍需后续接通，不能把“批次已冻结”显示成“内容已优化”。

## 复用与调度边界

复用 `FeedbackStore`、`feedback_batches`、质量库现有批次成员、撤销日志、原文解析与事务；不新增业务数据库，不复制全文，不另造批次API。每次最多冻结10批，每批最多50条，可配置1—20批。返回 `more_possible` 时调用方应再次运行，不能宣称完整收集。正常返回 `drained` 只表示本次截止时间内已审核待入批集合为空，不表示整个网站没有未审核反馈。

`first_due` 必须包含时区，作为首个低峰采集时刻；`interval_days` 仅7或14。时刻转为UTC后按固定天数计算，夏令时地区若需固定当地钟点须由后续调度层处理。边界按审核决定时间严格早于截止时刻（`< cutoff`）；恰好截止时才完成审核的材料进入下一周期。首次运行也收集先前未入批的已采纳材料；漏跑后按最近到期时刻收集积压，不静默丢弃旧材料。

新批次ID由计划身份、截止时刻及固定(id, revision, decision)集合确定。源校验在锁外执行，提交时复用SQLite `BEGIN IMMEDIATE`，重新比较待入批集合。并发同批会复用既有批次；人工审核/撤回/冻结改变集合时以409冲突退出，下次重新读取。已有批次成员是持久化消费断点，崩溃后不重复入批，也无需保存不安全的offset。运行回执只输出状态、截止时刻、批次ID，不输出用户私密说明。

没有材料时不创建空批次。原文失效或完整性异常时失败，不将材料误算为已处理。后续使用任何批次仍需调用 `read_batch` 重新核验有效性；周期采集不绕过现有撤销恢复机制。

## 运维入口

由有权管理本机质量库的运维人员显式执行，不作为未授权HTTP接口开放。配置文件保持在仓库外，使用已有真实数据目录、撤销日志位置和封存网页产物路径。

```json
{
  "data_dir": "/absolute/private/data",
  "web_dir": "/absolute/sealed/website",
  "schedule": "weekly-content-feedback",
  "first_due": "2026-12-14T03:00:00+08:00",
  "interval_days": 7,
  "max_batches": 10
}
```

如现有部署使用自定义撤销目录，添加 `revocation_dir` 并指向同一个既有目录，不能为运行方便重置撤销日志。命令拒绝未初始化的数据目录，避免拼写错误生成一个空业务库。

```sh
PYTHONPATH=server/src python -m research_workbench.feedback_cycle --config /absolute/private/feedback-cycle.json
```

本地候选未安装系统计划任务、未对8791验收业务库运行、未改变用户预览。调度器重复调用该单次算子即可按到期边界继续采集；不能把本项目每5分钟的开发自动任务误认为业务采集周期。后续需将运行回执纳入运维调度和改进任务状态，并补充受控的完整材料导出及AI分析。

## 生成端现有能力及后续接入

已核对生成库固定版本 `81ecaf94b49319de671d087f510daa228c5d107e`：

- [contracts/improvement.py](https://github.com/intellistream/auto-research-report/blob/81ecaf94b49319de671d087f510daa228c5d107e/src/sage_vllm_daily/contracts/improvement.py) 已有 `FeedbackBatch`、`ChangeCandidate`、`EvaluationInput/Result`、`PromotionInput/Decision`；提升要求独立holdout和基线/候选版本一致，复用这些契约而非重建一套字段。该模块明确只定义外环契约，不能当作自动评测发布已经实现。
- [assemble_current_guidance.py](https://github.com/intellistream/auto-research-report/blob/81ecaf94b49319de671d087f510daa228c5d107e/deploy/daily-report/assemble_current_guidance.py) 可将核对指导绑定到精确任务ID，保留原客户端、缓存、预算及发布完整性检查。只能接入已审核、证据支持的指导，不能将原始用户反馈拼入system消息自动执行。
- [evaluate_section_feedback.py](https://github.com/intellistream/auto-research-report/blob/81ecaf94b49319de671d087f510daa228c5d107e/scripts/evaluate_section_feedback.py) 已有冻结基线/候选及输入、评分标签隔离、模型请求节流、成本与保持性测量等做法。其固定用例不是通用反馈执行器，需经适配并独立验收后复用。

后续顺序：受权导出批次当前有效原文/反馈材料及哈希 → 有预算的结构化AI合理性/成本评估 → 映射既有ChangeCandidate与生成任务 → 独立holdout → 人工批准 → 受控发布/回滚及本人可见结果回执。未审核反馈的周期收集/AI预判仍需独立接通，不能因当前算子只收已采纳材料而丢失该需求。

## 验证

`server/tests/test_feedback_cycle.py` 覆盖周/双周边界、时区、漏跑、未到期/无材料、审核时间截断、未审核排除、50条有界分批、重启及手工冻结交叉、并发去重、来源失效、校验期间撤回和真实封存资料CLI重试。已有 `test_content_feedback.py` 同时回归人工API及撤销恢复。


## 未审核反馈的周期AI预评估（本地候选）

`feedback_ai_cycle.queue_due/run_due`补齐“无需先人工采纳即可由AI预判”的处理路径。
复用同一个周/双周FeedbackSchedule与质量库，schema4→5新增仅含版本引用的任务队列。
到期采集当前pending/needs_evidence反馈，正负评价均支持；反馈更新时间及最近审核时间须严格早于cutoff。
已accepted/declined的不重新预评估；已采纳生成改进材料继续走现有freeze_cycle_batch。
默认每轮最多入队50条、处理3项，可分别配置1—100和1—20；积压跨轮续接，不按offset跳过。
同一审核人、计划与反馈修订/审核版本唯一，不因每次轮询重复入队。

执行器要求调用者提供稳定审核人身份与每次可重新核验的authorize，不能把定时器当管理员。
BEGIN IMMEDIATE争用执行租约；租约过期只允许恢复处理，不允许绕过SiteBudget重复发送未知请求。
已保存建议后崩溃可恢复且不再付费；模型请求前崩溃可重领；未知费用/结果进入blocked，保留账本。
缺密钥或全站预算不足保留queued并停止本轮；恢复配置后可继续。其他失败不无限重试，也不饿死后续反馈。
反馈编辑/撤回/审核/分类变化把旧任务标为invalidated，删除则级联清理；独立撤销日志重放同样有效。
旧租约持有者不能覆盖新租约或失效状态。回执只输出任务ID/状态/错误码，不包含私密说明或供应商原始错误。

状态queued/running/evaluated/blocked/invalidated仅描述AI建议处理；evaluated不是独立候选评测通过，
不是人工采纳、批准或发布。预评估结果沿用AI.md的suggested与原文核验、恢复接口。
当前执行器已接入默认关闭的服务内调度宿主（配置见下节），审核UI和人工解阻入口仍待完成；
没有在8791实际业务库启用，无自动发布。完整链路仍需生成候选、独立评测与批准发布/回滚。
部署前备份质量库；回退旧源码须配套兼容数据库并保留独立撤销日志。

test_feedback_ai_cycle.py覆盖未审核/边界入队、有界续接、并发单调用、已保存后崩溃恢复、发送前重领、
未知交付账本保护、配置及额度恢复、来源撤销与旧备份重放、删除与执行者隔离。


## 应用内调度宿主（默认关闭）

feedback_scheduler.FeedbackScheduler接入现有FastAPI lifespan与管理员workers health，
启动时创建唯一后台轮询任务，退出先取消并等待，再关闭模型客户端和数据库。
后台身份须显式配置为现有反馈审核人员；复用运行时账本鉴权，并检查只读账号、维护状态及恢复屏障。
权限版本改变会停止该进程的代办操作，需运维核查后重启，不自动接受升级后的授权。
模型发送前与返回前沿用同一实时检查。没有web cookie的后台任务不是匿名管理员。

仓库外私密配置使用以下环境字段（或同名启动JSON键）：

- WORKBENCH_FEEDBACK_CYCLE_ENABLED：默认0，明确设为1才运行。
- WORKBENCH_FEEDBACK_CYCLE_REVIEWER_ID：必须出现在WORKBENCH_FEEDBACK_REVIEWER_IDS，且当前非只读、有可写角色及有效agent状态。
- WORKBENCH_FEEDBACK_CYCLE_FIRST_DUE：带时区的首个到期时间，如2026-12-14T03:00:00+08:00。
- WORKBENCH_FEEDBACK_CYCLE_NAME：稳定计划名，默认feedback-preassessment；不要为每次启动更换。
- WORKBENCH_FEEDBACK_CYCLE_INTERVAL_DAYS：7或14，业务材料截止周期。
- WORKBENCH_FEEDBACK_CYCLE_POLL_SECONDS：30—3600，默认300；只是有界队列续接频率，不是反馈业务周期。
- WORKBENCH_FEEDBACK_CYCLE_MAX_JOBS / COLLECT_LIMIT：每轮处理/入队上限，默认3/50。

沿用回答模型及SiteBudget配置，不加第二套密钥或账本。该宿主只产生待人工审核建议，
不会在低峰期自动发布内容；发布窗口和批准后的生成/评测/发布仍是后续阶段。
管理员GET /api/admin/workers/health新增feedbackAI，展示enabled/running、最近轮询、
成功数、pending_count和quarantined_count（阻塞任务数）；失败和私密供应商错误只显示固定代码。
即使后续空轮询成功，未处理的阻塞任务仍可见。数据库不可读时计数为null，不误报零。
默认禁用，无本机实际计划/凭据改动；本地启用须先确定审核账号、首个周期与预算。


### 私密启动配置

生产式启动入口 `python -m research_workbench.runner --config <private.json>` 对配置键有白名单，
不能只验证 `WorkbenchConfig.from_env`。周期的 ENABLED、REVIEWER_ID、FIRST_DUE、NAME、
INTERVAL_DAYS、POLL_SECONDS、MAX_JOBS、COLLECT_LIMIT 八个字段均使用
`WORKBENCH_FEEDBACK_CYCLE_` 前缀，并已接入该白名单。
先执行同一入口的 `--check` 验证日期、白名单审核人及数值边界；检查模式不建数据库或启动监听。
只有私密配置显式启用才生效，环境中遗留的调度设置不会被 runner 继承。
不支持自动发布配置键，缺省依然关闭；本次修复没有替用户开启业务调度。
