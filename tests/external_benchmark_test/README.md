# External benchmark profiles

## Native packing holdout

`test_native_packing_holdout.py` compares the default and native
`skip_oversized_evidence` policies on the cleaned LongMemEval-S histories at 600
and 1,200 estimated evidence tokens. It takes six cases per question family from
the reserved partition after the prior screening cases, excluding the early
stratified smoke cases. The same cases appeared in the earlier oracle-corpus
baseline, so reservation here refers to packing-policy selection.

Set `BENCH_NATIVE_PACKING_LABEL` and `BENCH_LONGMEMEVAL_FULL_PATH` with the LocalAI
environment loaded. Use `longmemeval_s_cleaned.json` at Hugging Face revision
`98d7416c24c778c2fee6e6f3006e7a073259d48f`, SHA-256
`d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442`.
Run `uv run pytest tests/external_benchmark_test/test_native_packing_holdout.py -q`.

The checkpoint keeps lexical and blinded paired LocalAI grades, gold and
unlabelled evidence counts, model-judged irrelevant counts, estimated pack
tokens, reported model usage when available, and separate recall and generation
timings. The judge shares the reader model, and evidence annotations are
incomplete. Native packing includes its ordinary notices and budget behavior.

Set `BENCH_SELECTIVE_BACKFILL_ABLATION=1` with a fresh label for the three-arm
trial on the next reserved slice. This enables the daemon's
`ONTYRA_RECALL__SELECTIVE_EVIDENCE_BACKFILL` setting in the selective arm only.

## Paired LocalAI retrieval diagnostic

The diagnostic partition selects 20 cases per LongMemEval question type and 20 per
MemArena permission outcome. A fixed seed and sorted case IDs make the selection
independent of file order. The remaining cases are reserved for validation.

```bash
source .benchmark-data/localai.env
BENCH_DIAGNOSTIC_LABEL=localai-balanced-v1 \
BENCH_LONGMEMEVAL_PATH=/tmp/longmemeval_oracle.json \
BENCH_MEMARENA_DIR=/tmp/memarena-bench \
uv run pytest tests/external_benchmark_test/test_diagnostic_ablation.py -q
```

Each case checkpoints four reads of the same seeded database. The arms use fusion
alone, fusion with BGE, fusion with Kev, and fusion with both. Resume with the same
label. Use a fresh label for a different model profile. The runner measures retrieval
and delivery, including protected evidence in denied cases. The Qwen chat model
is outside this experiment.

```bash
uv run python tests/external_benchmark_test/ablation_report.py PATH_TO_CHECKPOINT
```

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

Set `BENCH_PERMISSION_DIAGNOSTIC=1` for the same 20 authorized and 20 denied cases
used in the retrieval ablation. The live permission suite compares ordinary recall,
a prompt policy marker, a filtered index, and authorized gold evidence. The last two
arms use dataset labels to estimate what gating can achieve. Their results do not
validate production authorization.

Set `BENCH_PERMISSION_OWNER_SCOPE=1` with a fresh label to replace the filtered
index arm with an owner-scoped arm. Both visible and protected records are indexed
in one database. The dataset's access decision determines the fixture's owner
placement, and Ontyra uses the requester's owner scope during recall.

For the production grant holdout, run:

```bash
BENCH_GRANT_HOLDOUT_LABEL=grants-v1 BENCH_MEMARENA_DIR=/tmp/memarena-bench \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_grant_holdout.py -q
```

The holdout uses 12 authorized and 12 denied MemArena cases outside the original
diagnostic slice. The fixture stores the labelled sessions as standalone text
under a separate authenticated account. Each case exercises direct reads,
combined search, and combined recall before grants, under the labelled policy,
and after revocation. The 1,200-token recall setting and distractor set are shared
across the three stages. The checkpoint tracks exact session delivery separately
from reference-fact overlap, which can also come from owned distractors.
Each row includes retrieval latency and estimated pack tokens. The default profile
uses the local hash embedder.

Set `BENCH_GRANT_EXCERPT_WORDS=180` and use a different label to split only the
protected candidate sessions into standalone excerpts. The owned distractors
and case order stay fixed. The evaluator records each excerpt's parent session,
tracks fact-bearing records through search and recall, and applies each
session's permission to every excerpt in the fixture.

