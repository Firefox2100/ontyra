---
title: 复现对话调取实验
---

本测试检查智能体能否理解追问、找到目标记录，并在上下文不足时追问。比较前请阅读[设计决策和参考成绩](../research/conversational-context.md)。

## 下载与校验

准备 Python 3.12 和 uv，在源码仓库根目录运行以下命令。

```bash
uv sync --locked --extra embedded --extra mcp --extra ingest
uv run --no-sync python scripts/canard.py fetch
uv run --no-sync python scripts/canard.py validate
```

仓库保留题目偏移量和标注。下载命令从[马里兰大学发布页](https://doi.org/10.13016/zcop-ns5d)获取压缩包。[CANARD 作者](https://qanta-org.github.io/research/projects/canard.html)标明许可为 CC BY-SA 4.0。请将压缩包、结果和本地配置保存在 Git 忽略的 `.benchmark-data/` 目录中。

两个命令都会先核对固定的 SHA-256，再读取 ZIP 中的 5,571 条测试数据并检查 30 个目标的对话来源。预期有 24 个主体和 18 个字段。`validate` 可以离线运行。校验失败时保留原文件，请核对上游版本并移走旧文件后再下载。这两步都不调用模型。

## 建立本地基线

在线测试使用隔离的嵌入式数据库，会将数据集文本发送到配置的模型端点。请使用可信的服务，避免在配置文件和日志中保存凭据。以下示例使用本机端点。使用远程服务时请修改配置副本中的三个地址和聊天端点。

```bash
cp tests/external_benchmark_test/canard.profile.example.json .benchmark-data/canard-profile.json
export BENCH_PROFILES=.benchmark-data/canard-profile.json
export BENCH_LIVE=1 BENCH_LLM_URL=http://127.0.0.1:8081/v1
export BENCH_LLM_MODEL=qwen4-35b-a3b-heretic BENCH_LLM_TEMPERATURE=0
export BENCH_LLM_THINKING=0 BENCH_LLM_EFFORT_OFF=off
uv run --no-sync python scripts/canard.py run baseline
```

每次使用一个配置。输出上限为 128 词元，证据预览预算为 600 词元。先运行主对照，再去掉文章和章节标题，只保留实际问答。每完成一题便保存进度。中断后使用原标签继续。修改代码、提示词或模型设置后请换用新标签。已完成的标签会复用保存的结果。

## 检查改动

两次运行应使用相同的压缩包、配置、模型版本、生成参数和提示词，并记录代码版本及本地改动。脚本检查协议、模型名、配置名、输出上限、摘要、题目列表、条件和目标。配置名称相同并不能排除服务端模型发生变化。

```bash
uv run --no-sync python scripts/canard.py report baseline
# 修改代码后，使用相同的基准环境
uv run --no-sync python scripts/canard.py run candidate
uv run --no-sync python scripts/canard.py compare baseline candidate
```

报告要求主对照有 270 行，去掉标题的对照有 60 行。每个条件各 30 题。即使总分上升，也要检查新增的无依据猜测和错误送达。比较命令会列出成对得失的题目偏移量，从零开始，可在本地核查原始对话。

给 `compare` 加上 `--fail-on-regression` 后，只要某个条件净得分下降，或出现新的无依据查找或错误送达，退出码即为 1。输入无效时返回 2。重复运行也可能造成波动，请复测意外变化再判断原因。报告和比较均可离线读取本地检查点。

## 检查主体跟踪

下载数据并按上文导出配置和模型环境变量后，单独运行以下 20 题诊断。

```bash
export BENCH_BATCH_SEED=1 BENCH_TRACKING_LABEL=tracking-baseline
export BENCH_CANARD_PATH=.benchmark-data/CANARD_Release.zip BENCH_RESULTS_DIR=.benchmark-data
export BENCH_LLM_MAX_TOKENS=128 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_canard_tracking.py -qs
```

结果保存在 `.benchmark-data/canard-tracking-tracking-baseline.json`。沿用标签可续跑，复测需更换标签。
逐题比较送达 ID、动作和主体来源。孤立提问应追问主体，跟踪和辅助两组应精确送达标注记录。

## 重放完整对话

沿用上面的数据和在线配置。另选 8 段完整对话，共 80 轮。两个智能体条件都向模型提供标题，分别附上最近一轮或此前所有问答。

```bash
export BENCH_BATCH_SEED=1 BENCH_DIALOGUE_LABEL=natural-baseline
export BENCH_CANARD_PATH=.benchmark-data/CANARD_Release.zip BENCH_RESULTS_DIR=.benchmark-data
export BENCH_LLM_MAX_TOKENS=128 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_canard_dialogues.py -qs
uv run --no-sync python tests/external_benchmark_test/canard_report.py .benchmark-data/canard-dialogues-natural-baseline.json
```

更换标签并导出 `BENCH_DIALOGUE_NATIVE_ONLY=1` 可单独运行确定性测试，恢复四组测试前需取消该变量。
同一标签续跑时会重放已完成的跟踪请求以恢复会话状态，跳过已完成的模型调用。代码或提示改变后请更换标签。

`missed_subject` 表示有目标时要求澄清，`wrong_subject` 包括对开放问题的猜测。
`previous_target` 是错误中与上轮标注相同的子集，需结合 `source` 判断是否真实沿用了上轮主体。

## 比较主体角色与澄清

沿用完整对话测试的环境变量，另选 8 段对话共 69 题。两个智能体条件使用相同的标题、最近一轮问答和候选名称，仅改变指令。
比较 `last` 和 `roles`，并查看 `open` 行和逐题退步。

```bash
unset BENCH_DIALOGUE_NATIVE_ONLY
export BENCH_DIALOGUE_ROLES=1 BENCH_DIALOGUE_LABEL=roles-baseline
uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_canard_dialogues.py -qs
uv run --no-sync python tests/external_benchmark_test/canard_report.py .benchmark-data/canard-dialogues-roles-baseline.json
unset BENCH_DIALOGUE_ROLES
```

仅重放服务时，请更换标签并同时设置 `BENCH_DIALOGUE_ROLES=1` 与 `BENCH_DIALOGUE_NATIVE_ONLY=1`。服务使用当前代码，复现历史分数需使用对应版本。
