# 私人笔记功能实施清单（issue #5）

> 用途：把「公开日报/专题选文 → 私人笔记 → 原文回溯」的完整实现拆成可照着做的清单。
> 对照 issue：<https://github.com/KazzeMaru/auto-research-report-website/issues/5>
> 基线：`kazze/main` = `63abe54`；upstream `intellistream/main` = `dd1def4`（无公共选文文件）。
> 本文件只描述计划，不代表已经实现；每完成一项就在第 11 节勾选。

---

## 0. 先做这三件事（避免跑偏）

1. **确认工作目录**：`E:\studyfiles\dsh\Thunderagent\site-kazze`（worktree），分支 `feat/private-notes-public-selection`。
   主 clone 的 `public/word-reports/{topics,flow-index}.json` 被 ACL 锁住，**不要**在主 clone 里工作。
2. **确认不可改动项**（第 1 节）。任何一条被改掉，验收一定失败。
3. **先在 issue 里发第 2 节的核查表**，拿到确认后再写代码（issue 明确要求「先回复核查表并记录基线」）。

---

## 1. 基线与不可改动项

### 1.1 基线

| 项 | 值 |
|---|---|
| 分支 | `feat/private-notes-public-selection`（基于 `kazze/main@63abe54`） |
| 合并基 | upstream `09c1bb2` |
| 后端 | `server/src/research_workbench`，Notes v1 已合入（`dd1def4` 在 upstream） |
| 前端选文 | 已有 `PublicContentSelection` / `public-content-source.ts`（fork #2/#3 合入） |
| Node | 22.x；Windows 用 `npm.cmd`，`core.autocrlf=false` |

### 1.2 不可改动项（改了就验收失败）

1. **不新增数据库字段、不新增 target 分支**：只用 Notes v1 已有的 `{ dailyReportId, anchor, title? }`。
2. **`dailyReportId` 的规范值**：`{kind}:{id}@{64 位小写 sha256}`，例如 `daily:2026-12-02@…`、`topic:aclgraph@…`；不是日期、不是数据库 id。
3. **anchor 格式**：`pub-sel:v1?ptr=<URL 编码的结构指针>&s=<码点>&e=<码点>`；`ptr` 指向**源 JSON**，`[s,e)` 是 Unicode 码点左闭右开；anchor 不含 `exact/pre/suf`，原文只放 `highlightText`；≤1000 字符。
4. **服务端必须重新核验**：前端「核验原文」只是提示，写入路径必须 `PublicSourceResolver.resolve(target, highlightText)`；不能信任客户端的已核验标记。
5. **版本钉死**：笔记永远指向 `@` 后面的版本；版本不存在时提示「原文版本不可用」，**不得**自动切到最新版本。
6. **账号隔离**：只能写/读 `visibility: "private"` 的本人 Notes；不得新增共享/公共笔记语义。
7. **静态镜像不发请求**：`VITE_PUBLIC_SELECTION_PREVIEW=true` 时只能选区/复制定位；真实保存必须 `VITE_WORKBENCH_MODE=enabled` + 已登录工作台后端。
8. **不改私人研究报告协议**：`WorkbenchReportSelection`、`ReportNoteTarget`（含 `reportId/sectionId`）保持原样，只做复用。

---

## 2. 复用核查表（直接贴到 issue）

> 说明：状态分「已合入 / 在途 / 本次新增」三类，不把 fork 分支当成 upstream 已交付。

| 能力 | 已有实现 / 在途 PR | 本次处理 |
|---|---|---|
| 公开正文选区捕获（DOM→投影→码点） | 已合入 `63abe54`：`PublicContentSelection.tsx`、`public-content-source.ts` | 直接复用，不改捕获算法 |
| 选区恢复与高亮（`?selection=`） | 同上 `:115-126` + `revealPublicSelection` | 复用；仅在笔记跳转时补 `version` 校验提示 |
| 原文核验接口 | 已合入后端 `GET /api/notes/v1/public-source`（`agent_notes/api.py:120`） | 复用；保存失败/版本不可用提示要区分 |
| 私有笔记 CRUD | 已合入：`workbench-notes-api.ts` + `/api/notes/v1/items` | 复用；`upsertItem/deleteItem` 不改协议 |
| 笔记鉴权与双账号隔离 | 已合入：Notes RBAC + `visibility=private` | 复用；补跨账号测试 |
| 版本冲突/幂等/删除屏障 | 已合入：`checkReceipt`（`WorkbenchNotesPanel.tsx:81-87`）、回执枚举 | 复用；公共 target 下同样处理 |
| 公共 target 校验 | 已合入：`validation.py:262` 允许 `dailyReportId`、`service.py:604-605` 写入前核验 | 复用；补伪造原文 422 测试 |
| 选文面板入口（添加笔记） | 在途：fork PR #2/#3 只有核验/复制定位 | 本次新增（P1） |
| 公共笔记列表/编辑/删除 | 在途：`WorkbenchNotesPanel` 只认 `ReportNoteTarget` | 本次泛化（P2） |
| 查看原文链接 | 已有 `publicSelectionPath()`（`public-content-source.ts:116-121`） | 本次接入按钮（P4） |
| 本地草稿 | 无 | 可选（P6），不进 DoD |

