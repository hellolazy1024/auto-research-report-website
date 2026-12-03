# 划词笔记开放接口：Phase 2A 对接指南

Phase 2A 先行交付单向「笔记端 → 工作台」的私有笔记契约与本地 Mock Server，供并行开发的笔记服务、浏览器插件和工作台前端联调。Batch Push 是主链路，Pull Sync 是补偿链路；本文不承诺工作台反向编辑同步、冲突合并或正式服务上线。

**下文所有 UUID、Secret、PAT、Session 和 CSRF 值均为公开的本地测试夹具，仅限本地 Mock 测试，严禁用于生产。** Mock 只在内存保存数据，重启或 reset 后全部丢失，不连接生产数据库、索引或其他服务。

## 1. 交付文件与运行要求

目录：`docs/contracts/notes-integration/`，共 7 个交付文件。

| 文件 | 用途 |
| --- | --- |
| [note-event.schema.json](./note-event.schema.json) | Draft 2020-12 事件 Schema；`$id=urn:workbench:notes:event:v1`；含 Target、Identity、BatchPushRequest 定义 |
| [notes.openapi.yaml](./notes.openapi.yaml) | OpenAPI 3.1.0；请求、响应、鉴权、大小限制、错误码与完整示例 |
| [hmac_signer.py](./hmac_signer.py) | Python 3 标准库 HMAC 参考实现、CLI 与固定测试向量 |
| [hmac_signer.mjs](./hmac_signer.mjs) | Node.js 内置模块 HMAC 参考实现、CLI 与同一固定测试向量 |
| [mock_server.mjs](./mock_server.mjs) | 零 npm 运行依赖的内存 Mock、严格事件校验器及公开测试夹具 |
| [test_notes_contract.mjs](./test_notes_contract.mjs) | `node:test` / `node:assert/strict` 合规套件，覆盖静态契约、跨语言签名、真实 HTTP 和生命周期回归 |
| [README.md](./README.md) | 本中文对接指南 |

使用 Node.js **22+** 与系统 `python3`。Mock、Node 签名器和测试没有任何第三方 npm 依赖，不需要 `node_modules`。Python 签名器仅使用标准库。OpenAPI 使用 YAML 1.2 的 JSON 子集，可直接由 `JSON.parse` 读取；所有引用、示例和真实 HTTP 响应均由内置模块在每次测试中校验，没有可选的第三方包校验分支。测试中的 Python 子进程使用 `-I -S -B`，禁用第三方 site packages 和字节码写入。跨语言签名测试始终需要 `python3`。

测试按六组组织：A 为 OpenAPI/Schema，B 为 Python ↔ Node HMAC，C 为完整 HTTP 业务场景，D 为批次原子性、重放竞态、reset、分页隔离与安全错误回归，E 为独立安全审计回归，F 为版本优先级、输入边界与文档一致性检查。Node 导出的验签函数名为 **`verify`**，测试中以 `verifyRequest` 别名使用。

## 2. 快速启动与本地联调

在仓库根目录执行：

```bash
node docs/contracts/notes-integration/mock_server.mjs
```

默认严格监听 `127.0.0.1:18795`。CLI 支持 `--host` / `--port`，也可用 `NOTES_MOCK_HOST` / `NOTES_MOCK_PORT` 覆盖默认值。`0.0.0.0` 等非 loopback 地址默认直接拒绝，只有显式 `--unsafe-allow-non-loopback` 才能创建此配置。本地联调应保持 loopback。

```bash
curl --silent --show-error http://127.0.0.1:18795/healthz
curl --silent --show-error http://127.0.0.1:18795/mock/state
curl --silent --show-error -X POST -H 'X-Mock-Reset: 1' http://127.0.0.1:18795/mock/reset

node --test docs/contracts/notes-integration/test_notes_contract.mjs
python3 docs/contracts/notes-integration/hmac_signer.py --self-test
node docs/contracts/notes-integration/hmac_signer.mjs --self-test
```

测试自行创建 `127.0.0.1:0` 临时端口、注入确定性 `nowSeconds` 时钟并在 `after()` 关闭服务器，不依赖手动启动的 Mock，也不占用默认端口。默认地址配置的测试通过隔离子进程截获 `listen` 参数验证，不实际绑定 `18795`。

| 本地调试接口 | 行为 |
| --- | --- |
| `GET /healthz` | 返回 `200`、`status: "ok"`、实际 host/port、服务名和 schemaVersion |
| `GET /mock/state` | 仅返回测试 ID、笔记/墓碑摘要、计数与 `pullCursorHead`；不返回笔记正文、选区、密钥、签名或凭据哈希 |
| `POST /mock/reset` | 无正文；必须 `X-Mock-Reset: 1`；Origin 如存在必须精确匹配允许来源，否则 403 `origin_rejected`；缺少/错误 reset header 为 403 `csrf_invalid`，重复为 400 `invalid_request`；清空笔记、墓碑、nonce、幂等记录、限流桶、导出日志和 cursor；保留夹具身份/权限配置 |

上述调试接口仅属于本地 Mock，在 OpenAPI 中标记为 `x-mock-only: true`；GET 同样要求空正文。不要将其开放到公网。所有接口拒绝未声明或重复的 query 参数（400 invalid_request）。

### 2.1 用户、项目与绑定夹具

权威定义为 `mock_server.mjs` 的 `createDefaultFixtures()`；测试也直接读取这个函数，不另造一套凭据。

| 夹具名 | 工作台用户 UUID | GitHub ID | 角色 / 状态 / authzVersion | 本地项目 UUID | 已绑定 `int_notes_local` |
| --- | --- | --- | --- | --- | --- |
| researcher | `11111111-1111-4111-8111-111111111111` | `10001` | researcher / active / 1 | `aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa` | 是，`notes-app` / `ext-user-10001` |
| otherResearcher | `22222222-2222-4222-8222-222222222222` | `10002` | researcher / active / 1 | `bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb` | 否，用于跨 owner 隔离测试 |
| viewer | `33333333-3333-4333-8333-333333333333` | `10003` | viewer / active / 1 | `cccccccc-cccc-4ccc-8ccc-cccccccccccc` | 是，`notes-app` / `ext-user-10003` |
| disabledUser | `44444444-4444-4444-8444-444444444444` | `10004` | researcher / disabled / 2 | 无 | 是，`notes-app` / `ext-user-10004` |
| unboundUser | `55555555-5555-4555-8555-555555555555` | `10005` | researcher / active / 1 | 无 | 否，用于证明 HMAC 不等于用户授权 |

