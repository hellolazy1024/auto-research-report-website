# 统一认证：本地注册、密码登录与离线管理员（Auth Schema v3）

本文冻结网站后端与前端的接口。本地账号与 GitHub 账号共用成员、会话、CSRF、研究归属和管理员授权；两种身份不会自动合并。网站仍要求配置固定 Origin、GitHub OAuth 和稳定的 GitHub 引导管理员 ID。

## 成员与会话

`CurrentMember.public()`、会话接口、注册/登录响应、管理员成员列表及更新响应使用相同成员字段：

| 字段 | 类型与含义 |
| --- | --- |
| `user_id` | UUID 字符串，稳定的内部身份与研究归属键 |
| `auth_provider` | `github` 或 `local` |
| `auth_kind` | `auth_provider` 的兼容镜像；Python 同名只读 property |
| `github_id` | GitHub 正整数 ID；本地账号为 `null` |
| `github_login` | GitHub 登录名；首次 OAuth 前的引导管理员可为 `""`；本地账号为 `null` |
| `username` | GitHub 默认登录名；本地账号保留注册大小写 |
| `display_name` | 默认等于 `username` |
| `is_admin` | 布尔值；公开注册始终为 `false` |
| `status` | `active` 或 `disabled` |
| `daily_generation_limit` | 整数 `0..100000`，默认 5 |
| `active_job_limit` | 整数 `1..100`，默认 1 |

管理员成员列表另保留 `created_at`、`last_login_at`。Python `CurrentMember` 保留原七个位置参数，公开成员对象恰好 11 个字段。新字段默认 `auth_provider="github"`、`username=""`、`display_name=""`。

统一 `SessionPayload`：

```json
{
  "authenticated": true,
  "member": {
    "user_id": "<uuid>",
    "auth_provider": "local",
    "auth_kind": "local",
    "github_id": null,
    "github_login": null,
    "username": "IntelliStream",
    "display_name": "IntelliStream",
    "is_admin": true,
    "status": "active",
    "daily_generation_limit": 5,
    "active_job_limit": 1
  },
  "csrf_token": "<64位十六进制字符串>",
  "expires_at": "2026-12-08T02:00:00Z"
}
```

`expires_at` 为 UTC，取会话绝对到期与空闲到期的较早时间。以下接口的成功及错误响应均设置 `Cache-Control: no-store`、`Vary: Cookie`。

| 接口 | 成功状态 | 行为 |
| --- | --- | --- |
| `POST /auth/local/register` | 201 | 公开注册，即刻激活普通成员并登录 |
| `POST /auth/local/login` | 200 | 本地密码登录，签发新会话 |
| `GET /auth/me` | 200 | 只读检查会话，返回 SessionPayload；不触碰会话时间或消费 OAuth notice |
| `GET /api/session` | 200 | 保持旧行为，先消费一次性 OAuth notice，再检查并按既有间隔刷新会话 |

未登录、停用或未配置时，检查接口分别返回相应 `401`、`403` 或 `503`。旧 `/api/session` 的 OAuth notice 错误继续保留原有可选 `github_login` 字段，保证兼容；新增本地接口的错误严格为 `{"detail":{"code":"...","message":"固定中文消息"}}`，不回显密码、验证输入或数据库错误。

## 注册与登录请求

注册只接受严格 JSON 对象 `{"username": "Alice", "password": "<用户密码>", "displayName": null}`。登录只接受 `username` 与 `password`。禁止类型转换及额外字段，包含 `is_admin`、`isAdmin`、`role`、`status`、额度、`github_id`、`auth_provider` 的注册请求全部返回 **400 invalid_input**。

