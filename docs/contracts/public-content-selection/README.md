# 公共内容选取与原文定位交接说明

本增量基于 #126 合入后的 main（`09c1bb2624d8d374a3479198557dd6979b8e4e0b`），落实 #114 的公共 SourceResolver、文本投影和共享 Golden 要求，是 #135 评论、反馈、AI 三组的共同前置。它不代表三个功能或 PR 1 的全部工作已经完成。

## 本次交付及范围

用户在**工作台**的公开日报、固定版本专题报告正文中选择一句、一段或连续多段正文，可添加笔记、提交反馈、复制选文链接，再次打开链接恢复固定版本和选区。保存笔记和提交反馈时由既有后端自动核验原文及固定版本，无需先点击手动核验。同一段内可跨链接、加粗等 DOM 节点；跨段时按阅读顺序保留完整中间段落。用户无需手工填写报告 ID 或字符位置。选文预览按原有换行逐段显示，每段首行使用两字宽的视觉缩进，自动换行的续行不缩进；空白段落在展示中折叠为零高度；仍保留原文中的空行、空格和字符，不向highlightText或定位坐标加入额外空格，也不删除其中内容。

- 日报：导语、普通正文段落、条目的问题/方法/边界/来源正文；按源 JSON 索引定位，来源行移至页脚、筛选条目不重新编号。
- 专题报告：摘要、章节及子章节段落、章节结论、局限段落。编辑导引、动态示意图、统计图、标题、引用按钮、表格及暂未标记的其他字段不在本次范围。
- 专题剖析：ACL Graph、推理诊断和推测解码的问题标题、分析小标题、背景、现有工作、研究机会与页面提供的关键判断。见下文的专题剖析快照约定。
- 私人研究报告：继续使用已有 `WorkbenchReportSelection` 和私人报告生命周期；本次复用其 DOM 捕获和 Unicode 换算，不更改私人报告协议。
- 静态镜像：只显示到可信工作台固定版本的干净链接，不调用 Notes API，不传递原页面查询参数、选中文本或令牌。
- 本次只提供选区公共组件和回调；评论编辑器、正负反馈表单、AI 对话界面分别由对应小组实现。

选文框下方的主操作按“复制选文链接、添加笔记 / 放入AI助手、反馈意见”排列为两行两列；等宽等高，随可用空间和文字换行自适应，最小高度44px。原取消功能改为功能框下方的向上箭头（收起并清除选文）；窄窗口顶部入口仍可只折叠面板并保留选文。笔记与反馈侧边入口统一尺寸、上下相邻并保持8px间距。笔记不展示按编辑次数递增的版本编号，服务端并发校验仍使用原有版本字段。阅读页的笔记与反馈侧键常驻，不依赖选区、草稿或记录数量。无草稿时，反馈侧栏点击后复用 GET /api/feedback/v1/items，以当前 source 固定原文身份筛选；服务端仍按登录用户隔离，最多先展示25条并提供已有反馈页入口。只有成功查到零条时显示“当前没有反馈”，笔记同样显示“当前没有笔记”；加载、未登录及失败状态独立展示。没有打开侧栏时不预取反馈。页面型专题复用既有笔记原文预加载，原文与外部图片编辑器之间协调同一个反馈侧键，避免重复覆盖。反馈意见仅作为入口，点击后在网页右侧的独立侧栏中编辑原文评价；不改变正文区域尺寸。侧栏可拖动左边缘调整宽度，也支持方向键调整、点击空白或 Escape 收起。收起后从右侧“反馈”入口继续编辑，草稿在当前页面内保留；取消工具栏选区不丢弃已经打开的反馈草稿。明确对另一选区点击反馈时切换原文并开始新的草稿，页面来源/版本切换、账号或权限变化、会话清理时清空。草稿不写入本地存储。复用 FeedbackSubmission 的原文、target、幂等提交和回执核对；权限和服务端原文核验保持不变。侧栏在原生阅读弹窗内打开时挂载在该弹窗中，避免被浏览器顶层遮挡。按钮是否可用仍沿用登录状态与来源能力判断。

## 数据流

```mermaid
sequenceDiagram
    participant U as 用户
    participant W as 页面选区组件
    participant S as Notes API / SourceResolver
    participant F as 已封存的公开报告文件
    participant K as 本人既有 Notes 私域存储
    U->>W: 选取一段或连续多段正文
    W->>W: DOM → 文本投影 → 码点区间
    W-->>U: 提供添加笔记、反馈、复制选文链接
    U->>W: 保存笔记或提交反馈
    W->>S: Notes PUT / Feedback POST（target、highlightText、输入内容）
    S->>F: 读取清单中的固定版本，校验文件哈希
    F-->>S: report.json
    S->>S: 同版投影、区间及原文核验
    alt 原文及版本核验通过
        S->>K: 笔记写入本人 Notes；反馈写入已有反馈存储
        K-->>W: 已有写入回执
        W-->>U: 保存成功
    else 原文不符或版本不可用
        S-->>W: 拒绝保存并返回错误
        W-->>U: 显示失败提示，保留输入供处理
    end
```