表中的 External Binding 是二元组 `provider / external_user_id`，同时必须处于指定 integration 的显式绑定范围内。夹具名 `researcher` 等是本地测试标签，不是线上可接受的 `identity.kind`。

### 2.2 Integration 与公开测试 Secret

| Integration ID | sourceApp | enabled | Secret（仅限本地 Mock，严禁生产） |
| --- | --- | --- | --- |
| `int_notes_local` | `notes-app` | true | `wb_test_hmac_secret_local_mock_only_01` |
| `int_notes_disabled` | `disabled-app` | false | `wb_test_hmac_secret_disabled_mock_02` |

两个签名器另有固定 `GOLDEN_TEST_VECTOR`：`wb_test_hmac_secret_vector_do_not_use_in_prod`。它只用于两个语言实现的已知答案自检，**不是**本地服务 `int_notes_local` 的 Secret；固定 timestamp 也不是当前请求时间。

### 2.3 PAT 夹具

下表 token 均可直接用于本地 `Authorization: Bearer <token>`。PAT 格式为 `wb_pat_<prefix>_<secret>`；Mock 按 prefix 查元数据，保存并比较 `SHA-256(secret)`，不会把原始 PAT 放入调试接口。

| 夹具名 | 完整测试 PAT（严禁生产） | owner / scope / 特殊状态 |
| --- | --- | --- |
| researcher | `wb_pat_devrw001_mockSecretReadWriteToken1234567890` | researcher；`notes:read` + `notes:write` |
| readOnly | `wb_pat_devro002_mockSecretReadOnlyToken12345678901` | researcher；仅 `notes:read` |
| writeOnly | `wb_pat_devwo003_mockSecretWriteOnlyToken1234567890` | researcher；仅 `notes:write` |
| stale | `wb_pat_stale004_mockSecretStaleEpochToken123456789` | researcher；双 scope，但 authzVersion=0，用户为 1 |
| revoked | `wb_pat_revok005_mockSecretRevokedToken123456789012` | researcher；双 scope，已撤销 |
| expired | `wb_pat_expir006_mockSecretExpiredToken123456789012` | researcher；双 scope，1970-01-01 已过期 |
| viewer | `wb_pat_viewr007_mockSecretViewerToken1234567890123` | viewer；双 scope，仍不能 upsert |
| otherResearcher | `wb_pat_other008_mockSecretOtherUserToken1234567890` | otherResearcher；双 scope，用于隔离测试 |

PAT 绑定签发时的 `authz_version`（Mock 字段为 `authzVersion`），必须与当前用户一致。scope 不覆盖角色限制：viewer 可读、可删除自己的笔记/创建自己的删除墓碑，不能 PUT/upsert。viewer 夹具初始没有活动笔记，测试通过成功列表读取与本人墓碑读取/删除验证权限。

### 2.4 Session / CSRF 夹具

| 夹具名 | Cookie 值（`__Host-workbench_session=` 后的值） | `X-CSRF-Token` | authzVersion |
| --- | --- | --- | --- |
| researcher | `wb_sess_mock_researcher_001` | `csrf_mock_researcher_001` | 1 |
| stale | `wb_sess_mock_stale_002` | `csrf_mock_stale_002` | 0，必定 `401 authz_stale` |
| viewer | `wb_sess_mock_viewer_003` | `csrf_mock_viewer_003` | 1 |

Session 写入还必须带精确 Origin：默认允许 `https://workbench.sage.org.ai`、`http://127.0.0.1:18795`、`http://localhost:18795`；Mock 也自动加入实际绑定的 loopback Origin，包括临时端口。scheme、host、port 必须完全一致，不能带尾部 `/`，不做通配或后缀匹配。

本地 HTTP 示例通过手工 Cookie header 传测试 token。真实站内浏览器流程应由 HTTPS 服务签发符合 `__Host-` 约束的 Cookie（Secure、Path=/、不设置 Domain），CSRF token 通过站内受信流程获取；不要让插件伪造或读取 Session Cookie。

### 2.5 报告夹具

| 夹具名 | reportId | owner | 状态 |
| --- | --- | --- | --- |
| online | `dddddddd-dddd-4ddd-8ddd-111111111111` | researcher | 在线，`reportVersion=rep-v1` |
| archived | `dddddddd-dddd-4ddd-8ddd-222222222222` | researcher | 已归档超过 30 天，`archivedAt=2020-01-01T00:00:00Z` |
| deleted | `dddddddd-dddd-4ddd-8ddd-333333333333` | researcher | 永久删除 |
| other | `dddddddd-dddd-4ddd-8ddd-444444444444` | otherResearcher | 在线，用于跨 owner 测试 |

Mock 用固定 `state=archived` 表示已经进入 30 天归档限制期，不模拟生产归档计时任务。日报示例使用 `dailyReportId=daily-2026-12-01`、`anchor=paper-01`；该字符串锚点没有对应的报告所有权夹具。

## 3. 三种集成模式与端点

| 模式 | 适用场景 | 凭据与授权 | 写入要求 | 端点 |
| --- | --- | --- | --- | --- |
| 1：同源 Session | 工作台站内前端 | `__Host-workbench_session`；当前 authz_version | PUT/DELETE 必须同时有 `X-CSRF-Token` 和精确 `Origin` | `/api/notes/v1/items` 及单条资源 |
| 2：scoped User PAT | 浏览器插件、用户自己的工具 | `Authorization: Bearer wb_pat_<prefix>_<secret>`；当前 authz_version；GET 用 `notes:read`，PUT/DELETE 用 `notes:write` | 每次写入 `Idempotency-Key`；DELETE 另带 `X-Note-Version` | 同上 |
| 3：S2S HMAC | 独立笔记后端与工作台之间 | 启用的 integration + HMAC + 显式用户绑定 | 真实 body bytes 签名、timestamp、nonce、幂等键 | `POST /api/integrations/notes/v1/events:batch` |

**同一用户 API 请求禁止混用 PAT Authorization 与 Session Cookie**，否则 `400 invalid_request`。插件不应持有 integration Secret；S2S Secret 只放在笔记后端的受控配置中。