- 注册用户名完整匹配 `^[A-Za-z0-9][A-Za-z0-9._-]{2,31}\Z`：3–32 个 ASCII 字符，不去除首尾空白。
- 注册密码 8–128 个字符，UTF-8 至多 512 字节，保留所有空白。登录密码 1–256 个字符、UTF-8 最多 512 字节，用户名非空且最多 64 字符；注册及登录密码均禁止 NUL。管理员密码默认 16–256 字符，拒绝纯空白；公开注册保留纯空白密码。
- `displayName` 缺省、`null` 或去除空白后为空时使用用户名；否则去除首尾空白后至多 64 个字符，禁止 Unicode `Cc` 控制字符（含 ASCII 与 C1）及 `Cf` 不可见格式字符（如 BOM `\uFEFF`、零宽空格 `\u200B`、双向覆盖符 `\u202E`）。先去除首尾空白再检查，因此 `"\tAlice\t"` 规范化为 `"Alice"`。
- 本地用户名通过 `username_norm=username.strip().casefold()` 唯一匹配，保留原始大小写用于展示。登录查找和账号限流均使用相同的 strip/casefold 规则。
- 两个 POST 接口均检查初始化/配置、固定 Host、唯一且精确匹配的 Origin，并拒绝 `Sec-Fetch-Site: cross-site`。这两个入口无需 `X-CSRF-Token`；既有研究写入、成员修改、退出接口仍必须验证 CSRF。
- Content-Type 必须为 `application/json`（允许 charset 参数）；请求体最多 4096 字节，读取超时 5 秒。组合应用的外层请求中间件使用相同限制。

| HTTP | code | 固定消息 |
| --- | --- | --- |
| 400 | `invalid_input` | 提交内容无效，请核对后重试。 |
| 409 | `username_taken` | 该用户名已被注册，请更换其他用户名。 |
| 401 | `invalid_credentials` | 用户名或密码错误。 |
| 429 | `account_locked` | 登录失败次数过多，请稍后再试。 |
| 403 | `member_disabled` | 账号已停用，请联系管理员。 |
| 429 | `rate_limited` | 请求过于频繁，请稍后重试。 |
| 415 | `json_required` | 请使用 JSON 提交。 |
| 413 | `input_too_large` | 请求内容过长。 |
| 408 | `input_timeout` | 提交超时，请重试。 |
| 503 | `auth_unavailable` | 登录服务尚未配置完成，请联系管理员。 |

来源不符为 `403 origin_rejected`，Host 不符保持既有 `400 invalid_host`。来源错误使用入口的固定中文消息（组合网站：`请从研究工作台发起操作。`；本地路由检查：`请求来源验证未通过，请通过本站重试。`），Host 错误同样不回显输入。

## 密码、限流和会话

密码散列：`hashlib.scrypt`，16 字节随机盐，`n=16384,r=8,p=1,dklen=32,maxmem=64*1024*1024`，编码为 `scrypt$16384$8$1$<URL-safe无填充Base64盐>$<URL-safe无填充Base64派生值>`。HTTP 散列与校验均在 `asyncio.to_thread` 执行；校验使用 `hmac.compare_digest`。不存在的用户名使用进程启动时预先计算的 dummy hash，执行相同 scrypt 校验；不会匹配只有 GitHub 身份的成员。

限流使用进程内、线程安全、容量有界的滑动窗口，默认 60 秒。多个进程不共享窗口；网站实例锁仍限制同一数据目录的运行实例。

| AuthConfig 字段 | 默认值 | 环境变量 |
| --- | --- | --- |
| `local_register_rate_limit` | 每 IP 10/窗口 | `WORKBENCH_LOCAL_REGISTER_RATE_LIMIT` |
| `local_login_ip_rate_limit` | 每 IP 20/窗口 | `WORKBENCH_LOCAL_LOGIN_IP_RATE_LIMIT` |
| `local_login_account_rate_limit` | 每账号 10/窗口 | `WORKBENCH_LOCAL_LOGIN_ACCOUNT_RATE_LIMIT` |
| `local_login_max_failures` | 5 | `WORKBENCH_LOCAL_LOGIN_MAX_FAILURES` |
| `local_login_lockout_seconds` | runner 默认 900 秒；直接 AuthConfig 保留 PR #103 的 300 秒 | `WORKBENCH_LOCAL_LOGIN_LOCKOUT_SECONDS` |
| `trusted_proxy_client_ip_header` | `""`（禁用） | `WORKBENCH_TRUSTED_PROXY_CLIENT_IP_HEADER` |