## 前后端共同契约

`PublicSelection` 由前端公共模块导出：

```ts
{
  source: { kind: "daily" | "topic", id: string, version: string },
  target: { dailyReportId: string, anchor: string, title?: string },
  highlightText: string,
  blockPointer: string,
  endBlockPointer?: string, // 跨段选区的末段
  start: number,
  end: number
}
```

沿用 Notes v1 已有 `{dailyReportId, anchor, title?}` 分支，不增加数据库字段或新的 target 分支。`dailyReportId` 在这里是历史字段名，其规范值为：

- 日报：`daily:2026-12-02@<64位小写版本哈希>`。
- 专题：`topic:aclgraph@<64位小写版本哈希>`。
- anchor：`pub-sel:v1?ptr=%2Fsections%2F0%2Fparagraphs%2F0&s=3&e=5`。

跨段定位使用 `pub-sel:v2?ptr=%2Fabstract&s=2&to=%2Fsections%2F0%2Fparagraphs%2F1&e=3`。首尾指针是同一固定版本内的不同段落，两个偏移分别相对首段、末段。服务端独立取出首段尾部、全部中间正文和末段头部，段间以一个 LF 连接，合计上限 20000 个 Unicode 码点。日报条目的来源段落按阅读页顺序排在条目末尾，各段保留原 JSON 指针。标题、操作按钮等未纳入正文投影的文字不计入摘录。若折叠或筛选造成中间正文不可见，读者须展开或清除筛选后重选。v2 快照另含 `endBlockPointer`，单段继续生成 v1，已有单段反馈可照常编辑和定位。

anchor 最多 1000 字符，只含结构指针和位置，不含 `exact`、`pre`、`suf` 或任意扩展字段。原文只放在 Notes 已有的 `highlightText` 中。已有非规范旧 target 不做批量重写；新的 `daily:`、`topic:` 和 `pub-sel:` 命名空间必须接受严格核验。

位置采用 **Unicode 码点的左闭右开区间 `[start,end)`**，不是 JavaScript UTF-16 下标或视觉字形数；emoji 算一个码点，`e` 加组合重音算两个。不做 Unicode 归一化、空格合并或换行替换。投影版本是 `public-text-v1`；以后修改投影规则必须保留旧规则的解析能力，不能静默改变已有 anchor 的含义。

日报正文原有“问题：”“方法：”等标签由同一解析函数拆除后展示；Python 使用同样规则和显式空白集合。其指针仍指向**源 JSON**中的段落，不是拆除标签后的新数据库记录。捕获与回放都检查整个 DOM 文本块是否匹配投影，避免只匹配到碰巧相同的片段。

## API 与后端处理

新增只读接口：

```http
GET /api/notes/v1/public-source?dailyReportId=<URL编码的标识>&anchor=<URL编码的anchor>
```

复用 Notes 的 Cookie/PAT 认证；响应 `Cache-Control: no-store`。请求无 body，只接受这两个参数，不接受客户端文件路径、URL 或用户 ID。

```json
{
  "target": {"dailyReportId": "topic:sample@<version>", "anchor": "pub-sel:v1?ptr=%2Fabstract&s=2&e=3"},
  "highlightText": "😀",
  "projectionVersion": "public-text-v1",
  "artifactSha256": "<report.json文件字节哈希>",
  "blockPointer": "/abstract",
  "start": 2,
  "end": 3
}
```

`version` 是报告版本标识，`artifactSha256` 是清单中 JSON 文件的字节哈希，二者不能混用。返回示例中的尖括号是说明用占位符。

服务端从现有发布清单及 `LiveReportsManager` 快照租约读取版本文件；无 live 快照时读取既有工作台静态构建清单。使用 `SafeDirectory`、字节大小上限和 SHA-256 校验，所有租约在成功或失败后释放，不从网络临时抓取原文。

| 情况 | 行为 |
| --- | --- |
| 正常、版本和位置存在 | 返回服务端重建的原文与坐标 |
| 未登录、权限或令牌 scope 不足 | 沿用 Notes 401/403 |
| 固定版本不在当前已发布清单中 | 404，不切换到最新版本 |
| 非法标识/anchor、越界、版本不符、文件哈希不符或伪造原文 | 422；写入失败 |
| 存储不可用 | 沿用 Notes 503 错误处理 |

Notes 现有直接 PUT 和 HMAC 批量写入都通过公共核验。客户端跳过只读核验按钮，也不能写入伪造原文。批量中的原文契约错误会回滚该批次并返回错误，不引入新的批量状态枚举。已有幂等回执、版本冲突、永久删除屏障优先执行；源文件不可用不阻止用户删除笔记。读取已存笔记无需重新读取公开文件，但跳转原文仍可能显示版本不可用。

本接口不创建笔记，也不是永久的“核验授权凭证”。反馈组必须在其服务端写入路径复用 `PublicSourceResolver.resolve(target, expected_text)`，不能信任客户端的“已核验”标记。AI 也不直接执行任意 SQL。

## 后续三组怎样接入

