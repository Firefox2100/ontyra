# Ontyra × DeepSeek Harness（DSH）原生插件整合

状态：已实现并交付（M1–M6），本文档只记录设计与已知边界。本文件只在本地保存，不加入版本控制。

## 1. 目标与约束

把 Ontyra 的长期记忆接进 DeepSeek Harness，行为与 `integrations/claude-code`、
`integrations/codex` 一致：会话开始给 briefing、每条人类消息做 recall、记录 episode、可选的
capture 提醒（随注入上下文附带，不额外占用回合）、可选的完整工具面、随插件发布的技能。

约束（用户已确认）：

- **原生插件**，不通过 MCP 配置行暴露工具；用户不需要在 DSH 里手工配置 MCP。
- **插件不改 ontyra 的对外约定**：现有 REST 已覆盖全部能力。审查后只修了两个服务端**健壮性**
  缺陷（`proposal:` 前缀被重复拼接、`ask explain` 对错表名报 500），没有新增能力、没有改 schema。
- 设置页面**必须存在**：基础配置（Ontyra 地址、凭据）与行为配置分开。
- 凭据**不写进 Cordis patch**：只保存引用，值进 `$DSH_HOME/.credentials.yaml`。
- `capture`、`episodes` 现已**默认开启**（`captureEvery` 默认 5；早期版本默认关闭，交付前按用户反馈
  改开：记忆证据 `quote` 要在 episode 账本里匹配，与 Claude/Codex 插件一致），`subagents` 仍**默认关闭**。
- 以后更强的整合（例如由插件托管 daemon、记忆面板）继续以原生方式加进这个插件。

## 2. 为什么是 bundle + 客户端卡

DSH 的 Claude/Codex 桥接包（`@deepseek-ai/dsh-hooks-claude-code`、`dsh-hooks-codex`）**没有随
桌面版发布**（`MODULE_NOT_FOUND`），所以 `hooks.json` 无法复用。DSH 的等价缝隙是插件事件：

| Claude/Codex | DSH 缝隙 | 依据 |
|---|---|---|
| `SessionStart`（briefing，resume/compact 重投） | `agent/pre-step` + 私有 session projection | `dsh-time-context/src/index.ts:158-242` 是官方模板 |
| `UserPromptSubmit`（recall） | 同一个 `agent/pre-step`，过滤 `source.kind === 'user'` 的消息 | `PreStepDecision.messages` 即本步完整批次 |
| `Stop`（episode、capture 的 block） | `agent/turn-stopping` + `agent.steer()` | “runs before an otherwise completed turn closes and can steer to keep it open” |
| MCP lite profile 的工具 | `ctx.tools.register(definition)` | MCP 客户端本身也走这条路（`dsh-mcp-client/src/tools.ts:177`） |
| 插件自带的 SKILL.md | `ctx.skills.register(...)` | `dsh-skill` 注册表 |
| hook 里 `pwd` / `git rev-parse` | `ctx.workingDirectory.get(session)` | 做过 realpath，可靠 |

设置页的落点：`plugins.item` 被官方设置页占位，bundle 自己的配置槽是
`plugins.bundle.config`（key = 包名）与 `plugins.row.config`（key = `<包名>#<row>`）。
**但这两个槽都没有表单**（`PluginManagerPage.tsx:822` 只传 `{ view: 'page' }`），用户最初反馈「只有
介绍、没有输入框」。最终实现按用户指出的参考插件 `../dsh-ai-providers` 注册到通用设置的
`settings.section`（`whileServed(['ontyra'])` + `order: 45`），卡片自己读 `configForms.describe()`
的镜像渲染。第三方注册没有闸门（`dsh-client-modules/src/index.ts:905` 只看 `dsh.client.platform`），
但表单**不会**自动生成，必须自带客户端半。

## 3. 包结构

```
integrations/dsh/
  package.json          # dsh.bundle.patch + dsh.client{platform:'web'} + exports{'.','./client','./locale/*.json'}
  cordis.patch.yml      # 插入 Host 插件 entry，id = "ontyra"（即设置命名空间）
  locale/<lang>.json    # 插件行的标题与描述，八种语言（经 exports 暴露）
  assets/ontyra-mark.svg# 插件行的图标（package.json 的 icon）
  lib/index.js          # Host 插件（ESM，手写，无构建）
  lib/client.js         # 设置卡（lazy-CJS 工厂 bundle，手写，无构建）
  lib/tools.js          # 15 个原生工具的映射面（lite 暴露 13 个）：描述/参数/渲染手写，路由由契约测试钉住
  lib/{context,ontyra,settings,inject,inject-core,skill}.js
  skills/ontyra-memory/SKILL.md # DSH 版技能（工具名带 ontyra_ 前缀，语言随 DSH 走）
  scripts/doctor.mjs    # 只读自查：daemon 存活、Host 是否在发客户端半
  test/*.test.js        # node --test：契约、注入、卡片、技能、元数据
  README.md
  DESIGN.md             # 本文件
```