| 方法与路径 | 成功响应 / 要点 |
| --- | --- |
| `POST /api/integrations/notes/v1/events:batch` | HTTP 200 + `requestId` + `results[]`；每批单个 owner，1..100 个事件 |
| `GET /api/notes/v1/items` | `items` / `nextCursor` / `hasMore`；仅本人；支持 `sourceApp`、`projectId`、`reportId`、`includeTombstones`、`limit`、`cursor`；跨 owner/未知 project/report 筛选为 404 |
| `GET /api/notes/v1/items/{external_note_id}?sourceApp=notes-app` | 返回完整活动事件及 `noteId`、`indexState`；未知、已删除或其他 owner 均为安全 404 |
| `PUT /api/notes/v1/items/{external_note_id}?sourceApp=notes-app` | 正文为完整 `operation=upsert` 事件；路径/query 必须与正文一致 |
| `DELETE /api/notes/v1/items/{external_note_id}?sourceApp=notes-app` | 无正文；`X-Note-Version` 是本次删除的新版本；服务端填写删除时间 |
| `GET /notes/export?owner_user_id=<uuid>&since_cursor=...&limit=100` | Pull Sync 补偿；返回 `identity` / `events` / `nextCursor` / `hasMore`，仅包含该 owner 的事件和删除墓碑 |

Pull Sync 的 `/notes/export` 在真实架构中由**笔记服务提供方**暴露，工作台从预注册的 provider base URL 拉取；本 Mock 在同一 loopback 端口模拟这条导出链路。不要根据回调 payload 中的任意 URL 发起拉取。首次不传 `since_cursor`，之后保存并继续使用不透明的 `nextCursor`。`hasMore=false` 时也可能返回非空 checkpoint，用于后续轮询。每次必须提供 UUID `owner_user_id`（规范化为小写），其原始 query bytes 由 HMAC 覆盖。缺失返回 400 `invalid_request`，格式错误 422 `validation_failed`，无启用绑定 400 `identity_unbound`，用户停用 403 `forbidden`。返回 `identity: {kind: "workbench_user_id", value: ownerUserId}`，`events[]` 仍是纯 PrivateNoteEvent，仅包含该 owner 在该 integration/sourceApp 下的事件与墓碑。Mock cursor 有效期为 24 小时，同时绑定 integration 和 owner，跨 owner 使用返回 410 `cursor_expired`，重启/reset 后失效；遇到 `410 cursor_expired` 时丢弃旧 cursor 并重新拉取。

OpenAPI 定义 **6 个**安全方案：`IntegrationId`、`IntegrationSignature`、`UserPAT`、`WorkbenchSession`、`CSRF`、`ExactOrigin`。前两者必须一起使用；Session 写入必须组合 CSRF + ExactOrigin。**Pull Sync 仅支持 HMAC**，X-Timestamp 与 X-Nonce 必填，不能把 User PAT 当作导出凭据。

## 4. S2S HMAC-SHA256 规范与可运行示例

### 4.1 八行规范串

以 UTF-8 编码，严格按下面顺序用 **LF (`\n`)** 拼接，末尾**没有换行**：

```text
WB-NOTES-V1
<X-Integration-Id>
<X-Timestamp>
<X-Nonce>
<UPPERCASE_HTTP_METHOD>
<exact-path-and-query>
<Idempotency-Key>
<sha256(raw-body-bytes), lowercase hex>
```

结果为 `HMAC-SHA256(secret, canonical_utf8_bytes)`，HTTP header 为 `X-Signature-256: sha256=<64位小写hex>`。对原始 body bytes 计算 SHA-256；不要在网关或接收端重新序列化 JSON、变更空格/换行、Unicode 转义、query 顺序或百分号编码后再验签。`canonical_sha256` / `body_sha256` 是签名器返回的诊断字段，**不是 HTTP header**，发送请求前必须剔除。

`X-Timestamp` 为 0..9007199254740991 的非负安全整数 Unix 秒文本，最多 16 位十进制数字（不是毫秒）；拒绝小数、布尔值、指数形式和非数字。`X-Nonce` 为 22..200 个非空白可打印 ASCII 字符，至少 128 位随机性；两个参考实现默认生成 192 位随机 nonce。参与规范串的字段都拒绝 CR/LF 注入及不完整 Unicode surrogate。重复安全 header（包括 Cookie）一律拒绝。GET Pull Sync 使用空 body 的 SHA-256；省略 `Idempotency-Key` 时第七行仍保留为空行。

### 4.2 验证顺序

Verification order: bounded body; duplicate security header and query checks; content-type and required-header checks; enabled integration and constant-time HMAC; ±300-second timestamp; prune expired nonces; read-only nonce replay check; rate limit; nonce capacity check and atomic insert; strict UTF-8/RFC 8259 parse and raw integer token checks; envelope and event-size checks; UUID normalization, strict identity and enabled binding; active owner, role, source and project checks; full schema and semantic validation of every event; keyed raw-body idempotency; report ownership; optimistic concurrency; permanent source block and lifecycle checks; commit and bounded receipt storage.

先按 Content-Length 和实际流式字节限制 body（413），再拒绝重复安全 header（400）。HMAC 与时间窗通过后，从 nonce Map 头部删除过期项，在第一个未过期项停止；检查重放（409）后限流（429），通过容量检查后才原子登记 nonce。429 不新增 nonce。`maxNonces` 默认 50000，满时 503 `storage_unavailable`，绝不驱逐未过期 nonce；过期时间为单调存储时钟 now + 601 秒，覆盖 ±300 秒的签名窗口。时钟回退时只推迟过期，不提前释放 nonce。清理成本为摊销 O(1)。

幂等回执使用有序 Map：`maxReceipts` 默认 10000，`receiptTtlSeconds` 默认 86400；从头清理过期记录，容量满时驱逐最旧回执。超过保留窗口的重试重新执行版本判断，可能不再返回原 requestId。闲置限流桶在 60 秒过期后清理。上述参数可通过 `createMockNotesServer(options)` 配置。Mock 在收完 body 后同步检查/提交；正式后端需要事务、唯一约束和持久幂等实现。

