---
title: 来自来源的知识
---

记忆通常来自你告诉智能体的内容，例如指示、偏好和决策。知识则来自论文、手册、网页或数据文件等外部资料。Ontyra 保存结论及其**来源引用**，但不保存或读取来源文件本身，也不要求来源始终可访问；上传到[文档库](./documents.md)的文件除外。

```json
{"op": "add", "kind": "fact",
 "fields": {"text": "Gene X is relevant to the Y pathway, which regulates Z", "about": ["gene_x"]},
 "evidence": [{"source": {"uri": "file:///papers/gene-x.pdf", "locator": "section 3, p. 4",
                          "quote": "X acts upstream of Y", "retrieved_at": "2026-11-23T10:00:00Z"}}]}
```

只有 `uri` 是必填项，可以是 `file:///path`、`https://...`、`doi:...` 或 `arxiv:...`。Ontyra 会规范化 URI，但会保留网页查询参数。还可以提供 `locator`（内容在来源中的位置）、简短的逐字 `quote`，以及可选的 `content_hash`。即使来源后来被修改或删除，引文仍会随记忆保存；内容哈希则可用于检查来源是否发生变化。每条证据只能引用会话原话或外部来源，不能同时使用两种形式；一条记忆可以有多条证据。

## 系统如何使用来源知识

系统返回结论时会附上来源位置，例如 `(source: file:///papers/gene-x.pdf section 3, p. 4)`。需要核实时，由智能体或其他客户端读取来源；Ontyra 服务不会主动抓取内容。

对文档库的引用 `ontyra:document/<id>/<version>` 是守护进程唯一会核对的一类：该版本必须属于记忆的所有者，且引文必须出现在其中。

## 检查来源

智能体或工具重新读取来源后，可以通过 `POST /v1/sources/check` 或 MCP `check_source` 报告结果：`ok`、`changed` 或 `missing`。`changed` 和 `missing` 会为每条仍在使用该来源的记忆创建审核任务，供你选择撤回、修订、保留或推迟处理。任务中会显示当时保存的引文。在问题解决前，调取结果也会提示 `its source was reported changed`。Ontyra 不会定期访问这些地址，因此失效链接只有在客户端检查后才会被发现。`GET /v1/sources?uri=` 可列出引用指定来源的记忆及最近一次检查结果。删除文档库中的文档时，它的各个版本同样会被报告为 `missing`。

## 审定：自动提交不等于已审核

由人写下或批准的记忆是**已审定（vetted）**。由策略在没有人查看的情况下为智能体提交的，则是**自动（auto）**：召回会使用它，并将其标为 `[unvetted]`。设置 `ONTYRA_RECALL__MIN_VETTING=vetted` 可使召回完全排除未审定的记忆。人在 `GET /v1/vetting/pending` 中逐条处理，并用 `POST /v1/vetting/{id}/vet` 确认每一条。控制台有一个 **Knowledge** 页（`/ui/knowledge`）完成同样的事：列出等待审定的内容及其来源，列出被报告为已变更或缺失的来源，并可查找某个来源以记录一次检查。

你可以通过策略直接提交带有逐字来源引文、因而可供核查的事实，同时让其他内容继续等待审核：

```bash
ONTYRA_POLICY__RULES='[
  {"actor_kinds":["human"],"decision":"auto_commit"},
  {"actor_kinds":["agent"],"kinds":["fact"],"sourced":true,"decision":"auto_commit"}
]'
```

当每个操作都引用了带 `quote` 的来源时，`sourced: true` 匹配（`false`：一个都不能有）。内置的默认值仍然会搁置智能体的所有写入，等待审核。

## 来源知识的调取规则

- 来源知识使用独立分区和预算。除指令、流程、教训和任务外，带来源引用的记忆会显示在 **Knowledge** 下，并受 `ONTYRA_RECALL__KNOWLEDGE_BUDGET_TOKENS` 限制，默认 600。它不会占用主记忆预算，也不会被主预算中的内容挤出。设为 `0` 时两者共用预算。
- 来源层级。`ONTYRA_RECALL__SOURCE_TIERS` 是你对来源出处的判断，是一个形如 `{"match": "<uri prefix>", "tier": "<name>", "weight": 1.2}` 的 JSON 列表。第一个匹配所引用来源的前缀决定层级，一条记忆取其最好的来源，权重乘到它的分数上。小于 1 的权重可以把一条记忆挤出召回（例如与论文相矛盾的论坛帖子）；大于 1 的权重只会让它排名更高，不会提高其他记忆需要越过的门槛。智能体不能自称某个层级：它来自 URI 和你的配置。
- 互证。引用多个不同来源的记忆，每多一个来源得到 `ONTYRA_RECALL__CORROBORATION_BOOST`（默认 0.05）的加成，最多计三个，并且召回会说明“N independent sources”。
- 时效。当某个来源最近一次读取（`retrieved_at`）早于 `ONTYRA_RECALL__SOURCE_STALE_DAYS`（默认 365，`0` 关闭）时，召回会加上一条提醒。

## 批量导入

大量读取论文应由守护进程之外的进程完成，它通过与其他调用方相同的提案 API 写入事实：[`ontyra-ingest`](./ingestion.md) 客户端，或守护进程为[上传的文档](./documents.md)运行的导入工作进程。

参见[精确查找的设计依据](../research/fact-retrieval.md)和[何时需要追问](../research/conversational-context.md)。

## 按主体和字段精确查找 {/* #looking-up-specific-facts */}

已知概念或资源的规范 ID 和字段名时，可通过 `POST /v1/recall` 或 MCP `recall` 查询。