两条「无构建」的事实：

- Host 半：`plugin_manager` 只要求入口是成品（`lib/index.js` 即成品），安装时不运行任何构建脚本。
- 客户端半：DSH 支持手写 plain JS 工厂 bundle（官方模板
  `dsh-agent-preset/skills/dsh-doc/templates/decoration/client.js`），Host 通过
  `/plugins/??<pkg>/client.js` 提供，dev 时 `/plugins/events` SSE 自动换版本。

## 4. Host 插件

### 4.1 配置（Config，schemastery，全部 `.volatile()`）

命名空间 = Loader entry id = `ontyra`。

| 字段 | 默认 | 含义 |
|---|---|---|
| `baseUrl` | `http://127.0.0.1:8787` | daemon 地址 |
| `tokenRef` | `ONTYRA_TOKEN` | `.role('credential-ref')`，只存引用 |
| `harness` | `dsh` | 上报的 harness 标识 |
| `briefing` | `true` | 会话开始/压缩后注入 briefing |
| `recall` | `true` | 每条人类消息做 recall |
| `budgetTokens` | `1200` | 传给 recall/briefing |
| `timeoutMs` | `2500` | 注入（briefing/recall）的单次 HTTP 预算，超时静默放弃 |
| `toolTimeoutMs` | `20000` | 工具调用预算，每次调用现读；远端 daemon 的 recall 约 2.3 s |
| `tools` | `true` | 暴露原生工具（按步过滤，改了下一步生效） |
| `toolsProfile` | `lite` | 下拉：`lite` 暴露 13 个；`full` 再加 `ontyra_concepts`、`ontyra_propose_ontology_change` |
| `episodes` | `true` | 记录 episode |
| `capture` | `true` | capture 提醒（含规则/偏好/纠正类措辞即时触发；随注入上下文附带，不额外占用回合） |
| `captureEvery` | `5` | 每 N 轮定期提醒一次 |
| `subagents` | `false` | 子 agent 是否也注入 |

### 4.2 原生工具

`ontyra_recall`、`ontyra_check`、`ontyra_briefing`、`ontyra_ask`、`ontyra_get`、`ontyra_remember`、
`ontyra_correct`、`ontyra_forget`、`ontyra_feedback`、`ontyra_consult`、`ontyra_check_source`、
`ontyra_pending_proposals`、`ontyra_amend`；
`ontyra_concepts` 与 `ontyra_propose_ontology_change` 仅 `full`。

- `ontyra_correct` 与 `ontyra_forget` 是意图级入口：前者只带改动的字段（`revise` 的 overlay 语义），
  后者按 id 或按锚点路径 `retract`（历史保留，策略照旧决定是否立即生效）。服务端对应
  `POST /v1/memories/{id}/correct` 与 `POST /v1/memories/forget`，MCP 同名工具在 lite 档就有。
- 名称、描述、参数与路由写死在 `lib/tools.js`，由 `test/contract.test.js` 对着 MCP 契约逐条断言
  （见 §6）；不生成代码，也不引入构建步骤。
- 全部 15 个工具**都注册**进一个 `AgentToolRegistry`（`@deepseek-ai/dsh-tools/pipeline`），再
  `ctx.tools.include(registry)`；每个 agent 只看到 `registry.set(agent, names)` 给它的那几个，
  `names` 由 `toolVisible(settingsNow(), name)` 过滤。`set` 在 `agent/created`、每次 `agent/pre-step`
  以及插件加载时对已有 agent 调用。0.3.0 以前用 `register(tool, { when })` 逐步判定，该选项已被移除
  （见 §10）；一步的工具集在 pre-step **之前**捕获，所以设置改动最迟在下一步生效，仍不需要重载。
- id 映射：模型给的 `table:id` 前缀一律**替换**（`idOf()` 剥任意前缀，`recordRef()` 补回正确的表），
  所以 `proposal:abc` 贴进 amend 路径得到 `/v1/proposals/abc/amend`，`trace:abc` 变成
  `recall_trace:abc`。这两个曾是真机 404/500 的 bug。
