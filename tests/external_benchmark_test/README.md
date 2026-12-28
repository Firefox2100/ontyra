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

For the fresh shared-ranking comparison, set
`BENCH_GRANT_PACKING_ABLATION=1 BENCH_GRANT_PROXIMITY=1` with
`BENCH_GRANT_EXCERPT_WORDS=180`. The tie-break only sees matches returned
after the native grant check. To screen shorter excerpts using the same
cases and the current merge, use `BENCH_GRANT_FIT_SCREEN=1` and
`BENCH_GRANT_EXCERPT_WORDS=90` with a new label. Both modes use the
default packing settings and the same 1,200-token rendered evidence limit.
Use `BENCH_GRANT_ANSWERS=1` to include the answer-use and denied-disclosure
measurements.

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

Set `BENCH_LONGMEMEVAL_COMPLETE_PREFERENCES=1` to load the twenty
additional reference-derived rubrics without changing the frozen pilot.
`BENCH_LONGMEMEVAL_FAMILY=single-session-preference` limits a run to that
family. Report the pilot and extension separately and retain prose scores
on the same generated answers for review.

The qualifier holdout compares the whole verifier, the claim matrix, and the
same matrix with an independent coverage review. The coverage review sees the
recommendation, reason, and claims. It sees no cited records. The seeded
diagnostic pairs a fixture-authored claim list with that list missing the
material qualifier, so it can test the review independently of extraction.

```bash
source .benchmark-data/localai.env
BENCH_CITATION_COVERAGE_LABEL=qualifier-holdout-localai-v1 \
  BENCH_CITATION_COVERAGE_SEEDED_LABEL=qualifier-seeded-localai-v1 \
  BENCH_LLM_MAX_TOKENS=384 BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_citation_claim_coverage.py -q
```

The paraphrase comparison tests the original coverage prompt against a
prompt that asks for an exact quote for each missing qualification. Both
see the same supplied claim lists. The benchmark checks whether each quote
occurs in the recommendation or reason.

```bash
source .benchmark-data/localai.env
BENCH_CITATION_SPAN_LABEL=qualifier-spans-localai-v1 BENCH_LLM_MAX_TOKENS=384 \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_citation_qualifier_spans.py -q
```

The end-to-end citation comparison generates a citation list from a
fixture-authored candidate pool and extracts claims independently from the
fixed recommendation. It reuses the generated citations in four paired
evidence variants: complete, withheld qualifier, wrong subject, and
contradiction. The whole verifier and claim matrix see the same cited records.
The exact-quote arm adds an audit of the generated claims before applying
the same matrix verdict. Raw reviews and LocalAI usage are checkpointed per
scenario.

```bash
source .benchmark-data/localai.env
BENCH_CITATION_END_TO_END_LABEL=fresh-localai-v1 BENCH_LLM_MAX_TOKENS=384 \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_citation_end_to_end.py -q
```

The natural-omission comparison generates recommendations from fresh preference
briefs, then generates claims from those recommendations. A reviewer reads the
answer and claim list before either audit runs. The review file records the
generation checkpoint SHA-256 and maps each scenario ID to a list of objects
with a verbatim `quote` and an `omission` description. An empty list records a
complete extraction, and `null` records a generation or extraction failure.
Both audits receive the unchanged generated answer and claims, with the
reviewer's labels available only to the evaluator.

```bash
source .benchmark-data/localai.env
BENCH_NATURAL_OMISSION_GENERATE=natural-localai-v1 BENCH_LLM_MAX_TOKENS=512 \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_citation_natural_omissions.py -q -k generate

BENCH_NATURAL_OMISSION_AUDIT=natural-localai-v1 \
  BENCH_NATURAL_OMISSION_SOURCE=.benchmark-data/citation-natural-generation-natural-localai-v1.json \
  BENCH_NATURAL_OMISSION_GOLD=.benchmark-data/citation-natural-gold-natural-localai-v1.json \
  BENCH_LLM_MAX_TOKENS=384 BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_citation_natural_omissions.py -q -k audit
```

Set `BENCH_NATURAL_COMPOUND=1` with a fresh generation label to use the
compound-constraint cohort. An optional format recovery stage reruns failed
claim extractions with the recommendation preserved and an explicit reminder
of the eight-item schema limit. Complete extractions are retained verbatim.
Label the recovery artifact before auditing it.