以上六项均可放入 runner 的私有 JSON 配置文件；`--check` 会验证并拒绝非法值。五项数字配置必须为 `1..100000` 的整数。限流及锁定响应携带 `Retry-After` 整数秒；每种限流仍保留每窗口 `limit * 10` 的进程全局上限，账号限流及密码失败锁定不因客户端 IP 改变而重置。

客户端 IP 默认使用直接连接地址，严格忽略 `CF-Connecting-IP` 和 `X-Forwarded-For`。`WORKBENCH_TRUSTED_PROXY_CLIENT_IP_HEADER` 只允许 `""`、`"cf-connecting-ip"`、`"x-forwarded-for"`，大小写输入统一转为小写，其他值拒绝启动。只有显式启用且直接连接地址为 loopback 时才读取所选请求头；非 loopback 连接始终忽略转发头。IPv4、IPv6 及 IPv4-mapped IPv6 均规范化，`::ffff:127.0.0.1` 视为 loopback。

**Named Cloudflare Tunnel → Website loopback** 部署推荐在私有 runner 配置中设置 `"WORKBENCH_TRUSTED_PROXY_CLIENT_IP_HEADER": "cf-connecting-ip"`，保持 Uvicorn `proxy_headers=False`。仅在可信代理覆盖该头、且 loopback 入口只接受可信本机程序连接的拓扑下启用；Cloudflare Tunnel 的不同外部客户端将使用各自的 IP 限流桶。`CF-Connecting-IP` 必须恰有一个头且内容为单个有效 IP；缺失、重复、逗号列表或格式错误均回退到直接连接 IP。

使用 `"x-forwarded-for"` 时，可信 loopback 代理必须把其观察到的客户端 IP 追加到列表末尾；合并所有同名头后只取最右侧值，忽略攻击者可能预置的前缀。缺失或最右侧值无效时回退到直接连接 IP，绝不从左侧挑选替代地址。

错误密码在 `BEGIN IMMEDIATE` 内原子累计失败次数，达到阈值的这一次仍返回 401；后续在锁定期限内返回 429。锁定期结束后重新开始失败预算，成功则清零。校验完成后的事务再次检查锁定、当前密码散列和成员状态，防止并发锁定、停用或轮换绕过检查。只有密码正确才返回 `member_disabled`；错误密码始终返回 `invalid_credentials`。

注册在同一事务内创建成员、凭据、会话及 `auth.local.register` 成功审计；唯一性冲突整笔回滚。登录成功更新 `last_login_at`、重置失败状态、清理到期会话、签发新会话并记录 `auth.local.login`。登录失败及锁定审计、失败计数须先提交再返回错误。

本地认证与离线管理员 action/result 参考表（无明文密码或散列）：

| action | result | 含义 |
| --- | --- | --- |
| `auth.local.register` | `success`, `rate_limited` | 公开注册及有界限流拒绝审计 |
| `auth.local.login` | `success`, `invalid_credentials`, `member_disabled`, `account_locked`, `rate_limited` | 统一登录；正确密码遇 member.status 非 active 或 credential.disabled_at 非空为 403，错误密码为 401 |
| `local.login` | `success`, `invalid_credentials`, `rate_limited`, `local_disabled`, `admin_required` | PR #103 历史审计原样保留，不重写 |
| `local_admin.provision` | `success` | operations CLI 首次建立管理员 |
| `local_admin.bootstrap` | `success` | bootstrap CLI 首次建立管理员 |
| `local_admin.rotate_password` | `success` | 任一 CLI 轮换密码，撤销旧会话 |
| `local_admin.disable` | `success` | operations CLI 停用账号、凭据并撤销会话 |

限流拒绝审计按 action 每窗口至多一次，避免写入放大。错误密码、未知账号和校验期间轮换均为 401，不清除已有浏览器会话；有效密码遇停用账号为 403，撤销并清除旧浏览器会话。

## GitHub 跳转兼容

