# 公共笔记功能（issue #5）Review 交接单

> 目的：让另一个工作区独立复核这次实现，重点找**正确性、契约、边界条件**上的问题，而不是重复我已经跑过的测试。
> 生成时间：2026-12-04；实现分支：`feat/private-notes-public-selection` @ `8c68f62`（实现提交 `f48fd3b`，其后 `8c68f62` 只新增本文件）。

## 1. 背景

- 任务 issue：<https://github.com/KazzeMaru/auto-research-report-website/issues/5>
  （「私人笔记功能：选文记录、笔记管理与原文回溯」）
- 已开过 PR，为了先做真实验收已关闭：<https://github.com/KazzeMaru/auto-research-report-website/pull/8>
- 实现范围：在**公共阅读页**（日报、通用报告式专题页）支持「选中正文 → 添加笔记 → 保存/重开/编辑/删除 → 回到原文同版本同段」。
- 明确不在本次范围：
  - 自定义专题页（`distributed-inference-control-plane` / `aclgraph` / `speculative-decoding` / `inference-diagnosis`）没有接入选文组件，因此没有「笔记」入口；
  - 服务端未改一行代码，复用已有 Notes API；
  - GitHub OAuth 未接（本地验收用 local auth）。

## 2. 交付物

| 文件 | 状态 | 说明 |
| --- | --- | --- |
| `src/pages/public-notes-model.ts` | 新增 | 纯函数：`sourceIdentity` 投影、分组、构造 upsert、回执/错误解释 |
| `src/pages/PublicNotesDrawer.tsx` | 新增 | 抽屉：tab、列表、编辑、保存、删除、跳转、登录态 |
| `src/pages/public-notes-drawer.css` | 新增 | tab/抽屉布局、`body.public-notes-open` 让出正文宽度 |
| `src/pages/PublicContentSelection.tsx` | 修改 | 新增 `onAddNote`；选文工具条「添加笔记 / 登录后添加笔记」 |
| `src/pages/DailyReportReader.tsx` | 修改 | 挂载抽屉，传入 `daily:<day>@<report.version>` |
| `src/pages/TopicResearchReport.tsx` | 修改 | 同上，`topic:<id>@<report.version>`；抽屉已抽到 `details` 外层 |
| `src/pages/public-notes-model.test.tsx` | 新增 | 6 用例 |
| `src/pages/public-notes-drawer.test.tsx` | 新增 | 5 用例（jsdom，mock session/api） |
| `docs/plans/2026-12-04-private-notes-implementation.md` | 新增 | 实施清单与验收矩阵 |

提交历史（分支顶端）：

```
f48fd3b fix(public-notes): keep drawer reachable and reflow the article
954cfed docs(plans): record implementation and verification status
63578b2 feat(public-notes): add selection-bound notes to public readers
b725865 docs(plans): add private notes implementation checklist
```

关键契约先读：

- `docs/contracts/public-content-selection/README.md`（公共选文协议、`dailyReportId` 规范值、`GET /api/notes/v1/public-source`）
- `docs/contracts/notes-integration/`（`notes.openapi.yaml`、事件 schema、mock server、契约测试）
- 服务端实现：`server/src/research_workbench/public_content_source.py`、`server/src/research_workbench/agent_notes/{api,validation,service}.py`

## 3. 怎么跑起来

### 3.1 只读代码（最低要求）

```bash
git clone https://github.com/Anjiangy/auto-research-report-website.git
cd auto-research-report-website
git checkout feat/private-notes-public-selection
npm ci
npx vitest run src/pages/public-notes-model.test.tsx src/pages/public-notes-drawer.test.tsx src/pages/topic-report.test.tsx
npm run build
```

Windows 注意：用 `npm.cmd` / `npx.cmd`；先 `git config core.autocrlf false`（否则 `public/group-research` 哈希校验会失败）。

### 3.2 真机联调（可选，已有一套在跑）

- 后端：DevBox `rideside` 上 `research_workbench.runner`，Windows 通过
  `coder port-forward user/rideside --tcp 8099:8099` 映射到 <http://127.0.0.1:8099/>。
  该环境是**验收环境**：不要重启后端、不要改库、不要跑 NPU 任务。
- 账号：`alice-e2e` / `bob-e2e`，密码 `Passw0rd-e2e-local`（本地 auth，非 GitHub）。
- 前端 dev：`VITE_WORKBENCH_MODE=enabled npm run dev -- --port 5199`（可选，用 8099 更接近验收形态）。
- 新库必须先迁移到 v4 再启动，否则 Notes 路由 404：
  `python -c "from research_workbench.agent_storage import migrate_control_plane_to_v4; migrate_control_plane_to_v4('/root/wb/data/workbench.sqlite3')"`

### 3.3 服务端测试（POSIX）

```bash
pytest tests/test_notes_memory_and_rbac_api.py tests/test_public_content_source.py -q
# 期望：426 passed
```

## 4. 对照 issue 验收的既有证据

| # | issue 验收点 | 已有证据 | 复核方式 |
| --- | --- | --- | --- |
| 1 | 未登录/保存失败/版本冲突/原文不可用有提示 | 抽屉登录态、`explainNotesError`、409/410 提示 | 未登录打开面板；断网保存；双标签页保存 |
| 2 | 选文→保存→重开→改删→回原文 | 16 项 API 级 E2E 全过；浏览器冒烟 | 用 alice 走一遍 |
| 3 | 两账号互不可见 | bob 列表为空、直取 alice note 404 | 双账号并列 |
| 4 | 重试不重复、旧请求不复活 | 同 `Idempotency-Key` 返回同 noteId；旧版本 409 | 用 curl 重放 |
| 5 | 中文/emoji/链接/加粗回放 | 测试覆盖纯文本渲染 | 存带 emoji/链接的笔记 |
| 6 | 窄窗不挤压正文 | `@media(min-width:1024px)` 才让宽度，窄屏抽屉全宽 | 1440/1280/375 三档 |
| 7 | 区分静态与真实后端 | 本地 8099 是真实后端 | — |
| 8 | 核查表已回帖 | issue 评论 `7385639219` | 打开 issue 看 |

