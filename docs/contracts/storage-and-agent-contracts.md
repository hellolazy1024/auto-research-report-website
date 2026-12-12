# Phase 0：分层存储、静态分片与 Personal Agent 接口契约

冻结日期：2026-11-30。与[唯一基线](baseline-and-convergence.md)、
[域名/认证/RBAC/隐私](domain-auth-rbac-privacy.md)共同生效。
MUST/必须、MUST NOT/禁止均为后续验收条件。Archive v3 是现有基线；
StorageBackend、单次读取、条件/Range 请求和静态分片属于 Phase 1，Agent 属于 Phase 2，
本文不声明这些未来能力已经实现，也不授权线上迁移或部署。

## 1. Hot / Warm / Cold：生命周期与访问面

| 层 | 时间/用途 | 读取与删除契约 |
| --- | --- | --- |
| Hot | 经核实的 engine `finishedAt` 起 `[0, 30 * 86400)` UTC 秒 | active owner 通过普通 owner route 读取；active Admin 通过显式审计只读 route 监督；owner 可删除 |
| Warm | 公共静态 shards / read-through cache；不是私人报告的第二个保留窗口 | 公共分片只含已复核公开数据；私人 read-through cache 必须服务端隔离，每次命中先重新授权，不能进入 Pages/CDN 公共缓存 |
| Cold | `now >= finishedAt + 30 * 86400`；未删除归档，可迁移 S3/R2 | owner 内容 GET/HEAD 返回 `410 report_archived`，仍可经独立 archive 目录删除；active Admin 仅显式审计只读读取 |

固定策略为 `ONLINE_REPORT_DAYS = 30` / `report-online-30d-v1`；
`report_days` 兼容配置只允许 30。接收延迟、读取、缓存、re-enable 或维护延迟均不重置 cutoff。
Cold 不等于删除，不因自然过期物理清除；自然清理 study/job 不级联删除 retained catalog。
owner 删除持久化后所有角色立即拒读，先写独立 deletion/revocation 事实再异步 purge；
cache、对象副本、备份或未完成的 offload 不能复活内容。Admin 没有写入/删除他人内容的旁路。
权限与显式管理员路由以[隐私契约](domain-auth-rbac-privacy.md)为准。

## 2. StorageBackend：保留 Archive v3 catalog

Website SQLite 仍是元数据、归属、删除事实及唯一研究账本的权威源。
保留 `wb_research_artifacts` 的 `storage_id`、`storage_key`、`byte_length`、`sha256`、
`content_type`、`artifact_version` 和状态列；禁止将 payload 填回 SQLite BLOB。
现有 `storage_id = local-private-v1`，将来以独立注册的 `s3-private-v1` / `r2-private-v1`
adapter 演进；`storage_key` 是后端内相对 key，不是可供浏览器直连的 URL。

以下为协议签名（Python 伪代码；可采用等价 async 实现，语义不变）：

```python
class StorageBackend(Protocol):
    def stage_write_stream(self, operation_id: str, chunks: Iterable[bytes], *,
                           expected_length: int, expected_sha256: str) -> StagedObject: ...
    def commit_immutable(self, staged: StagedObject, storage_key: str) -> ObjectStat: ...
    def stat(self, storage_key: str) -> ObjectStat: ...
    def open_read_stream(self, storage_key: str, *, offset: int = 0,
                         length: int | None = None) -> ContextManager[BinaryIO]: ...
    def delete_prefix(self, prefix: str, *, operation_id: str) -> DeleteResult: ...
```

- `StagedObject` 为不透明 staging handle，绑定 operation、实测 length/SHA 和 backend；
  `ObjectStat` 至少返回 key、length、已验证 SHA、固定 content type 及不可变 version identity。
  `DeleteResult.complete` 仅在对象与 multipart/staging 残留全部清除后为 true。
  后端不信任浏览器路径，不自行判定 owner；调用者必须先授权并使用 catalog 的 key。
