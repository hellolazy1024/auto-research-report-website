# Phase 0 Contract Addendum：v5.0 Research Personal Agent

冻结日期：2026-12-01。状态：Owner 已批准的架构决策与 Phase 2A 存储交付契约。

本补充与 [Baseline & Convergence](baseline-and-convergence.md)、
[域名、认证、RBAC 与隐私](domain-auth-rbac-privacy.md)、
[Storage & Agent](storage-and-agent-contracts.md)、
[统一认证与本地注册](unified-auth-local-register.md)共同生效。
以下明确修订项优先；其余域名、准入、隐私、Archive v3 和 Engine 边界保持原契约。
MUST/必须与 MUST NOT/禁止均为验收条件。本交付提供离线迁移和存储原语，
不代表 HTTP、模型适配器、UI、调度器已经接入；不授权部署、线上迁移或更改生产服务。

## 1. Owner Decision 1：DecisionRAG Engine & ZDR

主 DecisionRAG Engine 冻结为 OpenCode Go `jev-1.14`，canonical ID
`typesafe/jev-1.14.0`，端点
`POST https://opencode.ai/inference/go/systemone/v1/systemone`。
每次召回必须同时执行 owner 隔离的本地 SQLite FTS5（always-on parallel recall）；
远端失败时本地召回继续提供 fallback。远端不是本地索引的唯一入口。

Strict ZDR guardrail：每次发送前核验模型配置、provider、canonical ID、ZDR 属性与
owner 授权。禁止因超时、限流或配额耗尽而静默回退到非 ZDR 的
`gpt-6-luna-decision`。使用非 ZDR 需要独立、明确、可撤回且带版本的 owner 授权；
缺失或未知隐私属性时 fail closed，不发送私人内容。模型降级不能改变内容归属或保留期。

费用按 list-price usage accounting 记录，不能把套餐价、赠送额度或折扣当作零成本。
每次调用保存 provider、model_id、canonical_id、usage_identity、price_version、
input/output/cached tokens 和整数 cost_nusd；禁止保存 prompt/response 或原始 usage JSON。

## 2. Owner Decision 2：Auto-Indexing ≠ Long-Term Memory

Sessions、reports、notes 自动建立可检索 L0–L3 tree 与 FTS5 index；这是原始对象的
owner-only 派生索引，不是将内容自动写入长期个人记忆的同意。
L0 路由、L1 concise summary、L2 内容单元、L3 细节均必须保留来源与 retention_class。
源对象的删除、截止日期、授权变化同步约束所有层级，不允许以索引副本延长访问。

`agent_memories` 的旧兼容提议接口默认 `confirm_first`：`memory.proposed` → owner 明确确认 →
原子提交 → `memory.updated`。proposed body 不进入 KB/FTS5；取消 turn 不自动确认。
用户可 opt-in `auto_commit_with_undo`；会话必须快照非空 `consent_version`，
每次自动提交核验当前模式与同意版本，记录该版本并提供原子 one-click undo。
撤回同意后新提交恢复 confirm_first；任何后台任务都不能自行开启该模式。

**明确修订 Storage & Agent §7 的 `memory.updated` 条件**：该事件仅在
（a）owner 本次明确确认，或（b）owner 已主动选择且仍有效的
`auto_commit_with_undo` + versioned consent 条件下，重验当前 owner/epoch 后，
于 memory/KB nodes/FTS5/来源引用的同一事务提交成功后发出。
Undo 原子清空 body，设 retracted/deleted_at，增加 version，清除全部关联节点、
FTS postings 与来源引用，并增加 kb_generation/change_seq。不可只隐藏 UI。
`turn.completed` 后仍禁止任何业务 SSE；之后的记忆操作属于新的授权请求。

## 3. Owner Decision 3：30-Day Report Retention Exception

原始报告的在线窗口仍为经核验 finishedAt 起 `30 * 86400` UTC 秒。
`now >= user_readable_until` 时 owner GET/HEAD（含条件请求）仍返回
`410 report_archived`。Admin 只允许既有明确、逐次审计的 read-only research routes；
普通 owner route 无 Admin override，Admin 也没有私人 Agent/notes 访问入口。

对过期报告派生 KB，允许保留且仅保留：