Set `BENCH_GRANT_PACKING_ABLATION=1` with 180-word excerpts and a fresh label
to select the next 12 authorized and 12 denied cases per the same partition.
The three arms use the current merge, reserve up to a third of the budget for
shared context, or order context by rank relevance divided by the square root
of estimated item cost. The benchmark caps the exact rendered evidence at
1,200 estimated tokens. It checks access and traces at each grant stage and
records the first fact-bearing shared rank before packing.

With a configured chat model, set `BENCH_LIVE=1 BENCH_GRANT_ANSWERS=1` to score
every pack with the same evidence-only prompt. Identical prompts within a case
reuse one answer. The checkpoint records fact overlap, abstention, and model
token usage when available.

The mixed-evidence holdout uses 24 synthetic cases across museum installation,
rail surveys, wetland sampling, archive transfers, supplier returns, and touring
rehearsals. Every answer needs one exact identifier from the requester's
records and one from a partner's records. The same fixture varies record
length, includes competing notes, and holds back a private partner record as a
canary. It compares the current merge and the one-third reservation at 600 and
1,200 estimated evidence tokens, then repeats the checks after revocation.
The score reports pack coverage for each lane, exact answer fields, partial
abstention, and retrieval and model latency. Use the local hash retrieval
profile to reproduce the comparison:

```bash
source .benchmark-data/localai.env
unset BENCH_PROFILES BENCH_EMBED_URL BENCH_EMBED_MODEL BENCH_EMBED_DIM
BENCH_MIXED_GRANT_LABEL=mixed-reserve-localai-v1 BENCH_LLM_MAX_TOKENS=192 \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_mixed_grant_budget.py -q
```

The preference pilot uses the ten reserved LongMemEval preference cases.
Each case has a local rubric with required recommendation attributes and,
where applicable, recommendation attributes to avoid. The pilot pairs
no-memory and labelled-evidence prompts. It reports both the prior
prose-overlap score and the new attribute score on each identical answer.
The reply separates affirmative recommendations, notes, and abstention.
The deterministic checks ignore caution text, and invalid output structure
is recorded independently.

Set `BENCH_PREFERENCE_REPLAY_PATH` to a complete pilot result and use a new
label to apply rubric changes to the same saved answers without calling the
model. The checkpoint records the source label and scorer version.

```bash
source .benchmark-data/localai.env
BENCH_PREFERENCE_RUBRIC_LABEL=preferences-localai-v2 BENCH_LLM_MAX_TOKENS=450 \
  BENCH_LONGMEMEVAL_PATH=.benchmark-data/longmemeval_s_cleaned.json \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_preference_rubrics.py -q
```

Set `BENCH_LONGMEMEVAL_PREFERENCE_RUBRICS=1` with a fresh result label to use
the same prompt and dual scoring on annotated cases in the full LongMemEval
answer-use suite. The pilot's ten annotations cover a subset of the
preference family, and phrase checks provide a deterministic signal for
review alongside answer quality.

The frozen preference validation uses sixteen new synthetic cases. The
runner verifies hashes of the pilot annotations, the two scorers, and the
validation fixture before answering any question. Each answer gets both
scores across the no-memory and labelled-evidence arms. On disagreements,
two separate judge calls see only the question, prose preference reference,
and candidate answer. Input field order is reversed for the second reading.
An invalid, uncertain, or split verdict stays unresolved in the results.

```bash
source .benchmark-data/localai.env
BENCH_PREFERENCE_VALIDATION_LABEL=frozen-localai-v1 BENCH_LLM_MAX_TOKENS=450 \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_preference_validation.py -q
```

To compare prompt formats, run the frozen cases with one shared recall
snapshot per case:

```bash
source .benchmark-data/localai.env
BENCH_PREFERENCE_PROMPT_LABEL=prompt-arms-localai-v1 BENCH_LLM_MAX_TOKENS=450 \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_preference_prompt_arms.py -q
```

The current prompt uses Ontyra's rendered text. The block arm uses the same
rendered items in the same order, wrapped in JSON with explicit memory IDs.
The citation arm adds a request to cite the supporting blocks. All answers
use the frozen attribute scorer. Citation checks record whether a reference
resolves to a retrieved record or the labelled preference record.

The multi-record follow-up replays controlled evidence over eight of the frozen
questions. Each phase supplies three records, with two, one, or zero preference
records and an overlapping distractor. The three prompts see identical text,
IDs, and order within each phase. Use this explicitly controlled replay to
isolate answer use from candidate retrieval:

```bash
source .benchmark-data/localai.env
BENCH_PREFERENCE_MULTIRECORD_LABEL=multirecord-localai-v1 BENCH_LLM_MAX_TOKENS=450 \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_preference_multirecord.py -q
```

The rubric measures agreement with the full preference profile. A separate
blinded review sees only the delivered records and candidate replies. It assesses
use of available preferences, unsupported personal claims, useful general advice,
and support for each cited recommendation.

Use `BENCH_PREFERENCE_MULTIRECORD_REVIEW_PATH` to point at the completed
multi-record result and set `BENCH_PREFERENCE_MULTIRECORD_REVIEW_LABEL` to
run the attribution review. It reuses the saved answers and evidence, changes
candidate position, and explicitly checks whether the cited preference
belongs to the requester. The replay keeps the initial review for comparison.

The requester-rule comparison uses the same saved evidence packs and generates
fresh answers for both policies. The control is the original citation prompt.
The other arm adds an instruction to cite only relevant preferences of the
requester and to give general advice when records contain none. The attribution
review sees the evidence and both replies with policy labels withheld.

```bash
source .benchmark-data/localai.env
BENCH_REQUESTER_GATE_LABEL=requester-rule-localai-v1 BENCH_LLM_MAX_TOKENS=450 \
  BENCH_REQUESTER_GATE_SOURCE=.benchmark-data/preference-multirecord-multirecord-localai-v1.json \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_preference_requester_gate.py -q
```

The independent citation verifier holdout has eight new synthetic scenarios.
It tests direct and joint support, partial evidence, the wrong or
unidentified requester, an irrelevant or contradictory record, mixed valid
and invalid citations, and an unknown ID. The verifier receives only the
cited records, and reports each record's subject and contribution separately
from whether the records jointly cover the recommendation. The harness
rejects unresolved IDs and incomplete or malformed model verdicts.

```bash
source .benchmark-data/localai.env
BENCH_CITATION_VERIFIER_LABEL=citation-verifier-localai-v1 BENCH_LLM_MAX_TOKENS=256 \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_citation_verifier.py -q
```

The paired claim comparison uses eight fresh recommendations. LocalAI
decomposes each recommendation and reason before seeing any cited records.
The claim-based verifier then labels subject identity and checks individual
claims for each cited record. Local code accepts only when all records
belong to the requester, each contributes, the set covers every claim,
and no record contradicts a claim. The existing verifier sees the same
citations in the other arm. The holdout includes a mixed set of a full
supporting record and a contradictory record.

```bash
source .benchmark-data/localai.env
BENCH_CITATION_CLAIM_LABEL=claim-matrix-localai-v1 BENCH_LLM_MAX_TOKENS=384 \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_citation_claim_verifier.py -q
```

Set `BENCH_CITATION_CLAIM_REPLAY` to a completed comparison and use
a fresh label for a format-only retry. This reuses every whole-verifier
decision and every case with a valid claim extraction. For the remaining
cases it requests the same claims with a single-key JSON format and
reruns the claim checks on the original citations.

For the paired session-versus-passage retrieval experiment, set
`BENCH_PERMISSION_PASSAGE_LABEL` and `BENCH_MEMARENA_DIR`, then run
`uv run pytest tests/external_benchmark_test/test_permission_passages.py -q`.
Unset `BENCH_EXTERNAL_LIMIT` to run all 40 diagnostic cases. The passage arm
preserves source-level access decisions and scores delivery at session granularity.
Both arms carry session citations and share one token budget. Set
`BENCH_PERMISSION_PACK_TOKENS` to change the default 1,200 estimated tokens.
The benchmark removes optional overflow notices and drops any evidence that
would exceed the hard cap.

Set `BENCH_PERMISSION_PACKING_ABLATION=1` with a fresh label to replay one
ranked passage list per case. The arms keep the ranked prefix, cap each session
at two passages, and add a score floor of 85% of the highest ranked score to
that cap. Each arm uses the same hard budget. The checkpoint tracks individual
labelled passages with reference-fact overlap before and after packing.

Set `BENCH_PERMISSION_RANKING_ABLATION=1` with a fresh label to compare fusion,
BGE, Kev, and both with the same passage index and prefix packer. Use a fusion
profile with both providers configured and leave the packing ablation unset.

Set `BENCH_PERMISSION_CONTEXT_ABLATION=1` with a fresh label to compare raw
passage search keys with keys prefixed by session date and participants. Both
arms use fusion and the same packer. Only the disposable benchmark search
documents and vectors are updated. The delivered revisions remain original.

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