- 执行：`client.call({ method, path, body }, signal)` 打 REST；`context` 由 `lib/context.js` 从会话的
  cwd/工程文件观测得到，模型显式传入时覆盖观测值（裸字符串 signal 会被包成 `{concept}`）。
- `output.render`：recall/briefing 返回 daemon 的 `rendered` 文本，其余 JSON 文本。
- 超时：注入用 `timeoutMs`（挡住每一步，必须短）；工具调用用 `toolTimeoutMs`（每次调用现读，
  默认 20000）。`ToolDefinition.timeoutMs` 只是注册期的 120 s 兜底，真正每次生效的是
  `client.call(..., settingsNow().toolTimeoutMs)`——跨主机 daemon 的 recall 约 2.3 s。

### 4.3 注入（`agent/pre-step`，prepend）

```
await next()
decision.kind === 'reject' || signal.aborted  → 原样返回
subagents=false 且当前 agent 是子 agent        → 原样返回
briefing 与 proposals 并发取（首次 / compaction/end 之后）
否则存在本 turn 未 recall 过的人类 prompt      → POST /v1/recall
silent 或 rendered 为空                        → 不注入
注入文本用 <ontyra-context trust="reference-only"> 包装
```

早退条件只看「三种投递是否全关」：`delivering = briefing || recall || capture`，只有
`!delivering && !episodes` 才直接返回——关掉 briefing/recall 不该连带关掉 capture 与 episode。
用户 episode 与 assistant episode 都是 `void episode(...)`：历史不是前置条件，回合关闭不该等 daemon
（审查前这里是 `await`，daemon 慢时每条人类消息最多多耗一个 `timeoutMs`）。

注入永远是持久 user-role 消息 + 自定义 `MessageSource`
（`{ kind: 'ontyra', form: 'snapshot', sections: [{ name, text }] }`），append-only、KV 友好，
**不新造事件类型**；「本 session 已投递」记在 `ctx.sessionProjections.register({ key: 'ontyra', ... })`
的私有状态里，`compaction/end` 时置位重投。

去重记账必须按会话分开：`turn` 是每会话编号，briefing 周期号也带会话 id，所以监听器里的
`recalledTurn: Map<sessionId, turn>` 与 `attempted: Map<sessionId, Set<cycle>>` 都以
`String(session.id)` 为键，并在 `agent/disposed` 时清掉。用一个插件级「上一个 turn」会让
并发会话里第二个会话的 turn 1 被静默跳过——这是本轮自查抓到并修掉的 bug，回归用例在
`test/inject.test.js`（`each session recalls its own turn, even when the numbers collide`）。
子 agent 门控在**两个**入口都要有：`agent/pre-step` 与 `agent/turn-stopping`，否则子 agent
的转录仍会写进 episode 账本。

`context` 组装：

- `uris`：`file://<本机 host>` + 工作目录 + git 根（存在 `.git` 时）——**锚点带机器名**，见下。
- `signals`：`process.platform`；工程文件探测
  `pyproject.toml`/`requirements.txt`→python、`package.json`→nodejs、`Cargo.toml`→rust、
  `go.mod`→go、`compose.yaml`→docker；存在 `.git`→git。
- **锚点来源统一**：工具执行和注入都用 `workingDirectory.get(session)`（realpath 规范化后的 cwd），
  不再让工具读 `session.header.cwd`——否则同一会话两处 `file://` URI 可能不同，写下的记忆召回不到。
- `session`：`agent.session.id`（ledger 去重与更正通知依赖它）。

**锚点必须带机器名（多设备 / 共享 daemon），且由代码决定。** daemon 对无 host 的 `file:` URI 用
**它自己**的 `recall.machine` 补 host，所以插件若发 `file:///D:/work`，两台设备的同路径会折叠成同一个
`file://localhost/D:/work`，记忆互相串台。两层实现：① 客户端声明自己是谁——插件每个请求带
`X-Ontyra-Machine: <折叠后的 hostname>`（`lib/ontyra.js`），钩子也带；② daemon 侧
`services/anchors.py: qualify()` + `anchored_to()` 把该请求里**所有** `file:` 锚点的 host 改写成声明的
机器（REST 在 `POST /v1/proposals`，MCP 在 `remember`，读同一个头）。因此模型手写或从别处抄来的 host
会被覆盖，而不是存成一个永远匹配不上的锚点。插件自身还会重写（`hostOf`/`fileUri`/`qualifyFileUri`，
含 `file://D:/repo` 这种盘符被当 host 的两斜杠写法；`qualifyOps()` 克隆 op 不改调用方对象），
所以对着旧 daemon 行为也一样。