| retention_class | 到期处理 |
| --- | --- |
| `source_excerpt` | 删除全部正文与可重建正文的 FTS5 postings；包括 highlights、逐字摘录及带报告来源的 memory |
| `user_summary` | 只保留经过内容约束的简洁研究摘要，最多 `MAX_RETAINED_SUMMARY_CHARS = 1200` 字符；禁止用多节点分片伪装原文 |
| `user_note` | 保留用户自行撰写的 note_markdown；不得把报告摘录错误标为用户笔记 |
| `metadata` | 只保留 source identifier；不允许正文、HTML、附件或原文编码副本 |

source 转为 `summary_only`；每次检索先检查 cutoff、source state 和 tombstones，
不依赖 sweeper 的及时性。存活结果标 `source_archived=true`，不得提供原文下载。
Cleaner 从保留的摘要/用户笔记/有界 title 重建 search_text，清空 highlight_text，
取消 pending/running upsert ingest，增加 generation/change_seq。
禁止通过 Agent 回答、notes、SSE replay、export、notepad、工具结果或 cold lazy-load
绕过 cutoff。来源标注是强制数据流契约；派生文本必须携带全部 source IDs。

主动 owner 删除与自然到期不同：立即对所有角色拒读，永久 tombstone，
级联清理全部摘要/笔记/元数据节点、记忆正文、FTS、消息/事件/工具结果、notepad、
待摄取任务及 cold archives。不得把 deleted 降级为 summary_only；晚到 ingest 不得复活。

## 4. Owner Decision 4：Highlight Notes Integration

三种认证面严格分离：

| 调用者 | 冻结认证与接口 |
| --- | --- |
| 同源 Workbench UI | Session Cookie + CSRF + Origin；owner 由服务端会话推导 |
| S2S | HMAC-SHA256 Batch Push：`POST /api/integrations/notes/v1/events:batch`；签名覆盖规范化方法、路径、原始 body digest、timestamp、nonce 和 Idempotency-Key；时间偏差 ±300s，Nonce 单次消费 |
| 浏览器扩展/用户工具 | scoped User PAT：`wb_pat_<prefix>_<secret>`；只允许 `notes:read`/`notes:write`，绑定 owner_user_id + authz_version，Viewer 禁止通过 notes:write 创建/更新 |

Control plane 仅存 secret_ref，不存集成密钥；PAT secret 只在签发响应出现一次，
每个 token 生成独立 16-byte 随机 salt；落库格式为
`hmac-sha256-v1$<salt.hex()>$<HMAC-SHA256(salt, secret UTF-8).hexdigest()>`。
验证必须解析版本与 salt 并使用 `hmac.compare_digest`；拒绝无 salt、未知版本或格式错误的 hash。
撤销、停用、过期、epoch 变化
立即拒绝；PAT 不授予 Agent、研究执行、管理员或跨 owner 权限。
Nonce 原子插入、按 expires_at 清理；网络重试使用新 nonce 和原 Idempotency-Key。
receipt 同 key/同 body 返回原结果，改 body 返回 409，只存固定结果码。

Pull Sync：`GET /notes/export?since_cursor=...`，owner-scoped、单调 change_seq cursor，
包含 version 与 tombstones，不能漏掉删除或返回已过期 highlights。
身份映射只接受 `workbench_user_id`（UUID）、numeric `github_id`，或经验证的
`external_binding`。禁止用可变 username/login/email 自动匹配或授权。
每个 integration 的 external_user_id 与 owner_user_id 均唯一。

Notes `visibility` 必为 private；highlight 或 note 至少一项非空。
`version >= 1` 乐观并发：较旧 ignored_stale；同版本同内容 duplicate；
同版本不同内容 version_conflict；delete 必须增加 version。
未知 note 的 delete 也必须留 tombstone，阻止晚到 upsert。被永久删除的 note ID
不能用于恢复；新笔记须新身份。过期报告禁止重导入非空 highlight_text，
允许继续写 user-authored note_markdown；主动删除报告禁止任何派生笔记重建。

## 5. Phase 0 §7.1 九项补充条款

### 5.1 精确表集合与独立版本命名空间

