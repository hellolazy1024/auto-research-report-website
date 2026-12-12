# 网站审核批次向生成库交接

本地候选，仅导出当前仍有效的已审核材料，不创建生成策略、调用模型或发布内容。
复用生成库固定版本
[`461d5de` 的 improvement 契约](https://github.com/intellistream/auto-research-report/blob/461d5de22cb165a2fbae4c67340d89ee08af3d2e/src/sage_vllm_daily/contracts/improvement.py)
中的 `FeedbackBatch` / `ArtifactRef`。生成库 `workflow/improvement.py` 只是兼容导出，不能当作已存在的自动生成/部署执行器。

## 读取接口

`GET /api/feedback/v1/review/batches/{uuid}/handoff?baselineVersion=<40位小写Git提交>`

沿用当前审核人鉴权。客户端必须明确填写所准备评估的生成库基线，不能使用会移动的 main。
该值仅是声明；返回 `baselineBinding=declared_only`，并未证明它等于实际运行的生成版本。
真正生成/评测时还需对接部署清单校验基线，发布时再校验当前版本。

包格式为 `website-feedback-handoff-v1`：

- `websiteBatchId`：已有网站冻结批次，不重新建立批次数据库。
- `generatorContractCommit`：本适配器核对过的契约版本，和待评估的基线版本分别表达。
- `status=reviewed_material`、`requiresRevalidation=true`：仅供进一步核验的材料。
- `feedbackBatch`：生成库可校验的 `baseline_version`、`traces`、`reviewed_cases`。
  traces 保持空数组，因为网站没有真实生成算子轨迹，不伪造轨迹。
- `artifacts`：每项包含同一 `artifact_id/path/sha256` 及 `content`。
  content 是规范 JSON 文本加末尾 LF，使用 UTF-8 编码后逐字节计算 SHA-256。
  path 固定为 `cases/<sha256>.json`，相对接收方指定的隔离目录，不接受反馈提供的路径。
- `materialSha256`：全批按反馈 ID 排序后的内容身份，供后续重新读取时比对。

每条材料包含固定原文和定位信息、反馈说明、评价/原因、人工公开审核结论、分类、
反馈修订和审核版本；不导出 owner、审核人身份或内部审核备注。
`evidenceStatus=reviewed_observation`：人工采纳或正向反馈并不能自动证明事实真伪，
仍需来源证据和独立评测。反馈、原文和审核说明都是数据，不能直接追加到生成 system 指令。

## 失效、规模和状态边界

仅导出完整有效的冻结批次（1–50条、最多2MB）。原文缺失/改变、撤回/删除、
修订/审核变化导致成员减少时整批拒绝，不能静默缩小材料后继续生成。
读取前后重新检查权限、固定来源及版本；最终再次核验冻结集合。
不向文件系统写入、不发送到外部、不创建结果数据库。

导出的副本不能被远程撤销。接收方必须在生成、评测和发布前重新调用此接口，
比对批次及 `materialSha256`；拒绝已失效材料，不能把一次下载当作永久授权。
当前未实现接收方的强制门禁，因此该包不能直接进入生产发布。

下一步复用生成侧 `ChangeCandidate`、`EvaluationInput/Result`、`PromotionInput/Decision`。
候选必须绑定实际基线与变更文件，评测必须有独立 holdout，发布另需人工批准和回滚回执。
已有 `assemble_current_guidance.py` 是精确任务指导适配器，继续使用原客户端/缓存/预算；
只有审核后的候选可以接入，不能把反馈原话直接用作指导。

网站回归：`python -m pytest -c server/pyproject.toml server/tests/test_feedback_handoff.py`。
另外已用固定上游模型定义进行隔离字段兼容验证；这不等于运行了真实生成引擎。