旧数据（host 为 `localhost`、为空，或写着这台机器以前的 hostname）一次性迁移：`GET /v1/memories`
读 `content.anchors` → 每个需要改的记忆发一个 `revise` 提案（只覆盖 `anchors`，`reason_code:
refined`）。选择 `revise` 而非 `POST /v1/resources` + `same_as`，因为前者只动数据、不需要
global-write 权限，也不会给每个旧锚点留一个等价链。这是一次性数据修复，仓库不留脚本：2026-11-26
已对共享 daemon 上的 17 条记忆跑过（`localhost` / `ai-pc` → `x-x99`，全部 committed）。

### 4.4 episode 与 capture

- `assistant/message` 是持久事件，episodes 打开时发 `POST /v1/episodes`
  （`{ session, role, content, meta: { harness } }`），受 `episodes` 开关控制。
- capture 提醒不再用 `agent.steer`（那会多占一个回合）：满足 `capture`（规则/偏好类措辞，或每
  `captureEvery` 轮）时，把一行提醒作为 `capture` 段附加在注入上下文里（`<ontyra-context>` 之外）。
  模型在同一回合内自行决定是否写入或反馈，无话可写就什么也不做。

### 4.5 凭据

- 配置里只有 `tokenRef`（`role('credential-ref')`）；Host 用 `ctx.credentials.resolve(tokenRef)` 取用。
- **不要**用 `role('secret')` 存 token：它只做线上脱敏，写入仍然进 Cordis patch
  （`dsh-settings/src/index.ts:391`），正是要避免的。
- 值由设置卡通过 `ctx.remote.credentials.set(ref, value)` 写入 `$DSH_HOME/.credentials.yaml`；
  客户端插件与官方设置页共用 owner peer，`remoteAccess` 对 owner 直接放行
  （`dsh-api-remote-access/src/index.ts:202`）。读只给 `describe()`，永不回传值。
- daemon 未开鉴权时 token 留空，不发 `Authorization`。

### 4.6 失败模式

daemon 不可达、超时、非 2xx、JSON 意外：注入静默跳过（一条 debug 日志），工具返回错误文本
（`isError`），会话本身绝不被阻塞。

### 4.7 技能

`skills/ontyra-memory/SKILL.md` 是 DSH 专用改编版（工具名带 `ontyra_*` 前缀，正文讲何时写、怎么定
锚点、何时 check）。Host 侧在 `apply` 里 `ctx.inject(['skills'], …)` 可选取得 `ctx.skills`，用
`parseSkill()` 拆出 frontmatter 的 `name`/`description` 与正文，`ctx.effect(() => ctx.skills.register({
name, description, content }))`；部署没有技能服务、或文件读不到时静默跳过。`test/skill.test.js`
反向校验：技能里出现的每个 `ontyra_*` 都必须是本插件真的注册了的工具。

### 4.8 DSH 专有面：记忆标签页、写路由、审批卡片

这三样只在 DSH 存在，因为它们用的是别的 harness 没有的缝。共同约束：**动作一律经 Host 半**，客户端半从不直接打 daemon（跨源 CORS、token 不出凭据库）。