Legacy website baseline 为 **20 表**，pre-local-auth compatibility 为减去
`wb_auth_local_credentials` 的 **19 表**。PR #111 workspace baseline 为
`EXPECTED_WEBSITE_TABLES` **24 表**，pre-local-auth variant 为 **23 表**。
Control-Plane v4 的当前精确集合为 **36 表**。

| 独立版本 | 权威标记 | v4 迁移后 |
| --- | --- | --- |
| Research / Archive | `wb_research_meta.version` / `ARCHIVE_SCHEMA_VERSION` | 唯一行 3 |
| Auth | `wb_auth_schema.version` / `AUTH_SCHEMA_VERSION` | 唯一行 3；支持真实 v1/v2/v3 升级 |
| Workspace | `wb_workspace_meta.version` | 唯一行 1 |
| Workbench | `wb_runtime_meta(key='workbench_schema_version').value` | 字符串 `"4"` |
| Private KB | `agent_kb_meta.schema_version` | 每个 owner 独立为 1 |
| SQLite database-wide | `PRAGMA user_version` | 保留原值，禁止改写 |

36 个 Control-Plane 表按职责分组如下：

| 分组 | 精确表名 |
| --- | --- |
| Runtime（1） | `wb_runtime_meta` |
| Auth（8） | `wb_auth_schema`, `wb_auth_members`, `wb_auth_sessions`, `wb_auth_oauth`, `wb_auth_invitations`, `wb_auth_notices`, `wb_auth_audit`, `wb_auth_local_credentials` |
| Research（8） | `wb_research_meta`, `wb_research_studies`, `wb_research_jobs`, `wb_research_keys`, `wb_research_usage`, `wb_research_tombstones`, `wb_research_audit`, `wb_research_deliveries` |
| Catalog（3） | `wb_research_reports`, `wb_research_artifacts`, `wb_artifact_operations` |
| Workspace（4） | `wb_workspace_meta`, `wb_research_independent_roots`, `wb_research_conversations`, `wb_research_conversation_jobs` |
| Agent / integration（12） | `wb_agent_meta`, `wb_project_settings`, `wb_agent_usage_ledger`, `wb_agent_calls`, `wb_agent_stream_leases`, `wb_agent_stream_attempts`, `wb_agent_outbox`, `wb_external_integrations`, `wb_integration_bindings`, `wb_notes_tokens`, `wb_integration_nonces`, `wb_integration_receipts` |

每个 owner 的 Private KB 当前为 **27 个业务表 + 1 个 FTS5 虚拟表 + 4 个 FTS5 shadow 表**，
共 32 个 SQLite table entries；不计入 36 个 Control-Plane 表。历史基线为 19 个业务表
（原 15 个加静默记忆 v2 的 4 个辅助表）；#174 本地文献增加 8 个独立表：

```text
agent_kb_meta
agent_sessions
agent_turns
agent_messages
agent_turn_events
agent_tool_calls
agent_memories
agent_memory_schema
agent_memory_meta
agent_memory_runs
agent_memory_suppressions
kb_sources
kb_nodes
highlight_notes
agent_source_refs
kb_ingest_outbox
kb_tombstones
note_sync_cursors
note_write_receipts
local_files
local_file_bindings
local_file_uploads
local_file_jobs
local_file_locations
local_file_versions
local_file_pages
local_file_storage_schema
```

FTS5 虚拟表为 `kb_nodes_fts`；四个 shadow 表为 `kb_nodes_fts_data`、
`kb_nodes_fts_idx`、`kb_nodes_fts_docsize`、`kb_nodes_fts_config`。
这是 external-content FTS5，**没有 `kb_nodes_fts_content` 表**。
三个核心 FTS triggers 为 `kb_nodes_ai`、`kb_nodes_ad`、`kb_nodes_au`；
后续 Notes indexes / triggers 不增加业务表。

