# Benchmark refresh and follow-up experiments

**Follow-up.** The interrupted ranking trial described below was rerun after
[bounding embedding inputs](benchmark-context-results.md#reproduction-and-implementation).
[All 48 histories](benchmark-context-results.md#full-history-ranking-on-longmemeval-s)
completed without another embedding overflow. The fresh run retained the
default ranking weights.

The December 26 refresh repeats the synthetic and offline decision suites, the
500-case LongMemEval oracle-history answer comparison, the complete pinned
LongMemEval and MemArena retrieval fixtures, and all 144 MemArena permission
cases under the native grant lifecycle. The live decision and agent evaluation
suites use the saved LocalAI profile. The document consult run uses a disposable
loopback daemon seeded from the Espressif v1.2 datasheet and BYOKG-RAG paper.

The previous [optimisation result](benchmark-optimization-plan.md#final-checkpoint-and-promotion-decisions)
found that 112 of 155 gold-only answer wins lost labelled material at the
ranking cutoff. Full-history widening added zero labelled evidence. The
refresh checks whether that stage breakdown repeats before comparing settings
that change ordering. Each run has a separate label under `.benchmark-data`.

## Completed synthetic baseline

The synthetic and offline decision invocation finished with 79 tests passed
and seven opt-in tests skipped. Hash recall matched its frozen regression
baseline at 257/442 cases, including 79/130 holdout cases. The 93 missing
expected items split into 43 absent from the retrieved candidate set, 49
dropped later, and one unknown. Paraphrase scored 1/49, consistent with using
hash recall as a regression guard for this run. The real embedder and ranking
profiles are evaluated separately.

The two worker-training cases require a separate Torch environment and a
local Qwen3-Reranker model directory. This workspace has neither prerequisite.
The offline learning and policy-gate tests ran in the synthetic invocation.

The oracle-history hash retrieval profile also finished all 500 LongMemEval
cases. It retrieved 467/896 labelled turns (52.1%) with 39.3% precision and
64/500 strict case passes. Labelled-turn recall was 33.9% for multi-session
and 49.4% for temporal, versus 87.9% for direct user and 80.4% for direct
assistant questions. These are retrieval metrics from the hash reference.

## Completed MemArena grant comparison

The 144-case LocalAI grant benchmark reproduced the earlier delivery result.
Both policies had zero direct, search, pack, evidence or answer hits in 361
denied, ungranted or revoked states per arm. The test's trace checks passed.

| Authorized outcome | Current merge | Overflow skipping |
| --- | ---: | ---: |
| Any authorized material | 46/71 | 56/71 |
| Fact-bearing evidence | 11/71 | 29/71 |
| Answer fact overlap | 11/71 | 23/71 |
| Median rendered evidence tokens | 1,104 | 1,118 |
| Median recall time | 162 ms | 165 ms |

Every improvement was paired with zero losses on the corresponding metric.
Skipping gained 18 fact-bearing deliveries and 12 answer overlaps. The
delivery and answer utility remained below the 80% and 70% promotion gates.
The previous run recorded the same fact-delivery counts and one fewer merge
answer overlap, consistent with some generation variation under the same
delivery outcome.

## Interim LocalAI reference

After 110 of 500 cases, recall scored 29, gold evidence 75, and no memory
six. On the same IDs in the previous reference the scores were 27, 75,
and six. The refreshed trace placed 40 of 51 gold-only successes at the
ranking cutoff. This is a checkpoint from an ordered run and should only
be compared against the same IDs until the complete set finishes.

## Ranking experiment

The four-arm experiment varies lexical and Kev weights independently at 600 and
1,200 requested tokens. Increased lexical weight tests whether exact entities
and terms are being outranked by broader semantic matches. Reduced decision
weight tests whether the model's score is suppressing useful evidence that
fusion or BGE retained. Their joint arm measures whether the changes reinforce
each other or move the same cases. The selected settings are fixed for all
families before reading the holdout outputs.

Use complete labelled evidence as the primary retrieval outcome, paired answer
quality as the downstream outcome, and partial evidence, recall time, model
tokens and answer calls to explain the trade-offs. Inspect cases where evidence
coverage rises and answer quality falls. Promotion requires replicated gains
and lifecycle and authorization checks on a separate mixed owned/shared corpus.
An isolated LongMemEval improvement is insufficient.

The one-case full-history smoke run finished all eight arms. No arm delivered
any of the three labelled records. The native packer rendered 629 or 717
estimated tokens on the 600-token request, and all four 1,200-token prompts
matched their corresponding 600-token prompts. The experiment therefore reports
requested budgets, observed pack size, and over-budget counts separately.
The source citations place every fixture event in the knowledge section, whose
separate 600-token allowance was overriding both request budgets. The full
ranking trial pools that section into the request allowance for every arm
so the budgets actually reach the packer. Native first-item overflow still
applies. The synthetic comparison uses the standard section allowances.
The corrected smoke still delivered a single item in each arm. In the
default ranking the first two passages totalled 4,815 characters before
rendering, so the second item did not fit even at 1,200 estimated tokens.
The observed equality in that case is therefore explained by item size
after the budget correction.

The separate decision-model dialogue run shows a similar gap between proxy
metrics and task success. On the 16 turns that need history, querying the
union improved labelled recall to 87.5%, versus 56.3% for the two-message
query, while exact suite passes fell from 8/16 to 6/16. Applying the decision
gate to union at 0.85 improved standalone passes from 56/64 to 57/64, but
reduced history-dependent recall to 75% and still passed 6/16. The hand-labelled
oracle route passed 14/16 history-dependent turns. This motivates measuring
what a new query retrieves and displaces, alongside whether the gate selects
the intended branch.

An offline screen of the previous checkpoint reconstructed blended rankings
within the captured trace. It used answerable cases where both the reranker
and decision model returned scores. At rank five, lowering Kev's weight
changed complete labelled coverage from 53 to 56 of 72 update cases, 48 to 46
of 121 multi-session cases and 72 to 68 of 127 temporal cases. Reconstructing
BGE-only order gave 57, 45 and 67 respectively. At rank ten those three
counts were unchanged across the reconstructed arms. This is a fixed-pool
replay of rounded scores before native cutoff and packing. The mixed results
make a general Kev reduction a weak candidate and motivate the live paired
comparison, including the control families.

The cutoff trace also distinguishes very low ranks from a steep score drop.
Among cases whose first observed loss was the cutoff, all cutoff-lost labels
were already at rank five or better in 15/23 updates, 16/47 multi-session
questions and 9/32 temporal questions. Median rank of a lost label was four,
eight and 6.5, respectively. If the live trial reproduces this split, compare
margin calibration on updates with a separate candidate-coverage intervention
on the multi-session and temporal cases. Measure abstention and irrelevant
evidence alongside recovery. A rank floor that admits weak evidence can
change answers even when all candidates are eligible.

## What the previous oracle misses show

A deterministic sample of four non-abstention oracle misses from each of three
families was chosen by ascending SHA-256 of `adjudication-v1:<case-id>`. This
manual review used existing answers and references. It was performed with the
sampling filter visible and does not estimate the false-negative rate of the
scorer over the full corpus.

| Family | Clear answer matches missed by the scorer | Other outcomes |
| --- | --- | --- |
| Multi-session | One answer corrected its initial count and ended at five distinct kits | One wrong point total, one unresolved count, one competing primary and conditional count |
| Temporal | Three answers gave the requested person or a correct elapsed-day count | One named the expected relative while disputing the premise |
| Knowledge update | Three answers gave the correct item, count, or location | The fourth matched the expected direction, but the evidence described a proposed change rather than a completed change |

These examples justify auditing both deterministic passes and failures with a
score-blind reviewer. Preserve the frozen score. Record factual correctness,
whether the response commits to one answer, and support from the supplied
evidence separately. In particular, a mention of the reference inside a
contradictory answer should not earn an automatic pass. Claim-level diagnosis
can separate evidence coverage from answer attribution, an approach also used
by [RAGChecker](https://arxiv.org/abs/2408.08067). The upstream
[LongMemEval harness](https://github.com/xiaowu0162/longmemeval) uses
family-specific semantic grading, so Ontyra's deterministic scores should be
compared only with results under the same protocol.

Two of the sampled disputes concern the evidence itself. The two labelled
dinner-party turns establish two dated parties, while the reference requires
three. A temporal question asks about jewelry, while the matching dated turn
describes a chandelier. A reviewer should be able to flag missing evidence or
a premise conflict even when the response matches a reference token.

## Research implications

- **Multiple evidence needs.** A single relevance score can rank several records
  about one side of a question above every record about the other. Evaluate
  bounded query decomposition with the same eligible pool and pack budgets.
  Compare complete evidence and additional calls against an equal-cost
  repeated retrieval control. IRCoT motivates retrieving against intermediate
  needs; for Ontyra, query planning can stay with the caller while recall
  receives explicit query facets. [IRCoT](https://aclanthology.org/2023.acl-long.557/)
- **Temporal scope.** Separate explicit date ranges from relative phrases and
  comparisons that require both endpoints. Test soft date-aware scoring before
  filtering, because a hard window can erase the earlier event needed to answer
  the comparison. Keep record timestamps distinct from dates mentioned within
  records. [LongMemEval indexing and retrieval experiments](https://arxiv.org/abs/2410.10813)
- **Sparse evidence chains.** If the paired ranking run still loses records
  outside captured candidates, test one bounded expansion over existing
  provenance or typed links with per-record eligibility. HippoRAG 2 gives a
  useful retrieval comparator; its graph ranking gain does not establish that
  Ontyra needs a new graph store or broad neighbour expansion.
  [HippoRAG 2](https://arxiv.org/abs/2502.14802)
  · [BYOKG-RAG](https://aclanthology.org/2025.emnlp-main.1417/)
- **Broader holdout.** Use text-only LongMemEval-V2 trajectories for procedural
  and tool-use experience, alongside MemArena for shared permissions and
  Ontyra's synthetic lifecycle cases. Report each dataset separately. V2
  evaluates compact context for downstream answers and distinguishes reader
  quality from query latency. [LongMemEval-V2](https://github.com/xiaowu0162/LongMemEval-V2)
  · [MemArena](https://arxiv.org/abs/2608.02613)

The Zotero desktop API was enabled but refused the local connection, so the
sources here were verified via public primary sources.

## Follow-up runs

The baseline gates the oracle review, ranking trial, and four-arm BGE/Kev
component replay. The ranking profiles then run against the separate 442-case
synthetic corpus, including its fixed 130-case holdout. The public and synthetic
experiments report results in separate files. The two alternate LocalAI
reviewers failed their smoke runs during model loading, so the queued review
uses the known-working reader model in a separate score-blind call. Agreement
with that judge is a diagnostic and needs manual adjudication where it matters.

## Final assessment

The 500-case LocalAI reference reproduced the prior aggregate within two
answers per arm. Current recall scored 210/500, gold evidence 352/500, and
no memory 38/500, versus 211, 354, and 39 in the matched reference. Recall
gained 11 cases and lost 12. Median recall took 1.03 seconds and generation
took 3.07 seconds with 829 input tokens. The prior generation median was
2.37 seconds. The run does not isolate the cause of that timing difference.

| Family | Current recall | Gold evidence | No memory |
| --- | ---: | ---: | ---: |
| Direct user | 56/70 | 60/70 | 6/70 |
| Direct assistant | 31/56 | 39/56 | 4/56 |
| Preference | 20/30 | 18/30 | 4/30 |
| Knowledge update | 35/78 | 65/78 | 6/78 |
| Multi-session | 42/133 | 103/133 | 12/133 |
| Temporal | 26/133 | 67/133 | 6/133 |

Gold alone won 160 paired cases and lost 18. Ranking cutoff accounted for
115 gold-only wins, including 49 multi-session and 32 temporal cases.
Fifteen lost evidence later, five had missing labels outside the captured
pool, 21 had all labels delivered, and four lacked labels. The frozen
oracle score was 70.4%, below the 75% prerequisite. The score-blind audit
accepted 23/30 sampled deterministic misses and found two ambiguous
responses among 30 sampled passes. Because the audit is stratified by
family and score and uses the same model as the reader, it cannot replace
the aggregate score. Independently adjudicate scorer disagreements before
treating the oracle score as a reader ceiling.

The full-history ranking trial stopped after 12/48 cases when a 5,088-token
embedding request exceeded LocalAI's 4,096-token context during fixture
population. The [follow-up research](benchmark-evidence-research.md) describes
how to distinguish batch overflow from an oversized input. At 600 requested tokens
lexical weighting gained two answers with no losses but delivered no
additional complete labelled sets. At 1,200 it tied the default. On the
complete 130-case synthetic holdout, default scored 101, lexical 100,
lighter Kev 99, and combined 97. Keep the default weights. Repair embedding
input handling before repeating the public holdout. Preserve the partial run
and use a fresh label if the indexed representation changes.

The 160-case component comparison delivered 62/215 labelled items with
fusion, 86 with BGE, 83 with Kev and 93 with both. Mean recall time was
0.21, 1.07, 0.53 and 1.40 seconds, respectively. Exact scores fell from
23 with fusion to 19 with both. The older permission diagnostic labels
forbidden evidence in ordinary retrieval. Its forbidden hits and the hash
retrieval fixture's 0/73 withheld cases are separate from the authenticated
grant checks, which recorded zero protected hits in 361 states per arm.
Use the authenticated fixture to evaluate policy enforcement.

Document consult hit 56/66 at eight entries. The hand-written query-parts
arm covered 12/13 applicable questions. Agent consult retrieved the needed
material for 58/66, correctly abstained on 36/37 absent-fact cases, and
averaged two calls per question. Test bounded query facets on matched
multi-session and temporal cases at equal retrieval and token budgets.
Measure complete evidence and displaced material before running the reader.

The live decision and agent invocation finished with 58 passes, four
failures, and three skips. Kev judging timed out. The tool-selection fixture
lacks a case for `get_shared`, and both presentation fixtures failed to
retrieve the expected confidential-minutes record. Investigate those fixture
and provider failures separately from ranking promotion.