---

## 3. 目标数据流

```
用户在 /#/reports/:date 或 /#/topics/:id?version=…&view=report 选中一段
  → PublicContentSelection 产出 PublicSelection
  → 「添加笔记」→ 打开公共笔记面板（新）
  → target = { dailyReportId: sourceIdentity(source), anchor, title? }
  → upsertItem（PUT /api/notes/v1/items/:externalNoteId?sourceApp=workbench-web）
  → 后端 PublicSourceResolver 重新核验版本/anchor/原文
  → 回执写入列表；「查看原文」= publicSelectionPath(note.target)
```

关键身份：

```
sourceIdentity(source) = `${kind}:${id}@${version}`
note.target.dailyReportId === sourceIdentity(source)   // 同页判定
```

---

## 4. 改动清单（按阶段）

### P0 文档与 issue 回复（0.5 人日）

| 文件 | 动作 |
|---|---|
| `docs/plans/2026-12-04-private-notes-implementation.md`（本文件） | 新增，随 PR 提交 |
| `docs/contracts/public-content-selection/README.md` | 在「后续三组怎样接入」后补一行：笔记组复用同一 target/回执；补「本地草稿不替代保存」 |
| issue #5 | 贴第 2 节核查表 + 基线 SHA，等确认 |

**验收**：issue 中有核查表、基线和「哪些是本次新增」的明确说法。

### P1 选文面板加「添加笔记」入口（1 人日）

| 文件 | 改动 |
|---|---|
| `src/pages/PublicContentSelection.tsx` | ① props 增加 `onAddNote?: (selection: PublicSelection) => void`；② 在 `:199-210` 的 actions 组里，`workbenchEnabled && active && onAddNote` 时加 `<button>添加笔记</button>`；③ 按钮禁止在 `previewOnly` 下显示/生效；④ 点击只回调，不在本组件里写 Notes |
| `src/pages/DailyReportReader.tsx`（挂载点 `:234`） | 传 `onSelectionChange`/`onVerifiedSelection`/`onAddNote`；持有「当前选区」state；`onAddNote` 时打开公共笔记抽屉 |
| `src/pages/TopicResearchReport.tsx`（`:340`） | 同上；注意 topic 的 `view=report` 场景 |
| `src/pages/public-content-selection.css` | 按钮与 rail 紧凑态样式；窄窗（<144px 白边）走 compact trigger 时不挤压正文 |

**验收**：选中一段 → 面板出现「添加笔记」；未登录/预览模式只有「复制定位」；点击后回调拿到完整 `PublicSelection`（含 `target.dailyReportId/anchor/highlightText/blockPointer/start/end`）。

### P2 笔记面板支持公共 target（2 人日，核心）

| 文件 | 改动 |
|---|---|
| `src/pages/workbench-agent-contracts.ts` | 新增 `hasPublicNoteTarget(note)` 类型守卫（`operation==="upsert"`、`typeof target.dailyReportId==="string"`、`typeof target.anchor==="string"`）；`NotesListParams` 暂不加字段（见风险 R3） |
| `src/pages/WorkbenchNotesPanel.tsx` | ① 新增可选 prop `publicTarget?: DailyReportNoteTarget`；② `reportNotes()`（`:76-80`）改为按 target 匹配：有 `publicTarget` 用 `dailyReportId`，否则沿用 `reportId`；③ `EditorSession.target`（`:60-63`）类型放宽为 `ReportNoteTarget \| DailyReportNoteTarget`；④ `beginCreate/beginEdit/saveNote` 对公共 target 不做 `normalizeReportTargetForWrite`；⑤ `hasReportTarget` 判断不适用于公共分支；⑥ `evaluateNoteStatus` 增加公共分支（版本缺失→`orphaned`，不猜位置） |
| 新文件 `src/pages/PublicNotesDrawer.tsx` | 公共页面的抽屉/侧栏：登录态、选区、列表、编辑器；内部复用 `WorkbenchNotesPanel`（传 `publicTarget`）与 `WorkbenchNoteEditor` |
| `src/pages/workbench-notes-api.ts` | 不改；`listItems` 仍用 `sourceApp/projectId` 分页拉取，前端按 `dailyReportId` 过滤 |

