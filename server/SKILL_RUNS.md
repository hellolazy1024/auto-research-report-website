# 分阶段科研 Skill 运行底座

`paper_reading`、`problem_definition`、`method_design`、`review_diagnosis`
使用 `workflow_specs.py` 的原创工程阶段定义。`deep_research` 保持合同枚举兼容，
继续使用既有深研确认链，不进入这四个本地工作流。

## 执行器接入

站内 v4 Agent 启用且 `config.answer_llm.configured` 时，`create_app()` 自动装配
`NatureSkillExecutor`。它与普通问答共用 `WORKBENCH_ANSWER_LLM_*` 配置及
`OPENCODE_GO_API_KEY` 凭据回落源，使用既有 OpenCode Go SSE 客户端，保持同一模型、
网关、代理与 ZDR 策略；不切换模型、不重试模型 HTTP，也不引入引擎 SDK。
仅允许现有客户端审核的 ZDR 模型/网关组合，即使操作员为其他用途关闭 strict_zdr，
科研执行器也不会向未审核组合发送材料。普通问答行为保持不变。

仍可通过 `create_app(agent_skill_stage_executor=adapter)` 注入可信的异步执行器；
显式传 `False` 关闭自动装配。离线未配置凭据或显式关闭时仍返回
`503 stage_executor_unavailable`。
适配器接收 `StageInput`，返回非空且符合当前阶段种类、长度预算的 `StageResult`。
阶段键为 `(runId, workflowVersion, stage.stageKey, attempt)`；适配器不能自行重试收费请求。
未配置适配器时，创建和恢复接口返回 `503 stage_executor_unavailable`，不会创建积压任务。
存储测试可显式使用路由构造参数 `defer_execution=True`，用于测试排队与单独调度。

每个 Nature 阶段尝试以 run/version/stage/attempt 的摘要为身份，在既有 Track 2
成员账本与全站预算中预留完整请求字节估算、输出 token 和保守费用上限。
控制面只保存摘要、模型身份和用量标量，不复制查询、材料或模型正文，也不向聊天写入虚构消息。
每日次数按阶段尝试计；失败但已计费的阶段仍计入实际用量。发送前重新验证租约、取消、
会话授权、来源版本/冷热权限与额度，不能用一次创建时的额度检查代替模型发送门禁。

`NatureSkillExecutor` 在真正的客户端 `before_send` 中将财务意图及阶段标为
`unknown_pending`。发送后中断、无权威 token/list_cost 或进程崩溃时保留待核销状态，
显式恢复返回 `409 billing_reconciliation_required`，不伪造零费用。
仅 transport 明确未发送或自身发送门禁尚未返回时可以释放零费用预留；发送前超时可
恢复剩余阶段。HTTP 已关闭的未知请求只释放并发槽，成员/全站财务预留继续保留。
收到权威回执后先结算费用，再验证输出；空正文、超长正文、缺少阶段结构、空话或
引用未注入的材料定位均失败，不会因产物失败隐藏已知费用。取消/撤权后的晚到费用
仍可结算，不能借结算路径写入产物或恢复旧租约。

新增验收使用真实客户端协议解析与确定性 `httpx.MockTransport` 响应，
`model_calls = 0`，没有真实付费模型验收。
费用核销需可信服务处理；本提交没有面向客户端的账本修改或核销接口。

## 运行与恢复

所有 SQLite 操作均为线程内同步事务，由异步 API/runner 通过 `asyncio.to_thread`
调用。控制库先加锁，再进入 owner 私库；连接不跨 `await`。
租约使用随机 token、递增 epoch 和有效期限。每个写事务先做带 token/epoch 的
条件更新取得 fencing 资格，锁持续到阶段账本、产物、依赖和事件全部提交。
产物和尝试账本的新增也使用带 token/epoch 条件的 `INSERT ... SELECT`。
取消、隐私删除会立即使旧租约失效，晚到结果不能覆盖新状态。

阶段超时保留已完成阶段，返回 `partial + completedStages + nextStage`。
恢复必须显式提供 `expectedRevision` 和新的 `requestKey`，并重新检查权限、来源和额度。
只运行剩余阶段，每个阶段最多 `1 + maxBoundedLoops` 次尝试；到达上限后失败。
进程重启不自动重发任务；运行中租约过期后由用户显式恢复。
默认每阶段执行时限 60 秒，服务端可覆盖；必须低于配置的请求预算并留下至少 5 秒落盘余量。
心跳续租只更新活动时间，不改 phase。

## 材料、隐私与事件

每次读取都重验认证会话、项目 owner、材料 digest、固定版本、来源权限及依赖。
本地执行器只读取已选择且实际存在的 `locationId`，消费回执记录读取正文的 digest。
Nature 阶段只在发送门禁确认本次实际注入后记 `consumed`；digest 对应实际发送的
UTF-8 摘录，不冒充完整原文 digest。单条摘录最多 12,000 字节，全部摘录最多
36,000 字节，前序已落盘产物正文最多 24,000 字节，问题最多 4,000 字节，
另受共享客户端完整请求字节数与上下文窗口限制。截断标志随上下文传给模型。
前序产物必须属于本 run、当前仍可读，不能被当作独立证据；未选中段落不会自动注入。
只有元数据而没有本地正文位置的材料记为 `excluded`，不会声称读过全文。
既有远端深研私有材料仍为 `not_sent / engine_materials_unsupported`。
精读产物始终显式标明“视觉未核查”。

`nature_skill_prompts.py` 将 Item 109 原创科研规范映射到现有 v1 的全部 10 个阶段：
精读保留背景、问题、因果链、实验对照与 PPT 大纲；定义问题使用现实边界线、限制墙和
六字段路线卡，允许“近邻已解决，建议撤回”；方法设计使用同预算强基线和最小先否证
计划；审稿逐条盘点主张/证据并形成意见与回应建议。只输出 Markdown 大纲，不生成
`.pptx`，不执行实验，不捏造提升数字、原图数据或未指定会议的分数。
结构和定位校验不能替代科研人员对论证有效性与证据支持程度的审阅。

产物按 `source_excerpt` 保存，沿用来源期限，每次读取同时检查源与上游来源期限。
当前无法证明段落边界，因此来源到期、撤权、删除时清空整份衍生正文、checkpoint
及事件缓存，保留无敏感正文的删除收据和 `source.revoked` 事件。
既有来源撤销、项目删除、会话删除、授权 epoch 更新及恢复日志重放均接入清理钩子。

SSE 每次投递只读取已经提交的事件表，不保留正文内存广播缓存。持久事件窗口默认
900 秒、512 条；seq 在窗口清理和隐私删除后继续递增。
`Last-Event-ID` 可续读；窗口不足返回 `snapshot_required` 和快照地址，
不改变 `sourceRedacted`。每次连接及投递前重新鉴权，失效连接关闭，重连返回 401。
