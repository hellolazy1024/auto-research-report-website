# 社区研报网站

本仓库用于 WMASTER123 的公开内容反馈开发，起点为 KazzeMaru 网站代码。查看[反馈开发计划与进展](docs/contracts/content-feedback/PLAN.md)和[接口与联调说明](docs/contracts/content-feedback/README.md)。

主站：[社区研报与研究工作台](https://workbench.sage.org.ai/)。最新日报、技术专题和研究查询请使用此入口。

[GitHub Pages 公开档案镜像](https://lab.sage.org.ai/auto-research-report-website/)继续保留，用于公开内容浏览。

## 私人研究工作台后端

本仓库同时交付公开网站前端与独立运行的网站Python后端。公开GitHub Pages只提供公开内容；
私人工作台由server/src/research_workbench运行，同域提供页面、GitHub回调和浏览器API。
账号、准入、两个上限、唯一用量账本、研究/多报告归属及全部读取权限均由网站后端校验。
本仓库另含独立执行包 engine/src/research_execution，只接受网站服务器的受信执行请求，浏览器不直连引擎。
执行包复用固定且未修改的日报原研究程序；独立安装、运行及迁移来源见 [engine/README.md](engine/README.md)。
日报程序固定为 `intellistream/auto-research-report@0fdf0d94b6e70a2d672dd883ca0b0ee8c83a5936`。
Website 与执行包使用独立 Python 环境；实际双 TCP 集成以 `RESEARCH_ENGINE_PYTHON` 指向执行包环境。

独立安装、运行、内部契约及保留现有数据/会话的安全迁移步骤见[server/README.md](server/README.md)。
前端继续使用根目录Node22工具链；Python网站后端无需安装SAGE或导入上游账号包。
不要将OAuth、内部服务器凭据、SQLite或私人报告放入public、VITE变量或Git。

展示社区每日研究报告（`auto-research-report` 的产物）。本仓库交付公开展示前端与私人研究工作台后端；实际研究生成由受信内部引擎执行。

负责人：Changwu Li / @Li-changwu。日报归档对应 issue #45、#51—#53，支持只读展示和显式导入。三组设计评审、生产接入和发布验收状态以对应 issue 为准。

## 启动

需要 Node.js 22。仓库已包含发布版日报的网页数据，本地启动不需要模型密钥或 Python 环境：

```bash
npm ci
npm run dev
```

访问终端打印的地址（默认 http://127.0.0.1:5173/ ） 。首页按推理环节展示真实日报中的 PR，点击「日报档案」可阅读已发布的日报。历史 Word 原件在 [GitHub Release](https://github.com/intellistream/auto-research-report-website/releases/tag/word-report-preview-20261023-20261108) 提供下载。

`npm test` 验证版本、日期、正文、身份、图覆盖、安全链接、产物哈希和运行身份；`npm run build` 执行 TypeScript 检查及静态构建。静态结果在 `dist/`，用 `npm run preview` 预览，不能双击 `index.html` 代替 HTTP 服务。使用 HashRouter，刷新与深链接无需额外的服务器回退配置。

## 页面

### 负载分析

点击全站顶栏「技术专题」右侧的「负载分析」，即可打开同站的 `workloads/index.html`。原站的诊断概览、关系图、类内分析和分布视图源码在 `workloads/`，与研报门户一起执行 `npm run build`，产物位于同一个 `dist/`。本地用 `npm run dev` 即可浏览，两页共用站点端口。

展示数据来自 [负载与 MOD 证据仓](https://github.com/intellistream/llm-workload-mod-evidence/tree/aba5b7de8c2056dd9b42c275cb22cbc3f2d8f095)。`public/workload-data/catalog.json` 记录已导入的批次、版本与结果摘要。需要更新数据时，运行 `python scripts/import-workload-bundles.py <原仓检出目录>`；常规构建直接使用仓内数据。原站源端接入、任务派发和私有日志读取依赖采集端，本页只提供已导入观测的浏览与下载。

### 研究查询

公开站的“研究查询”进入固定 HTTPS 工作台；工作台在同一个网站后端提供页面、
GitHub 回调和浏览器 API。管理员开通后，成员登录即可新建多项本人研究，在同一研究中
多次生成报告并保留旧报告。退出、停用和所有格式读取均由网站后端校验；普通成员路由
始终校验本人归属。Archive v3 仅通过显式、审计的管理员只读路由提供未删除研究记录及
在线/冷归档报告的监督读取，不提供管理员修改/删除他人内容的旁路，所有者删除立即对所有角色生效。
Personal Agent 的私人对话与记忆不在此监督范围内。旧匿名任务链接只显示封存说明，不认领为当前成员的历史。

工作台的独立安装、配置检查、运行和迁移步骤见 [server/README.md](server/README.md)，
前端构建与发布边界见 [docs/workbench-release.md](docs/workbench-release.md)。使用
`node scripts/build-workbench.mjs --output /absolute/new/web` 创建带准确版本回执的工作台，
再由网站 Python 后端同域提供；普通 `npm run dev` 仍用于公开网站。

公开档案镜像使用 `VITE_WORKBENCH_MODE=public`，`VITE_WORKBENCH_ORIGIN` 设置为
主站 origin `https://workbench.sage.org.ai`。内部引擎 origin、服务器凭据、OAuth 和模型配置只留在私有服务配置，
不放入 VITE 或公开构建。网站后端使用受认证的持久内部协议调用研究引擎；浏览器不直连引擎，
不通过临时隧道发现、跨域代理或旧匿名接口回退。

### 公开选文预览

`VITE_PUBLIC_SELECTION_PREVIEW=true` 可在 `VITE_WORKBENCH_MODE=public` 下独立开启选文界面，无需部署后端。
支持已接入的日报正文和固定版本专题报告：选取同一段内的文字、展示选文、复制固定版本定位链接、重新打开链接回放选区。
保留右侧面板、窄屏入口和淡入淡出效果；核验按钮禁用并提示预览状态，不开启登录会话、后台核验或私域保存。
研究查询的私人报告及尚未接入的专题导引不在该开关覆盖范围内。真正的工作台仍使用 `VITE_WORKBENCH_MODE=enabled`，其核验流程不受预览开关影响。

GitHub Pages：开发 fork `KazzeMaru/auto-research-report-website` 默认开启选文预览，合并到 `main` 后自动构建部署。
组员直接访问 `https://kazzemaru.github.io/auto-research-report-website/#/reports/latest`，无需下载代码、安装依赖或运行本地服务。
其他仓库默认关闭；可在 **Settings → Secrets and variables → Actions → Variables** 新增 Repository variable：
名称 `VITE_PUBLIC_SELECTION_PREVIEW`，值 `true`，然后运行 **Actions → Website → Run workflow → main**。
工作流保持 `VITE_WORKBENCH_MODE: public`。显式设置变量为 `false` 后重新构建可关闭预览，包括上述开发 fork。
这是构建时开关，修改变量后必须重新构建，不能只刷新旧页面或仅重试旧部署步骤。

本地 PowerShell：

```powershell
$env:VITE_WORKBENCH_MODE = 'public'
$env:VITE_PUBLIC_SELECTION_PREVIEW = 'true'
npm run dev
```

### 贡献者

首页主导航的“贡献者”进入 `/#/contributors`，展示曹哲（xmdhb）、Changwu Li（Li-changwu）和 ruicheng（KimmoZAG）的介绍与 GitHub 主页。姓名、头像和个人签名来自公开 GitHub 资料；项目贡献介绍依据本仓库 README 与提交记录。三位当前均未在 GitHub 公开资料中填写独立个人网站。

展示资料维护在 `src/pages/Contributors.tsx`，后续可在此补充经本人提供的简介和个人主页。页面按需加载，不依赖日报目录成功加载或运行时 GitHub API 请求。

### 首页累计方向分布

首页在现有的每日柱状图和方向热图之后、推理流程之前，增加“累计 PR 方向占比”。支持“整体／社区对比”切换：整体显示所选来源的累计结构，社区对比用同色、同分类顺序的环形图并排显示 vLLM 与 vLLM Ascend，各按本社区总数计算比例。进入对比会显示全部来源，日期范围保留；选择单一来源时显示该来源的整体分布。

累计分布与首页趋势、流程图共用已加载的 `flow-index.json`、来源和日期筛选。沿用首页去重后的主 PR 口径，不额外读取日报正文或按审核状态排除条目。当前 17 份日报有 384 个主 PR（vLLM 237、vLLM Ascend 147）；仅作正文引用的前置 PR 不单独加入首页计数。分类沿用原文一级标题，分类不一致和未识别方向仍保留在分母中；空范围不补数据。

不再提供独立统计页或导航入口，时间趋势与具体 PR 沿用现有首页。

### 章首导语与当日聚焦

网站直接复用上游已经交付的章首导语，不调用模型，不再要求另生成一份问题总结。

- 结构化日报：内容章读取daily-report/0.4的chapters[].intro，原样保存在网站sections[].intro字段，并写入flow-index的intro。原导语段落保留在归档并标为已投影，阅读页只显示一次链接。
- 只有Word时：从第三至第十一章标题后、首个分组或条目前唯一的普通文字段落提取导语，不添加也不识别另一套总结标记。多段歧义、链接段、条目/分组内文字不推断为导语；已知失败/空章说明留在正文，不冒充关注句。第一、二章不是内容章导语，不从完整归纳或流程说明中另抽一句。
- 两条路径共用flow-index.json.chapters，保留day/version/stage/title/intro/sources/workIds。只索引当前版本；来源和依据从原章实际条目机械提取，空章不会成为有PR依据的关注点。结构化视图采用pipeline-report-view/3版本域，避免旧投影与新投影使用同一版本身份。
- 首页下方当前板块详情及日报章首显示“当日聚焦：”文字链接，绑定对应日期、版本和章节。首页省略原句开头“本章收录 N 项更新，涉及”“本章关注/涉及”“本节关注/涉及”这几类固定引导语，直接展示实际内容；阅读页与归档保留完整章首原句。上方全图与选择按钮保持简洁，不另列来源/版本说明。日期和单社区筛选继续要求整章依据匹配，不拼接多日结论，不从条目正文造句。没有可用导语时保留缺失状态与实际PR。

启动、测试及构建不生成总结或改写公开数据。对已导入的日报，可显式重新提取归档中已有的普通章首段落，并重建首页导语索引：

```bash
python3 scripts/import-docx.py --refresh-intros --output public/word-reports
```

该操作只补充导语字段及对应段落标记，不新增日期或版本，不改正文、来源、流程图和原件。测试使用临时目录与隔离的固定样例。导入器和前端检查可执行：

```bash
python3 -m unittest discover -s scripts
npm test
npm run build
```

### Word 日报本地预览

需要 Python 3.9+。导入器接受单份 DOCX、包含日报的目录或 ZIP。

```bash
python scripts/import-docx.py "/path/to/daily-reports.zip"
npm ci
npm run dev:docx
```

打开 `http://127.0.0.1:5173/#/` 查看推理流程总览，按来源和日期筛选 PR。选择流程节点后，可在下方按标题或 PR 编号搜索并翻页，点击条目跳到对应日报正文。首页只读取日报目录和独立的 `flow-index.json`，正文按需加载。已有本地数据可重跑导入命令补建索引。「研报阅读」打开最新一期，「日报档案」可切换日期。导入器将网页数据、正文引用的 PNG 和 Word 原件存到仓库旁的 `../work/docx-preview/`。普通开发模式和生产构建仍使用仓库的 `public/`。

文件名须以 `YYYYMMDD.docx` 结尾，并与正文日期一致。解析沿用日报的十一章模板、原有分组、正文段落和链接。同一份文件再次导入会保留现有版本和正文，刷新章首导语及首页索引；同日新内容会追加为修订版。无法识别主来源的条目会保留正文和链接，并在导入时标为待核对。

### 旧版样例入口

用 `npm run dev -- --mode legacy` 查看原先基于上游 JSON 契约的站点和样例。以下是旧版路由。

- /#/：优化方向首页；按一级标题显示累计 PR 占比、各方向数量/占比趋势、方向一览及对应真实 PR。审核和运行信息折叠在数据说明中。
- /#/reports：日期档案；保留真实与合成记录，搜索标题/日期/PR，按来源、状态、章节和日期筛选。
- /#/reports/normal：完整合成报告，十一章目录、八位置图、正文、来源入口和同版本下载。
- /#/reports/pending：待核查和临时位置混合样例。
- /#/items/:reportId/:encodedWorkId：对应报告版本内的条目与来源，显示证据及核验信息的缺口。
- /#/runs/:reportId：交付条目和可用程序检查；没有执行的发现/分析不显示为成功。
- /#/reports/empty、not-generated、failed：明确标记为合成的其他状态演示。

## 数据与安全

默认网站读取 `public/word-reports/`。其中包含日报目录、轻量 PR 索引，以及各版本的网页正文和流程图。Word 原件单独通过 Release 分发。更新发布数据时运行：

```bash
python scripts/import-docx.py "/path/to/daily-reports.zip" --web-only --output public/word-reports
```

提交生成的 `public/word-reports/` 改动并合并至 `main` 后，现有 Pages 工作流会将其随网站部署。以下数据契约说明适用于旧版样例。

`public/data/catalog.json` 是站点索引，`public/data/<report-id>/` 是单个报告版本的产物（报告 JSON、Markdown、Word、PNG、运行信息）。索引中的每个产物都带 SHA-256，前端下载前会校验；校验失败拒绝使用该版本。

前端复用 `schemas/DailyReport.schema.json`（上游 `auto-research-report` 中 `examples/daily-report/DailyReport.schema.json` 的副本），额外校验日期、合成标志、章节顺序、唯一身份和编号、正文完整性及图位置覆盖。上游契约变更时需同步此副本。

展示内容通过 React 转义；不启用来源 HTML 或自动加载外部图片。来源链接只允许无凭据的 HTTP(S)，下载只允许交付清单中 `/data/<report>/<file>` 下的文件。

已展示工程条目（含 needs_review）按上游章节填图一次，论文不填图。临时位置沿用 location_basis 并标明仍待分类核验。条目位置、正文交付、人工核查及发布状态分别显示。原始报告文件不被重写。

逐项来源核验可通过 `scripts/review-report-entries.py` 追加修订版本。审核决定必须绑定原报告的 `source_version`，逐项提供 `day`、`number`、`workId`、`status`（`passed` / `corrected` / `unverified`）、具体 `reason` 和包含原 PR 的 `source_urls`；正文修改放在 `changes` 中。先不带 `--publish` 检查，再用 `--reviewer Codex --reviewed-at <带时区时间> --publish` 保存。分类修改还须通过 `--figures` 提供已经核对的新流程图。旧报告和原始链接保留，新页面显示各项结论与核对依据，证据不足的条目继续标记待核对。

导出数据不包含模型提示词、完整归档、密钥或原始异常。本仓库是 public 仓库，提交进 `public/data/` 的内容会公开可见。

## 部署

[Website](.github/workflows/pages.yml) 负责 GitHub Pages 公开档案镜像，发布链为 `backend → build → sync → deploy`：
独立后端检查与 wheel 打包/隔离安装检查通过后，执行 `npm ci → npm test → npm run build`，
在 `main` 部署到 GitHub Pages；PR 只做检查不部署。常规构建还在仓库外校验私人工作台产物与回执，
不覆盖公开 `dist/`；日报发布因导入会修改归档而跳过此私人打包检查。常规构建无需同步时 `sync` 跳过，
`deploy` 仍可执行。网站与本仓库引擎的集成测试属于独立的 [Engine Integration](.github/workflows/engine-integration.yml)，
不会成为公开网站或日报发布的依赖。

Phase 0 的唯一演进基线、域名/权限/隐私边界和后续存储/Agent 接口见
[基线与收敛契约](docs/contracts/baseline-and-convergence.md)、
[域名、认证与隐私契约](docs/contracts/domain-auth-rbac-privacy.md)、
[存储与 Agent 契约](docs/contracts/storage-and-agent-contracts.md)。

公开档案镜像首次部署前需在仓库 Settings → Pages → Source 选择 “GitHub Actions”。镜像位于 `https://lab.sage.org.ai/auto-research-report-website/`，构建时保留 `VITE_BASE_PATH=/auto-research-report-website/`。主站 `https://workbench.sage.org.ai/` 使用根路径 `/`，由工作台构建脚本设置；镜像与主站继续沿用各自现有的发布方式。

右下角的「AI 提问」使用 [研报助手后端](https://github.com/intellistream/auto-research-report-super-intelligence-backend)。在仓库的 Actions variables 中设置 `VITE_CHAT_API_URL` 为完整的 HTTPS 接口地址（含 `/api/chat`），然后重新运行 Website 工作流。开发环境默认请求 `http://127.0.0.1:8765/api/chat`，也可通过同名环境变量指定地址。

## v2.0 系统日报

系统日报覆盖北京时间已结束的自然日，来源为 vLLM 和 vLLM Ascend 的当日合入 PR。网站接收运行目录中的 `manifest.json`、`report.json`、`flow.png`。这三个文件须来自同一次生成。

### 预览与复核

在网站工作目录执行以下命令，将路径和日期替换为本次运行的值。预览写到仓库外。

```bash
python scripts/import-pipeline-report.py /path/to/daily-report --expected-day YYYY-MM-DD --output ../work/pipeline-preview/word-reports
npm ci
VITE_DAILY_REPORTS_DIR=../work/pipeline-preview/word-reports npm run dev:pipeline
```

在 PowerShell 中，先运行 `$env:VITE_DAILY_REPORTS_DIR = (Resolve-Path ../work/pipeline-preview/word-reports).Path`，再运行 `npm run dev:pipeline`。

在预览页核对日期、章节、PR 编号、原文链接和流程图，沿用 v2.0 的发前复核。复核时记录检查命令给出的 `bundle_sha256`。内容修订后，对新产物重新检查并记录新摘要。

```bash
python scripts/import-pipeline-report.py /path/to/daily-report --inspect
```

### 首期发布

网站维护者可从最新的 `main` 建立发布分支，导入已复核的同一份产物。

```bash
python scripts/import-pipeline-report.py /path/to/daily-report --publish --expected-day YYYY-MM-DD --reviewed-sha256 REVIEWED_BUNDLE_SHA256
python -m unittest discover -s scripts
npm test
npm run build
```

提交 `public/word-reports/` 的变更，合并后由现有 Pages 流程部署。新日期成为该日期的当前版。同日新版本追加为修订版，原有当前版继续生效。需要将修订版设为当前版时，显式传入 `--promote`。

首期上线后，核对公开目录、日期页、一个 PR 深链接和流程图。重跑同一份产物，确认版本数和当前指针相同。再抽查既有日期的链接。

### 工作流发布

上游私有仓库 `main` 分支的生成任务成功后，提供名为 `daily-report-web-bundle` 的 Actions 产物。
网站维护者在网站仓库配置 `DAILY_REPORT_ARTIFACT_TOKEN`；
[`.github/workflows/pages.yml`](.github/workflows/pages.yml)（**Website**）中的日报运行验证与产物下载
需要该 token 对上游仓库的 **`Actions: read`** 权限。网站工作流的写入和 Pages 部署分别使用网站仓库自身的运行身份。

独立且不阻塞发布的 [`.github/workflows/engine-integration.yml`](.github/workflows/engine-integration.yml)
（**Engine Integration**）安装本仓库的 `./engine[dev]`，并将固定且未修改的日报程序
`intellistream/auto-research-report@0fdf0d94b6e70a2d672dd883ca0b0ee8c83a5936` checkout 到 `.test-producer`，
因此同一 token 还须具有上游仓库的 **`Contents: read`** 权限；只有 `Actions: read` 不足以跨仓库 checkout。
网站 `server[dev]` 安装在 `.backend-venv`；`.test-producer[api]` 与 `./engine[dev]` 安装在独立的
`.engine-venv`。两个环境分别执行 `pip check` 并校验包隔离；执行包环境另运行 `verify_producer()`。
实际双 TCP 测试通过
`RESEARCH_ENGINE_PYTHON` 使用执行包环境。
可手动运行；同仓库 PR 自动运行仅在 `vars.ENABLE_ENGINE_INTEGRATION == 'true'` 时启用，
且只关注 `engine/**`、`server/**` 与该工作流路径；fork PR 跳过此集成 job。
被启用的检查缺少 token 或权限不足时会明确报错，不会静默漏测。
此可选检查不得设为公开发布的必需门禁；`pages.yml` 的 `backend → build → sync → deploy` 与它解耦，
缺少 `Contents: read` 不阻塞公开网站/日报发布。独立 `backend` job 无需上游 token 或
`RESEARCH_ENGINE_PYTHON`，显式排除 `server/tests/test_site_engine_integration.py`。

复核完成后，在网站仓库的 **Website** 工作流中选择 `main` 并手动运行，填入上游 `source_run_id`、`report_day` 和已核对的 `reviewed_sha256`。三项均留空时执行网站常规重建。工作流只在导入、测试和构建通过后同步档案。同步和 Pages 部署在同一次运行中完成。部署后工作流核对线上版本、当前版 PR 索引和流程图哈希。

失败可在修复原因后用相同参数重新运行。首次公开发布验收通过后，再启用上游每日生成调度。

## 技术专题

### 流水线优化专题

专题原名“流水线重排”，现统一展示为“流水线优化”；继续使用原路径，保留既有问题和卡片深链接。新增 StreamEP（SOSP 2026）完整解读，围绕局部通信拖尾经整批同步扩大为等待的问题，说明异步推进、自然聚批和实现条件。

新增 /#/topics/pipeline-reordering 导引及 ?view=analysis 专题剖析，沿用 ACL Graph 的问题卡片、搜索、来源详情与深链接。导引采用连续版本：三种流水的范围说明、完整执行链、阶段交接、主机协同、算子间流水、整体组合及材料入口；六个章节同页保留。固定 A/B 两个微批与 S1/S2 两个模型阶段，阶段图区分 P2P 交接，算子图采用 C1→K→C2；时间为教学单位，不是实测。

剖析按用户选定的原③、②、④、⑥排列，重新编号为 1–4：并发争用、串行等待、跨设备交接、交错执行中的缓冲复用。主剖析包含四个问题、五篇论文和七条工程 PR，不再按三个执行范围分组。原①、⑤保留为导引工程案例，可继续打开原有详情，不计入本轮剖析统计；另有四份相邻边界参考。每题使用“背景与场景—现有工作与进展—研究机会”、关键判断和标准摘要卡片。问题与卡片身份、正文和来源保留，旧分类、问题及卡片地址继续兼容。冻结材料位于 src/pages/pipeline-reordering-data.json，展示选择和链接解析由 pipeline-reordering.ts 维护；来源边界见 topics/pipeline-reordering/README.md。


导航「技术专题」读取 `public/word-reports/topics.json`。ACL Graph 技术专题提供导引（默认入口）、综述（`?view=paper`，含同版 PDF、HTML、LaTeX、BibTeX、Markdown 与源码 ZIP）和动态报告（`?view=report`）。动态报告可展开 PR 趋势、可筛选的 PR 索引、具体分析和版本记录。旧 `?view=evidence` 链接转到动态报告的 PR 与趋势，旧取材附录链接继续定位到 PR 索引。推测解码提供 PR 索引、筛选与日报回溯入口。

技术专题从后端独立构建。取材复用此仓库的日报归档，论文及原始 PR 核验进入专题研究稿。后端 `build-topic-reports` 写入冻结的 `topic-reports/<id>/<version>/`，然后更新 `topics.json`。上游使用 `topics/README.md` 中的命令构建；站点提交索引及新增版本目录后，现有 Pages 构建即可发布。发布前执行 `python -X utf8 -m unittest discover -s scripts`、`npm test` 和 `npm run build`，覆盖索引、历史链、资产 SHA-256 及页面路由。

独立的学术稿使用 `scripts/import-academic-paper.py` 产出冻结资产和候选索引。当前正文以其稿件标识和资料截止日期引用；动态报告更新时继续提供此学术快照。

ACL Graph 的问题路线、证据判断与研究反馈由 [`topics/aclgraph/survey.json`](topics/aclgraph/survey.json) 维护，经 `python scripts/import-topic-survey.py` 校验并原子导入。前端消费导入数据，报告/论文更新后从当前报告结构提供导读，避免固定版本的前端摘要失效。`npm` 的开发、测试和构建入口会检查源与索引一致；新版本已移除旧导读时，校验明确提示待复核，允许使用当前报告结构正常构建。相同版本未导入、仍发布旧版本导读及错误引用继续阻止构建。维护字段、证据时间口径和更新步骤见 [专题维护说明](topics/aclgraph/README.md)。

## 旧版 JSON 数据导入

旧版页面的数据由上游仓库的导入脚本产出，需要该仓库的 Python 环境（校验复用 `sage_vllm_daily` 的 DailyReport 模型与组装完整性检查）：

```bash
# 在上游 auto-research-report 仓库根目录
.venv/bin/python scripts/site/import-report.py \
  --report-dir /实际运行目录/daily-report \
  --public-dir ../auto-research-report-website/public/data
```

脚本核对 manifest 中的文件哈希、身份、正文、章节及图号，只写入白名单字段，然后更新索引。提交 `public/data/` 的改动并推送 `main` 即可发布；导入是幂等的，相同版本不重复新增，内容冲突直接失败。

## 统计口径

统计实现位于 `src/statistics.ts` 和 `src/optimization.ts`，页面在 `src/Dashboard.tsx`，SVG 图表在 `src/OptimizationCharts.tsx`。仅读取 synthetic=false 的索引和报告，工程正文条目及待处理 PR 清单均计入，按 work_id（仓库+PR 编号）去重；同一 PR 的多版本只计一次。论文不并入 PR 总量。待核查和分析失败都不排除；未标记待核查不等于审核通过，多版本审核标记冲突单列。

优化方向直接沿用研报第三至第十章的一级标题：服务启动与模型准备、请求接入与调度、Prefill 输入上下文处理、P/D 分离部署的缓存交接、Decode 常规生成、推测解码、输出返回与状态更新、资源回收与缓存保留。前两章概览和位置图不作为方向，论文另列。临时分类仍计入交付章节并标记待核实；没有章节的待处理 PR 计入“待分类”，同一 PR 多版本章节冲突计入“分类不一致”，两者均保留在占比分母中。网页不按标题关键词重新分类。

环图显示当前来源/日期范围内累计 PR 的去重占比。趋势图按每个已交付报告日期内去重，同一 PR 跨日可以分别出现；支持数量和占比切换、图例显隐以及来源和起止日期筛选。点击环图或方向一览可筛选下方 PR 明细，但不改变图表占比分母。只有一个日期时只显示真实数据点；缺少日报的日期不补零，折线断开。真正空报告的数量为零，占比分母为零时显示未知。方向一览仅比较最近两个连续报告日期，占比变化使用百分点。

运行数据不完整时失败数量显示未知，报告加载失败时显示统计不完整，不以示例兜底。首页不加载合成报告，档案及示例详情保留。点击左侧品牌或顶栏“社区研报”均返回首页。

## 已知范围

本版支持统计首页、阅读与归档、下载、显式导入日报和研究查询。浏览器 UI 检查与上游交接说明见上游仓库的 `docs/website-preview.md`。

## 组内 MOD 与社区进展对照

导航“组内 MOD”（/#/group-mods）读取独立的冻结数据，不依赖日报目录加载成功。可按环节、类型、名称/问题/维护者/PR 编号、对照状态筛选；目录优先展示有据关联，直接露出具体仓库、PR 编号、准确中文释义和机制差异，再进入完整对照。技术专题及首页环节提供回链，全站搜索包含 MOD。

首份数据取材于 2026-11-26 的官网公开发布链：website 1a4dd5a8959627bb4d74f14fb51599a32314e2a9，benchmark publication 5b536e91f2e864bc0235832bd6c58ed8cd771d5e，visibility policy 9574380a21e9d62eb157da16be755692ce60b24a。主统计为 38 个 MOD（27 运行时、1 连接器、10 工具）；4 项外部参照、11 项待核查、29 项当前目录中的排除项不计入。方案本地审计另保留 1 项旧目录退役条目，不将它补回当前公共目录。

资格按公开投影中的 component.id、正式 MOD kind、implemented/implemented_restricted 生命周期、组内归属判定；性能标签不能覆盖生命周期。仅名称相似不构成有依据关系，维护者不自动等于项目负责人。8 条有依据的方法/边界对照、2 条候选，覆盖 7 个 MOD（其中 6 个有依据对照）；其余 31 个明确标为尚未完成社区方法对照。当前为 6 个后续研究假设和 1 个附属验证待办，均未运行实验，迁移收益均未验证。

主界面围绕具体 MOD—PR 对照：直接显示双方进展、关联依据、同维度机制差异、固定版本代码位置及对组内研究的意义。候选线索收在次要位置，不计有据对照。后续研究以 purpose=research 记录，必须有 supported 的具体 PR 和完整推理依据；purpose=verification 可独立于 PR，放入附属验证待办。Core 窗口级生效核查不再关联 #21191。

版本与记录收进来源与口径；旧 /group-mods/changes 和 view=history 链接继续有合理落点。导入、文字和研究假设修订不当作已完成的技术进展。环节占比仍按所看版本的全部 MOD—环节关联次数计算，同一 MOD 可跨多个环节。

维护输入在 data/group-research/curation.json 与 sources.lock.json。原始来源及论文全文保留在本地资料区，不整包提交。显式导入需要两组本地来源：

- --source-dir：官网公开投影文件，包括 data__ecosystem.json、data__mod-taxonomy.json、data__plugin-workshop-metadata.json、data__benchmark-source-manifest.json，以及前后两份 deployment-provenance.json / deployment-provenance-after.json。
- --evidence-dir：锁文件所列相对路径的公开 PR/论文核查原件。脚本核对原件哈希、PR 身份/版本和引用字段；不会联网下载。

```bash
npm run import:group-mods -- --source-dir /path/to/public-projection --evidence-dir /path/to/local-evidence
npm run check:group-mods
npm test
VITE_BASE_PATH=/auto-research-report-website/ npm run build
```

首次生成仅建立 baseline_created，事件用 toSnapshotRef=self 避免内容哈希自引用。内容冻结在 public/group-research/versions/<payload-sha256>/bundle.json，index.json 最后原子切换。重复输入复用当前版本；更新已有数据时必须显式传入 --previous 指向当前 bundle，防止误建另一条基线。开发、测试、构建只校验现有数据，不采集、不调用模型、不建立周期任务。

更新先完整核对三段发布锁、公开文件哈希和社区版本，再按稳定身份比较。PR head/body 与合并状态分开记录；观察时间、stars 或未引用字段变化不冒充技术进展。受影响关系及问题标“需复核”，旧判断保留在旧快照。变更已有对照判断时，在 curation.reviews 追加记录，提供 entityId、actor、action（retain/revise/withdraw）、previousReviewId、recordedAt、rationale 和与新 currentAgainst 规范化内容对应的 SHA-256 fingerprint；新引用也须对应所复核版本。resolved/contradicted 问题须有结论、来源和记录者，程序不因 PR 合并自动关闭问题。

快照可由 snapshot 参数固定读取，下载与当前所看版本一致。需要回退时应成套恢复同版本 index 和 bundle，先执行 check:group-mods；不单独更换正文或指针。明确撤回公开范围时，受影响旧正文移至 --audit-dir（默认仓库外部发布面之外的 .qa/group-research-withdrawn），公共索引保留撤回提示并停止提供原文件；已撤回内容不得通过历史回退恢复公开。

npm test 同时运行 Node 导入/变更测试和现有 Vitest 前端测试。Node 夹具在临时目录模拟第二次版本、失败和撤回；这些模拟记录不会进入公共数据。当前站点没有为本功能运行 MOD 性能实验。


### MOD 社区材料的离线整理

普通启动、测试和构建只读取已生成数据。材料索引和 MOD 候选初筛由显式离线命令执行：

```bash
npm run build:community-corpus -- --out .qa/mod-community/corpus-v1
npm run screen:mod-prs -- --corpus .qa/mod-community/corpus-v1 --out .qa/mod-community/screening-v1
```

索引使用 catalog 指定的当前日报与 `data/group-research/corpus-sources.json` 锁定的在用专题；日报主条目、正文引用和专题补充保留各自身份。完整语料、输入哈希、候选及命中依据留在 `.qa`，不由浏览 MOD 的页面加载。`retrieval-profiles.json` 的规则只产生待核查线索；正式比较仍须双边来源审阅后写入 curation，再按既有导入流程生成新快照。

公开快照仅增加材料范围摘要、每个 MOD 在该版本上的初筛与部分核查进度，以及编辑指定的核心 PR。初筛、原文核查、关系判断和实验验证分别记录；未召回或尚未核查不表示社区没有相关工作。旧快照继续可读，内容寻址文件不原地改写。
