---
title: 批量导入
---

`ontyra-ingest` 是一个独立的命令行客户端，位于 `integrations/ingest/`，与 Ontyra 服务分开发布。它读取文档，让语言模型提取其中的陈述，再用文档原文逐条核对。通过核对的内容会作为带来源引用的事实提交给 Ontyra。服务端无需了解这个客户端，只会看到一个普通智能体正在提交带来源的变更，因此[策略](./knowledge.md)、审定和审核仍按正常流程执行。

默认情况下它还会把每个文件上传到守护进程的[文档库](./documents.md)，由文档库保存文件并让文本可检索；事实引用该版本（`ontyra:document/<id>/<version>`），守护进程会用它核对每条引文。使用 `--no-upload` 时，除了每条事实引用的原文片段，不会保存来源内容，事实引用本地文件。

## 安装与运行

```bash
cd integrations/ingest && uv sync
export ONTYRA_URL=http://127.0.0.1:8787 ONTYRA_TOKEN=...      # 与插件使用相同的名字
export ONTYRA_INGEST_LLM_URL=http://127.0.0.1:8081/v1          # 任何兼容 OpenAI 的端点
export ONTYRA_INGEST_LLM_MODEL=qwen4-35b-a3b-heretic

uv run ontyra-ingest run papers/ --dry-run        # 抽取并核对，不写入任何东西
uv run ontyra-ingest run papers/ -p claims -p datasets
uv run ontyra-ingest parse paper.pdf              # 文件如何被读取并切分成块
uv run ontyra-ingest plugins                      # 解析器、身份识别器、配置档（profile）
```

每项设置都有对应的命令行选项，可通过 `--help` 查看。命令可以安全地重复运行：模型对各文本块的回答和已经接受的提案都保存在 `~/.local/state/ontyra-ingest/` 中。中断后可以继续，已经完成的内容不会再次处理。未通过引文核对的陈述会写入其中的 `rejected/` 目录，不会发送给 Ontyra。

## 由谁提出事实

对上传的文件，由 `--extract` 决定：

| 值 | 事实由谁提出 |
|---|---|
| `auto`（默认） | 若设置了 `ONTYRA_INGEST_LLM_URL` 或 `..._MODEL`（或 `--llm-url`、`--model`），用你的模型；否则若守护进程的工作进程有模型，由它提出；否则无人提出 |
| `client` | 你的模型，读取守护进程保存的段落。工作进程的模型看不到这些文本 |
| `server` | 守护进程的工作进程；命令在上传后即返回，结果见文档的 `ingest` 列表 |
| `none` | 无人提出：文档仅可检索 |

使用 `--parser mineru` 或 `--parser grobid`（或对 PDF 设置了 MinerU URL）时，由你读取文件并发送段落；守护进程无法对照文件核对它们，因此标记为 `parsed_by: client`。

工作进程只会提出引用所给文档的事实。多用户模式下它不会为账户添加概念（本体是共享的）：主体使用已有概念，或 `uploaded document`。

用 `--no-upload` 导入过的文件（或文档库出现之前导入的文件），之后再次运行时保持原方式，除非传入 `--upload`；上传后会以新的引用重新提出其事实。

## 让智能体来运行

插件附带的记忆技能会告诉智能体：当用户要求导入某份文档时，在它自己的 shell 中运行 `ontyra-ingest`。它会先说明要导入什么，可以先用 `--dry-run` 试一下，在后台运行命令，汇报每个文件的摘要行，之后用 `consult` 查找这些事实。智能体不会自己安装客户端，也不会直接调用守护进程，所以在智能体运行的地方，该命令必须在 `PATH` 中，并且环境变量已经设置好：

```bash
uv tool install ./integrations/ingest            # 把 ontyra-ingest 放到 PATH 中
# 在智能体的环境中设置 ONTYRA_URL、ONTYRA_TOKEN 和 ONTYRA_INGEST_*，同上
```

启用多用户认证时，请给客户端一个独立的智能体凭据，这样它的提案会记在它名下，并像其他智能体的提案一样经过审核。

## 论文：GROBID