```bash
BENCH_NATURAL_OMISSION_RECOVER=compound-localai-v1 \
  BENCH_NATURAL_OMISSION_SOURCE=.benchmark-data/citation-natural-generation-compound-localai-v1.json \
  BENCH_LLM_MAX_TOKENS=512 BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_citation_natural_omissions.py -q -k recover
```

The source-first audit replays the frozen natural-omission cases. One call
extracts and quotes requirements from the recommendation and reason without
seeing the generated claims. A separate call marks each requirement as
preserved, missing, or weakened. It returns the claim indices it used. The
checkpoint retains both stages, allowing a reviewer to distinguish a missed
requirement from a wrong coverage judgment.

```bash
source .benchmark-data/localai.env
BENCH_CITATION_REQUIREMENT_LABEL=natural-localai-v1 \
  BENCH_NATURAL_OMISSION_SOURCE=.benchmark-data/citation-natural-generation-natural-localai-v1.json \
  BENCH_NATURAL_OMISSION_GOLD=.benchmark-data/citation-natural-gold-natural-localai-v1.json \
  BENCH_LLM_MAX_TOKENS=768 BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_citation_requirement_coverage.py -q
```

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

The temporal oracle calibration compares the same gold messages as plain text,
with record dates, and with both record and question dates. Set
`BENCH_TEMPORAL_ORACLE_VALIDATE=1` with a fresh label to use a disjoint slice
and compare plain, dated, and dated with a separate structured answer field.

```bash
source .benchmark-data/localai.env
BENCH_TEMPORAL_ORACLE_LABEL=calibration-localai-v1 BENCH_LLM_MAX_TOKENS=512 \
  BENCH_LONGMEMEVAL_PATH=.benchmark-data/longmemeval_oracle.json \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_longmemeval_temporal_oracle.py -q
```

The cutoff screen reuses one eligible, native fusion candidate list per
question. At 600 and 1,200 tokens it compares the default with admitting up
to two candidates just below the cutoff, with and without a new-session
requirement. The session IDs come from the evaluation adapter. The benchmark
does not change the daemon's cutoff. Identical generated prompts within a
paired case reuse the model answer.

```bash
source .benchmark-data/localai.env
BENCH_CUTOFF_LABEL=screen-localai-v1 BENCH_LLM_MAX_TOKENS=512 \
  BENCH_LONGMEMEVAL_PATH=.benchmark-data/longmemeval_oracle.json \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_longmemeval_cutoff.py -q
```

For the disjoint cutoff validation, set `BENCH_CUTOFF_VALIDATE=1` with a
fresh label and use the full LongMemEval-S history file. The adapter supplies
explicit session citations and contextual recall scope in this arm. `BENCH_BATCH_SEED=1` defers live
document embedding during fixture population, then uses the native backfill
path and checks that indexing is complete before the first recall. It applies
only to benchmark setup.

Set `BENCH_LONGMEMEVAL_DATED_ORACLE=1` with a fresh answer-use label to
include recorded dates on gold temporal and update messages. Their recorded
question date is passed to all three answer arms.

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

## Full-history ranking comparison

Run the native ranking comparison after the baseline using the cleaned
LongMemEval-S histories. It compares the current profile, higher lexical weight
(0.40), lower Kev decision weight (0.25), and both changes. Each case seeds one
database and keeps the candidate lanes, BGE, permissions, reader prompt and
requested pack budgets fixed. The cited events share the request budget
instead of the separate knowledge allowance, so 600 and 1,200 apply to the
evidence lane under test. Native overflow is recorded as rendered.
An identical rendered prompt within a case reuses
its answer. Profile settings and case manifests are recorded in the checkpoint.

```bash
source .benchmark-data/localai.env
BENCH_RANKING_LABEL=ranking-factorial-v1 BENCH_BATCH_SEED=1 BENCH_LLM_MAX_TOKENS=512 \
  BENCH_LONGMEMEVAL_PATH=.benchmark-data/longmemeval_s_cleaned.json \
  BENCH_RESULTS_DIR=.benchmark-data \
  uv run pytest tests/external_benchmark_test/test_longmemeval_ranking.py -q
uv run python tests/external_benchmark_test/optimisation_report.py \
  .benchmark-data/longmemeval-ranking-ranking-factorial-v1.json
```