`EXPECTED_WEBSITE_V4_TABLES = EXPECTED_WEBSITE_TABLES | CONTROL_PLANE_V4_TABLES`。
显式离线迁移：事务外 foreign_keys=OFF，BEGIN IMMEDIATE 后重验基线，
逐条 execute DDL（禁止 executescript），补齐完全缺失的 workspace，迁移 auth
后添加角色/epoch/12 表，foreign_key_check 必须为空才提交；finally 恢复 foreign_keys=ON。
缺 Archive marker、非 3、未知表、symlink 或坏 FK 一律整体回滚。
有效 v4 重入仅 mode=ro 校验，数据库字节不变，不覆盖 viewer/maintainer 或已有 epoch。
独立 verifier 必须核验 36 表、各独立版本、完整 v4 列定义、基线必需列、
默认值、CHECK、UNIQUE、索引及 FK。Workbench marker 只允许缺失（旧基线）或 `'4'`；
任何其他值必须在写入前拒绝。DB 与 sidecars 经目录 fd、O_NOFOLLOW、单链接与权限校验，
打开后核验 SQLite 实际 fd 与 stat 记录的 inode 一致。只 pin 父目录 fd；已有 DB、
-wal、-shm、-journal 一律用 dir_fd + follow_symlinks=False 的 stat 检查，禁止额外
open/close 这些文件，以免释放进程内 SQLite POSIX record locks。新 private DB 仅以
O_CREAT|O_EXCL|O_NOFOLLOW 创建；竞争失败后回到 stat。通过 /proc/self/fd 的
fstat/readlink 核验 SQLite 已有 fd，不自行打开数据库。所有 36 表均核验 CHECK、FK、
UNIQUE 与命名索引；旧 archive fixture 缺失的后加索引、study owner 唯一键及 jobs
复合 owner FK 在离线迁移内补齐，保留原列顺序与所有行，v4 重验不再豁免。

### 5.2 双层物理隔离与威胁边界

`workbench.sqlite3` 仅存 Control plane：身份、配置、配额、状态、摘要 hash、
固定错误码、集成/PAT 元数据；零 Agent/notes 私人正文。
Data plane 固定为 `<data_dir>/private-agents/<strict_uuid>/agent_kb.sqlite3`。
UUID 仅接受 canonical lowercase hyphenated 格式；拒绝路径片段、大小写别名、NUL。
从根按组件 O_DIRECTORY|O_NOFOLLOW 打开；private dirs 0700、DB/sidecars 0600，
拒绝 symlink、多硬链接、非普通文件及已有宽松权限。每次打开/checkout 重验 DB owner。
32-connection LRU pool，单 owner checkout 排他、同线程可重入，in_use 永不驱逐；
全部占用时有界等待，shutdown 等待使用者完成再关闭。

应用 Admin 有 **ZERO path** 读取 private Agent/notes 内容；没有 admin bypass、
wildcard owner listing 或跨用户搜索 API。基础设施 root/备份操作者不等于应用 Admin；
POSIX 权限不是针对已控制同一 OS 账号攻击者的加密隔离。
调用者仍须从已验证会话推导 owner，传入 UUID 本身不是授权。

### 5.3 跨 DB 可恢复状态机与独立删除 journal

两个 DB 不使用 ATTACH 假装分布式原子事务。Control reserve/intent → private turn
→ provider attempt → private completion → Control settle；各阶段稳定 ID、幂等重放。
崩溃保留 reserved/running 与未知调用，reconciler 对账后推进，不能二次发送或退款。
generation fence 使删除前排队的 ingest 失效；写入事务内仍要复查 tombstones。

每个 user dir 独立 `private-deletions.jsonl`，与 `research-deletions.jsonl` 完全分离。
frame 为 privateJournalVersion=1、payload UTF-8 bytes、SHA-256、fact，fact 只含
owner、kind、objectId、at；O_NOFOLLOW、0600、file lock、完整写入与 fsync。
先持久 journal，再提交永久拒读 tombstone，之后可重试级联 purge。
恢复旧 private DB 时必须先完整校验并 replay 最新独立 journal，增加 kb_generation，
再开放 reader/ingest。坏 checksum/截断 tail 必须阻止恢复，禁止跳过坏行。
报告删除 fact 重放同时重新清除其派生 notes/memories，不能复活 ghost nodes。

### 5.4 Track 2 整数账务与 UTC 日界