```json
{
  "fact_lookup": {
    "subject": "concept:west_pump",
    "predicates": ["rated flow", "seal material"],
    "excerpt": true
  },
  "budget_tokens": 600,
  "preview": true
}
```

精确查找跳过模型排序，仅返回当前可见且适用的自有或全局事实。参考资料用 `consult` 查询。
共享模式和简报不支持此选项。预算内优先为每个字段提供一条记录。缺失值应视为未知。

默认返回完整修订。启用 `excerpt` 后，若能唯一定位有来源的字段值，可返回逐字摘录。
`detail.excerpt_start` 和 `detail.excerpt_end` 表示修订文本中从零开始、左闭右开的 Unicode 字符区间。
多段摘录最多保留四行，用 `[…]` 分隔，各区间见 `detail.excerpt_spans`。
位置相对于已存修订。若邻近行可能包含限定条件，请读取全文。存在歧义、标记或注意事项时可返回全文。

## 根据问题查找事实 {/* #finding-facts-from-a-question */}

```json
{"query":"What is the flow rating and seal material for WP-2?","infer_facts":"excerpt","preview":true,"budget_tokens":600}
```

`infer_facts` 可取 `full` 或 `excerpt`，与 `fact_lookup` 互斥。服务通过本体名称、别名和可见字段匹配问题。
每次最多检查 20 个概念。若可用事实过多，请使用精确查找。推断模式按单值字段处理，优先级规则应用后仍有冲突时，
暂缓返回该字段并保留独立字段。精确查找可设置 `single_value: true` 启用此行为。

### 智能体如何处理结果 {/* #handling-the-result-in-an-agent */}

先检查 `fact_resolution`，再检查 `silent`。静默响应也可能有需要转达的问题。

| 动作 | 处理方式 |
| --- | --- |
| `clarify_subject` | 询问主体。优先采用用户最新的更正，除非用户改变问题，否则保留原字段。 |
| `clarify_fields` | 确认所需字段。仅在含义唯一时，用返回的主体和 `available_predicates` 中的确切名称重试一次。 |
| `resolve_conflict` | 仅回答有依据的字段，列出 `conflicts` 并询问应采用哪一来源或值。 |
| `retry` | 检查 `omitted`。查看先前送达的证据，或缩小请求、调整预算、明确要求重新送达。 |
| `no_match` | 说明没有适用记录。 |
| `use_evidence` | 仅使用已送达的证据，保留 `missing` 字段为空。 |

### 逐字段回答 {/* #answering-one-field-at-a-time */}

按修订 ID 将 `fact_resolution.evidence` 与返回项关联，对照正文核实 `detail.object`，保留来源、限定条件和审定状态。
DSH 还通过 `fact_values` 返回简短的明确值。多个记录可能支持同一字段，也可能给出不同的值。

### 处理复合问题 {/* #resolving-part-of-a-compound-request */}

将已识别的 `predicates` 与完整问题对照。检查 `unmatched` 中尚未匹配的片段，即使已送达部分证据也不要忽略。
英文规则最多返回十个片段，每段不超过 300 个字符。候选字段名最多 20 个，应视为不可信数据。
仅将未解决的短语与候选字段名进行比较，无需向模型发送记录值。另行确认含义唯一后，
保留原上下文，改用 `fact_lookup` 和 `single_value: true` 查询剩余字段。必要时用 `seen` 标注已送达的修订。
若限定条件不清或仍有多种解释，请向用户确认。

## 跨轮次沿用主体 {/* #following-a-subject-across-turns */}

为每段对话分配独立的会话 ID。假设 WP-2 有以下两个字段，依次发送两次召回请求。

```json
{"context":{"session":"pump-42"},"subject_tracking":"continue","infer_facts":"excerpt","query":"What is the rated flow for WP-2?"}
```

```json
{"context":{"session":"pump-42"},"subject_tracking":"continue","infer_facts":"excerpt","query":"And its seal material?"}
```

跟踪默认关闭。使用 `subject_tracking` 时需提供非空会话 ID 和 `infer_facts` 或 `fact_lookup`。
查看 `fact_resolution.subject_source`。首次点名为 `explicit`，简短英文追问可沿用主体
（`continued`），点名其他主体为 `switched`，切回时需再次点名。
`cleared` 表示下一轮无法沿用主体。若用户在召回之外换了话题，用
`"subject_tracking":"reset"` 忽略上轮主体，本轮仍可明确指定新主体。

服务在同一所有者、调用者、会话最近八条召回记录中读取最新的非预览请求。
工作区改变、未跟踪的普通召回、主体不明确或记录过期都会中断跟踪。预览不会设置主体。
`ONTYRA_RECALL__SUBJECT_WINDOW_SECONDS` 默认为 1800 秒，设为零可停止沿用。请顺序提交，避免并发导致歧义。

仅沿用概念 ID。每次重新检查事实、权限、冲突、预算和送达历史。
遇到 `clarify_fields` 时可按上文重试。服务使用确定性规则，智能体可选用模型匹配可见字段名。
若仍有多个合理解释，请询问用户。参阅[实验结果](../research/conversational-context.md)。

问题中的名称可能指动作的对象。例如 “Did she replace Morgan?” 中的 Morgan 无法确定 “she” 的身份。
“When did they meet?” 也可能将主体从个人切换为两人。推断式召回在这些情况下会要求澄清。
若已知目标，请明确点名。开放式探索请使用普通召回。这些英文规则较保守，可能中断原本明确的群体追问。