The 48 cases are distributed equally across a screening split and a holdout
split. Multi-session and temporal questions make up two-thirds of each split.
Knowledge-update and direct questions provide controls. Cases used for the
earlier cutoff screen or validation are excluded. These questions belong to
the public baseline corpus, so holdout here refers to selection for this
ranking experiment. Set `BENCH_RANKING_LIMIT=1` with a separate label for smoke
testing. Compare paired answer and complete-evidence wins and losses at each
budget and on each split. All ranks are produced by native recall with the
requested settings. The comparison does not exercise shared grants.

### Embedding context and paired evidence selection

Set `max_context_tokens` on each JSON profile, or `BENCH_EMBED_MAX_CONTEXT_TOKENS` on the
single-model shortcut. The default is 4096. Use a fresh label when switching embedding
policies. The ranking checkpoint records the window policy and context. Batch seeding
backfills 16 documents at a time and checks for missing vectors before recall.

For the independent structured comparison, load the same LocalAI environment and run

```bash
BENCH_SETS_LABEL=structured-v1 BENCH_RESULTS_DIR=.benchmark-data BENCH_BATCH_SEED=1 \
  BENCH_LLM_MAX_TOKENS=128 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_evidence_sets.py -qs
```

The first domain is for development. Five held-out domains share the same record schema.
Each question freezes one native fusion result. A and B retain its cut, C and D add
0.10 to the relative margin. B and D first select up to two compatible records using
the requested fields and subject. All four use the same ordered fill that skips items
which do not fit. Native includes production rendering and serves as a separate reference.
The fixtures have one source per record and no shared grants. Run the separate mixed
grant lifecycle suite for access and revocation. Identical prompts reuse one response
within each case. Selection time excludes the shared ranking and replay preparation.

For the longer records set `BENCH_SETS_STRESS=1` with a new label. E filters D's
pool to the caller's exact subject, current status and requested fields before filling.
Use `BENCH_SETS_PROBE=1` with another label for the diagnostic replay of the stress
fixtures. F filters positive top-eight candidates, G filters all positive candidates,
and H and I repeat G and E with exact duplicate removal. These modes assume synthetic
records of a known shape, no source tiers, and a static owner. They are unsuitable for
providing access to shared data. All modes disable the separate knowledge allowance and
check that the candidate pool was not packed down before selection. The cap is the
Ontyra rendered token estimate. Reader input tokens are reported separately.

### Exact fact lookup

With the live profile loaded, compare native recall, exact subject and predicate
lookup, and exact lookup with excerpts. The 30 questions span six domains. Variants
cover short and long records, supersession, missing values and ambiguous lines.
All arms share the request budget and reuse identical prompts within one case.

```bash
BENCH_FACT_LABEL=fields-v1 BENCH_BATCH_SEED=1 BENCH_LLM_MAX_TOKENS=128 \
  BENCH_RESULTS_DIR=.benchmark-data PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_fact_lookup.py -qs
```

Each returned value needs the matching record in the pack. Missing fields require
an explicit JSON null. Whole-answer credit also requires exactly the requested keys.

### Question-only fact retrieval

Load the LocalAI environment, then run

```bash
BENCH_QUESTION_LABEL=language-v1 BENCH_BATCH_SEED=1 BENCH_LLM_MAX_TOKENS=128 \
  BENCH_RESULTS_DIR=.benchmark-data PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_question_facts.py -qs
```

Six fresh domains each use seven questions covering labels, registered aliases,
repeated predicate mentions, competing values, supersession, ambiguous subjects and
missing fields. The same user question goes to native recall and both inference
modes. Each case checkpoints six rows. Expected values and supporting record keys
are used only by the evaluator. Non-null fields require delivered evidence.
Inspect answer format errors separately from candidate delivery. The checkpoint
contains synthetic text and per-arm costs. Identical prompts reuse one response.

For the generation-length control set `BENCH_QUESTION_EXCERPTS=1` and
`BENCH_LLM_MAX_TOKENS=512` with a fresh label. The harness now checks the
generation cap in checkpoint metadata. Use a new label to rerun the original
128-token protocol too, since the first completed run predates that metadata.

### Fact clarification and conflicts

After loading the LocalAI benchmark environment, use a fresh label for a new run.
Reuse it to resume after the last complete case.

```bash
BENCH_CLARIFY_LABEL=agent-v1 BENCH_BATCH_SEED=1 BENCH_LLM_MAX_TOKENS=128 \
BENCH_RESULTS_DIR=.benchmark-data PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
uv run --no-sync pytest -p pytest_asyncio.plugin \
  tests/external_benchmark_test/test_fact_clarification.py -qs
```

