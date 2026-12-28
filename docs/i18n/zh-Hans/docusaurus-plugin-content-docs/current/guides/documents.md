---
title: 文档库
---

Ontyra 可以把文件（操作规程、论文、数据手册）作为带版本的文档保存。每个账户只能看到自己的文档。

**文档处理工作进程**会把每次上传的文件读成段落，`consult` 和 `search` 会返回这些段落并注明所属版本。段落属于参考资料：recall 和 briefing 从不推送它们。工作进程（或你自己的客户端）还可以从中提出事实。

## 启用

| 数据库 | 文件存放位置 | 设置 |
|---|---|---|
| SurrealDB 服务器 | 存储桶：数据库主机上的文件夹，或 S3 兼容存储 | `ONTYRA_BLOBS__BACKEND` |
| 嵌入式 | 数据库旁边的目录 | 默认启用；`ONTYRA_BLOBS__DIR` 可更改位置 |

`compose.yaml` 已配置为文件夹。如果自行运行服务器：

- **文件夹：** 设置 `ONTYRA_BLOBS__BACKEND=file:/data/blobs`，并在启动 SurrealDB 时设置
  `SURREAL_BUCKET_FOLDER_ALLOWLIST=/data/blobs`。
- **S3 兼容存储**（例如 SeaweedFS）：设置
  `ONTYRA_BLOBS__BACKEND=s3+http://seaweedfs:8333/ontyra`，并在 SurrealDB 服务器上设置
  `AWS_ACCESS_KEY_ID` 和 `AWS_SECRET_ACCESS_KEY`，不要写进 URL。

如果该设置与数据库记录的文件存放位置不一致，守护进程会拒绝启动。

## 启动工作进程

工作进程是独立的进程，解析文件不会拖慢或拖垮记忆召回。`compose.yaml` 会运行一个。如需自行运行，请安装 `ingest`
附加依赖，并指向守护进程：

```bash
ONTYRA_INGEST_WORKER__URL=http://127.0.0.1:8787 ontyra ingest-worker
```

启用身份验证后，请为守护进程设置 `ONTYRA_AUTH__WORKER_TOKEN`（至少 32 个字符），并将同一值设为工作进程的
`ONTYRA_INGEST_WORKER__TOKEN`（compose 中为 `ONTYRA_WORKER_TOKEN`）。该令牌只能访问任务接口。工作进程会读取所有账户上传的文件，因此请把它部署在守护进程所在的环境。

内置解析器支持纯文本、Markdown、HTML 和带文字层的 PDF。扫描件或版面复杂的 PDF 可设置
`ONTYRA_INGEST_WORKER__MINERU_URL`（或设置 `__GROBID_URL` 并令 `__PARSER=grobid`）。

向量由守护进程用其配置的嵌入模型计算；没有嵌入模型时，段落只按文本检索。

## 从文档中得到事实

为工作进程配置聊天模型（`ONTYRA_INGEST_WORKER__LLM_URL`、`__LLM_MODEL`、`__LLM_KEY`；compose 中为
`ONTYRA_EXTRACT_*`），上传时加上 `?extract=server`。它以智能体身份提出事实，因此适用你的[审核策略](./knowledge.md)。记忆引用文档时只能写作
`ontyra:document/<id>/<version>`，并附带该版本中确实出现的引文；守护进程会核对。[`ontyra-ingest`](./ingestion.md) 会上传文件，也可改用你自己的模型。

## 使用

```bash
# 新文档
curl -X POST "http://127.0.0.1:8787/v1/documents?filename=spec.pdf&title=Spec" \
  -H "Content-Type: application/octet-stream" --data-binary @spec.pdf
# 上传下一版本、列出、查看、下载
curl -X POST "http://127.0.0.1:8787/v1/documents/<id>/versions?filename=spec.pdf" \
  -H "Content-Type: application/octet-stream" --data-binary @spec.pdf
curl http://127.0.0.1:8787/v1/documents
curl http://127.0.0.1:8787/v1/documents/<id>
curl -OJ "http://127.0.0.1:8787/v1/documents/<id>/content?version=1"
curl -X DELETE http://127.0.0.1:8787/v1/documents/<id> -H "X-Ontyra-Actor-Kind: human"
```

文档的 `ingest` 列表显示每个版本的状态：`waiting`（等待客户端发送段落）、`queued`、`running`、`done` 或 `failed`（附原因），以及所处阶段 `parse` 或 `extract`。检索范围是最新的已读取版本。

若要用自己的解析器读取文件，上传时加 `?parse=client`，再用 `PUT /v1/documents/<id>/passages?version=1` 发送段落。守护进程无法对照文件核对它们，因此段落及其引用会标记为 `parsed_by: client`。`GET /v1/documents/capabilities` 说明最近是否见到过带模型的工作进程。

```bash
# 查资料：结果在 "passages" 中，每条都带来源和定位
curl -X POST http://127.0.0.1:8787/v1/consult -H "Content-Type: application/json" \
  -d '{"query": "maximum inlet pressure"}'
# 查看某一版本的段落；重新读取（解析失败或更换解析器后）
curl "http://127.0.0.1:8787/v1/documents/<id>/passages?version=1"
curl -X POST "http://127.0.0.1:8787/v1/documents/<id>/parse?version=1"
```

在工作进程出现之前上传的文档没有任务：调用 `parse` 即可创建。

启用身份验证后，请加上 `Authorization: Bearer <token>`。只有人类可以删除文档：删除会清除所有版本及其文件和段落。由它得出的记忆会保留，**包括它们引用的原文**，并且每条都会得到一个
`review_source` 任务（来源被报告为 `missing`）：不应比文档活得更久的记忆请撤回。此前做的数据库备份仍包含该文档。

## 谁能读取文档

只有其所属账户：下载、段落、`consult` 和 `search` 不会回应其他人；记忆只能引用与记忆本身同一所有者的文档（因此共享的全局记忆不能引用私有文档）。共享一条记忆只共享其文本，不共享引用来源。提取任务只能看到一个文档的一个版本，无法得知你的其他记忆。已停用账户的文档不会交给任何工作进程。

## 限制

- 单个文件：`ONTYRA_BLOBS__MAX_UPLOAD_BYTES`，默认 50 MiB，最大 120 MiB。通过 `http://`
  连接数据库时，SurrealDB 只接受 4 MiB；请使用 `ws://`。
- 单个账户的所有版本：`ONTYRA_LIMITS__MAX_DOCUMENT_BYTES`（公开部署默认 1 GiB，本地不限）。

## 中断后的处理 {/* #interrupted-operations */}

重新解析时，替换段落和更新任务在同一事务中完成。旧文本的嵌入结果不会覆盖内容已变的段落。
迁移 0014 记录待清理的文件。配置存储后，守护进程会在启动时及之后每五分钟重试清理。
只要同一账户仍有版本引用该摘要，就会保留文件。

## 备份

数据库导出只包含文档记录，**不包含文件内容**。

- **文件夹存储桶：** 定时备份和 `ontyra db export` 会把文件复制到导出文件旁的 `blobs/` 目录；
  保存导出文件前，系统会确认每个文档版本均有对应的备份文件。请将 `blobs/` 目录与导出文件一同保留，以便用 `ontyra db import` 恢复。
- **S3 兼容存储：** 请直接备份对象存储。
- **嵌入式：** 请将文件目录与数据库目录一起复制。