JSON 使用零依赖 RFC 8259 递归下降解析器，最多 32 层容器。所有层级解码转义后检查重复 key（包括 `version` 与 `vers\u0069on`），错误为 400 `invalid_request`。每个数字保留 JSON Pointer 对应的原始 token；schemaVersion、github_id value、version、selector start/end 必须匹配 `^(?:0|[1-9][0-9]*)$` 且经 BigInt 检查不超过 9007199254740991，并满足字段最小值。`1.0`、`1e0`、精度截断的小数和负数均为 422 `validation_failed`。

Cursor 无服务端登记表：格式为 `<base64url(payloadJson)>.<base64url(hmacSha256(cursorMacKey, payloadJson))>`，pull payload 为 `{v:1,integrationId,ownerUserId,epoch,offset,issuedAt,expiresAt}`。恒定时间验证 MAC，并检查版本、integration/owner、reset epoch、`now <= expiresAt` 与 `0 <= offset <= ownerLog.length`。ownerLog 保留被擦除快照的序号槽；只输出有效事件。reset 递增 epoch，重启更换密钥，任何校验失败为 410 `cursor_expired`。

### 4.3 Node.js API：直接发送本地 Batch Push

从仓库根目录复制执行，先启动 Mock：

```bash
node --input-type=module <<'JS'
import { signHeaders, generateNonce } from './docs/contracts/notes-integration/hmac_signer.mjs';
const pathAndQuery = '/api/integrations/notes/v1/events:batch';
const payload = {
  schemaVersion: 1,
  identity: { kind: 'github_id', value: 10001 },
  events: [{
    externalNoteId: 'node-demo-001', sourceApp: 'notes-app', version: 1,
    operation: 'upsert', visibility: 'private',
    projectId: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
    target: { reportId: 'dddddddd-dddd-4ddd-8ddd-111111111111',
      sectionId: '/methodology', anchor: '/methodology' },
    highlightText: '研究 📝', noteMarkdown: '**中文笔记**', tags: [], color: 'yellow',
    createdAt: '2026-12-01T09:00:00Z', updatedAt: '2026-12-01T09:00:00Z',
  }],
};
const rawBody = Buffer.from(JSON.stringify(payload), 'utf8');
const signed = signHeaders('wb_test_hmac_secret_local_mock_only_01', {
  integrationId: 'int_notes_local', timestamp: String(Math.floor(Date.now() / 1000)),
  nonce: generateNonce(), method: 'POST', pathAndQuery,
  idempotencyKey: 'node-demo-write-001', rawBody,
});
const { canonical_sha256, body_sha256, ...headers } = signed;
const response = await fetch(`http://127.0.0.1:18795${pathAndQuery}`, {
  method: 'POST', headers, body: rawBody, signal: AbortSignal.timeout(5000),
});
console.log(response.status, await response.json());
JS
```

Node 导出 `canonicalString(fields)`、`sha256Hex(bytes)`、`generateNonce()`、`sign(secret, fields)`、`signHeaders(secret, fields)`、`verify(signature, secret, fields, { nowSeconds, maxSkewSeconds })` 和 `selfTest()`；`rawBody` 可为 UTF-8 string 或 Uint8Array/Buffer。需要窗口检查时为 `verify` 传 `nowSeconds`；该纯函数不检查用户绑定、重放或幂等状态。

### 4.4 Python API：同样的原始字节约定

```bash
python3 -B <<'PY'
import http.client
import json
import sys
import time
sys.path.insert(0, 'docs/contracts/notes-integration')
from hmac_signer import generate_nonce, sign_headers

path = '/api/integrations/notes/v1/events:batch'
payload = {
    'schemaVersion': 1,
    'identity': {'kind': 'external_binding', 'provider': 'notes-app', 'external_user_id': 'ext-user-10001'},
    'events': [{
        'externalNoteId': 'python-demo-001', 'sourceApp': 'notes-app', 'version': 1,
        'operation': 'upsert', 'visibility': 'private',
        'projectId': 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
        'target': {'dailyReportId': 'daily-2026-12-01', 'anchor': 'paper-01'},
        'highlightText': '研究 📝', 'noteMarkdown': '**中文笔记**', 'tags': [], 'color': 'blue',
        'createdAt': '2026-12-01T09:00:00Z', 'updatedAt': '2026-12-01T09:00:00Z',
    }],
}
raw_body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
signed = sign_headers('wb_test_hmac_secret_local_mock_only_01',
    integration_id='int_notes_local', timestamp=str(int(time.time())), nonce=generate_nonce(),
    method='POST', path_and_query=path, idempotency_key='python-demo-write-001', raw_body=raw_body)
headers = {key: value for key, value in signed.items() if key not in ('canonical_sha256', 'body_sha256')}
connection = http.client.HTTPConnection('127.0.0.1', 18795, timeout=5)
try:
    connection.request('POST', path, body=raw_body, headers=headers)
    response = connection.getresponse()
    print(response.status, response.read().decode('utf-8'))
finally:
    connection.close()
PY
```

Python 导出 `canonical_string`、`sha256_hex`、`generate_nonce`、`sign`、`sign_headers`、`verify`、`self_test`；参数名用 snake_case。`verify(signature, secret, now_seconds=..., **fields)` 在失败时返回 False。两个语言输出相同签名的前提是所有字段和 **raw bytes 完全相同**，不是仅仅 JSON 对象等价。

### 4.5 签名器 CLI + curl 实调（Bash，无 jq）

```bash
NOTES_BODY='{"schemaVersion":1,"identity":{"kind":"workbench_user_id","value":"11111111-1111-4111-8111-111111111111"},"events":[{"externalNoteId":"curl-demo-001","sourceApp":"notes-app","version":1,"operation":"upsert","visibility":"private","target":{"dailyReportId":"daily-2026-12-01","anchor":"paper-01"},"highlightText":"研究 📝","noteMarkdown":"curl 本地联调","tags":[],"color":"yellow","createdAt":"2026-12-01T09:00:00Z","updatedAt":"2026-12-01T09:00:00Z"}]}'
NOTES_REQUEST_PATH='/api/integrations/notes/v1/events:batch'
NOTES_TIMESTAMP="$(date +%s)"
NOTES_NONCE="$(node --input-type=module -e "import { randomBytes } from 'node:crypto'; process.stdout.write(randomBytes(24).toString('base64url'))")"
export NOTES_HMAC_SECRET='wb_test_hmac_secret_local_mock_only_01'
NOTES_CURL_HEADERS=()
while IFS= read -r notes_header; do
  NOTES_CURL_HEADERS+=(-H "$notes_header")