- **读**：`lib/http.js` 用 `ctx.webServer.register({ kind: 'prefix', path: '/ontyra', resource })` 注册 `/ping`、`/services`、`/memories`（可带 `uri`，把工作区过滤交给 daemon）、`/memories/{id}`（展开单条的来源）、`/delivered`（daemon 投递账本，按 session/workspace 收窄）、`/outbox`（待发写入）、`/last`（最近一次注入给某会话的分段，只读镜像，绝不回灌进提示词）。Host 的 `resource` 路由**只服务 GET/HEAD**（`dsh-host-webserver` 的 `RESOURCE_METHODS`），别的方法在匹配前就 405。
- **写**：`/ontyra/correct`、`/ontyra/forget`、`/ontyra/outbox/retry`、`/ontyra/preview` 是 `kind: 'exact'` 的 `handler` 路由（`(req: IncomingMessage, res: ServerResponse)`），自己读 body（上限 64 KiB）、校验 `x-ontyra-client` 头与 `content-type`，再把 daemon 的 4xx 原样透出、5xx 归一为 502。
- **预演（preview）**：`/ontyra/preview` 把问题转发成 `POST /v1/recall` 并加 `preview: true`。daemon 侧（`RecallRequest.preview`）在预演时既不过滤账本（含 `seen`），也不写 `delivery`/`usage`，只留一条 trace，所以「看看会召回什么」不会把记忆花掉；响应里 `pack.preview` 标出来，界面据此说明这是预演。窗口语义与真实召回完全一致，否则预演会给出一个不会发生的答案。
- **标签页**：客户端半注册 `conversation.view`（`id: 'ontyra-memories'`、`order: 31`、八语言 label），一个页签四个 pane：`now`（连接、最近一次注入、按类型计数）、`preview`（预演召回）、`delivered`（投递账本）、`library`（列表/编辑/遗忘）；只读浏览与预演都不写投递账本，避免「看一眼就被算作已交付」。行内可展开详情、改 text、retire；顶部在 outbox 有积压时显示条数与 `Send now`。
- **审批卡片**：`lib/review.js` 把待审提案变成 `ctx.userQuestions.ask()` 的问题（每题 Approve / Reject / Request changes，`custom` 作理由），答案落到 `POST /v1/proposals/{id}/approve|reject|request-changes`。工具是 `ontyra_review`，`ctx.inject(['userQuestions'])` 取得，超时 10 分钟（人在读），且**不在 `TOOLS` 里**：daemon 没有这个工具，契约镜像与它的测试只描述 daemon 的面。`tools.js` 用 `LOCAL_ONLY` 标注，技能测试据此放行。
- **原生工具能力（只有 DSH 有）**：`ontyra_pending_proposals` 的 `output.presentationMeta` 产出 `{ card: 'ontyra-proposals', proposals: [...] }`——一段可重放的展示提示，UI 可以选择把它画成卡片；其它工具没有这个缝，故只有它带。稳定性守则（注入块是参考、`Must follow:` 例外、只有 `committed` 才算存下、路径锚点不写 host、不批准自己的提案、有人在场时用 `ontyra_review`）走 `ctx.systemPrompt.section({ name: 'ontyra-memory', order: 60 })`，不进每轮注入，前缀缓存才不会被稳定的字重复打断。
- **子 agent**：默认不是完全不注入，而是「只读窄片」——只给 recall（它自己的 prompt 需要），不给 briefing、不给 capture 提醒、不记 episode；开关 `subagents: true` 恢复全量。

## 5. 客户端设置卡

- 注册 `settings.section`（普通设置页的一节，与官方 provider 设置同列），`id` = 包名；仅在 Host
  真的 serve `ontyra` 命名空间时用 `whileServed` 显示。
- **连接**：`baseUrl` 文本框；token 密码框（只写，显示已设置/未设置，保存走
  `ctx.remote.credentials.set`，清空走 `unset`）；`tokenRef` 是引用名，值从不进 Cordis patch。
- **行为**：`briefing`、`recall`、`tools`、`episodes`、`capture`、`subagents` 复选框 +
  `captureEvery`、`budgetTokens`、`timeoutMs`、`toolTimeoutMs` 数字框 + `toolsProfile` 下拉（`lite` / `full`，
  选项文字随界面语言；非法值在 `coerce()` 里被拒，不会写进 patch）。
- 卡片文案随界面语言切换：`ctx.locale.register` 注册 en/zh/ja/es/fr/de/ru/pt 八套字典，
  键集必须与 `en` 完全相同（`test/client.test.js` 断言），缺键回落键名而非留白。
- 表单句柄自取：section 槽的 owner props 只有 `{ close }`。**读**走 `ctx.configForms.describe()`
  的镜像（`getSnapshot().view.namespaces` 里找 `ns === 'ontyra'` 的 `value`），**写**仍走
  `ctx.configForms.get('ontyra')` 的 `set`/`unset`。
  理由：共享 `ConfigForm` 只有在 Host 序列化的 schema 能被 `rehydrate` 且 `validate` 通过后才进入
  `ready`，否则永远停在 `loading`（`config-form.ts:181-220`），旧实现在此状态下渲染空白；镜像携带
  同一份脱敏 JSON 但没有这道关卡，且写入只依赖 `revision`（decode 失败前就已拿到）。
- 订阅镜像的 `subscribe` 并 `setState`（`getSnapshot()` 每次返回新对象，不能直接交给
  `useSyncExternalStore`；写入成功后镜像自行折叠 Host 的答复）。
- 三种非 ready 状态都渲染可见文本：`loading`（附 `error`）、`unavailable`（附 Host 实际 serve 的
  命名空间列表）、只读；卡片外面再包一层错误边界，渲染失败显示一行原因而不是留白。