金额单位固定 `nano-USD`：`1 USD = 10^9 nUSD`，currency='USD'。
usd_to_nusd 仅接受 Decimal/str/int；拒绝 float/bool、负数、NaN、非整 nUSD 精度及溢出。
Track 2 acceptance-day 使用 UTC，与 Track 1 既有北京时间日界独立。
所有六项限制必须显式配置：daily turn/token/cost、execution、stream、burst_60s。
reserve 在一个短事务内核验 active/role/epoch、幂等 digest、日预算与执行槽。
未结算逐 turn 使用 `MAX(reserved, SUM(recorded calls))`，tokens 统一为
`input_tokens + output_tokens`（cached_tokens 是 input 的计价明细，不重复计数）；
已结算使用 actual。reservation extension 在同一事务重验 epoch、状态及上述预算；
跨午夜运行不转移 acceptance-day。
`wb_agent_calls.price_version` 为非空、不可变字段；默认继承 turn 的价格版本，
重复 call ID 或 `(provider,usage_identity)` 的价格版本不同必须返回 idempotency conflict。
Admin 自用同样限额，Viewer 不可新执行。usage 以 (provider,usage_identity) 去重，
settle exactly-once，差异回调冲突。prepared/sent_unknown 未对账不得结算；
已 started 或 sent_unknown 不能 release/refund。纯聚合运维统计禁止私人内容。
Stream lease 单 turn 唯一，接管增加 fence；连接槽与执行槽分离，每次重连计 burst。

### 5.5 Report-ready durable Outbox

报告发布事务使用 `wb_agent_outbox` 持久记录 report_ready/event_key，
消费者以 lease_token/lease_until claim，向 owner KB `kb_ingest_outbox` 幂等投递；
private ingest 同时检查 source_version/kb_generation/tombstones/cutoff。
成功 private commit 后 ACK Control outbox；重复投递不能重复节点或覆盖删除。
indexing failure 只重试独立索引流程，绝不回滚已发布报告或阻塞 Engine ACK。
Outbox 状态不得携带报告正文，业务 SSE 不得在 `turn.completed` 后追加索引事件。

### 5.6 五级 RBAC 与单调 authz_version

`anonymous` 仅表示未认证，不入成员表；持久角色仅 viewer/researcher/maintainer/admin。
`wb_auth_members.role` CHECK 四值；初次加列时以 is_admin 回填 admin/researcher，
重跑绝不覆盖显式角色。`authz_version >= 1`；旧 sessions 加列默认 **0**，
与原 Auth v3 迁移的会话延续不同：进入 Control v4 必须重新认证签发当前 epoch。
角色变更、disable/re-enable、全局撤销均事务内 SQL epoch+1、同步 is_admin、
无内容审计。敏感请求拒绝 epoch 0/stale、disabled、revoked、expired。
PAT 同样即时失效。恢复对账应用权威 epoch floor，禁止下降；恢复流程还必须
恢复最新资格/撤销事实，不能仅靠 floor 重建角色或停用状态。

### 5.7 >180-Day inactive session cold archive

资格边界固定 `(now-last_active_at) >= 180*86400`，无 prepared/running turn，
未删除且未归档。路径为 `<user_dir>/cold/sessions/<YYYY-MM>/<session_id>.jsonl.gz`。
以确定性 JSONL + gzip(mtime=0) 写私有 staging，计算 SHA-256，fsync、原子 replace、
fsync dir；BEGIN IMMEDIATE 重验资格和 change_seq 后提交 cold key/hash/archived_at。
保留/建立 L1 session_summary 路由，删除 hot turns/messages/events/tool calls 与 L2/L3
session detail；长期 memory 和独立用户 notes 保持各自生命周期。
文件先于 DB pointer 发布，未引用文件不可读；每次 mkdir 后 fsync 父目录。
重写先持久化 staging 和 `cold/.rewrite-intents/<session_id>.json`，其中记录
session/key/old hash/new hash/staged name，再 replace、fsync 目标目录、提交 DB hash、
删除 intent 并 fsync。load/rewrite/journal replay 在 cold 操作锁下先恢复 intent：
只接受 target 的 old/new hash，必要时验证 staging 后完成 replace 与 DB 更新；
任何第三种 hash 必须 fail closed，不允许忽略篡改检测。即使 recovery 发现 target
已是 new hash，仍须先 fsync YYYY-MM 目录，再 commit DB hash，最后 unlink intent
并 fsync intents 目录；fsync 失败不得推进 DB 或移除 intent。
L1 session_summary 共用每个关联 report 的剩余摘要预算（含传递来源）；不足时截断，
剩余为 0 时写 metadata 路由、空 body 与纯 session identifier title，保留来源引用，
不能因已满预算阻塞 cold archive。