Six synthetic domains each have eight questions. Compare rendered text,
structured handling and an optional single model-assisted field retry at
600 and 1,200 tokens. Each arm starts with the same retrieval per budget.
The structured client handles clarification without generation and clears
disputed slots itself. The retry may select two distinct allowed names in
question order for an exact lookup. Identical prompts share a response within
each case. Requests, seconds and tokens include reused calls for comparison.
Use `uncached` to count actual calls. The strict score requires the expected
action, exact values or nulls and delivery of supporting records.

Run `uv run python tests/external_benchmark_test/clarification_report.py .benchmark-data/fact-clarify-agent-v1.json`
to compare action selection and supported slots separately. The latter diagnostic
allows prose around a single correct code in each supported slot and requires
literal null for unresolved slots. It does not judge the prose.

### Field-level answers

With the LocalAI environment loaded, run the following from the repository root.

```bash
BENCH_FIELDS_LABEL=guard-v1 BENCH_BATCH_SEED=1 BENCH_LLM_MAX_TOKENS=128 \
BENCH_RESULTS_DIR=.benchmark-data PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_fact_fields.py -qs
uv run --no-sync python tests/external_benchmark_test/field_report.py .benchmark-data/fact-fields-guard-v1.json
```

Use a new label when changing service behaviour. Each case pairs an ordered
answer prompt, a field-keyed exact-copy prompt and a lookup of the indexed
records. Client logic masks unsupported fields for all arms. The third arm
measures data availability without generating prose. Scripted follow-ups
submit a standalone clarified question in preview mode. A partial paraphrase
requires both fields to pass. Exact scoring compares the resulting field map,
service action and delivered support. The retained-value diagnostic allows
surrounding prose in the correct field and excludes cross-field mixing.
It does not judge caveats or the quality of generated explanations.

### Partial questions and subject boundaries

Load the LocalAI profile and run the following with a fresh label. Reuse the
label to resume the same protocol.

```bash
BENCH_PARTIAL_LABEL=holdout-v2 BENCH_BATCH_SEED=1 BENCH_LLM_MAX_TOKENS=128 \
BENCH_RESULTS_DIR=.benchmark-data PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_partial_fields.py -qs
uv run --no-sync python tests/external_benchmark_test/partial_report.py .benchmark-data/partial-fields-holdout-v2.json
```

Ten synthetic domains each have ten questions. Six repeat the initial screening
domains. Four were added after the name changes. The three arms share the same
600-token preview. The selector sees a single unmatched phrase and the visible
remaining names. A separate call checks whether its candidate uniquely fits.
The selection arm retrieves the proposed field, and the confirmation arm shares
that result only on acceptance. Neither model call sees the values. The report
scores final evidence keys, including clarification on unknown subjects, absent
fields and ambiguous properties. It counts a wrong extra record as unsupported.
Only the final evidence sets and requested clarifications are scored. Use
`selection` and `confirmation` to distinguish abstentions from malformed replies.

### CANARD conversational context