- 手写 JS + `require('react')`，不依赖 `@deepseek-ai` 的客户端包（其构建预设不随包发布）。
- 插件行本身也本地化：`locale/<language>.json` 的 `meta.title` / `meta.description` 由 Host 的
  `readPluginMeta()` 读取，**必须经 `exports` 暴露 `./locale/*.json`** 才能解析到；缺 `en.json`
  时标题回落包名，所以英文那份不可省。`test/meta.test.js` 钉住八个文件、非空字段与 exports 形态。

## 6. 契约一致性

`lib/tools.js` 是手写的（不生成代码），但工具集合、描述、必填参数、**接受的参数名**与**路由**由
`test/contract.test.js` 与 `integrations/contract/mcp-tools-lite.json` 逐条比对：名称顺序、full
档多出的两个、每条描述逐字相等、每个工具的必填参数、每个工具声明的参数都必须是 daemon 契约里有的
参数（不许自造），以及每个工具 `request()` 落到的 `method + path`（`ROUTES` 表，对应
`src/ontyra/transports/rest/routers/` 的真实前缀）。改路由或改描述时，契约测试失败即提醒同步
`export_contract.py`。技能文件由 `test/skill.test.js` 校验工具名不漂移。

为什么不生成：生成只能给到参数 schema，而每个工具还需要一张「DSH 参数 → REST 请求体」的映射
（`request()`）和一段渲染（`render()`），这两样是手写的领域知识。生成的收益只是描述文本，用一条
逐字断言就能拿到同样的保证，还少一个构建步骤。

这条路由断言是补上来的：最初 `ontyra_ask`/`ontyra_get` 写成 `/v1/explore/ask` 与
`/v1/explore/memories/{id}/detail`，而 daemon 的 explore 路由**没有** `/explore` 前缀，真机
逐工具烟测立刻 404。教训：契约 JSON 只描述参数，不描述路径，路径必须有独立的断言或烟测。

`tests/unit_test/test_architecture.py` 已保证 integrations 不 import ontyra（本插件为纯 JS，天然
满足）。JS 侧纯函数用内置 `node --test`，不新增 npm 依赖。

## 7. 里程碑

| # | 内容 | 状态 |
|---|---|---|
| M1 | 包骨架、原生工具 | 完成：真机逐工具调通（现有 11 个 lite 工具 + full 的 2 个）；`ontyra_remember` 落库 `committed`，`ontyra_recall` 取回真实记忆，`ontyra_propose_ontology_change` 产出 `pending` 变更 |
| M2 | projection + pre-step 注入 | 完成：真机收到 `<ontyra-context>` briefing；锚点不匹配时静默 abstain |
| M3 | episodes 与 capture | 完成：capture 提醒改为注入上下文里的一行（不再 `agent/steer` 多占回合），默认开启 |
| M4 | 设置卡 + 凭据 | 完成：真机确认三个分区与 14 个控件、保存与令牌写入均可用；卡片改读 `describe` 镜像后才稳定渲染 |
| M5 | 收口 | 完成：技能注册已在真机挂上（本会话技能目录出现 `ontyra-memory`）；DESIGN/README/AGENTS 同步；JS 侧 35 个用例全绿 |
| M6 | 打磨（用户 m02724） | 完成：`toolsProfile` 改下拉、八语言卡片文案、`locale/` 元数据（八份 `meta.title`/`meta.description`，经 exports 解析实测通过）、图标由维护者补上（`assets/ontyra-mark.svg`） |
| M7 | 交付前审查修复 | 完成：`ontyra_amend` 的前缀重复、`ontyra_ask` 的 trace 表名（两个真机 bug）、episode 串行阻塞、capture 独立性、工具按步过滤、锚点同源、doctor 默认端口、README/DESIGN/SKILL 过期描述、`package.json` 分发字段；服务端同步修 `_id()` 前缀容错与 `_explain` 错表 → not found |

## 8. 安装与验证

```
plugin_manager action=install_bundle target=D:\GitHub\ontyra\integrations\dsh
```

`lib/*.js` 的改动用 `set_bundle enabled=false` → `true` 重载即可；`package.json`（manifest，例如
新增 `dsh.client`）的改动需要重启桌面进程。

客户端半是否真的进了模块图，可以在运行中的 Host 上直接确认，不必靠目视：

```
# SSE 图：data: {"type":"graph","graph":{"entries":[{"id":"dsh-ontyra-memory","url":"plugins/??dsh-ontyra-memory/client.js&rev=…"}]}}
GET http://127.0.0.1:<gui-port>/plugins/events      (Accept: text/event-stream，读一帧后断开)
# 取到 url 再抓产物，应当 200 且正文是本文件的 browser half
GET http://127.0.0.1:<gui-port>/plugins/??dsh-ontyra-memory/client.js&rev=…
```

