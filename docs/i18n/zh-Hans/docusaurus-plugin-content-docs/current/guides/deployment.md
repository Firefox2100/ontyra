---
title: 使用 Docker 部署
---

每个版本都会把 Ontyra 服务发布为 Docker 镜像，即 Docker Hub 上的 `firefox2100/ontyra`（标签为 `1.2.3`、`1.2`、`1` 和 `latest`）。仓库中的 `compose.yaml` 把它与 SurrealDB 一起运行，持久数据通过 bind mount 保存在 `./data` 目录中。

## 运行

```bash
git clone https://github.com/Firefox2100/ontyra.git ontyra && cd ontyra
cp .env.example .env            # 设置 ONTYRA_DB_PASSWORD
docker compose up -d            # 拉取与此检出版本相同的 firefox2100/ontyra
curl -s localhost:8787/health
```

镜像本身默认监听回环地址。若使用桥接网络，请显式设置 `ONTYRA_SERVER__HOST=0.0.0.0`，并把宿主机端口发布在 `127.0.0.1` 上。在不启用认证的情况下运行时，还要设置 `ONTYRA_SERVER__ALLOW_OPEN_NON_LOOPBACK=true`。面向互联网的反向代理部署，请使用 `ONTYRA_SERVER__DEPLOYMENT=public` 以及[认证与账户](./authentication.md)中描述的多用户设置；那里还介绍了单点登录、MCP OAuth、每账户限额和审计记录。

未启用认证时，守护进程只响应 `Host` 头为 `localhost` 或回环地址的请求，以免网页通过 DNS
重绑定访问它；其他请求返回 `403`。需要更多主机名时，在 `ONTYRA_SERVER__ALLOWED_HOSTS`（JSON 列表）中列出。
设置了 `ALLOW_OPEN_NON_LOOPBACK=true` 时，只有设置该列表后才会检查：如果端口只发布在回环地址上，
可设为 `["localhost"]`。

Ontyra 会拒绝超过 `ONTYRA_SERVER__MAX_BODY_BYTES` 的请求体并返回 `413`。默认上限为 2 MiB，设为 `0` 可关闭该限制。请求模型还会限制文本长度和单个提案中的操作数量，上限为 100。反向代理仍应设置请求体大小、请求速率和连接数限制，这些属于边缘层的安全职责。

若要把部署放在检出目录之外，把 `compose.yaml` 和 `.env` 复制到你选择的目录，然后在那里运行 `docker compose up -d`。`.env` 中的 `ONTYRA_VERSION` 决定镜像版本（检出目录中的 compose 文件默认使用该检出自身的版本）。若要运行自己构建的镜像，`docker compose build` 会从检出目录构建。

## 升级

升级时，把 `ONTYRA_VERSION` 设为新版本（或检出该版本的标签），然后运行 `docker compose up -d`。数据保留在 `./data` 中。如果新版本的数据库结构更新，Ontyra 会在启动时迁移数据库：

1. 如果启用了定时导出（`ONTYRA_BACKUP__DIR`，见下文），它会先把整个数据库导出到该目录中的 `upgrade-<原版本>-to-<新版本>-<时间>.surql`。这些文件不会被自动清理，恢复其中一份就是回退的办法。
2. 它按顺序运行待执行的迁移，并把每一项记录在数据库中。

迁移只向前进行。已被较新版本迁移过的数据库会被较旧的版本拒绝，数据库保持原样。若要回退，请重新运行较新的版本，或把升级前的导出导入一个空数据库。若要手动迁移，请设置 `ONTYRA_DB__MIGRATE=manual`，这时在运行迁移之前，Ontyra 会拒绝启动：

```bash
docker compose run --rm ontyra db status     # 数据库结构版本、待执行的迁移，以及结构之外的残留项
docker compose run --rm ontyra db upgrade    # 运行待执行的迁移
docker compose run --rm ontyra db history    # 此版本知道的全部迁移
```

数据库结构在 1.0 冻结（版本 `0001`）。在此之前创建的数据库由第一个迁移接管：补上旧版本尚未定义的字段，不删除任何内容。

### 升级到 1.3 {/* #upgrading-to-13 */}