对学术论文，`--parser grobid` 会通过 [GROBID](https://github.com/kermitt2/grobid) 读取 PDF。它像读者那样切分论文：标题、摘要、带编号的章节、段落、公式、图表标题、脚注和附录，而参考文献、致谢和资助信息会被单独区分开，不会被当作内容导入。论文的 DOI 或 arXiv 编号取自其头部信息，因此配合 `--identity basic`，来源就是 `arxiv:2507.04127`（或 `doi:...`），与文件名和论文版本无关。用只含 CRF 模型的镜像即可在 CPU 上运行：

```bash
docker run -d --name grobid -p 127.0.0.1:8070:8070 grobid/grobid:0.8.2-crf
uv run ontyra-ingest run paper.pdf --parser grobid --grobid-url http://127.0.0.1:8070 \
    --identity basic
```

GROBID 为每个块提供页码；客户端会把图和表重新放到各自页面的末尾（GROBID 把它们列在正文之后）。它读取表格的能力不如 MinerU，所以表格很多的文档请用 MinerU；论文正文里陈述的数字仍然会被抽取。定稿版 PDF 往往不印 arXiv 编号，可用 `--as arxiv:2507.04127` 把它归入 arXiv 版本。头部信息核对（`ONTYRA_INGEST_GROBID_CONSOLIDATE`）会向 Crossref 查询该论文，默认关闭，因此不会有任何数据离开本机。

## 一份文档会经历什么

1. 用所选的解析器**解析**成带标题和页码的块。
2. **识别**（使用 `--no-upload` 时）：来源 URI 是文件本身，或者用 `--identity basic` 时，取自其首页中找到的 DOI 或 arXiv id。上传的文件以其文档库版本标识。
3. 沿着章节**切块**（`--chunk-chars`），每个块都保留它的标题链。表格（标题和各行）单独成块：与正文放在一起时模型会跳过表格行，单独时则为每一行生成一条陈述。
4. 按块和配置档**抽取**。模型必须给出一段从该块中复制出来的引文。
5. **原文核对**：引文必须逐字出现在该文本块中，空白差异除外。未通过的陈述会让模型修正一次，再次失败就丢弃。最终保存的引文始终来自文档原文。陈述中若出现其摘录里根本没有的数字（模型编造或抄错的值），同样会被丢弃并记入 `rejected/`；之前保存的结果也适用这一条。
6. **提交提案**：每条陈述对应一个 `add` 操作，证据中包含来源的 uri、locator、quote、title 和 content hash，最后再写入概览。提交前会先解析主体对应的概念，详见下文。

## 文档会变化

客户端的记录以**来源**（URI）为单位，而不是以文件为单位，所以文档的新版本只需为变化的部分付出代价。

- **未变化的分块不会重新询问。** 分块的已保存结果按其所在章节和文字查找，而不是按位置或页码，因此编辑，或前面新增页面，只会让文字变了的分块重做。新的提取提示词、模型或 `--min-usefulness` 只重做受其影响的部分：改写 `datasets` 提示词只会重新读取数据集，不动 claims。解析器修复会改变文字，同样会被识别。
- **已发送的陈述不会再次发送。** 新的陈述带着新的内容哈希提出。重新读取的块会被模型换一种说法重写；若新陈述与已发送的陈述出自同一段落（引文相同，或一条引文包含另一条）、陈述的引文中数字相同、且用词足够相近，就视为同一条陈述并沿用原记忆（不会被撤回再重复发送）。把表格行改写成句子，或省略表格编号，仍算同一条。每条旧陈述最多对应一个新说法，取最接近的。数字不同或出自不同段落，则是另一条陈述。在前面加入文字会让块边界移动，所以新版本的论文大约有三分之一的块需要重新读取。
- **只有文档不再表述的陈述才进入审核。** 客户端把来源报告为 `changed`（`/v1/sources/check`），并用 `texts` 指明这些陈述，每条只得到一个 `review_source` 任务（撤回、修订或保留），仍然成立的陈述不会有任务。每条只提出一次。若某条旧陈述已由一条仍然保留的陈述重新表述（较早的读取把两种说法存成了两条记忆），它不会进入审核：客户端提出一个 `supersede`，由保留的说法取代它（报告中的 `restated`），与其他代理的取代一样等待审核。
- **移动过的文件是同一个来源。** URI 跟随内容：之前读过的文件，换了名字或文件夹后仍属于原来的来源（`sources.json` 记录哈希、URI 和路径）。DOI 或 arXiv 编号（`--identity basic`）则完全与路径无关。
- **既移动又编辑过的文件**什么都匹配不上，会开始一个新来源。请指明旧来源：`ontyra-ingest run new/path.pdf --as file:///old/path.pdf`（URI 见 `sources.json`）。

`ontyra-ingest check` 会显示到目前为止读取过的每个来源现在在哪里：`ok`、`changed`（路径相同但内容变了：请重新导入）、`moved` 或 `missing`。加上 `--search DIR`（可重复）后，已不在原路径、但在该目录中按内容找到的文件会被重新关联。加上 `--report` 后，已消失的来源会以 `missing` 报告给 Ontyra 服务，为每条引用它们的记忆开启一个审核。

旧读取结果在新读取中找不到时（例如修复解析器之后），旧的陈述同样会进入审核。

## 参考资料，以及指向它的指针

数据手册中的数百条内容属于参考资料，不应像用户偏好或规则那样主动出现。因此，带来源引用的事实使用 `scope: reference`。它们不会进入自动调取、简报或检查结果，也不会占用这些内容的预算。需要时使用 `consult` 查询：

```bash
curl -X POST $ONTYRA_URL/v1/consult -H "Authorization: Bearer $ONTYRA_TOKEN" \
  -H 'content-type: application/json' \
  -d '{"query": "light sleep current", "topic": "esp32-s3-wroom-1"}'
```

（即 MCP 服务器和插件的 `consult` 工具）。命中的结果带有其来源、locator 和引文。

客户端还会为每份文档保存一条简短的**概览**记忆，作用域为 `topical`，并通过 `about` 关联文档主题。主题是一个概念，可以由模型根据标题和开头生成，也可以通过 `--topic` 和 `--alias` 指定。概览说明文档涵盖哪些内容，并提醒智能体可以按需查询。只有当前工作与该主题有关时，概览才会出现：

- 消息提到了这个主题（或别名）：“what current does the ESP32-S3-WROOM-1 draw in sleep”；
- 工作发生在一个登记为使用它的地方：

```bash
curl -X POST $ONTYRA_URL/v1/resources -H "Authorization: Bearer $ONTYRA_TOKEN" \
  -H 'content-type: application/json' \
  -d '{"uri": "file://myhost/home/me/firmware", "instance_of": ["esp32-s3-wroom-1"]}'
```

在其他情境中，概览和文档条目都不会出现。使用 `--scope contextual` 后，条目可以根据文本相似度被自动调取，但这通常不适合文档资料。

## 选项

| 选择 | 可选值 |
|---|---|
| 解析器（`--parser`） | `builtin`（txt、md、html、带文字层的 PDF；不需要服务）、`mineru`（通过 MinerU 4.1 及以上版本的 API 做版面感知的 PDF 解析，`--mineru-url`；用 `ONTYRA_INGEST_MINERU_TIER` 选择 flash、basic、standard 或 advanced）、`grobid`（通过 GROBID 服务解析学术论文，`--grobid-url`，见下文）、`auto`（配置了 MinerU 时，PDF 用 MinerU）。更多解析器通过 `ontyra_ingest.parsers` 入口点组注册。 |
| 配置档（`-p`） | `claims`（自成一体的陈述）、`datasets`（文档所引入或使用的数据集，按可复用性打 0-5 分，`--min-usefulness`） |
| 身份识别（`--identity`） | `file`、`basic`（取自文本中的 DOI / arXiv）；更多通过 `ontyra_ingest.identity` 组注册 |
| 概念（`--concepts`） | `existing`（复用本体中已有的概念，否则用文档自己的概念）或 `create`（定义新的主体）。数据集总是得到它自己的概念，位于 `dataset` 之下。 |
| 模型 | `--model`、`--llm-url`：任何兼容 OpenAI 的聊天端点 |

没有 `global_write` 时客户端无法定义概念，主体会归到 `uploaded document` 或已有概念下。默认策略下，智能体的所有写入都进入审核队列；带 `sourced: true` 的规则可以让带来源的事实立即提交，并标记为未审定（见[审定](./knowledge.md)）。
