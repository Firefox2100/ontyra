---
title: 认证与账户
---

Ontyra 提供三种认证模式。无论使用哪一种，**客户端都不能通过请求参数指定记忆所有者**。未启用账户时，记忆属于全局空间；启用账户后，所有者由经过认证的账户决定。

| 模式 | 设置 | 谁可以调用 | 所有者 |
|---|---|---|---|
| 开放（默认） | 无 | 任何能连上该端口的人 | 全局记忆 |
| 单令牌 | `ONTYRA_AUTH__TOKEN` | 携带该令牌的请求 | 全局记忆 |
| 多用户 | `ONTYRA_AUTH__MULTI_USER=true` + `ONTYRA_AUTH__ADMIN_TOKEN` | 携带某个账户凭据的请求 | 该账户 |

令牌以 `Authorization: Bearer <token>` 发送，适用于 REST、MCP，以及（作为登录凭据）控制台。`/health` 保持开放；API 文档也保持开放，公开部署除外（见下文）。通过[单点登录](#单点登录oidc)，用户可以通过你的身份提供方登录，MCP 客户端也能自行登录。

:::caution 公开部署需要完整的边界
开放模式和单令牌模式不适合互联网多租户服务。公开部署时，请设置 `ONTYRA_SERVER__DEPLOYMENT=public` 并启用多用户认证。Ontyra 应放在反向代理或负载均衡器之后，由前置服务负责 TLS、HSTS、速率限制、请求体大小限制和可信转发头。SurrealDB 和模型适配器不应暴露到公网。如果启用了控制台，请设置 `ONTYRA_AUTH__UI_ALLOWED_ORIGINS='["https://memory.example.com"]'`。公开模式会自动为 cookie 添加 Secure 属性，并拒绝显式设置 `ONTYRA_AUTH__UI_COOKIE_SECURE=false`。
:::

公开部署还会拒绝那些会让一个账户影响另一个账户的设置：`ONTYRA_RERANK__POOL=all` 和 `ONTYRA_RERANK__LIVE`（重排器会从所有人的反馈中学习，一个账户就可能污染或泄露到另一个账户的排序），以及由很少几种不同字符组成的 `ONTYRA_AUTH__ADMIN_TOKEN`。公开部署不提供 `/docs`、`/redoc` 和 `/openapi.json`（设置 `ONTYRA_AUTH__DOCS=true` 可恢复），并默认应用每账户的[限额](#限额)。

本地模式是默认值。它支持回环地址、纯 HTTP，以及开放或单令牌的使用。在非回环地址上的开放监听会被拒绝，除非用 `ONTYRA_SERVER__ALLOW_OPEN_NON_LOOPBACK=true` 明确确认。这是为桥接网络中的容器准备的（其宿主机发布仍被限制在 `127.0.0.1`），而不是用于公开暴露。

## 开放与单令牌模式

未设置令牌时，任何能连接端口的人都会被信任，因此服务必须只监听回环地址。调用方仍可通过 `X-Ontyra-Actor`、`X-Ontyra-Actor-Kind` 和 `X-Ontyra-Harness` 声明身份，Ontyra 会据此应用审核策略，例如允许 `human` 自动提交、让 `agent` 等待审核。这些标签没有经过认证。

要求令牌（至少 32 个字符）：

```bash
export ONTYRA_AUTH__TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

把相同的值作为 `ONTYRA_TOKEN` 交给客户端（Claude Code 和 Codex 插件直接读取它；DSH 插件读取 `tokenRef` 所指名的凭据）。只有一个令牌，它能打开一切。它的行为者类型由 `ONTYRA_AUTH__SINGLE_USER_KIND=human|agent`（默认 `human`）固定；请求头无法提升它。

### 给智能体单独的令牌

只有一个令牌时，Ontyra 无法区分你和你的智能体：两者出示同一个值，所以得到同一种类型。在默认的 `human` 下，智能体的写入无需审核就会提交，它的反馈也按你的分量计算。请求头解决不了这个问题，因为任何有 shell 的智能体都可以发送任意请求头。请为各个工具链另设一个令牌：

```bash
export ONTYRA_AUTH__AGENT_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

携带 `ONTYRA_AUTH__AGENT_TOKEN` 的请求一律是 `agent`，无论其请求头声称什么：它的写入走智能体策略（除非有规则另行规定，否则等待审核），它的反馈按智能体计算，而且它不能登录控制台。把这个值作为 `ONTYRA_TOKEN` 交给各插件和 `ontyra-ingest`，`ONTYRA_AUTH__TOKEN` 则留给你自己和控制台。这样，读取自身环境变量的智能体只能找到智能体令牌。两个令牌必须不同；智能体令牌需要主令牌同时存在，并且在多用户模式下会被拒绝——那里由每个账户的智能体凭据承担同样的作用。

### 导入工作进程的令牌

[文档库](./documents.md)的工作进程有自己的凭据，适用于所有需要认证的模式：

```bash
export ONTYRA_AUTH__WORKER_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

把同一个值作为 `ONTYRA_INGEST_WORKER__TOKEN` 交给工作进程。它只能打开任务路由（`/v1/jobs/…`），其他令牌打不开这些路由，它也必须与所有其他令牌不同。认领到的任务只能访问一个文档的一个版本。

## 多用户模式

每位用户都有一个**账户**和一份私有记忆。账户可以创建多个**凭据**，分别供控制台、Codex、Claude Code、DSH 配置档或脚本使用。每个凭据都有独立的令牌、名称和类型：

- `human`：这个人。可以审核提案；如果你的策略允许人类，则立即提交。
- `agent`：代表此人行动的智能体。它的写入遵循针对智能体的策略（默认被搁置，等这个人批准）。

一个账户可以看到和做什么：

- 它读取**自己的记忆和全局记忆**，绝不读取别人的。
- 它可以自由写入自己的记忆（策略允许的话）。写入**全局记忆**（以及更改共享的本体和资源）需要 `global_write` 权限。要把记忆放在那里，在提案上发送 `"space": "global"`；没有权限时会被拒绝。
- 提案由同一账户的人类凭据审核；全局提案由具有 `global_write` 的人类审核。智能体凭据从不审核。
- `admin` 管理账户和凭据（并重新训练重排器）。只有管理员的人类凭据才能使用它。

使用内置 `admin` 账户的初始令牌启动 Ontyra：

```bash
export ONTYRA_AUTH__MULTI_USER=true
export ONTYRA_AUTH__ADMIN_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
uv run ontyra serve
```

然后通过 API 创建账户和凭据（`ADMIN` 即该令牌）。新凭据的令牌在响应中**只出现一次**；存储的只有哈希。

```bash
A="Authorization: Bearer $ADMIN"
curl -s -X POST localhost:8787/v1/admin/users -H "$A" -H 'content-type: application/json' \
  -d '{"name": "alice", "permissions": []}'
curl -s -X POST localhost:8787/v1/admin/users/alice/credentials -H "$A" \
  -H 'content-type: application/json' -d '{"name": "me", "kind": "human"}'
curl -s -X POST localhost:8787/v1/admin/users/alice/credentials -H "$A" \
  -H 'content-type: application/json' -d '{"name": "codex", "kind": "agent", "harness": "codex"}'
```

其他管理调用：`GET /v1/admin/users`、`PATCH /v1/admin/users/{name}`（权限、`disabled`）、`POST /v1/admin/users/{name}/retire`、`GET /v1/admin/credentials`、`POST /v1/admin/credentials/{id}/revoke`、`POST /v1/admin/credentials/{id}/rotate`。被撤销的凭据或被禁用的账户会立即被拒绝。更改管理员令牌的办法是更改该设置。

**引导令牌是一把万能钥匙**：它是拥有 `admin` 和 `global_write` 的人类凭据，存放在环境变量里。当你有了自己的管理员（手工创建，或通过单点登录配合 `ONTYRA_AUTH__OIDC__ADMINS`）后，请删除 `ONTYRA_AUTH__ADMIN_TOKEN` 并重启：引导凭据会在启动时被吊销并失效；重新设置该值即可恢复。

把每个客户端各自的凭据令牌作为 `ONTYRA_TOKEN` 交给它：控制台用人类凭据，插件用智能体凭据。

在多用户模式下，`X-Ontyra-*` 请求头会被忽略。调用方的名字是 `account.credential`（例如 `alice.codex`）。

### 凭据期限、轮换与自助管理

凭据可以过期：签发时发送 `"expires_in_days": 30`，或设置 `ONTYRA_AUTH__CREDENTIAL_MAX_DAYS` 为所有新凭据设上限（它同时成为默认期限）。过期的凭据与被撤销的凭据一样被拒绝。**轮换**凭据（`POST /v1/admin/credentials/{id}/rotate`，或控制台里的“轮换”按钮）会在一次写入中用新令牌替换旧令牌：新令牌存在的那一刻，旧令牌即失效；名称、类型、运行环境和期限沿用。

已登录的人可以用人类凭据自行管理自己的账户，无需管理员：

| 调用 | 作用 |
|---|---|
| `GET /v1/account` | 你是谁：账户、权限、当前使用的凭据、已关联的身份 |
| `GET /v1/account/credentials` | 你的凭据（不含令牌） |
| `POST /v1/account/credentials` | 为自己签发**智能体**凭据（供 Claude Code、Codex 等使用）。人类凭据由管理员签发 |
| `POST /v1/account/credentials/{id}/revoke` 与 `/rotate` | 仅限你自己的；别人的凭据对你来说就像不存在 |
| `GET /v1/account/export` | 你的账户拥有的一切，合成一份 JSON 文档 |

控制台的**账户**页面提供同样的功能，并向管理员展示账户列表和审计记录。

### 注销账户，以及它保留什么

`POST /v1/admin/users/{name}/retire` 会停用账户并吊销其所有凭据。它的记忆会保留：修订是不可变的，我们有意没有实现硬清除（见研究笔记中的删除审计）。注销之前请先把数据交给本人：`GET /v1/admin/users/{name}/export`（管理员）或 `GET /v1/account/export`（本人）。导出内容包括带有每个修订的记忆、提案、情节、反馈、来源检查、任务和文档记录，以及账户的凭据（不含机密）和已关联的身份。它不包含上传的文件：请从[文档库](./documents.md)下载。

### 审计记录

账户与访问的变更会被记录：账户的创建、更新和注销，凭据的签发、吊销和轮换，身份的关联，单点登录，导出，以及引导凭据被关闭。`GET /v1/admin/audit`（可用 `action` 和 `user` 过滤）和控制台按时间倒序列出。事件从不包含令牌。失败的登录只写入守护进程日志而不入库，这样没有凭据的人无法填满数据库。事件在 `ONTYRA_AUTH__AUDIT_RETENTION_DAYS`（默认 365）天后清理。

### 限额

每账户的限额防止一个已认证账户囤积数据或占用超出其份额的资源（边缘层限制请求速率；这些限额限制存储量和昂贵操作）。未设置时，本地不限制，公开部署使用下表的默认值；`0` 表示不限制。

| 设置（`ONTYRA_LIMITS__…`） | 公开部署默认值 | 超出时 |
|---|---|---|
| `MAX_MEMORIES` | 20000 | 会新增记忆的写入被拒绝（HTTP 429） |
| `MAX_EPISODES` | 50000 | 情节被拒绝 |
| `MAX_PENDING_PROPOSALS` | 500 | 会进入等待审核的提案被拒绝 |
| `MAX_CREDENTIALS` | 20 | 签发凭据被拒绝 |
| `MAX_GRANTS` | 1000 | 再共享记忆会被拒绝 |
| `MAX_DOCUMENT_BYTES` | 1 GiB | 上传被拒绝 |
| `SCAN_COOLDOWN_SECONDS` | 30 | 在此时间内再次运行重复扫描、任务检测或概览会被拒绝（429，附带 `Retry-After`） |

调度器从不受限；共享的全局记忆由管理员维护，因此没有记忆数量限制。

## 单点登录（OIDC）

Ontyra 可以使用你的身份提供方（Keycloak、Authentik、Google、Entra 等）来认证人，并让 MCP 客户端自行登录。Ontyra 对控制台只是**依赖方**，对 API 和 MCP 只是**资源服务器**：它从不签发令牌、保存密码或做多因素认证，这些都留给提供方。它需要多用户模式。

```bash
export ONTYRA_AUTH__MULTI_USER=true
export ONTYRA_AUTH__OIDC__ISSUER=https://id.example.com/realms/main
export ONTYRA_AUTH__OIDC__CLIENT_ID=ontyra
export ONTYRA_AUTH__OIDC__CLIENT_SECRET=...            # 控制台使用的机密客户端
export ONTYRA_AUTH__OIDC__PUBLIC_URL=https://memory.example.com
export ONTYRA_AUTH__OIDC__AUDIENCE=https://memory.example.com/mcp
export ONTYRA_AUTH__OIDC__ALLOWED='["domain:example.com"]'
export ONTYRA_AUTH__OIDC__ADMINS='["email:you@example.com"]'
```

**谁能进入。** `ALLOWED` 是准入名单，空名单表示谁也不准入。规则形如 `sub:<subject>`、`email:<地址>`、`domain:<example.com>` 或 `group:<名称>`（分组来自 `GROUPS_CLAIM` 声明，默认 `groups`）。邮箱和域名规则仅在令牌声明 `email_verified: true` 时才生效。被准入但还没有账户的主体会得到一个**没有任何权限**的新账户（设置 `AUTO_PROVISION=false` 可关闭自动创建：此时管理员用 `POST /v1/admin/users/{name}/identities` 手动关联身份，所需的 subject 可以从审计记录里被拒绝的登录事件中看到）。

**权限始终由 Ontyra 自己决定。** 令牌中的任何内容（角色、作用域、分组）都不会授予 `admin` 或 `global_write`，所以提供方配置错误也不会让人成为管理员。唯一的例外是你自己的名单：匹配 `ADMINS`（规则语法相同）的人会获得这两个权限。身份从不按名称或邮箱与现有账户匹配，因为那会让能控制某个声明的人接管账户；关联现有账户是管理员的明确操作。被停用的账户无论提供方怎么说都会被拒绝。

`ADMINS` 中匹配到的身份，仅在匹配期间拥有两项权限。这些权限不会写入账户：把某人从名单中移除并重启后即失效；签发给该账户的凭据也不带这些权限（如需要，请直接给账户授权）。

**控制台。** 设置了 `CLIENT_ID`、`CLIENT_SECRET` 和 `PUBLIC_URL` 后，登录页会提供单点登录：带 PKCE（S256）的授权码流程，`state` 通过 cookie 绑定到浏览器，并检查 ID 令牌（用提供方密钥集验证签名，核对签发者、受众、过期时间和 nonce）。请在提供方处把 `https://memory.example.com/ui/login/oidc/callback` 注册为重定向 URI。会话仍是常规的控制台 cookie。粘贴令牌的方式仍可用于引导管理员和不透明凭据，但提供方的访问令牌在这里会被拒绝。

**API 与 MCP。** 设置 `AUDIENCE` 后，`Authorization: Bearer <jwt>` 接受来自该签发者的访问令牌：只接受非对称签名（`ALGORITHMS`；绝不接受 `none` 或 HMAC），`iss` 必须匹配，`aud` 必须等于 `AUDIENCE`，必须有 `exp`，允许很小的时钟偏差，并且 ID 令牌不能当作访问令牌使用。密钥来自提供方的 JWKS：会缓存，并在令牌指向未缓存的密钥时刷新（至多每 30 秒一次）。若无法连接提供方，缓存的密钥再多用一个周期，之后一律拒绝：**提供方故障绝不会让任何东西开放**。不支持提供方的不透明令牌（没有逐请求内省），而 Ontyra 自己的不透明凭据照常可用，适合脚本、钩子和插件。

提供方令牌默认是**智能体**，除非它的客户端（`azp` 或 `client_id`）被列在 `HUMAN_CLIENTS` 中：它的写入走智能体策略，不能审核，也永远不能执行管理操作——即使该账户本身是管理员。这就是让 Claude Code 或 Codex 等 MCP 客户端通过提供方登录而仍然安全的原因。

**MCP 登录。** 设置 `AUDIENCE` 和 `PUBLIC_URL`（或 `RESOURCE_URL`，即客户端连接的确切 URL）后，Ontyra 会在 `/.well-known/oauth-protected-resource` 发布受保护资源元数据（RFC 9728），并以 `WWW-Authenticate: Bearer resource_metadata="…"` 回应未认证的请求。支持 MCP 授权的客户端会据此找到你的提供方，完成浏览器登录并带回令牌。提供方必须允许此类客户端注册（动态客户端注册），或由你预先注册；并且必须把访问令牌签发为 JWT，其 `aud` 等于你的 `AUDIENCE`。这些都是提供方的设置，不在 Ontyra 范围内。Ontyra 本身不是授权服务器，所以这里不会向客户端通告 `/authorize` 或 `/token`。

**已测试的范围。** 已针对 Keycloak 26 检查过控制台登录、API 与 MCP 上的 Bearer 令牌，以及受保护资源元数据。Keycloak 默认在令牌的 `aud` 中放入 `account`，因此请给该客户端添加受众映射器（audience mapper），把它设为你的 `AUDIENCE`。MCP 客户端自己的浏览器登录、其他提供方，以及 TLS 之后的公开部署尚未检查；依赖它们之前请先在临时实例上试一试。

请把你依赖的邮箱和分组声明放进 ID 令牌（控制台）和访问令牌（API 与 MCP）；规则所需的声明在令牌里缺失时，该规则不会匹配。

## 控制台

只要要求任何令牌，`/ui/login` 就会请你输入令牌并开始一个 cookie 会话（HttpOnly、same-site strict，`ONTYRA_AUTH__UI_SESSION_HOURS`，默认 12；重启会让所有人退出登录）。只有人类凭据（或单令牌，但绝不是智能体令牌）可以登录。每个会改变状态的表单都需要一个被允许的 `Origin` 或 `Referer`，多用户会话在每次请求时都会重新检查凭据撤销、账户禁用和权限。公开的 HTTPS 部署必须启用 secure cookie，并按上文所示配置准确的外部来源。

Ontyra 不会抓取请求中提供的锚点 URI。唯一的对外 HTTP 目标是由运维人员配置的嵌入、重排和决策适配器；不要把这些设置指向不受信任的服务。

## MCP 工具与权限提示

每个 MCP 工具都带有注解，Claude Code 和 Codex 这类客户端用它们来决定是否先询问：

| 工具 | 只读 | 破坏性 | 说明 |
|---|---|---|---|
| `recall`、`check`、`briefing`、`ask`、`consult`、`get`、`concepts`、`search`、`overview`、`neighbors`、`list_memories`、`pending_proposals`、`pending_ontology_changes`、`find_duplicates`、`feedback_outliers`、`pending_tasks` | 是 | 否 | `recall` 和 `briefing` 还会在会话中记下它们送达了什么 |
| `check_source` | 否 | 否 | 存储客户端重新读取所引用来源后的发现；`changed` 和 `missing` 会开启审核任务，不会更改任何记忆 |
| `remember`、`propose_ontology_change` | 否 | 否 | 记录一个提案；只有策略提交了它，记忆才会改变，并且保留历史 |
| `detect_tasks`、`claim_task`、`complete_task`、`resolve_task` | 否 | 否 | 排入并关闭维护任务；`resolve_task` 还会以你的身份提交一个 `supersede` 提案（在通常的策略下提交或等待审核） |
| `reject`、`reject_ontology_change` | 否 | 否 | 关闭一个被搁置的条目，不提交任何东西 |
| `approve`、`approve_ontology_change` | 否 | 是 | 提交一个被搁置的条目，这可能取代或撤回记忆，或更改共享的本体 |

这些工具都不会操作 Ontyra 之外的系统（`openWorldHint` 为 false），并且都有便于阅读的标题。
