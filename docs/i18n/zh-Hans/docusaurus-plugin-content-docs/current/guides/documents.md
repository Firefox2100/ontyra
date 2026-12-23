---
title: 文档库
---

Ontyra 可以把文件（操作规程、论文、数据手册）作为带版本的文档保存。每个账户只能看到自己的文档。

文本提取、段落检索和引用功能尚未实现：目前文档库只负责保存和取回文件。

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

启用身份验证后，请加上 `Authorization: Bearer <token>`。只有人类可以删除文档：删除会清除所有版本及其文件。

## 限制

- 单个文件：`ONTYRA_BLOBS__MAX_UPLOAD_BYTES`，默认 50 MiB，最大 120 MiB。通过 `http://`
  连接数据库时，SurrealDB 只接受 4 MiB；请使用 `ws://`。
- 单个账户的所有版本：`ONTYRA_LIMITS__MAX_DOCUMENT_BYTES`（公开部署默认 1 GiB，本地不限）。

## 备份

数据库导出只包含文档记录，**不包含文件内容**。

- **文件夹存储桶：** 定时备份和 `ontyra db export` 会把文件复制到导出文件旁的 `blobs/` 目录；
  `ontyra db import` 会将其恢复。
- **S3 兼容存储：** 请直接备份对象存储。
- **嵌入式：** 请将文件目录与数据库目录一起复制。