Lazy-load 验证 owner、相对 key allowlist、O_NOFOLLOW、regular/single-link/0600、
压缩长度与 SHA。默认 compressed ≤16 MiB、decompressed ≤64 MiB、line ≤256 KiB，
流式有界读取（不调用无界 gzip.decompress）。读取后再次核验 session、tombstones、
来源 state 和 cutoff；删除/过期摘录必须 redacted，历史 payload 不携带授权权威。
删除重写已封存 cold file，采用相同 staging/hash/fsync 流程更新引用。

### 5.8 Background internalization 的授权与配额边界

本地确定性 indexing 无需长期记忆同意，但仍受 owner、来源 cutoff、删除与配置约束。
任何付费模型摘要/内化都是 Track 2 工作：当前 active、非 Viewer、有效 epoch、
显式预算与 provider 隐私授权均不可省略。后台任务不能借自动索引获得长期记忆同意，
不能把关闭 use_reports/use_notes 的来源带入模型上下文。
use_global_memory 默认关闭，use_reports/use_notes/use_public_daily 默认打开，
每个 study 配置用 (study_id,owner_user_id) FK 保证所有权。
Agent 触发 Deep Research 必须另取 owner 明确确认并独立通过 Track 1，不能借后台任务绕限额。

### 5.9 模型隐私属性与 unknown-send 保守对账

模型注册项必须带 provider、model_id、canonical_id、endpoint、ZDR/retention 属性、
授权版本及价格版本；未知隐私属性按不允许发送处理。allowlist 不等于用户同意。
调用状态为 prepared → sent_unknown → completed；可证明未开始才 not_started。
网络超时、进程退出、provider 缺少 usage 都不是未发送证据。重启保留 reservation，
通过同一个 provider usage_identity 对账，禁止换 call ID 重发或静默切换非 ZDR provider。
只有 definitive usage/未开始证据才结算或释放；所有对账日志只有固定状态码与数值。

## 6. Phase 2A 数据面实现约定与验收

Data-plane schema v1 的业务表为 agent_kb_meta、agent_sessions、agent_turns、
agent_messages、agent_turn_events、agent_tool_calls、agent_memories、kb_sources、
kb_nodes、highlight_notes、agent_source_refs、kb_ingest_outbox、kb_tombstones、
note_sync_cursors、note_write_receipts，以及 external-content FTS5 `kb_nodes_fts`
及 SQLite 自动管理的 shadow tables。三条 INSERT/UPDATE/DELETE triggers 同步 FTS；
`agent_kb_meta` 使用 `singleton INTEGER PRIMARY KEY CHECK(singleton=1)`、唯一 owner、
`schema_version`、`kb_generation` 与默认 0 的 `change_seq`。
`kb_nodes.id INTEGER PRIMARY KEY` 为 FTS 的稳定 content_rowid；`node_id` 唯一，
`parent_id REFERENCES kb_nodes(id) ON DELETE CASCADE`，拒绝重设父节点形成环。
撤回 memory 永久 tombstone；source/node 写入在事务内重验 generation、source version、
全部来源生命周期。report 必须有有限正数 readable_until；NULL 按不可读处理。
每个 report 的全部 user_summary（含 title/body）总计最多 1200 字符。
位置参数与关键字 source_id/source_key 共用相同版本门禁：node 必须提交当前
source_version；opaque source version 变更必须显式 expected_source_version CAS。
memory:<id>、memory_atom 与 note:<id> 的身份 tombstone 独立于所选 source 检查。
source_refs 原子落入 agent_source_refs(target_type='source',target_id=source_key)，
旧 lineage edge 不得通过省略参数移除。搜索、1200 字符预算、到期清理、主动删除、
cold redaction 均递归追踪 source lineage；主动删除同时 tombstone 全部派生 source。
readable_until 除 NULL 外只允许有限正数；SQL 同时要求 numeric typeof、>0、<9e999、
>now，Python 使用有限正数与严格 now<cutoff 检查。数据库损坏写入 Infinity、字符串、
非正数或 report NULL 时仍拒绝摘录，cleanup 将无效 cutoff 归一化为 NULL。
删除、撤回、到期及归档清理在 `PRAGMA secure_delete=ON` 下 rebuild FTS5，
清除 shadow segments 的旧文本；禁止启用 SQLite 3.42 的 FTS5 secure-delete 选项。
unicode61 配合确定性 CJK bigrams/unigrams 与英文技术 tokens，所有 MATCH token 引号化。
events payload UTF-8 ≤60000 bytes，turn.completed 唯一 partial index，终事件后拒写。