- `stage_write_stream` 以至多 65536-byte chunk、有限缓冲接收，校验完整 length/SHA，
  超额/截断/不符即失败；不持有 SQLite writer。未提交字节永不可读，失败 staging 可由原 operation 清理。
- `commit_immutable` 必须 durable、幂等且禁止覆盖：同 key/同 length/SHA 重试返回原对象；
  同 key 不同字节返回 `storage_conflict`。本地使用 fsync + 原子发布；S3/R2 使用条件创建、
  私有对象及校验后的持久版本身份，不能把 multipart ETag 当 SHA-256。
- 本地 key 保持 `objects/<report_id>/<sha256(report_version UTF8)>/report.<format>`；
  根/目录 0700、文件 0600，禁止 traversal、绝对路径、symlink/hardlink 或外部 URL。
  `stat/open_read_stream` 必须绑定相同不可变对象身份；打开后不得按路径换成另一文件。
- `delete_prefix` 仅接收服务器生成的完整 report UUID 前缀，禁止空/root/wildcard prefix。
  重复删除、对象不存在均幂等成功；局部失败保持原 purge operation pending 并重试，不能提前宣告完成。
- 使用既有 `wb_artifact_operations` 的 publish/purge intent、lease 与共享 artifact lock；
  file lock 在短 catalog transaction 之前。发布后重验 owner/member/parent/delete/execution，
  catalog/job/ledger/delivery commit 后才 ACK；网络/大文件流期间不得持有 SQLite write lock。
  迁移时 copy -> 核验 -> 在锁内重验删除事实并切换 catalog 引用 -> 延迟清理旧副本；
  delete 同时覆盖两侧与 staging，备份记录 backend/key/hash/版本，不能依赖公开 signed URL。

## 3. Single-Disk-Read、ETag/304、Range/206

当前 Archive v3 的 GET 会先校验再发送，选中格式读盘两遍；HEAD 不读 payload。
Phase 1 MUST 消除 GET 的前置全文件扫描：发布/迁移时完整验证并封存 immutable 对象，
请求时校验可信 catalog、对象身份与 fstat/length，仅从同一打开的 handle 顺序读取所选字节一次，
有限缓冲，不加载其它格式。后台 integrity scrub 独立执行，不嵌入每次 GET。
完整 GET 可随流计算 SHA；若发送后发现损坏，终止连接、标记 unavailable 并记录安全错误，
不能伪装成功或重新生成报告。Range 依赖已封存完整对象的 SHA，不为局部请求重读全文件。

每次请求的固定顺序（包括 HEAD、304、206、416）：

1. 校验当前 session、active/role、`authz_version`、最新撤销/删除事实、owner/parent 或显式 Admin 路由。
   owner 在 cutoff 后先返回 410；跨 owner/parent 仍按既有 404，未登录 401；不先泄露 ETag/长度/存在性。
2. 检查 catalog ready、对象安全身份/长度与可用性；只处理选中 format。Admin 读取无论状态均留审计，
   实际 actor/target/format 正确，零正文。发送响应头前再核验并发删除/撤销；持续流收到撤销信号即中止。
3. 设置强 `ETag: "<sha256>"` 与 `Accept-Ranges: bytes`，SHA 来自已验证原始字节，
   不动态压缩/改写 JSON/HTML/PDF。`If-None-Match` 对 GET/HEAD 优先于 Range，
   支持 tag list、弱比较及 `*`；匹配返回无 body 的 `304 Not Modified`，不读取 payload。
   不匹配继续读取；不能仅凭客户端 tag 绕过前两步。
4. GET 支持单个 `Range: bytes=start-end`、`start-`、`-suffix_length`，边界截到文件末尾。
   可满足返回 `206 Partial Content`、`Content-Range: bytes start-end/total` 和精确区段 Content-Length，
   只 seek/read 该区段一次。合法但不可满足（含空文件区段）返回 416、`Content-Range: bytes */total`；
   无效语法/未知 unit/多个 ranges 忽略 Range 返回完整 200，不实现 multipart。
   `If-Range` 仅强 ETag 精确匹配时应用 Range；弱 tag、日期或不匹配均返回完整 200。
   HEAD 忽略 Range，只返回完整 GET 的头/长度，或命中条件的 304，零 payload 读取。