`GET /auth/github/login?return_to=...` 完全保持原行为，出现 `return_to` 时优先使用，即使其值为空。仅未提供 `return_to` 时处理 `next`：`/#...` 经 `safe_return_to`；以单个 `/` 开头且不含 `#` 的安全路径转为 `/#` 加原路径后再次校验；其他输入回退到 `login_return_path`。PKCE、state、绑定 Cookie、一次性状态消费和回调验证保持不变。

## SQLite Schema v3 与双路径迁移

`AUTH_SCHEMA_VERSION = 3`。`wb_auth_schema` 只接受 `[(1,)]`、`[(2,)]` 或 `[(3,)]`；新数据库直接建 v3，v1 和 PR #103 v2 原地自动迁移到 v3，v3 重入无持久化修改。其他版本（含 0、负数、4、空表、多版本表）在任何持久化写入、甚至 `PRAGMA journal_mode=WAL` 之前抛出 `ValueError("unsupported auth schema version")`，数据库字节保持不变。

`wb_auth_members`：保留 `user_id TEXT PRIMARY KEY`、权限、状态、额度与时间字段；新增 `auth_provider TEXT NOT NULL DEFAULT 'github'`（只允许 github/local）、`username TEXT NOT NULL DEFAULT ''`、`display_name TEXT NOT NULL DEFAULT ''`。`github_id INTEGER` 允许空或正整数，`github_login TEXT NOT NULL DEFAULT ''`。联合 CHECK 保证 GitHub 必有 github_id、本地必无 github_id。本地数据库行的 github_login 为 `''`，所有公共投影转换为 `null`。

`is_admin` 限制 0/1，`status` 限制 active/disabled，日额度限制 0..100000，同时任务数限制 1..100，`created_at REAL NOT NULL`、`last_login_at REAL`。索引：`wb_auth_members_github_id_unique` 为 `github_id IS NOT NULL` 的部分唯一索引；保留 `wb_auth_members_created_user`、`wb_auth_members_login_nocase`，新增 `wb_auth_members_username_nocase`。

`wb_auth_local_credentials`：

| 列 | 约束 |
| --- | --- |
| `user_id TEXT` | PRIMARY KEY，REFERENCES wb_auth_members(user_id) ON DELETE CASCADE |
| `username TEXT` | NOT NULL |
| `username_norm TEXT` | NOT NULL UNIQUE |
| `password_hash TEXT` | NOT NULL |
| `created_at REAL` | NOT NULL |
| `updated_at REAL` | NOT NULL |
| `password_rotated_at REAL` | NOT NULL |
| `disabled_at REAL` | 可空，停用凭据时间 |
| `failed_attempts INTEGER` | NOT NULL DEFAULT 0，CHECK >= 0 |
| `locked_until REAL` | 可空 |

迁移在事务外关闭 `foreign_keys`，进入 `BEGIN IMMEDIATE` 后重查版本，v1 将所有旧成员复制到 `wb_auth_members_v3`，设置 provider=github、username/display_name=旧 github_login，再替换父表、重建索引、创建凭据表、更新版本。外键引用始终指向原表名；`foreign_key_check` 必须为空才能提交，失败整体回滚，最终恢复 `foreign_keys=ON`。不改变 `PRAGMA user_version`、任何非认证表、研究数据、会话、邀请、OAuth 状态、notice 或审计事实。

PR #103 v2→v3：GitHub 成员将 `auth_kind` 映射为 `auth_provider`，保留 GitHub ID/login，username/display_name 为 github_login。本地成员 provider=local、github_id=NULL、github_login=空串，username/display_name 使用凭据表 username，缺少凭据时回退旧 github_login。凭据原 8 列逐值保留（包括所有散列、时间和 disabled_at），仅增加 `failed_attempts=0` 与 `locked_until=NULL`；保留 `ON DELETE CASCADE`。PR #103 的 URL-safe 无填充 scrypt 散列不重算，原密码、有效 cookie 与 CSRF 均继续使用。

GitHub 登录同步更新 github_login、username、display_name、last_login_at。GitHub 管理员引导只检查 github_id 非空的管理员，因此可与本地管理员共存；停用最后一位活跃管理员的保护同时统计两种身份。