2026-11-18 实测：图里有 `dsh-ontyra-memory`（94 个条目中的第三方之一），产物 200、
`text/javascript`、41266 字节（磁盘 CRLF → 服务端 LF），正文含 `settings.section`、`toolsProfile`
的下拉与八套字典；2026-11-26 复查（DSH 0.2.2-rc.5）产物与工作树 `lib/client.js` 逐字相同，仅多
末尾 `;` 与 `//# sourceMappingURL=`。

以上探针已固化为只读脚本 `node integrations/dsh/scripts/doctor.mjs`：daemon 默认
`http://127.0.0.1:8787`（`--daemon` / `ONTYRA_URL`），**GUI 没有默认端口**——桌面端每次启动都换端口，
所以 `--gui` / `DSH_GUI_URL` 未给时两项 Host 检查打印 `skip` 而不是猜。它依次查 daemon `/health`、
一次空 recall、模块图里有没有本包、以及产物能否取到并含 `settings.section`。SSE 的第一帧
是注释帧（`:connected`），解析时必须跳过没有 `data:` 的帧——脚本第一版就在这里失败过。

## 9. 待确认

- 设置卡已真机确认（`settings.section` 三组、14 个控件、保存与令牌写入可用）。卡片的三种非
  ready 状态（`loading` / `unavailable` / 只读）都渲染可见文本，渲染异常由错误边界显示为
  `Ontyra settings failed to render: …`，所以「空白」不应再出现。
- 元数据（用户 m02724）：八份 `locale/<lang>.json` 已写入并用 `createRequire` 从 profile 侧按
  `<pkg>/locale/<lang>.json` 逐份解析通过（这正是 Host `readPluginMeta()` 的取法）；图标已由维护者补上
  （`assets/ontyra-mark.svg`，676 B），`test/meta.test.js` 会检查文件存在、扩展名合法且 ≤256 KiB。
- 子 agent 判定已实现为 `isSubagent(header)`（`origin === 'subagent'` 或 `delegationDepth > 0`），
  命中且 `subagents` 未开时**两个入口**（`agent/pre-step` 与 `agent/turn-stopping`）都直接返回：
  不注入、不记 episode、不提醒 capture。已经过真机验证（一次只读探测子 agent 反馈
  `ontyra-context: no`、`capture: no`）。
- recall 的触发条件不是「第几步」，而是「这一步的批次里出现了人类 prompt」（`source.kind ===
  'user'`），并按 `turn` 去重，因此排队 prompt 与 step 1 之外的人类输入都能触发一次；仍需在真机
  观察一轮新 prompt 的注入。
- 重载时 `agent/pre-step` 的注入是否会串到已存在的会话（观察中；`attempted` 键含 compaction
  周期，重启后会重问一次，由 daemon 的 session ledger 兜底）。
- `ontyra_propose_ontology_change` 已真机调用：`define` 产出 `ontology_change:01a1eeadd901f5201e3b01`、
  `status: pending`。拒绝要 `{reason}` 且**只允许人类**（`only a human can reject an ontology change`），
  所以冒烟留下的 pending 变更需要用户自己在设置页/控制台处理，而不是插件代劳。

## 10. DSH 0.3.0-rc.1 迁移（2026-12-13，对照 0.2.2-rc.5）

对照 `../deepseek-harness` 的 `dsh-v0.3.0-rc.1`（约 5000 个提交，`docs/upgrade-guide/v0.2.3-*`、`v0.3.0-alpha.1`
的各条指南）逐个核对本插件用到的面。**两处是真的破坏，已修；其余兼容。**

已修：

| 变化 | 影响 | 处理 |
|---|---|---|
| 版本门：`engines.dsh` 单独决定是否加载 | 旧范围 `>=0.2.2-rc.1 <0.2.3` 使 0.3.0 拒载整个插件 | `engines.dsh` 与 peer 依赖改为 `^0.3.0-rc.1`（下限抄运行版本，含预发布后缀）；`test/meta.test.js` 钉住 |
| `ctx.tools.register(tool, { when })` 被移除（`tool-registry-roots` 指南：工具执行器变成根注册表，按步条件由「提供者给每个 agent 加工具」取代） | `when` 被静默忽略：`tools` 开关与 `toolsProfile` 失效，lite 档也会露出 `full` 才有的两个工具 | `AgentToolRegistry` + `include` + `set`，见 §4.2；已用 0.3.0 的真实类验证：lite 13、full 15、关闭 0 |