200/206/304/416 都保留私有 `Cache-Control: no-store`、`X-Content-Type-Options: nosniff`、
`Referrer-Policy: no-referrer`、现有 frame/permissions/HSTS 及 HTML CSP sandbox 头；
不能为缓存优化放宽同源或 HTML sandbox。304 不发送 body/Content-Range。
条件请求只减少合法调用的 I/O，不允许共享私有内容缓存。S3/R2 由 Website 同源代理同样语义，
不重定向浏览器到对象存储/Engine。验收包含精确 cutoff、Admin cold、删除/撤销、条件优先级、
范围首尾/空文件、损坏对象及真实磁盘读取字节数/峰值内存证据。

## 4. 公共静态分片：manifest-v2.json

仅对已公开日报/专题索引分片；私人研究、Agent 或凭据永不进入静态 manifest/shard。
根 `manifest-v2.json` 的初始 bootstrap **未压缩 UTF-8 JSON 必须 ≤ 100 KiB（102400 bytes）**，
gzip 传输目标 **≤ 25 KiB**。CI 以真实生成字节检查硬预算，并报告 gzip 大小。

```json
{
  "format": "public-report-manifest-v2",
  "version": 2,
  "generation": "<reviewed-release-id>",
  "currentMonth": "YYYY-MM",
  "shards": {
    "YYYY-MM": {
      "catalog": {"path": "shards/YYYY-MM/catalog.json", "bytes": 1234, "sha256": "<64-lower-hex>"},
      "flowIndex": {"path": "shards/YYYY-MM/flow-index.json", "bytes": 5678, "sha256": "<64-lower-hex>"}
    }
  },
  "quarters": {}
}
```

- 按月交付 `shards/YYYY-MM/catalog.json`、`shards/YYYY-MM/flow-index.json`，
  同 generation、精确 SHA-256/bytes（解压后的原始 UTF-8 字节），日期/版本/PR 身份不变。
  默认只拉 manifest + 当前月所需至多两个 shards，首屏请求数与历史月数无关（O(1)）；
  禁止首屏 Promise.all 全量历史或为了累计统计下载所有 flow-index。
- root 只保留当前季度至多三个月的直接 descriptors；旧季度通过
  `shards/YYYY-Qn/manifest.json` 二级目录分页发现，root 的 `quarters` 仅保留最近四个季度
  descriptors 与一个更早目录的 hash-bound `next`。每个 descriptor 同样为 path/bytes/sha256，
  所有下级 manifest 也受 100 KiB 预算。首页累计统计若需要，使用一个预算内的预聚合公开摘要。
  上述月/季度地址最终必须在同次 root 的哈希链中，不能接受未受校验的动态 URL。
- shards、季度目录与 root 同一发布 generation 原子可见；构建先写 shards，再生成引用它们的 root。
  客户端按 `(generation, path, sha256)` 缓存并在消费前校验实际 bytes/hash；
  限制长度、同源相对 allowlisted 路径，无 traversal/外链。哈希不匹配即拒用并显示安全失败状态。
- 向后兼容迁移：先双写同一数据的 monolithic `catalog.json` / `flow-index.json` 与 v2 shards，
  保持旧 URL、report paths、day/current/version 语义。新客户端优先 v2；仅 manifest 404 时
  回退旧文件，不因校验失败/未知版本而静默回退。至少保留两个成功发布周期并核对新旧投影一致，
  再单独评审旧索引退役。此阶段只冻结契约，不修改现有 public 或前端。

## 5. 重组件升级门槛（anti-over-engineering gates）

下列数字是项目决策阈值，不是厂商容量承诺。先完成 WAL/短事务/索引/有界查询/清理与压测；
无内容指标连续 7 天采样，性能触发须至少出现三个独立 15-minute 高峰窗口，
每个窗口至少 1000 次相关操作。达到门槛才提出迁移 ADR，仍须验证收益、恢复/回滚与删除语义。