| 小组 | 直接复用 | 需要该组完成 |
| --- | --- | --- |
| 评论 | `PublicContentSelection` 的 `onSelectionChange` / `onAddNote`、`WorkbenchNotesApi`、Notes 私有 CRUD | 评论入口、编辑/列表交互、版本和幂等回执处理；把 `target`、`highlightText` 原样放入现有 upsert 事件 |
| 反馈 | 相同 target/原文及 Python resolver | 正负反馈 UI、反馈记录接口和存储、批处理与人工复核；提交必须附原文，并在服务端再次核验 |
| AI 检索 | 既有本人 Notes 检索与 `publicSelectionPath(note.target)` | 接入本人已授权检索工具、答案引用与原文链接；不检索他人私域，不新建第二份笔记数据源 |

`onSelectionChange` 是本地捕获结果，`onAddNote` 用于打开笔记输入面板，均不代表服务端核验通过。手动“核验原文”按钮及没有业务调用方的 `onVerifiedSelection` 回调已移除；保存路径继续使用既有 SourceResolver 自动核验，不能以客户端标记跳过。GET public-source 接口保留给现有调用方。取消、换报告版本和会话清理仍清空选区。组员应扩展这个公共工具栏/回调，不分别实现三套坐标计算。

定位链接由 `publicSelectionPath` 生成，固定 `version` 和 `selection`；专题额外 `view=report`，确保跳转到报告正文而非交互导引。专题历史版本缺失会明确提示；日报继续使用原有固定版本加载器。链接仅含公开源元数据；评论文本和原文不会进入 URL。

## 验证与验收

共享的 `golden.json` 由 TypeScript、Python 测试直接读取，覆盖 emoji、组合字符、重复句子、换行空格、标签拆分、原始段落索引，以及非法编码、越界与非规范来源。额外测试覆盖真实组件 DOM、定位回放、服务器核验回调、静态镜像、Notes 真实 SQLite 存取、其他账号不可读、删除屏障、CSRF、viewer 权限和 HMAC 批量写入。

标准环境为 Node 22、Linux Python 3.11+，后端有既有 `fcntl` 依赖。复现命令：

```sh
npm ci
python3 -m venv server/.venv
server/.venv/bin/pip install -e 'server[dev]'
RESEARCH_WORKBENCH_PYTHON="$PWD/server/.venv/bin/python" npm test -- --maxWorkers=4
server/.venv/bin/python -m pytest -c server/pyproject.toml server/tests --ignore=server/tests/test_site_engine_integration.py -n 2 --dist=loadfile --max-worker-restart=0 -W error::ResourceWarning
server/.venv/bin/ruff check server/src server/tests
server/.venv/bin/ruff format --check server/src server/tests
npm run build
```

跨仓库执行引擎集成测试不属于本改动；沿用其独立 CI。本地 Windows 检出需关闭自动 CRLF 转换，以保留仓库封存材料的字节哈希。

人工验收：在启用 `VITE_WORKBENCH_MODE=enabled` 的工作台打开报告，选中同一段内含链接或 emoji 的文字，核验后复制链接，重新打开应显示相同版本与选区；跨段时核验首段尾部、中间各段和末段头部，并检查原文回跳；退出或切换账号应清除工具栏状态。真实后端核验需要已有同源工作台服务、登录会话以及已发布版本文件，单独 Vite 静态预览不能模拟这些条件。

## 专题剖析快照

专题剖析使用网站源码中的编辑内容。相同专题的固定版本研究报告与专题剖析是两种不同的原文。反馈接口仍接收已有的 `topic:<id>@<version>`、anchor 和选文。剖析的版本为对应 UTF-8 快照文件的 SHA-256；题目、小标题和段落使用以 `/analysis/` 开头的位置指针。单段和跨段沿用 v1、v2 坐标。

1. 修改这三个专题的剖析文字后，在网站根目录运行 `npm run freeze:analysis`。审核生成的 `public/analysis-text/<topic>/<sha256>.json` 和 `src/pages/analysis-text-versions.ts`，与编辑内容一起提交，保留旧快照。正常构建会校验当前版本与页面数据一致；变更不会覆盖旧版。
2. 读者在专题剖析页直接选文。提交时后端从工作台已封存的网站静态文件中读取快照，同时检验发布清单哈希、文件名中的版本哈希和选区，而后复用既有反馈写入。网站自带的剖析快照独立于定时更新的日报清单。
3. 本人详情、复制定位及登录回跳使用 `view=analysis-source` 打开原版剖析摘录页。读者可看到当时的题目、段落上下文和原生高亮。固定版本不可用时页面提示失败。
4. 证据卡片、弹窗和动态图仍需各自定义稳定位置。跨越未接入的卡片区时提示缩小选区。对结构化原文新增字段时，须同时更新浏览器投影、Python 核验、快照生成和回归样例。

公共阅读区的通用页面定位另支持 `page:` 来源，包括证据弹窗、表格和整张图像。发布清单、快照字段和兼容关系见[全站反馈交接](../content-feedback/PUBLIC-PAGES.md)。