请一同备份数据库和[文档文件](./documents.md)。迁移 0014 新增待清理文件表。LangChain 适配器使用新的[嵌入空间](./embeddings.md#changing-the-embedding-model)，可在切换前准备索引，也可在启动后由后台填充。

在 `.env` 中用 `ONTYRA_EMBEDDING__MAX_CONTEXT_TOKENS` 设置端点的单条输入上限。默认值 4096，与向量维度 `ONTYRA_EMBED_DIM` 相互独立。
[跨轮次跟踪主体](./knowledge.md#following-a-subject-across-turns)需要主动启用。跟踪窗口 `ONTYRA_RECALL__SUBJECT_WINDOW_SECONDS` 默认为 1800 秒，设为零可禁止沿用。

## compose 默认配置

- SurrealDB 4 位于 `127.0.0.1:18787`，Ontyra 位于 `127.0.0.1:8787`，端口可通过 `.env` 中的 `ONTYRA_PORT` 和 `ONTYRA_DB_PORT` 修改。两者都使用宿主机网络并只监听回环地址。除非设置 `ONTYRA_AUTH__TOKEN` 或启用多用户模式，否则认证处于关闭状态。不要把端口暴露到不受信任的网络。
- MCP 端点（`/mcp/`，lite 工具档）和运维控制台（`/ui/`）。控制台提供英文和简体中文：默认跟随浏览器的语言，页头的语言菜单会把你的选择保存在 cookie 中。只有控制台自身的文字会被翻译；记忆、概念标签和引文都按原样显示。
- 智能体的写入等待审核；人自己的写入立即提交（[审核与策略](./review.md)）。
- 使用 `fusion` 记忆调取引擎，并从兼容 OpenAI 接口的服务器获取嵌入向量。
- [文档库](./documents.md)：上传的文件保存在 `./data/surrealdb/blobs` 下的文件夹 bucket 中，`ingest-worker` 服务负责读取。只有当 `ONTYRA_EXTRACT_MODEL` 指定了聊天模型时才会提出事实。启用认证时请设置 `ONTYRA_WORKER_TOKEN`。

## 指向你自己的嵌入模型

compose 默认通过 `ONTYRA_EMBED_URL` 连接嵌入模型，默认地址为 `http://127.0.0.1:8081/v1`，模型为 `qwen3-embedding-8b`，向量维度 `ONTYRA_EMBED_DIM` 为 4096。如果服务不可用，嵌入步骤会失败，记忆调取会回退到纯文本检索。请在 `.env` 中将这些变量改为自己的服务和模型，并设置对应的 `ONTYRA_ABSTAIN_COSINE`，详见[嵌入](./embeddings.md)。之后更换模型不会丢失记忆：先在 `.env` 中设置新模型，运行 `docker compose run --rm ontyra index prepare --yes`（它会用新配置启动一个一次性容器，正在运行的守护进程仍使用旧配置），为新模型准备好向量，再运行 `docker compose up -d` 立即切换（见[更换嵌入模型](./embeddings.md#changing-the-embedding-model)）。

## 备份

服务运行期间，可以把数据库结构和全部记录导出到一个 SurrealQL 文件：

```bash
ontyra db export                       # ./backups/ontyra-YYYYmmdd-HHMMSS.surql，仅你本人可读
ontyra db export /srv/backups --keep 14    # 导出到某个目录，保留最新的 14 份
ontyra db import backups/ontyra-....surql --yes   # 导入到一个空数据库（否则拒绝）
```

导入和导出命令读取与 Ontyra 服务相同的 `ONTYRA_DB__*` 设置，并且需要独立运行的 SurrealDB，不能使用内嵌数据库。上传的文件不在导出文件中：使用文件夹 bucket 时，`db export` 和定时导出会把它们复制到旁边的 `blobs/` 目录，`db import` 会恢复它们（见[文档库](./documents.md)）。启用定时导出时，Ontyra 会在升级数据库结构前自动导出一份；未启用时，请在升级前自行导出。

如需**定时导出**，先运行 `mkdir -p backups` 创建 `./backups`。否则 Docker 可能创建一个属于 root 的目录，导致 Ontyra 无法写入。设置 `ONTYRA_BACKUP__DIR` 后，服务会按 `ONTYRA_BACKUP__EVERY_HOURS` 的间隔导出，默认每 24 小时一次，并保留最近 `ONTYRA_BACKUP__KEEP` 份，默认 14 份。重启后会根据最新备份的时间继续计时，不会立即重复导出。compose 会挂载 `./backups`，并以 `ONTYRA_UID` 和 `ONTYRA_GID` 指定的用户运行服务。请在 `.env` 中将它们设为自己的用户 id 和组 id，确保目录可写且文件归你所有。备份包含全部记忆，应像数据库本身一样妥善保护。也可以先运行 `docker compose stop` 停止服务，再复制 `./data/surrealdb`。

## 不使用 Docker

[快速开始](../quick-start.md)介绍如何从检出的代码运行 Ontyra，并使用内嵌数据库。若要改用独立的 SurrealDB，请将 `ONTYRA_DB__URL` 设为 `ws://host:port/rpc`，同时配置 `ONTYRA_DB__USERNAME` 和 `ONTYRA_DB__PASSWORD`。Ontyra 会在启动时创建或迁移数据库结构（见[升级](#升级)；内嵌数据库不会自动导出，请先复制它的目录）。