兼容（读过源码或指南，未发现需要改）：`agent/pre-step`（仍是 `{ messages, … }` 的 waterfall，`agent` 在载荷里）、
`agent/turn-stopping`、`agent/disposed`、`compaction/end`、`ctx.sessionProjections.register`（客户端不可见单元
照旧只在 Host；0.3.0 起一次 `append([...])` 批量只发一帧，且读取不再抑制帧，本插件不依赖逐事件帧）、
`ctx.systemPrompt.section`（改成「已提交段落 + 追加通知」模型：段落文本变了会追加一条替换通知，所以
`RULES` 不要频繁改字）、`ctx.skills.register`、`ctx.userQuestions.ask`（`approval` 意图的 `always` 改名
`remember`，本插件只用提问卡，不受影响）、`ctx.workingDirectory.get`、`ctx.credentials.resolve`、
`settings.section` 与 `conversation.view` 两个槽（`id/order/label` 不变）、`ctx.locale`。

行为变化，要知道：

- **Web 路由默认要鉴权。** `ctx.webServer.register` 的路由 `auth` 默认 `required`：请求必须经 Connection 的
  `webserver/authorize` 得到 Peer，否则 401/503。浏览器端 `fetch('/ontyra/...')` 带会话 cookie，已在 0.3.0
  Host 上实测 `/ontyra/ping` 返回 200；无 cookie 得 401。处理器多了第三个参数 `peer`，本插件不用。若以后要让
  某条路由匿名（例如纯健康探针），显式写 `auth: 'anonymous'`。
- **`scripts/doctor.mjs` 的模块图检查依赖 `dsh-hmr` 插件。** `/plugins/events` 现在只由开发用的 `hmr`
  提供；没装它时该项 404 是预期。客户端半是否入图，也可以读首页内嵌的 `window.__DSH_BOOT__.entries`
  （0.3.0 实测含 `dsh-ontyra-memory`）。
- **其他 DSH 插件同样被版本门拒载**：`@dsh-ai-providers/openai`、`runtime` 0.6.0 在 0.3.0-rc.1 下被跳过，
  所以开发 profile 里没有模型路由；这不是本插件的问题。
- 客户端运行时换成 React 19（`react-19-client-runtime` 指南）。本插件是手写 JS，只 `require('react')`，
  未使用被移除的 API；**未在浏览器里确认渲染**（见下）。

用原生能力改进的地方：

1. **远端工作目录不再记到本机名下。** 0.3.0 的 `workingDirectory.host(session)` 在会话的工具调用跑在另一台
   机器（exec-host，例如 SSH）时返回该主机；此时 `cwdOf` 返回 `null`，`recallContext` 只带 session，不带本机
   的 `file://` 锚点、工程信号与平台概念（它们描述的是错的机器）。`ExecHostInfo` 只有 `handle` 与
   `displayName`，没有可靠主机名，所以**不**为远端自造 `ssh://` 锚点。已知缺口：模型在远端会话里手写的
   `file:` 锚点仍会被 `qualifyOps` 改成本机名；要做对需要 exec-host 暴露主机名。
2. **设置卡也出现在插件管理页的插件行上。** `settings.section` 的文档说明：当插件行没有自己的配置表单时，
   Plugins 页在登记它的包的那一行（或 bundle）上也显示该条目。这正是 §2 里「`plugins.bundle.config` 没有表单、
   用户只看到介绍」那个问题的原生解法。本插件已登记 `settings.section`，理论上无需改动；**但本插件的行带
   `config`，是否满足「无自己的配置」要靠真机确认，待验证**。
3. **工具专属提示文字有了正式位置**：`ToolDefinition.guidance`（工具可调用时才显示）。官方不鼓励新增，
   工具应自述于 schema；本插件的 `RULES` 是跨工具策略，不适合放进某个工具，保持 `systemPrompt.section`。

未做 / 待办：

- 没有在 0.3.0 的浏览器里确认设置卡、Memory 标签页与审批卡片的渲染：自动化导航被 Host 的来源检查 403
  拒绝（Host 侧的限制，非本插件）。需要人在浏览器里打开 Host 打印的带 token 地址确认。
- 没有跑带真实模型的会话来观察工具列表（缺可用的模型 provider，见上）。
- 开发用 profile `~/workspace/dsh-dev-home/profiles/ontyra-dev` 是一次性的，`baseUrl` 指向不存在的端口
  `127.0.0.1:18999`，避免碰真实 daemon。