done < <(
  printf '%s' "$NOTES_BODY" |
    node docs/contracts/notes-integration/hmac_signer.mjs sign \
      --integration-id int_notes_local --timestamp "$NOTES_TIMESTAMP" \
      --nonce "$NOTES_NONCE" --method POST --path-and-query "$NOTES_REQUEST_PATH" \
      --idempotency-key curl-demo-write-001 |
    python3 -c 'import json,sys; h=json.load(sys.stdin); [print(k+": "+v) for k,v in h.items() if k not in ("canonical_sha256","body_sha256")]'
)
curl --silent --show-error -X POST "http://127.0.0.1:18795$NOTES_REQUEST_PATH" \
  "${NOTES_CURL_HEADERS[@]}" --data-binary "$NOTES_BODY"

curl --silent --show-error \
  -H 'Authorization: Bearer wb_pat_devrw001_mockSecretReadWriteToken1234567890' \
  'http://127.0.0.1:18795/api/notes/v1/items/curl-demo-001?sourceApp=notes-app'
unset NOTES_HMAC_SECRET
```

同一条 `sign` 命令可换为 `python3 .../hmac_signer.py sign`，两者都从标准输入读取原始 bytes，也支持互斥的 `--body` / `--body-file`。CLI 验签用 `verify`、`--signature` 和 `--now-seconds`；退出码 0=成功，1=验签失败，2=输入错误。Secret 可以通过 `NOTES_HMAC_SECRET` 传入，输出不含 Secret。

### 4.6 重试规则

**必须更换新的 `X-Timestamp` 和新的 `X-Nonce`，保持同一个 `Idempotency-Key` 与完全相同的 raw body，然后重新计算签名。** 若仍在同一秒，可等待下一秒再生成新 timestamp；不要把时间戳误写成毫秒。先把本次 raw bytes 固定下来再发送，重试不要重新 JSON 序列化。

原包重发先命中 `409 replay_detected`；新 nonce + 同键不同 raw bytes 命中 `409 idempotency_conflict`。有效重试返回原缓存响应（包括原 `requestId`），不再次写入或推进导出序号。Mock 幂等记录在内存中保留到 reset/重启；不代表正式服务的幂等保留期限。S2S key 以 integration 为范围，用户写 key 以 owner 为范围，同范围内不要把一个 key 分配给不同写请求。

## 5. 身份映射与绑定红线

只允许以下三种 `identity`，字段不能混搭，也不能追加未知字段：

```json
{"kind":"workbench_user_id","value":"11111111-1111-4111-8111-111111111111"}
```

```json
{"kind":"github_id","value":10001}
```

```json
{"kind":"external_binding","provider":"notes-app","external_user_id":"ext-user-10001"}
```

`github_id` 必须是 1..9007199254740991 的安全正整数，不能用数字字符串替代；UUID 必须合法。**严禁按可变的 `github_login`、`username` 或邮箱自动归属用户**，即使它们附加在一个正确 identity 对象中也应拒绝。

有效 HMAC 仅证明请求来自持有 integration Secret 的服务，不能授权写任意 `user_id`。工作台必须先解析不可变身份，再确认 `wb_integration_bindings` 中存在该 integration 与 owner 的显式绑定；不存在返回 `400 identity_unbound`。后续还要检查 active 用户、角色、sourceApp 和 project/report 所有权。不要让一个正确签名绕过这些检查。

## 6. 三种 Target 与浏览器偏移转换

三种 Target 互斥：不能把 `reportId`、`dailyReportId`、外部 `url` 或其专属定位字段混在同一对象中。事件必须始终 `visibility: "private"`；来源是公开日报或公开网页也不能将笔记自动设为 public。

### 6.1 站内报告

```json
{
  "reportId": "dddddddd-dddd-4ddd-8ddd-111111111111",
  "reportVersion": "rep-v1",
  "sectionId": "/methodology",
  "anchor": "/methodology"
}
```

`reportId + sectionId + anchor` 必填，`reportVersion` 可选。report 与传入的 project 都必须属于已鉴权 owner；来源不存在或跨 owner 返回安全 404。

Report locations are normalized before persistence and semantic comparison in production and Mock. `sectionId` and plain `anchor` accept only schema JSON pointers made of known report field names and numeric indexes (for example `/sections/0/paragraphs/0/text`, `/chapters/1/subsections/0/blocks/2/text`) or numeric structural IDs (`sec-12`, `section-4`, `p-2`, `paragraph-3`, `blk-34`, `block-5`, `chapter-1`, `paper-1`). Bare report field names map to their root pointers; the supported legacy aliases `section-one`, `paragraph-one`, `methods`, and `retrieval-evaluation` map to `/sections/0`, `/sections/0/paragraphs/0`, `/methodology`, and `/methodology`. A leading `#` on these locations is removed. Arbitrary words, excerpts, whitespace, CJK text, and content-derived dictionary keys are never persisted as locations. An unsupported section becomes `/`; an unsupported anchor falls back to that normalized section.

`wb-sel:v1?ptr=...&s=...&e=...` retains only a verified schema pointer and safe integer offsets with `0 <= s < e`. Context parameters such as `pre`, `suf`, `exact`, and unknown aliases are discarded. Verified methodology paths include `/methodology/inclusionCriteria/0` and `/methodology/exclusionCriteria/0`; the bundled report corpus is checked in all three runtimes. An invalid or ambiguous position falls back to the normalized section. Legacy decoding for in-memory highlight matching does not authorize writing opaque anchors. Archived repairs sanitize persisted report provenance even if an older server retargeted the note to a daily or external target; production publishes the repaired archived HEAD once at a fresh version and export sequence (subject to the version ceiling exception below). Completed repairs are skipped using indexed dirty identities; future source lifecycle transitions enqueue only affected notes. Independent daily/external notes keep their own anchor and selector contract.

An active identity with report provenance cannot be retargeted to a non-report target: a newer upsert returns `409 version_conflict` (batch: HTTP 200 with item `version_conflict`). Report-to-report updates retain a content-free set of all prior report provenance IDs through subsequent updates and tombstones; ownership, archival and deletion checks cover the incoming target and every retained report. Legacy repair prefers the retained sync record’s reportId if verified by source provenance, otherwise the lexicographically first verified report ID, and atomically aligns wire target and report-filter metadata. A permanent deletion continues to return `source_deleted` and cannot be bypassed by retargeting.