| 迁移 | 可量化提案门槛 | 必须保留的性质 |
| --- | --- | --- |
| SQLite -> PostgreSQL | 调优后 writer 等待 p95 ≥ 100 ms 且 busy/locked ≥ 0.5%；或已确认需要 ≥ 2 个跨主机 Website writer | 一份权威 owner/auth/ledger/catalog、原子 reserve/settle、幂等键；表数量/文件大小单独不触发迁移 |
| SQLite/in-process -> Redis/broker | ≥ 2 个执行节点确需跨主机 claim；或 worker 有空闲时调度等待 p95 ≥ 5 s 且队列轮询/claim 占 DB 写事务 ≥ 20% | SQLite/SQL ledger 仍权威；transactional outbox + at-least-once 传输/去重，broker 不能建立第二套扣费账本 |
| POSIX artifact_root -> S3/R2 | 完成应有 purge 后磁盘占用 ≥ 70%，或按近 7 天增长预测 30 天内可用空间 < 20%；或 ≥ 2 台服务节点需共同读取 | 私有 immutable bytes/SHA、同源授权、删除传播/重试、备份恢复；不把 offload 当延长 owner 在线窗口 |
| SQLite FTS5 -> pgvector/Qdrant | 在 ≥ 200 条 owner 隔离标注问题上证明语义检索必要，候选 Recall@10 至少提高 0.10；且（需检索 ≥ 1,000,000 向量，或调优后检索 p95 ≥ 300 ms） | 查询前 owner filter，正文/embedding 均私有；无管理员跨 owner 检索；源删除同步清向量，不以规模替代效果证据 |

未达到门槛继续使用现有轻量实现；Redis、对象存储、Vector DB 都不能成为 Phase 0/1 基础部署依赖。
个人记忆检索基准只使用合成/owner 授权样例，不能将真实私人文本放进运维指标或共享评测集。

## 6. Phase 2：双轨配额与 exactly-once 账务

| 轨道 | 独立限额与账本 | 计费/并发边界 |
| --- | --- | --- |
| Track 1：Deep Research | 既有 generation daily count + owner active limit + `global_active_limit=10` | 保留当前北京时间 acceptance-day、固定 execution ID/confirmation、一次 reserve/settle/refund；logout 保留 accepted jobs |
| Track 2：Personal Agent | 独立 `agent_usage_ledger`（逻辑名）：每日 turns、每日 token/cost budget、并发 active SSE streams、每分钟 burst | Agent 日界固定 UTC，token/cost 任一耗尽即拒绝；所有阈值为服务端明确配置，Admin 自用也受限 |

Track 1 新创建的 execution request 按 `787afd43` 预留 5 分钟时钟偏差余量。

两个轨道的 quota key、reservation、统计和重置独立；Agent turn 不消耗研究次数，
Agent 工具若要触发付费研究，必须单独取得 owner 的明确确认并通过 Track 1 幂等提交/准入/限额。
禁止用后台工具或 Agent 重连绕过研究额度。

- `(owner_user_id, idempotency_key)` 唯一；同 key/同请求返回原 turn，改内容返回 409。
  一个短事务核验当前角色/epoch，reserve 一次 turn 与最大 token/cost 预算并写持久 intent，
  成功后才访问模型/工具。并发 reserve 不得超额；金额采用整数最小计费单位、明确 currency/model identity。
- 状态为 `reserved -> running -> settled`；开始前可 `reserved -> released`。
  provider/工具请求绑定稳定 turn/call ID；不确定是否发送/执行时保持 reservation 并对账，禁止另起付费请求。
  usage 按唯一 provider usage/call identity 去重；最终以同一事务 exactly-once settle 实际用量、
  释放未用预算与执行槽。模型已启动的取消/失败计一个 turn；已证实未启动才释放 turn 计数。