## 5. 已知限制（请在 review 中判断严重性，不要当成隐藏 bug）

1. 自定义专题页无笔记入口（未接 `PublicContentSelection`）。
2. 列表按 `sourceApp=workbench-web` 拉取后在**前端**按 `target.dailyReportId` 过滤；服务端 `GET /notes/v1/items` 没有 `dailyReportId` 参数。
3. 本地验收用 local auth，GitHub 登录只在真实部署可用。
4. 幂等重放返回的 `status` 是 `applied`（不是 `duplicate`），客户端把它当成功处理。
5. DevBox 上因 GitHub 拉取失败，用 patch 应用了 `f48fd3b`，得到等价提交 `0762888`；与 GitHub 上的 SHA 不一致。

## 6. 请重点盯的地方

按优先级：

**P0 / 正确性**
1. **版本身份**：`dailyReportId = daily:<day>@<report.version>` 是否就是服务端 `resolve_public_source` 认的 identity？客户端只发 `target{ dailyReportId, anchor }`，不传 `artifactSha256`/`projectionVersion`，服务端会重新 resolve——是否存在“旧版本还能写进新版本”的窗口？
2. **并发/重试**：保存的 `version = (view?.version ?? 0) + 1`；409 后如果用户不刷新直接再点保存，会不会一直 409？应不应该在冲突后强制 reload latest 或递增本地版本？
3. **幂等键生命周期**：新建笔记的 `idempotencyKey` 在编辑会话开始时生成；同一会话内多次保存是否复用？重试与“用户改了内容再保存”是否共用同一个 key（会误判 duplicate）？
4. **删除**：`deleteItem` 传 `version+1` 与新的幂等键；删除失败的提示是否可恢复？删除后再点「查看原文」列表是否立即消失？
5. **跨版本笔记**：`dailyReportId` 不同的笔记被放进「其他版本」并允许跳转；这是否符合 issue 的“回到原文固定版本”语义？跳转后锚点失效时提示是否足够？

**P1 / 安全与边界**
6. **XSS**：`noteMarkdown` 在抽屉里是按纯文本渲染还是 Markdown→HTML？如果是后者，是否有 sanitize？
7. **长度边界**：`highlightText` 最多 20,000、`noteMarkdown` 最多 50,000、`tags` ≤32×64 —— 客户端校验是否与服务端一致？超长选中时是截断还是拒绝？
8. **会话过期**：编辑到一半 401（`isAgentAuthLoss`）时，草稿是否保留？是否会把用户弹到登录页？
9. **原文不可用**：版本被归档/删除（`report_archived`/`source_deleted`）时，列表里的残留笔记如何展示与处理？
10. **无障碍/键盘**：抽屉打开后焦点是否进入、Esc 能否关闭、关闭后焦点是否回原位；tab 是否可键盘触发？

**P2 / 体验与性能**
11. 列表最多拉 10 页 × 100 条再前端过滤，极端情况下首屏延迟；是否该提服务端 `dailyReportId` 过滤。
12. 抽屉打开时 `#main-content` 加 padding，若页面有 fixed 定位元素（目录、浮窗）是否错位。
13. 移动端抽屉全宽时，关闭按钮是否始终在视口内。

**测试缺口**
14. 组件测试 mock 掉了 session/API，没有覆盖：真实 409 交互、离线、窄屏布局（jsdom 无布局）。
15. 没有把 E2E 脚本（`notes-e2e.mjs`）纳入仓库/CI。

## 7. 期望产出格式

请直接回一份 review，包含：

1. **结论**：`approve` / `needs changes` / `block`（一句话理由）。
2. **Findings 列表**，每条：
   - 严重级（blocker / high / medium / low）
   - 文件:行号
   - 现象与复现步骤（能贴 curl/浏览器操作最好）
   - 建议修法（不必写完整代码）
3. **issue 8 条验收逐条判定**：通过/不通过/无法验证 + 证据。
4. **可选**：你认为应该后置到 follow-up PR 的项。

## 8. 给另一个工作区的提问模板（可直接粘贴）

```text
请 review 一个已实现但尚未合并的公共笔记功能，目标不是复述实现，而是找出正确性/契约/边界问题。

上下文：
- 仓库：https://github.com/Anjiangy/auto-research-report-website（fork），分支 feat/private-notes-public-selection，顶端提交 f48fd3b
- 对应 issue：https://github.com/KazzeMaru/auto-research-report-website/issues/5
- 交接单（含背景、文件清单、验收矩阵、已知限制、重点问题、期望输出格式）：
  docs/plans/2026-12-04-notes-review-brief.md

请先读交接单和 docs/contracts/public-content-selection/README.md，再读：
- src/pages/public-notes-model.ts
- src/pages/PublicNotesDrawer.tsx
- src/pages/PublicContentSelection.tsx（只看 onAddNote 相关）
- server/src/research_workbench/public_content_source.py
- server/src/research_workbench/agent_notes/{api,validation,service}.py

重点回答交接单第 6 节的 15 个问题，按第 7 节格式输出。只做审查，不要改代码、不要动 DevBox 上的验收环境。
```