### 6.2 公开日报

```json
{"dailyReportId":"daily-2026-12-01","anchor":"paper-01"}
```

两项必填。不能同时带内部报告 ID、sectionId、reportVersion、外部 URL 或 selectors。

### 6.3 外部网页 / arXiv

```json
{
  "url": "https://arxiv.org/abs/2610.35868",
  "canonicalArxivId": "2610.35868",
  "title": "论文与研究笔记",
  "selectors": [
    {"type":"TextQuoteSelector","exact":"研究📝","prefix":"前文 ","suffix":" 后文"},
    {"type":"TextPositionSelector","start":3,"end":6}
  ]
}
```

`url + title + selectors` 必填；普通网页可不带 `canonicalArxivId`。URL 仅接受合法 http(s) URI，禁止 `https://user:password@host/...`，中文路径需百分号编码，国际化 host 使用 IDNA。`canonicalArxivId` 不带 `vN` 后缀，支持新式 `2610.35868` 和旧式 `hep-th/9901001`。`TextQuoteSelector.exact` 非空，prefix/suffix 可选；`TextPositionSelector` 使用从 0 开始、end 不包含的 **Unicode code point** 偏移，必须 `end > start >= 0`，且 start/end 不超过 9007199254740991。selectors 为 1..2 项，同一 type 不得重复。

### 6.4 UTF-16 → Unicode code point

浏览器 DOM Range 的文本节点 offset、JS `string.length` 和 `slice` 下标基于 UTF-16 code unit。emoji 等非 BMP 字符占两个 code unit；提交 selector 前应转换：

```js
function utf16OffsetToCodePointOffset(text, utf16Offset) {
  if (typeof text !== 'string' || !Number.isInteger(utf16Offset) ||
      utf16Offset < 0 || utf16Offset > text.length) {
    throw new RangeError('Invalid UTF-16 offset');
  }
  const previous = text.charCodeAt(utf16Offset - 1);
  const current = text.charCodeAt(utf16Offset);
  if (previous >= 0xD800 && previous <= 0xDBFF && current >= 0xDC00 && current <= 0xDFFF) {
    throw new RangeError('Offset splits a surrogate pair');
  }
  return Array.from(text.slice(0, utf16Offset)).length;
}

const text = 'A📝中文';
const start = utf16OffsetToCodePointOffset(text, 3); // 2，指向「中」
const end = utf16OffsetToCodePointOffset(text, 4);   // 3，选区 [2,3)
```

跨多个 DOM 文本节点时，先定义双方一致的文本抽取、拼接、空白与换行规则，得到完整定位文本及 UTF-16 偏移，再做转换。不要直接把局部节点 offset、UTF-8 字节偏移或可见字形数当作 code point 偏移；服务端的范围语义校验不会替客户端修复定位。

## 7. 幂等、版本并发、墓碑与来源生命周期