Source IDs、node IDs 与关联 refs 均不可通过 upsert 换 owner/来源；notes 分别索引
highlight=source_excerpt 与 note_markdown=user_note。摘要是否简洁、是否确为用户撰写
由上游 provenance/内容生成契约保证，不能仅凭客户端声明 retention_class 授权。
Control store、private store 是可信服务器内部原语，不得直接暴露原始 connection API 给 HTTP。

验收使用真实 v1/PR #103 v2/PR #108 v3 fixtures，逐表保全、FK、user_version、
byte-identical no-op；并发 epoch/reserve/connection pool；SQLite FTS5 双语 trigger；
memory consent/undo；notes version/tombstones；30d cutoff 与主动删除全链路；
180d archive、hash tampering、gzip bomb、有界读取及 backup+journal replay。
原 20 表与旧服务实现文件不在本交付修改范围，HTTP/调度接入必须作为后续独立交付验收。

## 静默记忆 v2 补充

当前自动提炼使用独立的 `silent_auto_v2` 验证提交入口；上述 `memory_mode` / consent 接口保留兼容，不再控制自动提炼。新增表通过 `agent_memory_schema` 独立版本化，`agent_memories.write_policy` 区分旧记录；缺少 v2 元数据时拒绝读取 v2 记忆。控制库与 private KB 原有版本号不改。迁移、来源门禁、默认开启与回滚边界见 [静默记忆 v2 说明](../silent-auto-memory-v2.md)。


## #174 本地文献的增量契约

Control-Plane 保持 36 表，站点上传限额保存在 `wb_runtime_meta` 的
`@local-files:limits:v1`。Private KB 仍使用 schema v1 标记；本地文件子系统由
`local_file_storage_schema` 标记存储版本 2，首次访问时事务安装或迁移上述八个独立表。
离线验证分别接收完整的旧版 19 表基线、旧本地文件 25 表结构和精简后的 27 表结构；
不修改正在验证的备份，不接收缺少部分扩展表的数据库。

`local_files` 保存所有者库内的稳定文件身份、原始字节数与摘要、当前版本和状态；
完整覆盖与诊断只保存在 `local_file_versions.coverage_json`，当前文件按 parse_version 关联。
`local_file_bindings` 表示 session/study/global 三种范围；来源引用不授予读取范围。
`local_file_uploads` 保存幂等接收、受理时限额快照和并发预留，失败与零关联原件仍占额。
`local_file_jobs` 使用可恢复租约及领取令牌，发布前重新核对文件与任务。
`local_file_locations` 为每个版本的片段保存稳定 location_id/node_id、原文顺序、
段落坐标、表示类型和复核状态；正文与标题以既有 `kb_nodes.body/title` 为权威，
不再在定位表复制。`local_file_pages` 按 file_id/parse_version/物理页共用页宽、页高
和旋转。字段掩码保留原位置中属性的缺省与 null，个别旧位置的不同属性保留为逐段覆盖。
TXT/MD/HTML 的行号、标题和选区仍逐段保留。`local_files_read` 与
`local_file_locations_read` 视图还原既有完整读取字段，外部契约不变。
普通检索使用当前版本；历史选择及回跳固定到原版本。知识树、位置、页信息、覆盖、
FTS 与 ready 状态在同一个事务发布；派生 search_text 和 external-content FTS 保留。

旧库迁移先核对两份正文/标题及当前 coverage 的一致性，补入缺失的当前版本记录，
再拆分共用页信息并删除重复字段；所有 ID、版本、顺序和来源关系保持不变。
安装使用 savepoint，不隐式提交外层事务；数据差异或 SQL 失败回滚整笔迁移后可重试，
不会静默选取并丢弃另一份内容。重复安装不改变已迁移数据。备份验证接受旧格式，
恢复后的 live owner 在普通打开门禁迁移。部署前应按既有完整备份/恢复流程在副本演练，
结构迁移不自动 VACUUM，也不改变按原件 byte_length 计量的配额。

