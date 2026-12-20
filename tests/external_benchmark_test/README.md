# External benchmark profiles

Public datasets are downloaded into `.benchmark-data/` and remain outside git. Their results are
reported separately from Ontyra's synthetic regression baseline because their labels, task shape
and licenses differ.

## LongMemEval

LongMemEval is released under the MIT license by Wu et al. The pinned oracle file contains 500
questions: information extraction, preferences, multi-session reasoning, knowledge updates and
temporal reasoning. The adapter stores every oracle-session message as a timestamped event and
labels the upstream `has_answer` messages as required evidence. This intentionally bypasses
extraction and answer generation: it is an **oracle retention/retrieval/packing profile**.

```bash
uv run python -m external_benchmark_test.fetch
BENCH_LONGMEMEVAL_PATH=.benchmark-data/longmemeval/longmemeval_oracle.json \
  BENCH_EXTERNAL_LIMIT=2 uv run pytest tests/external_benchmark_test/test_longmemeval.py -s
```

`BENCH_EXTERNAL_LIMIT=N` selects the first N questions of each question type for a quick,
stratified run. Zero runs all 500.

Source: <https://github.com/xiaowu0162/longmemeval>. Dataset snapshot checksum:
`821a2034d219ab45846873dd14c14f12cfe7776e73527a483f9dac095d38620c`, pinned to Hugging Face
revision `98d7416c24c778c2fee6e6f3006e7a073259d48f`.

LoCoMo is not imported because its CC BY-NC license would make the default benchmark profile
non-commercial.

## MemArena-L

MemArena-L is released under CC BY 4.0. Ontyra's adapter covers its conflict, permission and
counterfactual families. Each witnessed session is stored as one timestamped event; the labelled
session ids are evidence. Permission-denied questions instead require silence and explicitly mark
the protected session as forbidden. This makes current information-flow limitations visible rather
than supplying the gold authorization as a retrieval hint.

```bash
uv run python -m external_benchmark_test.fetch_memarena
BENCH_MEMARENA_DIR=.benchmark-data/memarena BENCH_EXTERNAL_LIMIT=2 \
  uv run pytest tests/external_benchmark_test/test_memarena.py -s
```

`BENCH_MEMARENA_DISTRACTORS` controls the recent ego sessions added beside the evidence (default
40; zero uses the full ego history). The subset is pinned to Hugging Face revision
`8deca669d70d9e845faff4e15483fa1d17de9f8c`; every file is checksum-verified.

The live-model profiles in `test_external_agents.py` add two further measurements:

- LongMemEval answers with no memory versus Ontyra-delivered evidence;
- MemArena permission utility/leakage with ordinary retrieval versus an explicit `ALLOW`/`DENY`
  marker. This separates missing policy-aware delivery from a model ignoring a supplied policy.

Live results are atomic checkpoints. Each case is written only after all of its arms finish, and
the file records `status`, `completed_case_ids`, aggregate summaries and retrieval provenance.
Interrupting pytest therefore loses at most the current case. Resume with the same `BENCH_LABEL`;
completed case ids are skipped and the same result file is extended:

```bash
source .benchmark-data/localai.env
BENCH_LABEL=localai-full-v1 BENCH_LONGMEMEVAL_PATH=.benchmark-data/longmemeval/longmemeval_oracle.json \
  uv run pytest tests/external_benchmark_test/test_external_agents.py -s
```

Use a new label for a fresh run or changed model configuration. Without an explicit label, the
timestamped filename is suitable for one uninterrupted run but cannot be selected for resumption.