- active SSE stream 另用有租约的连接槽；同 turn 最多一个内容流，重连原子接管并关闭旧连接，
  不重扣 turn/token 预算，也不得临时突破 owner stream cap。每次 connect/reconnect 都计入滑动 60s
  burst limit；重放本身不产生模型调用。执行槽与连接槽分开，断线不能提前释放尚在执行的资源/费用。
- 账本仅存 owner/turn/call IDs、额度/用量、模型/币种、状态、时间和固定错误码，
  **零 prompt、response、工具参数/结果、scratchpad、memory body**。
  `agent_sessions` / `agent_messages` / `agent_memories` 是独立 owner-only 内容存储，
  新表/授权字段需显式迁移，不修改 Archive v3 的既有含义。

## 7. Personal Agent SSE：端点、事件、取消与恢复

所有路径均在固定工作台同源域名；Named Tunnel 只连接 Website，浏览器永不连接 Engine。

| 方法/路径 | 行为 |
| --- | --- |
| `POST /api/agent/sessions/{session_id}/turns` | owner + CSRF + Idempotency-Key；reserve 后返回 201 `{turnId, eventsUrl}`，幂等重试返回原 turn；eventsUrl 仅同源相对路径 |
| `GET /api/agent/turns/{turn_id}/events` | 使用 fetch streaming 携带 Cookie、`X-CSRF-Token`、Origin 和可选 `Last-Event-ID`；重连只订阅原 turn，不再执行 |
| `POST /api/agent/turns/{turn_id}/cancel` | owner + CSRF；durable cancel 后 202 pending，已 terminal 返回 200；幂等，不隐含删除内容 |

connect/reconnect 必须先验证 session、allowlist、active/role、CSRF、Origin、当前 `authz_version`、
turn/session owner 和 stream/burst quota；不能把 token 放 query，原生 EventSource 不携带所需自定义头，
故使用 fetch。每个内容事件、工具副作用及 memory commit 前重验授权；无内容时至多 15s 复核。
撤销/disable/logout 立即停止该会话的 Agent 流并发出取消信号；研究 logout 仍遵循 Track 1 规则。

响应头固定 `Content-Type: text/event-stream; charset=utf-8`、
`Cache-Control: no-store, no-transform`、`X-Accel-Buffering: no`，保留同源安全头，
禁止代理缓存/压缩缓冲。至少每 15s flush 一条 `: ping\n\n` 穿过 Cloudflare Tunnel；
心跳不是业务事件，不分配 id/seq，不增加使用量。

```text
id: <turn_uuid>:12
event: message.delta
data: {"v":1,"turnId":"<turn_uuid>","seq":12,"at":"<UTC ISO8601 Z>","payload":{"messageId":"<uuid>","text":"..."}}

```

`seq` 为同一 turn 从 1 起严格递增的持久整数，id 为 `turnId:seq`；重放保留原 id/seq。
每帧 UTF-8 JSON 单行、大小 ≤ 64 KiB；大 delta 拆帧。客户端以 id 去重，不能把传输重放当 exactly-once 执行。

| event | 最小 payload 与约束 |
| --- | --- |
| `turn.started` | sessionId、messageId、reservationId、requestedSkill；首事件，一次逻辑开始 |
| `thinking.delta` | 固定 allowlisted phase/status 的简短进度；禁止原始 chain-of-thought、隐藏推理或系统提示词 |
| `tool.called` | callId、allowlisted tool 名、safe status；不发送 secret/内部 URL，不能自动批准付费副作用 |
| `tool.result` | callId、status、owner 可见的有限摘要或受授权 resourceId；不透传原始异常/credential |
| `message.delta` | messageId、追加 text；按 seq 顺序组装 |
| `citation.attached` | messageId、citationId、合法 HTTP(S) 公开链接或 owner-only resourceId；引用不提升权限 |
| `memory.proposed` | proposalId、owner 可见的有限内容/作用域；默认只提议，不自动提交长期记忆 |
| `memory.updated` | memoryId、version、operation；仅 owner 明确确认并在事务中重验 epoch/owner 后发出 |
| `usage.recorded` | usageId、token/cost 数值、currency、provisional/settled；唯一 usageId 去重，非正文 |
| `turn.completed` | status=`completed/cancelled/failed`、settlementState=`pending/settled`；唯一终事件，之后不再发送业务事件 |
| `error` | code、固定安全 message、retryable、traceId；不发送 prompt、堆栈、工具原始响应或 secret |