归档表清单加入本地凭据表；启动只读校验允许完整的旧 v1 表集合进入认证迁移。恢复按稳定 user_id 与非空 github_id 对齐，绝不把多个 `github_id=None` 视为同一身份；latest 可为 v1、PR #103 v2 或 v3；v2 缺失锁定列补默认值，保留当前 provider、用户名、展示名、资格、额度和凭据/锁定状态，移除旧凭据并撤销全部恢复会话，避免旧密码复活。归档权限探测仅在一次性副本内创建本地测试会话，不修改源账号或密码。

管理员 queue、usage、records、reports 包含 `username`；本地成员的 `githubLogin` 为 `null`。审计包含 `actorUsername`、`targetUsername`，对应 GitHub 字段同样为 `null`；actor/target 筛选同时支持稳定 ID、GitHub 登录名和本地用户名，不区分大小写，兼容缺少 username 的旧测试表。`denied`、`member_not_allowed`、`member_disabled`、`invalid_credentials`、`account_locked`、`rate_limited`、`local_disabled`、`admin_required` 归类 denied；actor 为空的 `administrator.bootstrap`、`local_admin.provision`、`local_admin.bootstrap`、`local_admin.rotate_password`、`local_admin.disable` 归类系统事件。管理员读取内容仍须走明确的管理员接口，普通研究接口仍隔离所有者。

## IntelliStream 离线管理员 CLI

先停止使用目标数据目录的服务，再在后端环境运行；CLI 获取同目录实例锁。路径必须为绝对路径，不得包含符号链接或 `..`，数据库与密码文件的父目录须已存在。POSIX 下两条路径的所有父目录均按组件以 `O_DIRECTORY|O_NOFOLLOW` 打开；祖先目录不得允许所有用户写入，带 sticky bit 的祖先（如 `/tmp`）除外。直接父目录即使带 sticky bit 也不得允许所有用户写入，因此可使用 `/tmp` 下的私有目录，但不可直接把数据库或密码文件放在 `/tmp`。

```bash
PYTHONPATH=server/src python -m research_workbench.local_admin bootstrap \
  --username IntelliStream \
  --database "$WORKBENCH_DATA_DIR/workbench.sqlite3" \
  --password-file "$WORKBENCH_DATA_DIR/intellistream-password.private" \
  --display-name IntelliStream --daily-limit 5 --active-limit 1
```

省略 `--database` 时使用 `$WORKBENCH_DATA_DIR/workbench.sqlite3`；未配置绝对数据目录则安全失败。先通过本地凭据表的 `username_norm` 查找账号，并验证 provider 为 local 且已有管理员资格；普通本地成员始终被拒绝，绝不提权。只有不存在本地凭据、准备创建新管理员时，才检查跨 provider 的 username/github_login（不区分大小写）占用；已被 GitHub 或其他成员占用则非零退出，否则创建 active 本地管理员。

密码由 `secrets` 生成，共 32 个字符，保证含大写、小写、数字与非空白 ASCII 符号，并使用 `secrets.randbelow` 打乱。明文只写入指定文件，标准输出仅为安全 JSON，标准错误、日志和审计均不包含密码。数据库、密码文件及 `.instance.lock` 拒绝符号链接、非普通文件和多硬链接。实例锁在固定的目录描述符下以 `O_NOFOLLOW` 打开并强制 `0600`，随后获取非阻塞排他锁；创建缺失锁目录时使用 `0700`，同样拒绝不安全祖先及可被所有用户写入的直接目录。

CLI 在整个操作期间保留数据库父目录及数据库文件描述符，强制数据库 `0600` 并记录 `(st_dev, st_ino)`。初始化之前、SQLite 每次打开连接、事务提交之前及提交后发布密码文件之前，验证数据库仍为同一 inode、普通文件且链接数为 1，同时核对固定父目录和 SQLite `database_list` 主数据库路径。检测到替换立即失败，尚未提交的事务回滚并清理临时密码文件，不向替换后的路径发布密码。

