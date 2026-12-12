# 本地交付补齐说明

本轮按负责人要求取消五分钟开发自动任务；独立质量评测不属于本轮交付范围。必要的构建、权限和功能回归仍执行。

## 笔记数量限制

每位用户最多 1000 条未删除笔记。限制位于现有个人库 `upsert_highlight_note` 写事务内，浏览器保存、HMAC 批量导入及拉取同步共用；更新、重复请求和删除不会额外占名额。超限返回 `note_limit_reached`，HTTP 409。批量导入逐项回执；拉取同步整页回滚并保留游标，释放名额后可重试。旧超额账号保留全部数据，可读、可编辑、可删除。

Notes 列表新增可选 `quota: {used,limit,remaining}`，计数是全账号而非当前文章。笔记面板显示配额及满额提示。已存在的个人数据不迁移、不删减。

## 小马 AI

“完整工作台”使用统一合法路由，携带当前会话/项目参数。历史会话从已有 `citation.attached` 事件和运行请求元数据恢复来源卡片与选文引用；恢复时检查来源、权限、删除及撤回。来源卡片的保存期不再受短期 SSE 重连窗口影响，仍服从既有源删除和冷归档处理。

## 反馈策略草案

审核页的“周期 AI 预评估”中，打开有模型建议的任务，选择“编辑生成策略草案”。可修改目标与指导，填写生成任务 ID 和生成库 commit，然后保存、批准、导出。再次修改会回到待批准；版本冲突返回 409；其他审核人不可操作本人任务。反馈变化、撤回或原文失效后不能继续使用旧草案。

- GET/PUT `/api/feedback/v1/review/ai-jobs/{job}/improvement`
- POST `/api/feedback/v1/review/ai-jobs/{job}/improvement/approve`
- GET `/api/feedback/v1/review/ai-jobs/{job}/improvement/export`

质量库 schema 5 → 6 增加 `feedback_improvements`，外键绑定原 AI 回执并级联删除，不另建数据库。部署前备份质量库及配置；源码回退需要匹配的库备份，独立撤销日志必须保留最新版本。

导出是与生成库 `ChangeCandidate` 兼容的 prompt 策略候选，包含内容哈希、来源与基线。`approved_not_published` 只表示审核批准，`evaluationStatus=not_run` 如实表示未评测，不能据此声称已生成新日报或已发布。

## 生成库接入

`scripts/prepare_feedback_guidance.py` 读取仓库外私密 Cookie 文件，向网站重新取得已批准材料，核对本地生成库真实 HEAD、干净状态及指导哈希，转换为生成库已有 `deploy/daily-report/assemble_current_guidance.py` 的 seed。核对实际 release-receipt.json 的 base_commit 与逐文件 SHA-256，保留原 seed 中同一发布目录的 entrypoint 和 generator/src，不将其替换成源码 checkout。保留既有客户端、缓存及预算机制；重复 task 指导拒绝静默覆盖。不会执行代码生成或发布。

```sh
python scripts/prepare_feedback_guidance.py \
  --site http://127.0.0.1:8791 --job JOB_UUID \
  --cookie-file /private/reviewer.cookie \
  --generator-checkout /path/to/auto-research-report \
  --seed /private/original-seed.json --output /private/approved-seed.json
```

使用之前必须准备真实生成器环境、原 seed 和权限。Cookie 不放进仓库。网站连接大模型不代表日报生成引擎已经配置。生成、发布和回滚的运行环境未接通时，不能把候选导出冒充自动优化闭环已完成。本轮不绕过生成库现有 PromotionInput 的独立评测要求、不伪造评测回执。

摘要的 `summary_context` 同时用于 `daily-summary:bound` 和 `daily-summary:bound:reselect`。审核人须填写 `daily-summary:bound-pair` 以明确批准两个阶段。以其中一个阶段为目标的旧批准须重新核对范围后编辑和批准，才能导出。含 `overview_checkpoint` 的 seed 会复用已有摘要，准备阶段会拒绝加入新的摘要指导。其他任务继续按原任务 ID 写入 `request_guidance`。

周/双周业务调度已有独立配置，和已取消的 Codex 开发定时任务不同；生产部署保持显式配置和人工批准边界。


## 本轮运行检查（2026-12-08）

本地真实 Go 模型已完成本人笔记、本人反馈、公开资料检索回答；修复 GLM 普通回答未限制推理强度导致输出额度用尽、空回答仍被标记成功的问题。普通回答与结构化反馈调用均使用 low 推理；空回答返回失败并保留实际用量，不重复收费请求或伪造答案。历史公开来源可恢复。

本地站点已接通网站自带的独立 research_execution 服务，复用固定 producer 0fdf0d94 的 Worker 和网站预算；实际公开资料查询生成 JSON/HTML/PDF 成功，审核结果 needs_review 如实保留。该研究查询引擎与每日定时生成/发布管线是不同组件，不能将研究报告下载成功视作日报自动发布闭环完成。

反馈模型建议、策略草案保存/审批/导出已通过真实 HTTP 联调。实际日报发布 release、运行 seed 和发布/回滚环境仍需由部署方接入；本轮没有部署新的日报、取消原生成器门禁或声称独立评测通过。私密账号、模型密钥、测试记录和本机配置均不进入源码。
