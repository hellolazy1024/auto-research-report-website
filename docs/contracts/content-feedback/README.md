# 内容反馈交接与实现顺序

本阶段已适配团队网站主线 `bca6a1e`（[#9](https://github.com/KazzeMaru/auto-research-report-website/pull/9)）。[团队 PR #7](https://github.com/KazzeMaru/auto-research-report-website/pull/7) 包含公开反馈的工作台界面、本人和审核 API、SQLite 存储及测试。核查结果已在 [issue #6](https://github.com/KazzeMaru/auto-research-report-website/issues/6#issuecomment-7377695375) 交接。网站端现支持审核归类、手动冻结及核对正文改进批次。生成侧候选评测和实际发布仍待跨组联调。见[批次接口与复现步骤](BATCHES.md)。

[反馈开发计划与进展](PLAN.md) 记录需求、审查发现、测试与团队交付流程。

## 工作台联调

反馈 router 与公共原文核验器通过工作台 schema v4 的启动路径挂载。后端复用同一份版本化网页数据或 live 报告清单。测试域必须有可匹配的固定版本报告文件。工作台用 Node 22 构建，浏览器和 API 同源，公开 Pages 仅预览。

审核名单由网站运维在私有配置中设置 `WORKBENCH_FEEDBACK_REVIEWER_IDS`，值为逗号分隔的**工作台内部 user_id**，修改后重新启动网站进程。默认名单为空。GitHub 名称只用于仓库协作，不能直接作为工作台授权标识。普通成员通过账号菜单的“我的反馈”打开列表，已指定的可写成员还能切换到“反馈审核”。筛选日期按 UTC 自然日计算，起止日均包含在内。

质量库当前为 schema v6。首次安装、从首版升级和恢复备份的步骤见下方“质量库迁移与恢复”。

可在 Linux 工作台开发环境按公共选文契约中的命令安装依赖。针对本改动，可运行 `python -m pytest -c server/pyproject.toml server/tests/test_content_feedback.py` 和 `npx vitest run src/pages/content-feedback.test.tsx src/pages/public-content-source.test.tsx`。普通前端构建与正式工作台发布是两个步骤；正式生成工作台发布包时，[已有构建器](../../../scripts/build-workbench.mjs) 会校验 Git origin 与干净源码，团队 fork 的 PR 合并之后还需按原站发布流程部署。

## 代码复用核查

| 能力 | 代码或任务依据 | 反馈组交付 |
| --- | --- | --- |
| 登录、准入、身份、同源和 CSRF | [auth/service.py](../../../server/src/research_workbench/auth/service.py)，`require_member` 在写请求上检查 Origin 和 CSRF | 从会话取得内部 user_id。普通查询限定本人，跨用户的审核查询另行授权。viewer 保持只读。 |
| 公共选文、可信来源 | [交接契约](../public-content-selection/README.md)、[选文面板](../../../src/pages/PublicContentSelection.tsx)、[resolver](../../../server/src/research_workbench/public_content_source.py) | 在面板接入单个操作。沿用 fixed target 和 highlightText，写入服务调用同一 resolver。它校验版本和 SHA-256 并返回选中原文、坐标和 artifact 哈希。它当前不返回整段文本。 |
| 私人研究报告 | [Notes 服务](../../../server/src/research_workbench/agent_notes/service.py)、[笔记任务](https://github.com/KazzeMaru/auto-research-report-website/issues/5) | 私人报告仅保存到本人 Notes，交由笔记组接入。反馈接口接受已发布的 `daily`、`topic` 和 `page` 固定版本目标。 |
| 数据、事务 | [工作台目录](../../../server/src/research_workbench/config.py)、[控制库门禁](../../../server/src/research_workbench/archive_contract.py)、[Notes 幂等与删除](../../../server/src/research_workbench/agent_notes/service.py) | 复用 SQLite、私有目录和事务实践。独立质量库保存当前态、快照、修订、人工审核决定和创建回执。v3 增加审核归类、批次与成员关系，可核对历史材料是否仍有效。 |
| 请求接入 | [网站组装](../../../server/src/research_workbench/app.py)、[请求体限制](../../../server/src/research_workbench/security.py)、[现有前端请求](../../../src/pages/workbench-agent-api.ts) | 在同源工作台挂载自己的 router 和受限客户端。共用登录会话、取消请求和账号切换清理，为具体写路由设字节上限。选文上限按 Unicode 码点，网络请求上限按 UTF-8 字节，中文和 emoji 都要验收。 |
| 统计和审核 | [已有管理员指标](../../../server/src/research_workbench/agent_storage/control_schema.py)、[历史报告修订](../../../scripts/review-report-entries.py) | 现有指标计量 Agent 的执行和用量。新增反馈队列和统计查询；已审核历史日报的修订沿用网站已有的版本发布机制。 |
| 生成侧对接 | [生成端基线 10246f53](https://github.com/intellistream/auto-research-report/tree/10246f53)、[批次、候选、评测与发布契约](https://github.com/intellistream/auto-research-report/blob/10246f53/src/sage_vllm_daily/contracts/improvement.py)、[网站依赖锁](../../../engine/src/research_execution/producer-lock.json) | 网站可手动冻结有效反馈修订；周期调度和候选评测待生成侧联调。生成仓库 main 的 improvement.py 与网站 producer-lock 所列文件 SHA-256 相同。生成端已有报告复核和评测样例，FeedbackBatch 是离线数据模型。 |
| AI 与跨组查询 | [整体任务](https://github.com/intellistream/auto-research-report-website/issues/135) | 给 AI 组提供仅本人的查询、计数、状态及原文链接。通用助手和工具注册由 AI 组负责。 |

## 阶段验收范围

Issue #6 首期要求覆盖日报和专题。按反馈任务负责人对公开阅读页、图片和跨段选文的补充要求，首页、公开 MOD、图表及证据卡片也可提交网站反馈。所有公开反馈可由指定账号审核，只有日报、专题正文中的适用文本可进入生成改进批次。界面问题留在网站队列。负责人确认的分工和验收要求见 [PLAN.md](PLAN.md) 及[团队复核记录](https://github.com/KazzeMaru/auto-research-report-website/pull/7#issuecomment-7402152330)。

笔记与助手接入时应完整保留 `target.dailyReportId` 和 `target.anchor`。单块使用 `pub-sel:v1`，连续多块使用 `pub-sel:v2`；页面来源按 `page:<页面标识>@<SHA-256>` 回到提交时的快照。来源解析、偏移和跳转使用[共享契约](../public-content-selection/README.md)。私人 Notes、助手工具的端到端联调，以及生成侧评测、批准发布、回滚回执继续由 #6 跟踪。

## 已确认的产品规则

- “有帮助”可直接提交。原因可选“讲解清楚”“证据充分”。“存在问题”必须从“事实错误”“缺少条件”“引用不符”“难以理解”“其他”中选择一项。选择“其他”时，去掉首尾空白后的说明必须非空。
- 审核权限来自显式指定的工作台账号。使用稳定的内部 user_id 授权，不按昵称匹配，也不把管理员、维护者整体授权。审核人员能看其他用户明确提交的公共反馈；审核内部意见与普通用户看到的结果分别投影。
- 撤回保留本人历史并从有效统计和所有后续处理排除。删除清除本条反馈的原文副本和说明，包括历次修订和派生材料中的副本。仅保留防重放所需的不含正文的标记。原公开报告本身不受影响。
- 用户提交后可查看本条意见的评估进度、历史内容修订进度和未来生成改进进度。每种进度绑定独立的真实记录。

## 当前存储与 API

运行时使用 `WORKBENCH_DATA_DIR/quality-feedback/feedback.sqlite3`。数据库由网站后端初始化，目录和快照置于私有数据目录。Git 交付建库、版本检查、查询代码和测试。短选文在数据库事务中保存。第二阶段计划按批次将导出和评测材料放入独立 artifacts 子目录。先保存批次关系与版本，再以临时文件和原子改名发布完整产物。恢复时以有效性标记校验产物，旧备份、已删除明细和未完成导出均不得重新发布。

| 同源入口 | 行为 |
| --- | --- |
| POST /api/feedback/v1/items | 登录成员提交 target、highlightText、评价、原因及说明。幂等键限定账号和操作。返回 id 与创建 revision；详情提供当前状态。 |
| GET /api/feedback/v1/receipt | 登录后用请求头 `Idempotency-Key` 查询本人创建回执。200 返回 `{id, revision:1}`，404 表示尚无回执，410 表示该请求创建的反馈已删除。 |
| GET /api/feedback/v1/items 与 GET /api/feedback/v1/items/{id} | 查询本人的列表或详情。支持有界分页、来源、时间、评价和状态筛选。返回可重放的固定版本定位及对外状态。 |
| PATCH /api/feedback/v1/items/{id} | 携带 expectedRevision 修改评价、原因和说明。原文目标不可切换。 |
| POST /api/feedback/v1/items/{id}/withdraw 与 DELETE /api/feedback/v1/items/{id} | 对指定 revision 撤回或删除。清除材料不依赖源站仍能读取该报告。 |
| GET /api/feedback/v1/review/items 与 GET /api/feedback/v1/review/items/{id} | 审核列表返回 `{items,total,groups}`，详情另含 `owner/internalNote/decisionVersion`。总数及四组统计覆盖全部命中反馈，分页只作用于 items。 |
| GET /api/feedback/v1/review/stats | 在相同筛选和有效性口径下汇总。按反馈 ID 计条数，修改不重复计数。归并后的问题数待第二阶段引入问题实体后统计。 |
| POST /api/feedback/v1/review/items/{id}/decisions | 记录审核人、时间、所针对的 revision、对外结论和可选内部备注。已撤回、已删除或版本过期的材料拒绝写入。 |

所有写请求以现有会话取得身份，并按同源和 CSRF 规则验证。外部输入不得指定 owner、审核权限或发布状态。建议使用 401 表示未登录，403 表示角色或同源校验失败，404 隐藏他人记录或表示固定版本不可用，409 表示旧版本或幂等键冲突，413 表示请求超限，422 表示选区、原文或评价输入不合法。来源存储暂时不可用要与确定失效区分；现有 resolver 将部分读取错误统一映射为 source_unavailable，联调时需核对。

## 未登录与本人只读查询

工作台访客可以选取已发布的公共引文、预览和复制定位。点击“登录后反馈”会携带固定版本与选区，登录回来后由本人填写评价并提交。静态镜像是否展示选文入口由站点配置决定。匿名请求不能列出反馈或写入质量库；已登录的 viewer 可以查看本人历史，提交仍需可写角色。

本人页和获授权的查询工具使用同一个工作台会话读取以下相对路径。后端从会话取得账号，调用方无需传用户 ID。查询工具只需下列 GET 调用；通用助手的工具注册由助手组对接。

| 查询 | 请求 | 应读取的字段 |
| --- | --- | --- |
| 我的有效与撤回数量 | `GET /api/feedback/v1/items?limit=1` | `countsByState.active`、`countsByState.withdrawn` 和 `total`。计数覆盖当前筛选的全部记录，包含未返回的页 |
| 我撤回的评价 | `GET /api/feedback/v1/items?state=withdrawn&limit=25&offset=0` | 逐项读取 `id`、`revision`、`rating`、`reason` 和 `assessment`。有效记录使用 `state=active`。非法状态返回 422 |
| 某条反馈的处理结果与引用 | `GET /api/feedback/v1/items/{id}` | `result` 是面向用户的结果。引文取 `snapshot.highlightText`，定位使用 `snapshot.target`。查不到本人记录时返回 404 |

例如一位读者提交了四条反馈，之后撤回一条，无筛选查询返回 `total: 4` 和 `countsByState: {"active":3,"withdrawn":1}`。筛选撤回后应返回总数 1、有效 0、已撤回 1。删除该条后，无筛选总数变为 3。评价、评估状态和日期等筛选对明细与计数同时生效；`state` 表示反馈生命周期，`status` 表示审核结论。未登录时提示登录，网络失败时显示查询失败，均不可将结果展示为零条。

## 刷新、重试与审核统计

反馈面板在 POST 前把随机请求键写入当前标签页的 `sessionStorage`，按工作台账号、固定来源版本和选区位置隔离。重开面板或刷新后重新选择同一处，会先查询本人回执。已收到回执可跳到原记录；尚无回执时可重新填写并点“继续上次提交”，重试沿用原键。若旧请求仍在途中，数据库唯一约束合并两次创建，同键异内容返回 409，可再次核对回执。已确认收到或已删除后，点“再次评价这段内容”才开始另一条。存储不可写时表单提示原因并阻止发送。浏览器只保存定位信息和随机键，重新打开独立标签页、换设备或清除会话存储后，可在“我的反馈”核对记录。

审核页每次加载或切换筛选只取一次审核列表。响应的 `total` 是各维度分别加总的结果，空原因计入 `value: null`。单独的 `GET /review/stats` 继续服务独立统计调用。详情在打开时重新读取当前修订；并发撤回后审核详情可返回 404。前端字段以[反馈类型](../../../src/pages/content-feedback-types.ts)为准，HTTP 契约回归分别校验列表、本人详情、审核详情及来源快照的真实字段。

## 质量库迁移与恢复

**部署目录。** 主库为 `$WORKBENCH_DATA_DIR/quality-feedback/feedback.sqlite3`，首次成功启动还会写入 `.quality-feedback-initialized`。撤回、删除与防重放事实单独保存在 `feedback-revocations.sqlite3`。若 `WORKBENCH_REVOCATION_DIR` 位于数据目录之外，反馈日志使用该目录。配置为空或位于数据目录内时，反馈日志默认使用数据目录旁的隐藏目录，例如 `/srv/workbench/data` 对应 `/srv/workbench/.data-feedback-revocations`。预先创建私有目录并授予服务账号读写权限（目录 0700、数据库 0600）。部署时应选用支持 SQLite 文件锁、持久同步与回滚日志的文件系统。现有工作台归档脚本按其自身清单备份，运维需将反馈主库和标记明确加入业务备份清单。

**初始化与升级。** 新部署自动建到 v6。已有 v2–v5 在启动时校验并回放匹配的独立撤回日志，再在同一事务中逐级升级到 v6。已有 v6 启动时仍校验日志并回放新事件。已有 v1 需停止工作台，在确认当前在线主库包含最近的撤回与删除后，使用服务账号运行下方命令。第二个参数使用实际的独立日志目录，服务重启时也要配置到同一目录。命令根据现有撤回记录和删除回执建立日志并完成升级，发现目标日志已存在时拒绝覆盖。迁移成功后留存 v6 业务备份。v1 副本缺少日志绑定及回放游标，恢复应使用已绑定日志的 v2–v6 业务备份和当前独立日志。

```sh
python -m research_workbench.feedback_recovery --adopt-live-v1 "$WORKBENCH_DATA_DIR" "$CURRENT_FEEDBACK_REVOCATIONS"
```

**恢复演练。** 停止写入，在隔离目录还原质量库及初始化标记。另从部署的独立存储确认当前撤销日志所在路径和新鲜度。日志缺失或来自其他部署时服务拒绝读取。两份文件若同时回退到同一旧时点，库内凭据无法证明之后发生过删除，因此日志需独立保管并防止随业务备份回滚。原始离线备份的保留期限与访问权限由部署方执行。

在已安装网站后端的环境中，以下命令检查指定文件并在隔离副本上回放。重放删除会清除主库中的快照、历次评价、审核记录，并恢复创建键的删除标记；重放撤回保留本人最后一次评价。若备份早于已撤回记录的最后一次修改，程序拒绝启动，须换用包含该修订的副本。更晚的删除可直接清理更早的备份。撤回与删除通过同一 SQLite 多库事务提交，任一部分失败时两边一起回滚。

```sh
python - "$RESTORED_DATA" "$CURRENT_FEEDBACK_REVOCATIONS" <<'PY'
import sys
from pathlib import Path
from research_workbench.feedback_store import FeedbackStore

data, authority = (Path(value).resolve(strict=True) for value in sys.argv[1:])
for required in (data / ".quality-feedback-initialized", data / "quality-feedback/feedback.sqlite3",
                 authority / "feedback-revocations.sqlite3"):
    if not required.is_file():
        raise SystemExit(f"Missing recovery input: {required}")
if authority.is_relative_to(data):
    raise SystemExit("Supply the independent current revocation directory")
FeedbackStore(data, authority)
print("Feedback revocation replay complete")
PY
```

回放成功后，在隔离工作台核对保留项、撤回项的本人历史、审核队列与统计、已删详情 404 及旧请求 410，再切换服务。回退服务代码时，在隔离环境使用由目标版本支持的业务备份与最新独立日志，由目标版本完成回放及读取验收，再决定是否切换。业务备份可恢复普通修改至其备份时间，后续撤回和删除由独立日志补齐。实际部署的目录和备份策略仍需现场演练。[恢复实现](../../../server/src/research_workbench/feedback_recovery.py) · [回归测试](../../../server/tests/test_content_feedback.py)

## 一致性与验收顺序

1. 先验证读者提交路径。固定来源版本和选区由后端核验。当前态、首版修订、可信快照与幂等回执在一个事务中提交，提交成功后返回回执。重复同键同内容返回同一结果，同键异内容返回冲突。两个标签页同时改同一 revision，只允许一个成功。
2. 接入本人管理与审核台。本人页和审核页从同一数据库读取。审核记录绑定确切的反馈修订，修改后须重新评估。服务端按角色投影字段，普通用户读不到内部备注。测试两位成员、viewer、指定审核员、未指定的管理员、登录过期及切换账号时的在途请求。
3. 以数据库的活动反馈作为共同统计来源。请求失败后重试、列表刷新、管理员审阅、撤回和删除后，数量与明细保持一致。审核与删除竞态不能恢复已删除正文。旧幂等回执不能回放已删除内容。
4. 接入定期分析。冻结有效 feedbackId 与 revision，归类去重、对照证据、辅助核查、人工复核、生成候选并独立评测。证据不足留待人工。批次冻结后仍在分析和发布前重验材料、权限和基线，阻止撤回、删除和过期修订继续使用。对衍生工件实现失效和清理，包括导出与删除竞态。
5. 交付发布门禁。要求 holdout 独立评测、passed_thresholds=true、版本和实际 producer-lock 匹配、材料仍有效、人工批准、具备回滚点。示例失败案例必须被拦下。实际采用或发布以相应系统的回执为准。若候选需要修改生成程序，先告知负责人，再另行安排生成仓库的 PR。
6. 提供两账号真实工作台联调、浏览器回放、前后端回归记录和限制。Pages 可演示选文并提示前往工作台；只有真实工作台的持久化、权限、撤回及发布阻断验证通过才能验收。分阶段提交，第一阶段只引入其需要的数据结构。

原始任务见 [fork #6](https://github.com/KazzeMaru/auto-research-report-website/issues/6)。
