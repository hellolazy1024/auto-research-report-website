# 真实只读验收账号

此功能连接真实后端、真实本地认证和 SQLite。不是 Pages 模拟管理员，不附带默认密码、研究记录、笔记或反馈。空列表表示该隔离环境尚无业务记录。

## 权限与数据边界

- 账号保留已有管理员读取接口的权限；普通笔记和研究接口仍按本人隔离，不因管理员身份绕过所有者校验。
- 反馈审核读取还需现有 reviewer ID 授权，创建命令为该验收账号配置此权限。
- 服务端统一拦截该账号的 POST/PUT/PATCH/DELETE 等业务写操作，包括反馈、笔记、生成任务和成员管理。Notes 的既有 PAT 与签名同步请求在识别账号后同样执行只读策略。仅允许真实登录及带 CSRF 校验的退出/退出全部会话。
- `member.read_only` 是会话能力提示，管理界面禁用修改按钮；服务端限制不依赖浏览器。
- 认证、会话活动和安全审计仍可落库。“只读”指用户业务操作，不是把 SQLite 文件设为只读。
- 使用既有管理员账号模型，无新增业务表。部署权限保存于数据目录 `read-only-users.json`，启动时自动读取并与可选 `WORKBENCH_READ_ONLY_USER_IDS` 合并；不能通过漏配环境变量取消文件中的限制。无效、符号链接或权限不安全的策略文件会阻止启动。
- 备份/迁移必须同时保存该私有策略和配置。旧版本代码不了解此策略，禁止把验收数据目录交给旧后端启动。文件删除或修改是离线运维操作，浏览器没有此权限。

## 首次本地启动（Linux / Windows WSL）

先安装仓库既有前后端依赖。使用新的独立目录，勿指向现有开发/生产数据目录。以下路径均为示例，应替换为自己的绝对路径：

```bash
# 源码需已提交；复用既有构建脚本，产生真实公开资料与同源私有工作台。
node scripts/build-workbench.mjs --output /absolute/releases/acceptance-web

export PYTHONPATH="$PWD/server/src"
python -m research_workbench.readonly_preview \
  --directory /absolute/private/acceptance \
  --web-dir /absolute/releases/acceptance-web --port 8791

python -m research_workbench.runner \
  --config /absolute/private/acceptance/site.private.json --port 8791 --check
python -m research_workbench.runner \
  --config /absolute/private/acceptance/site.private.json --port 8791
```

访问 `http://127.0.0.1:8791/#/login`，用户名默认 `acceptance-reader`；随机密码只写入命令回执中的 `passwordFile`（0600），不输出明文。登录后访问 `/#/research/admin`。创建命令拒绝覆盖已有目录；重复启动直接使用 runner。轮换密码复用 `operations local-admin rotate-password`，先停止后端，并保留只读策略。

`WORKBENCH_LOCAL_ONLY=1` 仅允许明确启用的 loopback HTTP；禁用 GitHub 登录和自助注册，不要求填入虚构 OAuth 凭据。不连接 Engine、外部模型或自动导入私人数据。公开资料随真实前端构建发布，不写成虚构业务记录。

## 与反馈自动更新调试的关系

此账号能检查已获授权的真实反馈和批次，不能提交反馈、冻结批次或触发自动更新。需要写入的开发调试使用另建的开发账号与明确授权，不把本账号解除只读。创建命令先初始化全新数据库，再复用既有 `migrate_v4` 离线迁移及校验，挂载真实笔记、反馈和 AI 接口；不预置业务数据、不配置模型密钥。本 PR 不宣称已完成反馈周期 AI 分析、生成、评测或发布闭环。

## GitHub Pages 与交付

PR 仅提交代码、测试和说明。密码、私有策略、配置、数据库不进入 fork 或静态产物。GitHub Pages 仍只有静态公开预览；真实登录请访问上述本机后端。若需要组员远程验收，部署独立 HTTPS 同源后端并按现有生产认证配置创建账号、保留只读策略；不要将本机地址配置成所有组员的在线后端。

回退代码前停止验收后端并保留私有目录；不降级运行含验收账号的数据库。无需删除原有开发环境或修改 Pages 工作流。