`local_file` 来源的每次直接或传递读取都核对当前真实会话及其项目范围；树缓存和磁盘
FTS 使用同一策略。本轮 excludedFileIds 持久保存，检索、历史及重试不会重新纳入它们。
文件依赖的笔记在外部同步/导出/PAT 路径不可读；相关研究回答不自动形成长期记忆。

删除通过新增的 local_file 撤销事实写入既有持久日志，再清理所有版本、原件、临时页图、
树、FTS 和派生摘录，重放旧备份仍执行删除。`sourceNotices` 仅保存无原文的删除提示。
v4 备份清单使用 `local_file_original`，仅接受指定 owner 下以 UUID 命名、摘要与大小匹配
的私有原件。未发布的上传和解析暂存不进入备份。


### #174 固定成员额度与按范围补解析

控制库的 `wb_auth_members` 增加 `local_file_bytes_limit`、
`local_file_count_limit` 两列。`@local-files:member-limits:v2` 迁移一次性补齐存量
空分量并保留正整数；创建触发器在成员插入事务中保存当时站点初始值，更新触发器
阻止清空。后续修改站点 `accountBytes/accountFiles` 只影响新成员，成员 PATCH
省略保留、正整数修改、null 原子拒绝。格式单文件上限继续用于所有成员的新上传。
不新增业务表、不改变控制库主版本，不撤销仅额度变化的已有会话。

`local_file_jobs.retry_plan_json` 是增量列，保存补解析的 `baseVersion` 与页/区域范围。
旧库首次访问时补列；离线恢复兼容旧版任务表，正常访问时再升级。发布仍在一个事务
更新完整新版本及 FTS5，成功片段可复用，历史版本位置保持。范围不可靠时记录整份回退
原因，不能将未完成补解析当作成功。

阅读元数据 `/reader` 只投影身份、格式、字节、当前版本与物理总页数；完整覆盖诊断仍在
原详情接口。按物理页的 `/pages/{page}?parseVersion=...` 传输为受权限控制的临时原页，
不新增存储表或公开缓存；它与 `/original`、位置及笔记采用相同所有者和当前范围规则。


### #174 全文取材与逐段来源

本轮不新增业务表或控制库版本。运行记录的 selectedFileVersions 保存已选文件及解析版本、
位置数与摘要；answerSourceCatalog 只保存本轮发送过的来源编号与真实入口，answerContext
保存字节数、保守 token 上界、输出预留及请求摘要，不复制文件全文。answerParagraphs
保存 body 中的 Unicode code point 起止边界；answerCitations 及 citation.attached 增加
可选 paragraphIndex。读取端用已核权的正文边界与来源回执恢复可选 paragraphs，旧记录保持
原格式。跨段来源复用不会因为段内去重而丢失。

local_file_context_too_large 为新增安全错误码；超限不准备/发送回答或规划模型调用，已有
轮次按零模型用量结算并保留输入。原请求字节限额继续生效，不能通过截掉显式文件正文满足
旧检索预算。中断的已展示正文保存为 answerPartialPersisted，仍以原轮次失败/取消状态及
真实费用回执或 pending 状态回读，不能把未完成正文标成 answerPersisted 成功。


### #174 内部全文输入精简与逐项链接校验

本次不新增业务表或前端字段。内部模型请求按文件/页面共用信息，逐位置正文只携带
本轮短来源编号、紧凑位置、内容类型与OCR/AI复核状态。运行中的来源映射及已保存的
answerSourceCatalog继续使用完整resourceId；模型返回编号后，现有paragraphs及来源
回执仍回填真实fileId/parseVersion/locationId和精确位置。所有可用正文、位置顺序、
版本和精确缺口保留；管理端的完整解析诊断、重试和文件生命周期不变。

公开检索入口对每项URL使用既有public_url规则核验，再记录合法结果与来源。非法入口
只移除自身；全部非法时沿用无有效结果处理。权限、供应方错误和账务异常继续传播，不能
归并成链接校验失败。请求字节由实际紧凑UTF-8 HTTP JSON核算，不扩大默认上限。