在相同目录以 `O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW` 创建随机临时文件，强制 `0600`，写入密码和换行，fsync 并关闭。数据库提交成功后才 `os.replace` 发布文件、fsync 目录，并核验最终权限 `0600`；失败清理临时文件。文件系统与 SQLite 不构成分布式原子事务：若提交后发布失败，命令非零退出，修复路径后使用 `--rotate` 重新生成可用密码。

已有本地管理员且未指定 `--rotate` 时返回 `{"status":"exists","rotated":false,...}`，不改密码、会话或密码文件。后续即使获准加入同名（含大小写变体）的 GitHub 成员，幂等检查与轮换仍只定位已有本地管理员，不修改 GitHub 成员及其会话。轮换：

```bash
PYTHONPATH=server/src python -m research_workbench.local_admin bootstrap \
  --username IntelliStream --password-file "$WORKBENCH_DATA_DIR/intellistream-password.private" \
  --rotate
```

轮换更新散列与时间，清零失败次数/锁定，以 `password_rotated` 撤销该用户所有未撤销会话；返回 `status="rotated"`、`rotated=true`、`revoked_sessions`，记录系统审计 `local_admin.rotate_password`。首次创建记录 `local_admin.bootstrap`。轮换不改变已有管理员状态或额度，幂等重跑也不重新激活停用账号。


## PR #103 operations local-admin CLI

以下接口保留原有参数与 JSON receipt，与 bootstrap 使用完全相同的 v3 表及 scrypt 格式，可交替管理同一管理员：

```bash
PYTHONPATH=server/src python -m research_workbench.operations local-admin provision \
  --data-dir /absolute/private/site --username IntelliStream --password-out /absolute/private/password
PYTHONPATH=server/src python -m research_workbench.operations local-admin rotate-password \
  --data-dir /absolute/private/site --username IntelliStream --password-out /absolute/private/password
PYTHONPATH=server/src python -m research_workbench.operations local-admin disable \
  --data-dir /absolute/private/site --username IntelliStream
```

可用 `--config <私有JSON路径>` 替代 `--data-dir`；provision 支持 `--rotate`、`--daily-limit` 和 `--active-limit`。已存在管理员的普通 provision 安全拒绝，bootstrap 无 --rotate 则幂等返回 exists。operations 轮换会重新激活账号与凭据，清零锁定；bootstrap 轮换保留停用状态，两者均撤销旧会话。disable 拒绝停用最后一位 active 管理员。

operations 生成 `secrets.token_urlsafe(32)` 的 43 字符密码（256 bit 随机熵）；只发布到原子替换的 0600 文件，不输出明文。receipt 保留 `operation`、`username`、`userId`、`authKind`、`isAdmin`、`status`、`rotated`；写密码的操作另含 `passwordOut` 与 `passwordOutMode="0600"`。两种 CLI 均持有 InstanceLock，使用 open_private_directory、O_NOFOLLOW 和数据库 inode pinning；现有账号严格通过 username_norm 定位，普通 local 用户不能提权，同名 GitHub 后续加入不会影响轮换/停用，新 provision 仍拒绝与 GitHub 占名冲突。


## 开发验收与运行数据边界

仓库保留真实登录、管理员授权、成员管理和业务 API。管理员账号须通过上文的 `local-admin` 运维命令显式创建；不提供默认账号、固定密码或预置的私人研究记录。

GitHub Pages 提供公开内容与选文界面预览。登录后的笔记、反馈、私域检索和管理操作需要同源真实后端；静态页面不提供模拟管理员登录。此前的管理员演示入口和带种子数据的本地启动脚本已从仓库移除，本地演示材料可在仓库外单独保存。

自动化测试的合成数据仅用于测试目录中的隔离夹具，不是网站初始业务数据。不得将本地数据库、密码文件、环境私密配置或手工验收记录提交到仓库或复制进静态发布目录。


仅浏览验收使用[真实只读验收账号](readonly-acceptance.md)：复用本地认证与管理员读取接口，由服务端限制写入，密码与数据不进入仓库。