所有 UUID（workbench_user_id、owner_user_id、projectId、reportId）在查找、比较和存储前统一转为小写。`externalNoteId` 为 1..200 个 Unicode code point，禁止 `.`、`..`、`/`、`\`、C0/C1 控制字符和 DEL；Batch 与 PUT/GET/DELETE 路径统一以 422 `validation_failed` 拒绝，避免创建无法寻址的笔记。

笔记主键为 `(sourceApp, ownerUserId, externalNoteId)`，版本为 `1..9007199254740991` 的整数。完成格式和所有权检查后，stale/duplicate/conflict 优先返回；只有实际新写入才检查来源生命周期。`createdAt/updatedAt/deletedAt` 使用合法 RFC 3339 时间；`createdAt <= updatedAt`，delete 的 `deletedAt >= createdAt`，比较保留完整小数秒精度。upsert 的 `deletedAt` 只能省略或为 null；delete 必须显式带非空时间（用户 DELETE 则由服务端构造）。

用户 DELETE 先判断版本：低版本返回 `ignored_stale`，同版已删除返回 `duplicate`，同版活动返回 409 `version_conflict`；仅新版本才生成 `deletedAt = max(serverNow, existing.createdAt, existing.updatedAt)`，可删除未来时间的笔记。

笔记删除是永久操作：原 `externalNoteId` 不能通过提高 `version` 恢复，来源仍在线或更换 target 也不能绕过墓碑。新笔记必须使用新的 `externalNoteId`。完成低版/同版并发判断后，更高版本 upsert 的单条 PUT 返回 410 `source_deleted`；Batch 整体返回 HTTP 200，对应项为 `status=source_deleted`、`errorCode=source_deleted`，不修改墓碑或推进导出序号。

引用永久删除报告的 upsert（即使被拒绝）或 delete 会在该笔记 key 上锁存 `permanentlyBlockedSource=true`；后续 delete 即使指向在线报告也不能清除该标记。所有更高版本 upsert 持续返回 PUT 410 / Batch 项 `source_deleted`；只有本地 reset 清空测试状态。

upsert 必须带 target、highlightText、noteMarkdown、tags、color，highlightText 与 noteMarkdown 至少一项去空白后非空。字符串长度按 Unicode code point，highlightText 最多 20,000，noteMarkdown 最多 50,000；tags 最多 32 个且唯一，每项 1..64 字符。批次最多 100 个事件，raw body 最多 **1 MiB = 1,048,576 bytes**；单条 PUT raw body及批次内每个事件的 UTF-8 JSON 序列化结果最多 **128 KiB = 131,072 bytes**。字节上限可能先于字符上限触发。

| 当前状态 / 请求条件 | 单条 PUT/DELETE | Batch Push | 状态变化 |
| --- | --- | --- | --- |
| 无记录，upsert v1 | 200 `applied` | 200，项 `applied` | 建立活动笔记；`indexState=pending` |
| 活动 v3，upsert v2 | 200 `ignored_stale` | 200，项 `ignored_stale` | 完整保留 v3，不追加导出事件 |
| 活动 v3，完全相同的 v3 | 200 `duplicate` | 200，项 `duplicate` | 不重写，不推进序号 |
| 活动 v3，同版不同内容/操作 | 409 `version_conflict` | **HTTP 200**，项 `status=version_conflict`、`errorCode=version_conflict` | 保留原 v3 |
| 活动 v3，delete v4 | 200 `deleted` | 200，项 `deleted` | 清除正文/选区等内容，保留 v4 最小墓碑 |
| 未知 note，delete v2 | 200 `deleted` | 200，项 `deleted` | 仍写 v2 墓碑，阻断迟到 v1 |
| 墓碑 v4，upsert v3 | 200 `ignored_stale` | 200，项 `ignored_stale` | 不复活，GET 仍为 404 |
| 墓碑 v4，upsert v4 | 409 `version_conflict` | 200，项 `version_conflict` + 同名 errorCode | 不复活 |
| 墓碑 v4，delete v4 | 用户 DELETE 返回 200 `duplicate` | 相同 delete 事件为 `duplicate`；时间等语义不同则 `version_conflict` | 保持墓碑 |
| 墓碑 v4，upsert v5，来源仍有效 | 410 `source_deleted` | **HTTP 200**，项 `status=source_deleted`、`errorCode=source_deleted` | 永久保留墓碑；新笔记须使用新的 `externalNoteId` |
| 新 timestamp/nonce，同 key、同 raw bytes | 返回原缓存 200 | 返回原缓存 200 | 幂等命中，无二次写入 |
| 新 nonce，同 key、不同 raw bytes | 409 `idempotency_conflict` | 同左 | 无变化 |
| 同 integration 重用 nonce | 用户 API 不使用 S2S nonce | 409 `replay_detected` | 早于幂等查询拒绝 |
| targeting 已永久删除 report | 410 `source_deleted` | 200，项 `source_deleted` + 同名 errorCode | 不允许重新挂载或通过改 target 绕过旧来源删除屏障 |
| targeting >30 天 archived report，highlightText 非空 | 410 `report_archived` | 200，项 `report_archived` + 同名 errorCode | 拒绝保留来源高亮 |
| 同上，highlightText="" 且自写 noteMarkdown 非空 | 200 `applied` | 200，项 `applied` | 允许仅保留自写笔记 |
| Pull Sync cursor 未知、过期、篡改或 reset 失效 | 不适用 | `/notes/export` 返回 410 `cursor_expired` | 丢弃 checkpoint，重新拉取 |

相同版本比较的是规范化后的事件语义：对象 key 顺序不影响比较，upsert 的缺省/显式 null deletedAt 视为相同；数组顺序与正文内容仍有意义。同 key 幂等比较的则是原始请求 bytes，重排 JSON 即可能冲突。收到 `ignored_stale` / `duplicate` 时检查 `currentVersion`，不要把本地旧版本覆盖回去。冲突应由笔记端重新拉取、选择内容并递增版本处理。

Report-target normalization above applies to **both upserts and batch delete events**, including optional targets on tombstones. Equal-version events differing only in discarded report context are `duplicate`; changed note bodies, verified locations, offsets, or other retained semantics remain `version_conflict`. Raw-byte idempotency is unchanged: changing discarded context under the same idempotency key still yields `idempotency_conflict`. Legacy upsert semantic digests are migrated under the owner transaction **before** retention erases any original body or selector context. If an older worker already scrubbed a row without migration, its original digest is preserved; only an identical raw retry can prove that digest using transient request data before migration. A redacted projection never substitutes for the original event. After archival republication, older retries are stale and equal-version retries compare against the new HEAD digest, for both PUT and batch. Delete exports remain minimal tombstones, and normalization never permits resurrection.

Mandatory retention has one version-ceiling exception: when the current version is `9007199254740991`, archival redaction or a mandatory retention/privacy tombstone keeps that version and publishes a **fresh export sequence**, with a recomputed digest for the redacted HEAD. No read, repair or export emits a larger integer. Incremental consumers must apply that fresh checkpoint even when the note version is unchanged. This exception is internal to retention and mandatory privacy erasure: a client DELETE at the same version as a live note still returns `409 version_conflict` (including at the ceiling), while DELETE of an existing ceiling tombstone is `duplicate`; versions above the ceiling remain `422 validation_failed`. The mock uses fixed report lifecycle fixtures and does not run retention or synthesize archival versions; it preserves the same client DELETE/version validation rules.

删除会清理活动记录里的正文及旧导出 upsert 快照，仅保留身份、版本、时间等最小墓碑；导出序号可能有空洞。列表默认不含墓碑，`includeTombstones=true` 可读最小墓碑；单条 GET 对墓碑仍返回 404。Mock 不模拟真实索引器，`pending` 不代表生产索引已完成。

## 8. HTTP 状态码与错误码完整字典

顶层错误统一为以下结构，顶层只有 `error`，内部只有 `code`、`message`、`requestId`：

```json
{
  "error": {
    "code": "validation_failed",
    "message": "Request does not satisfy the notes contract.",
    "requestId": "99999999-9999-4999-8999-999999999999"
  }
}
```

错误体不回显原文、Secret、PAT、Cookie、CSRF、签名或堆栈。以 code 做程序分支，不依赖英文 message 文案。响应含 `Cache-Control: no-store` 与 `Vary: Cookie, Authorization`；429 另带 `Retry-After: 60`（Mock 行为）。

| HTTP | code | 触发条件 / 客户端处理 |
| --- | --- | --- |
| 400 | `invalid_request` | 缺少/重复安全 header、非法 JSON/UTF-8、错误 Content-Type、PAT 与 Session 混用、非法 query 等；修正请求 |
| 400 | `identity_unbound` | 无显式 integration-owner 绑定；进入受信绑定流程，不按用户名补猜 |
| 401 | `unauthenticated` | PAT/Session 不存在、格式错误、已撤销或过期；重新认证 |
| 401 | `invalid_signature` | HMAC 错误、integration 未知或停用；检查原始 bytes 和配置 |
| 401 | `timestamp_out_of_window` | 正确 HMAC 的时间戳超出 ±300 秒；校时并重新签名 |
| 401 | `authz_stale` | 凭据 authz_version 与用户当前版本不一致；重新签发凭据 |
| 403 | `forbidden` | 禁用用户、角色不允许 upsert、integration 的 sourceApp 不符；修正授权 |
| 403 | `scope_denied` | PAT 缺少 `notes:read` 或 `notes:write`；申请最小所需 scope |
| 403 | `origin_rejected` | Session 写入缺少 Origin 或不在精确 allowlist；检查同源配置 |
| 403 | `csrf_invalid` | Session 写入 CSRF 缺失/不匹配；刷新站内 CSRF 状态 |
| 404 | `not_found` | note/source 不存在、note 已删除或跨 owner project/report；不泄露存在性 |
| 409 | `replay_detected` | S2S nonce 已使用；新 timestamp/nonce、同 key/body 重新签名 |
| 409 | `idempotency_conflict` | 同幂等键对应不同原始请求内容；不要盲目重试或用原 key 改内容 |
| 409 | `version_conflict` | 同版不同内容/操作；单条 API 返回此 HTTP，批次为 200 内逐项错误 |
| 410 | `source_deleted` | 笔记身份或来源报告已永久删除；新笔记须新身份，且不能挂载已删除报告；批次为 200 内逐项错误 |
| 410 | `report_archived` | >30 天归档来源仍提交高亮；只提交空 highlightText 和自写 noteMarkdown；批次为逐项错误 |
| 410 | `cursor_expired` | Pull cursor 无效、过期或 reset 失效；重新初始化拉取 |
| 413 | `payload_too_large` | 超过批次 1 MiB 或单条 128 KiB；减小内容/拆批 |
| 422 | `validation_failed` | Schema/语义不合规，包括 public、版本/时间/selector 错误、PUT 路径/query 与正文不一致；修正数据 |
| 429 | `rate_limited` | 达到限流额度；按 Retry-After 退避，S2S 重试重新签名 |
| 503 | `storage_unavailable` | 存储不可用或 Mock 内部异常；退避并按幂等规则重试，错误体不暴露内部异常 |

HTTP 200 也必须读取 `results[]`：`version_conflict`、`source_deleted`、`report_archived` 属于逐项失败；相邻项可能已成功，不要把整个批次当成全成功或全失败。格式/身份/所有权等预检失败则拒绝整个批次且不写任何项。

## 9. 面向笔记端与前端插件的安全核对清单

- [ ] 笔记始终显式 `visibility: "private"`；服务端拒绝 public，不做静默转换。
- [ ] 每批一个 owner、一个明确身份；只用 UUID / 正整数 github_id / 显式 external_binding；确认 integration-owner 绑定。
- [ ] 插件使用最小 scope 的 User PAT；Secret 仅保存在笔记后端；Session 与 PAT 不混用，PAT 撤销/过期/authz_version 更新立即生效。
- [ ] 站内 Session 写入同时有有效 Cookie、CSRF、精确 Origin；插件不复用 Session token。
- [ ] 固定 raw UTF-8 bytes 后签名；包含完整 method/path/query；禁止 CR/LF、重复安全 header；Secret/签名不进普通日志。
- [ ] 使用随机 nonce；重试更换 timestamp/nonce，保持 key/body bytes；按 429 退避，不无限重放原包。
- [ ] 只提交一个 Target 分支；对浏览器 UTF-16 offset 做 code point 转换；selector type 不重复、end > start；外部 URL 禁止内嵌凭据。
- [ ] 创建/更新时间有序，版本严格单调且不越过 JS 安全整数；尊重 duplicate/stale/conflict，不用旧 upsert 覆盖墓碑。
- [ ] 检查 project/report owner；跨 owner 与未知资源均按安全 404 处理；归档/删除来源限制也适用于重试和改 target。
- [ ] 按 UTF-8 bytes 限制大小，不能只测 JS `.length`；批次 <=100、<=1 MiB、每条 <=128 KiB。
- [ ] 逐项读取批次结果；删除清理本地正文和旧缓存；Pull Sync 接收墓碑并保存最终 checkpoint，cursor 过期重建同步状态。
- [ ] provider 拉取地址只用受信配置，限定导出凭据范围；不要信任 payload 提供的任意 URL。
- [ ] 私有响应不缓存；错误、诊断接口和日志不回显正文、选区、凭据或堆栈。
- [ ] 在无 `node_modules` 的环境运行全部合规测试、两个签名器自检；所有本地测试夹具不得复制到生产。

## 10. 独立安全审计修正记录

本次审计修正了重复 Cookie header 漏检、超限/中断请求的错误事件处理、亚毫秒时间顺序校验、跨语言 Unicode 与 timestamp 长度差异，以及不安全的数字身份/selector 范围。Schema 严格拒绝标识符末尾换行与 URL 内嵌凭据；列表对跨 owner 项目/报告筛选返回安全 404，所有路由拒绝未知/重复 query 参数。

OpenAPI 移除未实现的 PullSyncBearer，补齐本地调试端点、各路由真实状态/错误码、无缓存响应头与读取请求大小限制。测试无第三方 imports，始终验证所有引用和示例，并对每个真实 HTTP 响应检查 OpenAPI。新增回归覆盖 chunked 超限后存活、未认证请求不占用 nonce、全安全 header 重复、完整时间精度、导出 owner/source 隔离、跨 integration cursor、墓碑及角色限制。

各操作的顶层错误映射如下（完整 code 见 OpenAPI 的 `x-error-codes`；所有响应包含 `Cache-Control: no-store` 和 `Vary: Cookie, Authorization`）：

| 方法 / 路径 | 顶层错误 HTTP |
| --- | --- |
| `POST /api/integrations/notes/v1/events:batch` | 400, 401, 403, 404, 409, 413, 422, 429, 503 |
| `GET /api/notes/v1/items` | 400, 401, 403, 404, 413, 422, 429, 503 |
| `GET /api/notes/v1/items/{external_note_id}` | 400, 401, 403, 404, 413, 422, 429, 503 |
| `PUT /api/notes/v1/items/{external_note_id}` | 400, 401, 403, 404, 409, 410, 413, 422, 429, 503 |
| `DELETE /api/notes/v1/items/{external_note_id}` | 400, 401, 403, 404, 409, 413, 422, 429, 503 |
| `GET /notes/export` | 400, 401, 403, 409, 410, 413, 422, 429, 503 |
| `GET /healthz` | 400, 413, 503 |
| `GET /mock/state` | 400, 413, 503 |
| `POST /mock/reset` | 400, 403, 413, 503 |

批次的 version_conflict / source_deleted / report_archived 仍属于 HTTP 200 的逐项结果。GET/DELETE 必须空正文；即使是读取请求，也先执行流式上限检查（/notes/export 为 1 MiB，其余读取与用户写入为 128 KiB）。