This routing diagnostic uses the [University of Maryland CANARD release](https://doi.org/10.13016/zcop-ns5d)
by Elgohary, Peskov and Boyd-Graber (2019), built on QuAC. See the
[project description and CC BY-SA 4.0 licence](https://qanta-org.github.io/research/projects/canard.html).
Use the [reproduction guide](../../docs/docs/guides/canard.md) to configure one
LocalAI profile. Keep the archive and result files local. Run from the repository root.

```bash
uv run --no-sync python scripts/canard.py fetch
uv run --no-sync python scripts/canard.py validate
# With BENCH_LIVE=1 and the same model settings for both runs
uv run --no-sync python scripts/canard.py run v1
uv run --no-sync python scripts/canard.py report v1
# After changing the implementation
uv run --no-sync python scripts/canard.py run candidate
uv run --no-sync python scripts/canard.py compare v1 candidate --fail-on-regression
```

The loader checks the archive digest before reading the test split. Reuse a
label to resume a run, changing it whenever the case definitions, prompts
or model configuration change. The test stores each source answer span as a
fact in an isolated database, checking the next turn's dialogue ID and prefix.
Offsets, subject and predicate labels and context-sufficiency judgements are
local annotations. The task is record selection, not factual verification.
Joint relationships have one combined subject. The model receives separate
catalogues of names and fields, without target mappings, IDs or source values.

- `native` sends the unmodified question to inferred fact recall.
- `empty`, `last`, `turns` and `full` present the original question with no
  history, the preceding exchange, all prior exchanges, or all exchanges
  plus the article and section headings, respectively.
- `_checked` adds a separate same-model call on proposed lookups. It sees the
  dialogue, question and proposed labels. The paired arm shares the original
  preview and drops rejected results. The stored costs for checked rows are
  incremental. The report adds the original cost.
- `rewrite` gives the selector the dataset's standalone question instead of
  dialogue. `exact` bypasses selection with the annotated subject and predicate.
  All lookups use the same 600-token preview budget.

A correct route delivers only the annotated record, or explicitly requests
clarification when the identity is unsupported. A guess does not pass just
because it hits the right record. Missing or malformed model output also
fails. The last-exchange and turns-only judgements require a name or distinctive
fragment in context. Partial names are subjective, particularly for relationships.
Each question occurs in several arms. Some questions share a dialogue, so
do not count rows as independent samples.

The optional diagnostic below replays invalid person-subset selections from
the `last` and `turns` arms of the two v1 checkpoints. It uses the same prompts
and estimates the earlier output length by subtracting the repeated prompt's
reported input tokens from original total usage. It does not alter the main
scores. The calculation assumes stable prompt token counts.

```bash
export BENCH_CANARD_PATH=.benchmark-data/CANARD_Release.zip BENCH_RESULTS_DIR=.benchmark-data
BENCH_CANARD_REPLAY=people-384 BENCH_LLM_MAX_TOKENS=384 uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_canard_context.py -k replay -qs
uv run --no-sync python tests/external_benchmark_test/canard_report.py .benchmark-data/canard-replay-people-384.json
```

### CANARD subject tracking

Use the same validated archive and live model settings as above. The
[tracking runbook](../../docs/docs/guides/canard.md#check-subject-tracking)
covers labels and resume. Keep these results separate from the 30-case run.

```bash
export BENCH_BATCH_SEED=1 BENCH_TRACKING_LABEL=tracking-baseline
export BENCH_CANARD_PATH=.benchmark-data/CANARD_Release.zip BENCH_RESULTS_DIR=.benchmark-data
export BENCH_LLM_MAX_TOKENS=128 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_canard_tracking.py -qs
```

### CANARD whole dialogues

[Replay and report](../../docs/docs/guides/canard.md#replay-complete-dialogues)
with `BENCH_DIALOGUE_LABEL`. Use `BENCH_DIALOGUE_NATIVE_ONLY=1` and a separate
label for just the service arms. This diagnostic scores subject selection
over complete sequences, including turns that warrant clarification. No
answer generation or value retrieval is scored.

Set `BENCH_DIALOGUE_ROLES=1` with a fresh label for the independent
[role and clarification comparison](../../docs/docs/guides/canard.md#compare-subject-roles-and-clarification).
The `roles` arm replaces `full` and receives the same context as `last`.
Unset the flag before running the original 80-turn set.

### Clarification and recovery

Use the [live profile and model settings](../../docs/docs/guides/canard.md#establish-a-local-baseline).
The two synthetic runs require no downloaded dataset. Resume by reusing the
label. Use new labels after changes. The first run compares four policies on
30 cases. The second adds three paired alternatives on 20 fresh cases.

```bash
export BENCH_BATCH_SEED=1 BENCH_RESULTS_DIR=.benchmark-data
export BENCH_LLM_MAX_TOKENS=128 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
unset BENCH_RECOVERY_HOLDOUT
export BENCH_RECOVERY_LABEL=baseline
uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_clarification_recovery.py -qs
uv run --no-sync python tests/external_benchmark_test/recovery_report.py .benchmark-data/clarification-recovery-baseline.json

export BENCH_RECOVERY_HOLDOUT=1 BENCH_RECOVERY_LABEL=reply-baseline
uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_clarification_recovery.py -qs
uv run --no-sync python tests/external_benchmark_test/recovery_report.py .benchmark-data/clarification-recovery-reply-baseline.json
unset BENCH_RECOVERY_HOLDOUT
```

Each case shares selector outputs across policies. The report attributes
calls, tokens and wall time only to the steps each policy would take.
Physical chat calls are two per initial case and three per holdout case.
Lookup runs for every selected subject against the embedded service.
The subject catalogue and intended field are supplied. A correct ID guessed
before necessary clarification is counted as lucky and fails. Unresolved
cases require abstention. Invalid model output fails even when nothing was
delivered. See [interpretation](../../docs/benchmark-context-results.md#clarification-and-recovery).