**验收**：同一段选区保存后，重新打开同一 `version` 的页面能在列表看到、能编辑、能删除；另一版本页面看不到该笔记（版本钉死）。

### P3 列表过滤与跳转（1 人日）

| 文件 | 改动 |
|---|---|
| `src/pages/PublicNotesDrawer.tsx` | 列表只显示 `target.dailyReportId === identity` 的笔记；版本不一致的笔记进入「其他版本」折叠区 |
| 同上 | 「查看原文」按钮：`hash = publicSelectionPath(note.target)`；版本缺失时按钮 disabled + 文案「原文版本不可用」；删除始终可用 |
| 同上 | 跳转目标 `/#/reports/:date?version=…&selection=…` 或 `/#/topics/:id?version=…&selection=…&view=report` |

**验收**：点击「查看原文」恢复固定版本并高亮；删除后列表消失、后端 tombstone 生效。

### P4 状态与错误（1 人日）

| 场景 | 行为 |
|---|---|
| 未登录 | 入口隐藏或提示「登录后可添加笔记」；不得发 PUT |
| 保存失败（5xx/网络） | 错误保留在编辑器；重试复用 `idempotencyKey`；不重复创建 |
| `version_conflict` / `ignored_stale` | 提示「笔记已更新」+「刷新最新笔记」；不静默覆盖 |
| `source_deleted` | 报告删除：列表只读，禁用新增/编辑 |
| `report_archived` | 隐藏原文摘录，保留自写正文（沿用现有语义） |
| 原文版本 404 | 「原文版本不可用」；允许删除，编辑按只读处理 |
| viewer | 只读：可看/删除本人已有，不可新增/编辑 |
| 窄窗 | 抽屉改为底部面板或 compact trigger，正文宽度不被压缩 |

### P5 本地草稿（可选，1 人日，不进 DoD）

- IndexedDB，key：`draft:{userId}:{sourceIdentity}:{externalNoteId?}`。
- 存 `target/highlightText/noteMarkdown/tags/color/baseVersion/idempotencyKey/updatedAt`。
- 输入 debounce 300–500ms；保存成功清；失败保留；切号/退出清；恢复时提示「恢复草稿 / 放弃」。
- 文案必须写「草稿仅本机，保存需登录工作台后端」。

### P6 测试与验收（1 人日）

见第 7 节矩阵。

---

## 5. 类型与接口草案

```ts
// 公共页面的写入事件（不新增字段，只复用现有结构）
const event: PrivateNoteUpsertEvent = {
  operation: "upsert",
  externalNoteId: `note-${crypto.randomUUID()}`,
  sourceApp: "workbench-web",
  version: 1,
  visibility: "private",
  projectId,                    // 可选
  target: {
    dailyReportId: sourceIdentity(source),   // daily:2026-12-02@<hash> / topic:aclgraph@<hash>
    anchor: selection.target.anchor,         // pub-sel:v1?ptr=...&s=...&e=...
    title: source.title,                     // 可选
  },
  highlightText: selection.highlightText,
  noteMarkdown,
  tags,
  color,
  createdAt: now,
  updatedAt: now,
};
```

```ts
// 面板入口（建议）
<PublicNotesDrawer
  open={open}
  source={source}                    // {kind,id,version,title?}
  selection={selection}              // PublicSelection | null
  notesApi={notesApi}                // 未登录时 undefined
  memberRole={memberRole}
  onClose={() => setOpen(false)}
/>
```

---

## 6. 服务端核对清单（不需要改协议，但要测）

| 位置 | 现状 | 本次动作 |
|---|---|---|
| `agent_notes/api.py:120` | `GET /public-source` 已存在 | 加测试：合法/非法版本、伪造原文 422、未登录 401 |
| `agent_notes/validation.py:239/250/262` | 允许 `dailyReportId` target，≤300 字符 | 加测试：超长、非规范命名空间、混入 `reportId` |
| `agent_notes/service.py:604-605` | 写入前 `is_public_selection → resolve_public_source` | 加测试：PUT 伪造 `highlightText` 必须 422；版本不存在 404 |
| `agent_notes/api.py:129` 起 | `items` 列表不接受 `dailyReportId` | 暂不改；前端过滤（风险 R3） |
| `public_content_source.py:134/139` | `PublicSourceResolver.resolve` 返回 target/hash/blockPointer/start/end | 复用，不改返回结构 |
| `public_content_source.py:171-172` | `is_public_selection` 判断 `daily:` / `topic:` | 复用 |