固定 error taxonomy：`invalid_request`、`unauthenticated`、`forbidden`、`authz_stale`、
`not_found`、`quota_exceeded`、`rate_limited`、`stream_conflict`、`stream_resume_unavailable`、
`cancelled`、`provider_unavailable`、`tool_failed`、`internal_error`。
错误消息用服务端固定映射，不拼接异常文本。跨 owner 固定 404/not_found；
响应头前 HTTP 映射：400 `invalid_request`；401 `unauthenticated/authz_stale`；403 `forbidden`；
404 `not_found`；409 `stream_conflict/stream_resume_unavailable`；429 `quota_exceeded/rate_limited`；
502 `provider_unavailable/tool_failed`；500 `internal_error`。`cancelled` 仅为流内事件。
开始流后用 error 再 turn.completed；
授权已失效则直接关闭，不再向失效主体发送内容事件。安全 traceId 只关联无内容运维元数据。

Last-Event-ID 必须属于当前 owner/turn 且 seq 不超前；有界重放最多保留最近 10 分钟/1000 事件，
任一上限先到即裁剪。有效游标重放后继续 live，已经 terminal 可重放到终事件再关闭；
过旧/超前游标返回 409 `stream_resume_unavailable`，不能自动新建 turn。
内容历史/重放存储同样 owner-only，不能放入公共缓存、账本或管理员调试接口。

显式 cancel 立即持久化取消并中止模型/工具 I/O；断线立即停止新副作用，原执行至多保留 15s
供同 turn 重连，期间用量仍受预留上限约束。15s 内未成功重连则 durable cancel 并 abort；
重连与取消通过同一状态转换串行裁决，不能恢复已取消 turn 或重新发起模型调用。
实际已发生 token/cost 必须结算，未知 provider 结果保留 reservation 待对账；
cancel 不等于退款，重复 abort/callback 只结算一次。资源清理在 finally/租约恢复路径执行，
不能依赖客户端收到终事件。memory 提议与未提交草稿不能因 abort 自动持久化为长期记忆。

### 已发送消息的技能标识

创建 turn、读取/取消 turn、会话详情的 `turns[]`、用户 `messages[]` 及新发出的
`turn.started` 均提供 `requestedSkill`。它只从 owner 私有请求记录的显式 `tool` 投影，
允许 `kb_decision_search`、`report_section_reader`、`note_lookup`、`public_daily_search`、
`research_query`、`decompose_report`、`compare_reports`；普通消息、旧记录缺失或非法值为 `null`。
不从消息文字、执行时自动检索的工具、当前输入区选项或未校验参数推断技能。

技能随请求记录保留于 prepared/running/completed/failed/cancelled 及连接超时状态，
不依赖重放窗口。旧消息超出 `turns[]` 当前分页时，仍可从消息 DTO 恢复白名单技能；
冷归档采用相同投影，来源脱敏后不恢复被擦除的元数据。
前端只展示固定中文名，历史标签不随新草稿变化；安全重试继续复用经重验的 `retryInput`，
重新编辑保留原技能并要求用户重新选择失效引用。不增加账本内容、修改鉴权或扩大工具权限。

严格遵守[Personal Agent 隐私红线](domain-auth-rbac-privacy.md)：
Admin 仅可看 quota、stream 数及 rate/error 聚合，不能读 chat/scratchpad/memory、引用附件或事件重放。
验收必须涵盖两位 owner + Admin、epoch 撤销/重连、并发 reserve、重复 usage/cancel、
provider 超时/进程重启、Tunnel 心跳与断线，以及账本/审计/指标中零私人正文。
