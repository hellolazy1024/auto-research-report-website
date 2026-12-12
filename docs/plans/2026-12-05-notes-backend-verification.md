# 私人笔记功能 · 后端验收清单

## 验收范围

按 issue #5 验收公开日报和专题报告的选文记笔记流程。测试使用真实工作台后端、独立测试库和两个测试账号。以附件指定的 `9b09e334150cf8e3afcd7677e4d457ed2af391d4` 为验收基线，附件注明变更基线为 `6f60521`。分支、PR 和部署可能指向不同提交，留证时分别记录。 [Issue #5](https://github.com/KazzeMaru/auto-research-report-website/issues/5) · [验收提交](https://github.com/Anjiangy/auto-research-report-website/commit/9b09e334150cf8e3afcd7677e4d457ed2af391d4) · [PR #8](https://github.com/KazzeMaru/auto-research-report-website/pull/8)

## 一、环境准备

1. **准备隔离环境。** 使用 Linux 或 WSL 的 Linux 文件系统，安装 Python 3.11+ 和 Node.js（构建及部分后端回归会调用 `node`）。在仓库根目录运行 `python -m pip install -e './server[dev]'`。每个 data 目录只启动一个 runner。私有目录使用 `0700`，`site.json`、SQLite 等私有文件使用 `0600`。使用已有测试环境时，先确认其服务端提交与数据库版本。 [后端部署说明](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/README.md)
2. **准备 sealed 构建。** 在检出验收提交的干净临时副本中执行 `npm ci` 和 `node scripts/build-workbench.mjs --output /绝对路径/新目录`。该提交的构建脚本要求临时副本的 `origin` 指向 `https://github.com/intellistream/auto-research-report-website.git`。输出目录须尚未创建。保留输出根目录的 `workbench-release.json`，核对 `sourceCommit` 并由 runner 校验清单与文件。 [构建脚本](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/scripts/build-workbench.mjs#L93)
3. **配置并自检。** `site.json` 使用下方模板，将路径替换成独立的绝对路径。先运行 `python -m research_workbench.runner --config /路径/site.json --check`。本地 HTTP 使用 `http://127.0.0.1:8099`，远程部署填写实际的固定 HTTPS Origin。浏览器、请求的 `Origin` 和配置须一致。 [配置校验](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/src/research_workbench/config.py#L50)
4. **初始化并核对 v4。** 空库先启动一次 runner 完成基础表初始化，确认 `/healthz` 返回 200 后停止。对已初始化的测试库，在 runner 停止时执行下方迁移命令。已有 v4 的库应该报告 `upgraded=False`。启动只根据 `wb_runtime_meta.workbench_schema_version` 挂载 Notes 路由。验证时用已登录测试会话请求列表并确认 200，未登录确认 401。如果健康检查和会话正常、Notes 列表仍返回 404，先核对迁移和实际运行版本。 [v4 迁移实现](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/src/research_workbench/agent_storage/control_schema.py#L736) · [路由挂载](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/src/research_workbench/app.py#L297)
5. **准备账号。** 先用两个 `researcher` 测同角色的账号隔离，分别使用浏览器独立上下文或 Cookie jar。用测试环境的成员管理功能另设 `viewer` 检查写权限。`POST /auth/local/register` 接收 `username`、`password`、可选 `displayName`，返回 201 并已建立会话。`POST /auth/local/login` 返回 200。两者需要精确的 `Origin`。通过 `GET /api/session` 确认 `member.role` 和 `csrf_token`。 [本地认证路由](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/src/research_workbench/auth/service.py#L470) · [注册默认角色](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/src/research_workbench/auth/store.py#L494)
6. **准备资料。** 从当前部署的发布清单选两天日报（例如基线仓库内的 2026-11-29、2026-11-30）和一篇固定版本专题报告。每份报告用一个可核验的正文选区，记录 `dailyReportId`、`anchor`、`artifactSha256` 和原文定位链接。日报用 `daily:<日期>@<版本哈希>`，专题用 `topic:<slug>@<版本哈希>`，两者沿用 `dailyReportId` 字段。文件字节 SHA-256 在 `artifactSha256` 中单独核对。同时准备可保留的新旧两个版本，或准备可切换发布清单的隔离环境，以验证历史版本缺失。 [公共选区契约](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/docs/contracts/public-content-selection/README.md#L54)

本机隔离环境的 `site.json` 模板

```json
{
  "WORKBENCH_ORIGIN": "http://127.0.0.1:8099",
  "WORKBENCH_ALLOW_LOOPBACK_HTTP": "1",
  "WORKBENCH_DATA_DIR": "/absolute/private/data",
  "WORKBENCH_WEB_DIR": "/absolute/sealed-web",
  "WORKBENCH_ARTIFACT_ROOT": "/absolute/private/report-artifacts",
  "WORKBENCH_MINIMUM_FREE_BYTES": "0",
  "WORKBENCH_GITHUB_CLIENT_ID": "local-dev",
  "WORKBENCH_GITHUB_CLIENT_SECRET": "local-test-placeholder",
  "WORKBENCH_BOOTSTRAP_GITHUB_ID": "1",
  "WORKBENCH_MAINTENANCE": "0"
}
```

在已初始化的测试库上迁移，再重新启动 runner。

```bash
python -c 'import sys; from research_workbench.agent_storage import migrate_control_plane_to_v4; print(migrate_control_plane_to_v4(sys.argv[1]))' /absolute/private/data/workbench.sqlite3
python -m research_workbench.runner --config /absolute/private/site.json --port 8099
```

## 二、接口速查

浏览器请求使用会话 Cookie。`PUT`、`DELETE` 需要精确 `Origin`、会话对应的 `X-CSRF-Token` 和 `Idempotency-Key`。PUT 使用 `Content-Type: application/json`。DELETE 无请求体，并提交此次删除的新版本。记录 HTTP 状态码、错误体 `error.code` 和 `error.requestId`、成功写入回执的 `requestId`，以及存在时的 HTTP 响应头 `X-Request-ID`。分别保留这些值，便于查日志和比对重放回执。 [Notes OpenAPI](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/docs/contracts/notes-integration/notes.openapi.yaml) · [Notes 路由](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/src/research_workbench/agent_notes/api.py#L120)

| 用途 | 调用 | 核对字段 |
| --- | --- | --- |
| 会话 | `GET /api/session` | `authenticated`、`member.role`。`csrf_token` 只用于请求 |
| 原文核验 | `GET /api/notes/v1/public-source?dailyReportId=…&anchor=…` | `target`、`highlightText`、`projectionVersion`、`artifactSha256`、`blockPointer`、`start`、`end` |
| 列表 | `GET /api/notes/v1/items?sourceApp=workbench-web&limit=100` | `items`、`hasMore`、`nextCursor`。按需传 `cursor` 和 `includeTombstones=true` |
| 详情 | `GET /api/notes/v1/items/<externalNoteId>?sourceApp=workbench-web` | `version`、`target`、`highlightText`、`noteMarkdown` |
| 新建／编辑 | `PUT` 同详情路径 | `PrivateNoteUpsertEvent`，路径与请求体中的 `externalNoteId`、`sourceApp` 一致，观察 `status`、`noteId`、`version`、`currentVersion` |
| 删除 | `DELETE` 同详情路径 | `X-Note-Version: <当前存储版本+1>`，新删除返回 `status=deleted` |

从测试账号的浏览器 Network 保存一次合法 PUT 的原始 JSON。沿用原文核验返回的 `target` 与 `highlightText`。`anchor` 中的结构指针已经编码，作为 `public-source` 的查询值时用 `URLSearchParams` 或 `curl --data-urlencode` 对完整 anchor 编码。位置使用 Unicode 码点的左闭右开区间。 [前端事件构造](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/src/pages/public-notes-model.ts#L94)

## 三、验收用例

执行后填写 `PASS`、`FAIL` 或 `BLOCKED`。每条记录实际 HTTP 结果和关键字段。浏览器相关用例再附界面证据。版本和删除用例共用一条可丢弃笔记，其他用例使用独立的 `externalNoteId` 和幂等键。

### A. 会话与账号隔离

- [ ] **A1 未登录**。匿名请求 Notes 列表和 `public-source`，应返回 401。登录后用同一报告选区请求，应返回 200。
- [ ] **A2 双账号隔离**。Alice 和 Bob 都以 `researcher` 登录，各自在同一日报保存一条笔记。两边列表和正文抽屉均只显示各自条目。双方用各自会话读取对方测试笔记的详情均应得到 `404 not_found`，自己的详情为 200。
- [ ] **A3 写权限与会话边界**。用 `viewer` 会话读取公共原文应成功，保存新的测试笔记应返回 403。用 `researcher` 会话提交合法新建请求，分别省略 `Origin` 和 `X-CSRF-Token`，每次应得到 403，列表保持无该条记录。浏览器切换账号后检查旧账号的抽屉、标记和草稿均已清除。

### B. 原文核验、保存与重开

- [ ] **B1 保存**。选取已发布报告的同一段内文字，核验 `projectionVersion=public-text-v1`、摘录和位置与前端一致。保存返回 `200 applied`、`version=1`、`noteId` 和 `requestId`。列表与详情保留相同的 `target`、摘录和正文。
- [ ] **B2 刷新与回放**。刷新站点并重新打开抽屉，点击「查看原文」。记录定位链接中的固定 `version` 和选区参数，确认回放到原报告版本、同段落和同范围。
- [ ] **B3 多条角标**。在同一正文块保存两条笔记，关闭并重开抽屉后验证列表和数字角标，点击角标可看到对应笔记。
- [ ] **B4 写入端原文一致性**。在隔离环境中用独立测试 ID 提交一份合法 upsert 的副本，只把 `highlightText` 改成与原文不一致的短文本，预期 `422 validation_failed` 且无新笔记。用另一个测试 ID 核对一个合法格式但越界的选区也返回 422。 [后端原文解析](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/src/research_workbench/public_content_source.py#L103)

### C. 编辑、删除与版本

| 用例 | 请求顺序 | 预期结果 |
| --- | --- | --- |
| C1 编辑 | 从 v1 用新键提交 v2 | `200 applied`，详情 `version=2`，刷新看到新正文 |
| C2 旧版本与同版本冲突 | 当前为 v2，分别用新键提交 v1，或提交正文不同的 v2 | v1 为 `200 ignored_stale`，`currentVersion=2`。不同内容的 v2 为 `409 version_conflict`。两者都保留已保存正文。双标签页都从 v1 开始编辑并先后提交 v2，验证冲突提示、草稿和重新加载动作 |
| C3 删除 | 当前为 v2，用新键和 `X-Note-Version: 3` 删除 | `200 deleted`。详情 404，默认列表消失。墓碑列表有 `version=3`、`operation=delete`、`deletedAt`，且不含正文或摘录 |
| C4 删除版本校验 | 在 C3 前用不同新键依次测试缺头、v1、v2。C3 后用新键再删 v3 | 缺头为 `422 validation_failed`。v1 为 `200 ignored_stale`。v2 等于活跃版本，为 `409 version_conflict`。已删除后再删同版本 v3 为 `200 duplicate`，墓碑版本保持 v3 |

版本判定见 [服务端版本分支](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/src/research_workbench/agent_notes/service.py#L572) 和 [浏览器删除请求](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/src/pages/PublicNotesDrawer.tsx#L409)。

### D. 幂等与删除后重试

| 用例 | 请求顺序 | 预期结果 |
| --- | --- | --- |
| D1 同键同请求 | 同账号、同方法、同路径与查询串、同键、相同请求体字节，连续提交两次 | 两次均为 200，回执 `requestId` 和 `noteId` 相同，列表仅一条。DELETE 重放时还须固定 `X-Note-Version` |
| D2 同键不同内容 | 保持其他参数，改正文后复用 D1 的键 | `409 idempotency_conflict`，已存正文不变 |
| D3a 删除后复用原键 | 删除 D1 的测试笔记后，原样重放 D1 的 PUT | 命中仍保留的原回执时返回 200 及原 `requestId`。随后详情仍为 404，默认列表仍无笔记，墓碑保持原版本 |
| D3b 删除后用新键重试旧版本 | 用新键重发旧 upsert | `200 ignored_stale`，`currentVersion` 仍为墓碑版本，笔记未恢复 |
| D3c 删除后用新键提交更高版本 | 用新键提交墓碑版本 + 1 的合法 upsert | `410 source_deleted`，详情和列表继续保持删除状态 |

写入先查幂等回执，再检查版本和删除状态。对同键请求，用原文件重复发送以保持 UTF-8 字节一致。 [服务端写入顺序](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/src/research_workbench/agent_notes/service.py#L834)

### E. 多日期、专题与固定版本

- [ ] **E1 两天日报**。同一个账号给两天日报各写一条，列表 API 能按同账号取到两条，返回的 `target.dailyReportId` 分属两天，各自抽屉显示对应日期的笔记。
- [ ] **E2 专题报告**。对固定版本专题正文走一次核验、保存、刷新和回放，确认 `topic:<slug>@<版本哈希>` 和原报告一致，回到专题正文与同一选区。
- [ ] **E3 旧版本仍发布**。从同一报告的新版本打开旧版本笔记，界面提示版本不同，点击后打开原固定版本并恢复选区。确认同一报告的其他版本提示与其他日期的过滤行为。
- [ ] **E4 固定版本不可用**。在隔离测试环境准备一条旧版本笔记，再切换到不包含该版本的发布清单。原文核验以及对该来源的新建／更新应为 `404 not_found`。页面显示原版本不可用，保留已保存笔记。列表、详情仍可读，按新版本号删除仍成功。页面不可自动跳到最新报告的近似段落。 [公共来源缺失处理](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/docs/contracts/public-content-selection/README.md#L90)

### F. 字符和载荷边界

- [ ] **F1 中文、emoji、加粗和链接**。选取同段内跨加粗或链接的内容。比较原文核验、详情摘录和回放，确认 emoji 的位置按码点计算，列表预览保持字符完整。
- [ ] **F2 正文长度**。用 50,000 个 ASCII 字符且完整 JSON 小于 131,072 字节，应保存成功。用 50,001 个 ASCII 字符验证前端阻止提交，以及直接 API 在字节上限内返回 422。
- [ ] **F3 请求体字节数**。以 UTF-8 的完整 JSON 字节数计数。用 50,000 码点以内的多字节正文使请求体超过 131,072 字节，直接 API 返回 `413 payload_too_large`。浏览器正常保存应先提示「内容过长」并保留草稿。单独验证收到 413 回包时的编辑器提示。
- [ ] **F4 摘录长度**。用合法测试笔记请求，仅将 `highlightText` 设置为 20,001 码点且仍低于字节上限，预期 `422 validation_failed`。如需验证正向 20,000 码点边界，须有相应长度且可核验的已发布正文块。 [字段上限](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/src/research_workbench/agent_notes/validation.py#L335)

### G. 失败提示

- [ ] **G1 断网或服务不可用**。验证保存失败有提示且草稿保留。另在可控测试环境模拟服务端已经提交、浏览器未收到回执，恢复后用同一草稿重试。比对幂等键、请求体和最终列表，确认仅保存一条。
- [ ] **G2 错误反馈**。分别记录 `409 version_conflict`、`404 not_found`（固定原文缺失）、`410 source_deleted`（删除屏障）及 `413 payload_too_large` 的提示和草稿状态。浏览器异常响应可用本地拦截补测，留证时标记为模拟。

### H. 静态一致性

- [ ] **H1 sealed 站点**。在部署产物目录读取 `workbench-release.json`，核对其中的 `sourceCommit` 和验收提交。运行 `--check` 验证静态清单，启动后检查 `/`、实际加载的静态资源及固定报告路由。构建清单本身由 runner 从磁盘读入，可以不通过 HTTP 暴露。 [静态清单加载](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/src/research_workbench/web.py#L134)
- [ ] **H2 静态预览**。工作台模式未启用时，阅读可用，笔记抽屉、选文添加笔记入口和角标不显示。

### I. 回归

- [ ] **I1 原有私人笔记**。在 `/#/workbench` 验证原有私人报告笔记的列表、编辑和删除。
- [ ] **I2 前端检查**。重跑相关 Vitest 套件和 `npm run build`，记录实际提交、完整命令和通过数。
- [ ] **I3 后端检查**。在仓库根目录运行以下命令，记录通过数和失败项。服务端集成测试覆盖真实 Notes 路由及临时库，实际部署和浏览器结果分别留证。 [Notes API 测试](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/tests/test_notes_memory_and_rbac_api.py#L1648) · [公共来源测试](https://github.com/Anjiangy/auto-research-report-website/blob/9b09e334150cf8e3afcd7677e4d457ed2af391d4/server/tests/test_public_content_source.py#L139)

```bash
cd server
python -m pytest tests/test_notes_memory_and_rbac_api.py tests/test_public_content_source.py tests/test_notes_hardening_regressions.py -ra
```

## 四、已知限制

- Notes 列表以账号和 `sourceApp` 为范围。公开阅读器最多取 10 页、每页 100 条，再根据报告身份过滤。验收多日期时，同时保留列表原始响应与两个页面的抽屉证据。
- `color="none"` 的笔记有列表条目与角标，底色不显示。同一正文块的笔记合并到一个数字角标。
- 历史交接仍记录三项后续工作，包括完整焦点陷阱、服务端报告筛选、浏览器并发冲突自动化。

## 五、留证模板

| 服务端完整 SHA | sealed `sourceCommit` | schema | 测试账号／角色 | 报告版本及 `artifactSha256` |
| --- | --- | --- | --- | --- |
|  |  |  |  |  |

| 用例 | 层级 | 结果 | HTTP／业务状态 | 请求与回执 ID | 证据或阻塞原因 |
| --- | --- | --- | --- | --- | --- |
|  | API／浏览器／自动化 | PASS／FAIL／BLOCKED |  |  |  |

对失败用例保留触发步骤、请求方法与路径、脱敏后的关键字段及日志时间。截图、Network 和日志摘录去除 Cookie、令牌、口令、测试之外的个人内容。部署验收以目标环境的 API 与浏览器记录为准。

## 六、快速自检

先对匿名状态做自检。登录后使用各自的 Cookie jar 重跑列表，预期 200。

```bash
BASE=http://127.0.0.1:8099
curl -sS -i "$BASE/healthz"
curl -sS -i "$BASE/"
curl -sS -i "$BASE/api/session"
curl -sS -i "$BASE/api/notes/v1/items?sourceApp=workbench-web&limit=5"
```

在 Bash 为两个已注册的测试账号建立独立会话。密码经终端输入，Cookie jar 存在权限受限的临时目录。随后的原文核验和写入使用同一个账号的 jar 与 CSRF token。

```bash
umask 077
JARS=$(mktemp -d)
login_notes() {
  local username=$1 jar=$2 password
  read -rsp "$username 密码：" password
  printf '\n' >&2
  printf '%s' "$password" \
    | python -c 'import json,sys; print(json.dumps({"username":sys.argv[1],"password":sys.stdin.read()}))' "$username" \
    | curl -fsS -c "$jar" -H "Origin: $BASE" -H 'Content-Type: application/json' \
        --data-binary @- "$BASE/auth/local/login" \
    | python -c 'import json,sys; print(json.load(sys.stdin)["csrf_token"])'
}
TOKEN=$(login_notes alice "$JARS/alice")
BOB_TOKEN=$(login_notes bob "$JARS/bob")
JAR=$JARS/alice
```

`REPORT_ID`、`ANCHOR` 和 `NOTE_ID_ENCODED` 来自浏览器的合法测试请求。新建操作先选用独立的测试 ID 和幂等键。验证原样重放时保持两者及文件字节一致。

```bash
curl -sS -b "$JAR" -G "$BASE/api/notes/v1/public-source" \
  --data-urlencode "dailyReportId=$REPORT_ID" \
  --data-urlencode "anchor=$ANCHOR"

# note-event.json 保存合法 PUT 的原始 UTF-8 请求体
curl -sS -i -b "$JAR" -X PUT \
  -H "Origin: $BASE" -H "X-CSRF-Token: $TOKEN" \
  -H 'Content-Type: application/json' -H "Idempotency-Key: $KEY" \
  --data-binary @note-event.json \
  "$BASE/api/notes/v1/items/$NOTE_ID_ENCODED?sourceApp=workbench-web"
```

## 七、本次验证记录（2026-12-05）

WSL Ubuntu 22.04，Python 3.12.16，Node.js 22.22.0。服务端与 sealed `sourceCommit` 均为 `9b09e334150cf8e3afcd7677e4d457ed2af391d4`。本地 runner 使用独立 SQLite 数据库，首次初始化后迁移至 `workbench_schema_version=4`。测试账号 `notes-alice` 和 `notes-bob` 均为 `researcher`，由本地注册接口分别创建。

| `dailyReportId` | `artifactSha256` | 已核验选区 |
| --- | --- | --- |
| `daily:2026-11-29@4e2bb8584d6d75088ac0ac7ae3b19b46beb21c790578edf9e3a675890a543069` | `4b14337e92f1db6b05820b48e15aa9ff442440a5a7d5648d0eaffabacd4f1e9b` | `/intro/0` `[0,12)` |
| `daily:2026-11-30@f8a202d3b73b64810f26b933ef7e91e9d498e84a037e3a7a85687a9682f7a9f2` | `c969bf91b73e6374a493b15472b472c59d49ec2a844b361af8b1d8ac3cfd4719` | `/intro/0` `[0,12)` |
| `topic:aclgraph@74b1b63d799c5c3800d493578b829c19d2cc7ba30db2148de620440063b3ab3d` | `8227c8b8a753b716576509a0e34f4eede7ba65b711a8b44af79f09e2a8dcdd45` | `/abstract` `[0,12)` |

| 用例 | 本地实测 | 关键响应体 ID |
| --- | --- | --- |
| A1–A3 API | 匿名请求 401。双方列表和详情相互隔离，跨账号详情 404。分别缺少 Origin／CSRF 的写请求返回 403 | 跨账号详情 `5c9403a7-f1e6-4a8c-b7ea-d7eaf7b2d36e` |
| B1、B4 API | 三份原报告的选区核验均 200，返回的文件哈希和字节一致。保存 `200 applied`，不一致摘录 `422 validation_failed` | 保存 `97dd08ac-9b5f-4929-87e7-d021b89e7d22`，无效摘录 `2cff579c-8f47-41bc-bf68-2aaade89b330` |
| C1–C4 API | 确认版本递增、过期请求忽略、同版本内容冲突、v3 删除、最小墓碑及重复删除 | `409 version_conflict` 为 `aafb07b8-a637-4021-9a9f-c461979364bd`，删除为 `84efe8bd-c08f-40ee-a0d4-3b1942f93d4e` |
| D1–D3 API | 同键同字节返回原回执，同键不同内容 409。删除后原键返回原回执，新键旧版本被忽略，新键更高版本 410。默认列表与详情均保持删除状态 | `409 idempotency_conflict` 为 `20fa303f-9fda-4e70-8561-c2d3e7cc81fa`，`410 source_deleted` 为 `19ff9b4e-8abf-4ca5-9ad3-6fb49413a5d6` |
| E1、E2、E4 API | 两天日报与专题笔记均成功保存，列表的三个 `target.dailyReportId` 各自正确。缺失版本的核验和新建均 404 | 缺失版本核验 `27628640-2162-4671-a417-7c50dc0258f6` |
| F2–F4 API | 50,000 ASCII 保存成功，50,001 ASCII 与 20,001 码点摘录返回 422，超 128 KiB 返回 413 | `413 payload_too_large` 为 `0f1ea741-a366-4d8e-9b90-7f0c727bec36` |
| H1 | sealed 构建与 runner `--check` 通过，首页及两篇固定日报文件 200，内部清单 URL 404 | 磁盘清单为上方验收 SHA |
| I2 | `public-notes-model`、`public-notes-drawer`、`public-content-source`、`topic-report` 四个 Vitest 文件共 66 项通过 | — |
| I3 | 三个后端测试文件共 498 项通过。环境输出两条依赖弃用提示，分别来自 OpenTelemetry 和 Starlette TestClient | — |

当前记录来自本地测试账号和真实 HTTP runner。目标部署的浏览器验收待执行，重点包括跨版本回放、旧版本下架后已有笔记管理、错误提示与草稿保留，以及切换账号后的页面状态。第三节的清单可直接用于逐项留证。