---

## 7. 测试与验收矩阵（对应 issue 8 条）

| # | 验收项 | 测试/操作 | 通过标准 |
|---|---|---|---|
| 1 | 从选区创建私人笔记并保存 | 组件测试 + 真实后端手工 | 保存成功、刷新仍在、`externalNoteId` 不变 |
| 2 | 重新打开固定版本定位原文 | 打开 `?selection=` 链接 | 恢复同版本、同选区、高亮正确 |
| 3 | 修改/删除 | 编辑保存、删除确认 | 版本 +1、回执 applied/deleted；删除后 tombstone |
| 4 | 未登录/失败/冲突/版本不可用提示 | mock 401/500/409/404 | 提示明确、不静默、可重试 |
| 5 | 两个账号互不可见 | 后端 pytest 两账号 | B 账号列表/详情均无 A 的笔记 |
| 6 | 重试不重复、旧请求不复活 | 同 `idempotencyKey` 重试；旧 version 更新 | duplicate / ignored_stale，不产生第二条 |
| 7 | 中文/emoji/链接/加粗回放 | `golden.json` + DOM 回放测试 | `highlightText` 与选区完全一致 |
| 8 | 窄窗不挤压正文 | 820/1024 宽截图 | 正文宽度不变、工具栏走 compact |
| 9 | 静态预览 vs 真实后端 | 两种 env 启动 | 预览只能定位；真实后端可保存 |
| 10 | 服务端不信任客户端核验 | 伪造 `highlightText` PUT | 422，笔记不写入 |

---

## 8. 提交拆分与 PR 策略

建议 4 个 commit（一个 PR）：

1. `docs(notes): add private-notes implementation plan`（本文件 + issue 核查表）
2. `feat(selection): add note entry to public selection toolbar`（P1）
3. `feat(notes): support public content targets in notes panel`（P2 + P3）
4. `test(notes): cover public selection notes flow`（P6）

PR：

- 目标仓库：`KazzeMaru/auto-research-report-website`，base `main`（不要提到 upstream，选文代码只在 fork）。
- PR 描述必须写：基线 SHA、改动文件、复现命令、验收对照表、未做项（本地草稿/后端过滤）。
- issue #5 里同步贴 PR 链接与核查表更新。

---

## 9. 运行与验证命令

```sh
# 前端（Windows PowerShell 用 npm.cmd）
npm.cmd ci
npm.cmd run dev                     # http://localhost:5173
npx vitest run src/pages/topic-report.test.tsx
npx vitest run src/pages/public-content-selection.test.tsx
npm.cmd run build

# 后端（Linux/venv）
python3 -m venv server/.venv
server/.venv/bin/pip install -e 'server[dev]'
server/.venv/bin/python -m pytest -c server/pyproject.toml server/tests -k "note or public_source" -n 2
server/.venv/bin/ruff check server/src server/tests
```

环境变量：

- `VITE_WORKBENCH_MODE=enabled` + 已登录工作台：真实保存。
- `VITE_PUBLIC_SELECTION_PREVIEW=true`：只有选区/定位，无保存。

---

## 10. 风险与决策记录

| # | 风险/决策 | 处理 |
|---|---|---|
| R1 | `dailyReportId` 名字像日期/DB id | 文档与 UI 文案统一写「内容版本标识」；代码注释标注历史字段名 |
| R2 | `items` 列表不能按 `dailyReportId` 过滤 | P1 先前端过滤（个人笔记量小）；若评审要求服务端过滤，单开小 PR（`NotesListParams` 加可选字段 + SQL JSON 过滤），不混进本 PR |
| R3 | 版本不存在时编辑语义 | 只允许删除 + 查看自写正文；不猜位置、不自动迁移 |
| R4 | 公共笔记与私人报告笔记同面板 | 用 `publicTarget` 分支隔离；`normalizeReportTargetForWrite` 只对报告分支调用 |
| R5 | 归档语义不同 | 公共内容没有 `reportArchived`；版本缺失用 404 分支，不套用归档逻辑 |
| R6 | 本地草稿被误当保存 | 文案明确「草稿仅本机」；DoD 不含草稿 |
| R7 | 选区工具条挤压正文 | 已有 whitespace 测量（`PublicContentSelection.tsx:83-97`）；窄窗走 compact trigger，验收加 820/1024 截图 |
| R8 | SQLite/服务端测试在 Windows 不稳 | 以后端 CI（Linux）为准；本地只跑 `-k note` 子集 |

---

## 11. DoD 勾选表

- [ ] issue #5 已发核查表 + 基线
- [ ] P1 入口：选文面板出现「添加笔记」，未登录/预览隐藏
- [ ] P2 面板：公共 target 可新建/保存/编辑/删除
- [ ] P3 跳转：`publicSelectionPath` 恢复固定版本并高亮
- [ ] P4 状态：未登录/失败/冲突/版本不可用/viewer/窄窗
- [ ] P5 服务端测试：伪造原文 422、跨账号不可见、删除屏障
- [ ] P6 前端测试：选区→保存→重开→改/删 全链路
- [ ] `npm.cmd run build` 通过
- [ ] PR 描述含验收对照表与未做项
- [ ] （可选）本地草稿与「其他版本」折叠区

---

## 附录 A：文件地图（写代码时按图索骥）

| 文件 | 关键行 |
|---|---|
| `src/pages/PublicContentSelection.tsx` | props `:44-49`；开关 `:72-77`；清理 `:104-114`；恢复 `:115-126`；verify `:151-165`；rail 按钮 `:199-210` |
| `src/pages/public-content-source.ts` | `PublicTarget`、`sourceIdentity :59-63`、`parseSourceIdentity :64-73`、`encode/decodePublicAnchor :74-91`、`resolvePublicSelection :92-101`、`capturePublicSelection :102-115`、`publicSelectionPath :116-121` |
| `src/pages/workbench-notes-api.ts` | `resolvePublicSource :20-25`、`listItems :26-29`、`upsertItem :33-38`、`deleteItem :39-46` |
| `src/pages/workbench-agent-contracts.ts` | `DailyReportNoteTarget :175-178`、`PrivateNoteUpsertEvent :186-189`、回执 `:194-198`、`NotesListParams :215`、`NotesClientLike :218-223` |
| `src/pages/WorkbenchNotesPanel.tsx` | `hasReportTarget :16-19`、`reportNotes :76-80`、`checkReceipt :81-87`、`EditorSession :60-63`、`loadNotes :191-221`、`saveNote :313-350`、`deleteNote :352-375` |
| `src/pages/WorkbenchNoteEditor.tsx` | `NoteEditorDraft` 导出、create/edit 两种 mode |
| `src/pages/DailyReportReader.tsx` | 挂载 `:234` |
| `src/pages/TopicResearchReport.tsx` | 挂载 `:340` |
| `server/src/research_workbench/public_content_source.py` | `resolve_document :103`、`class PublicSourceResolver :134`、`resolve :139`、`is_public_selection :171-172` |
| `server/src/research_workbench/app.py` | 注入 `:28/:348` |
| `server/src/research_workbench/agent_notes/api.py` | public-source `:120`、items `:129` 起 |
| `server/src/research_workbench/agent_notes/validation.py` | target 校验 `:239/:250/:262` |
| `server/src/research_workbench/agent_notes/service.py` | 写入核验 `:604-605` |
| `docs/contracts/public-content-selection/README.md` | 契约 `:54-62`、接口 `:71-100`、接入表 `:104-114` |
| `docs/contracts/notes-integration/` | openapi、schema、mock、HMAC、契约测试 |

## 附录 B：术语

- **PublicSelection**：前端选区结构 `{source,target,highlightText,blockPointer,start,end}`。
- **dailyReportId**：Notes v1 历史字段名，实际存「内容版本标识」`{kind}:{id}@{version}`。
- **anchor**：`pub-sel:v1?ptr=…&s=…&e=…`，指向源 JSON 的结构指针 + 码点区间。
- **回执状态**：`applied/deleted/duplicate/ignored_stale/version_conflict/source_deleted/report_archived`。

## 12. 执行记录（2026-12-04）

- 代码：`63578b2`（feat，8 文件 +800/−7）、`b725865`（本计划）；分支 `feat/private-notes-public-selection`；PR https://github.com/KazzeMaru/auto-research-report-website/pull/8 。
- 前端验证：`public-notes-model.test.tsx` 6/6、`public-notes-drawer.test.tsx` 3/3、`topic-report.test.tsx` 17/17；`npm run build` 通过；全量 vitest 仅既有 `workbench-*` 环境性失败，新路径 0 失败。
- 服务端验证：Linux aarch64（910B DevBox）上 `pytest tests/test_notes_memory_and_rbac_api.py tests/test_public_content_source.py` → 426 passed，exit 0；包含 `test_real_notes_roundtrip_isolation_and_permanent_delete`（真实保存/双账号隔离/永久删除）与 idempotency/key rotation 用例。
- 未做：浏览器 + 真实后端的端到端联调（本机无私有 `site.json`/OAuth 凭据）；issue 验收 3–6 的 UI 步骤需在有后端的环境补。
