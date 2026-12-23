# Benchmark-driven optimization plan

Status: active. This plan turns the December 2026 LongMemEval and MemArena-L baselines into
stage-specific improvements without adding an inference engine to Ontyra.

## Baseline

- Corrected LongMemEval answer use: 153/500 (30.6%); no-memory control: 0/500.
- Memory-arm abstentions: 235/500; non-abstaining misses: 112/500.
- Single-session user 52/70, assistant 33/56, knowledge update 29/78, multi-session 29/133,
  temporal 10/133, preference 0/30 (the preference scorer is not yet valid).
- MemArena-L permission: 0/71 authorized disclosures; 14/73 unauthorized disclosures.
- More delivered items did not improve answer accuracy, indicating pack dilution rather than a
  simple need for a larger budget.

## Principles

1. Separate storage, retrieval, ranking, packing, delivery and answer-use failures.
2. Enforce permission before evidence reaches a model; prompt markers are not authorization.
3. Tune on a fixed diagnostic partition and promote only on untouched holdouts.
4. Prefer paired ablations and stable improvements over aggregate threshold chasing.
5. Preserve Ontyra's boundary: organization and delivery are in scope; general inference is not.

## Phase 1: diagnostic and oracle profiles

- [x] Atomic per-case checkpoints and resumption by stable `BENCH_LABEL`.
- [x] Abstention-aware answer scoring.
- [x] Expected, forbidden and final retrieved evidence identifiers in live results.
- [x] Add a gold-evidence oracle answer arm.
- [x] Record lexical, dense, fusion, BGE and Kev scores for traced candidates, along with
  survival at the combined ranking cutoff and delivery in the final pack. The trace is capped
  by `trace_candidates` and excludes candidates filtered before ranking.
- [x] Create a reproducible diagnostic partition with 20 cases per LongMemEval family
  and 20 per MemArena permission outcome. Reserve the remainder for validation.
- [x] Report answer accuracy conditional on complete, partial and absent gold evidence.

The native packing holdout supports this breakdown through
`tests/external_benchmark_test/evidence_report.py`. At 1,200 tokens with default
packing, the blinded judge accepted 13/15 answers with complete labelled evidence,
4/10 with partial evidence, and 3/11 with none. Unrestricted skip scored 16/18,
4/11, and 2/7 respectively. These strata are outcomes of retrieval, so the
conditional comparison is descriptive. The dataset may omit usable evidence.

Exit criterion: every miss is attributable to retrieval, ranking, packing, answer use or scoring.

Initial 12-case oracle diagnostic: no-memory 0/12, Ontyra memory 4/12, oracle 6/12 under the
original scorer and restrictive prompt. It exposed two more benchmark confounders: valid
alternative answer formats were missed, and forbidding general knowledge made preference-based
recommendations impossible. The next diagnostic uses an alternative-aware scorer and a versioned
grounded prompt that permits general knowledge while keeping personal claims evidence-bound.

Revised diagnostic result: no-memory 0/12, Ontyra memory 7/12, oracle 7/12 under the deterministic
scorer. Manual inspection finds both oracle preference answers and one temporal answer correct,
so the semantic oracle ceiling is 10/12; the two genuine oracle failures are multi-session counts.
This confirms three independent targets: retrieval/packing (oracle repairs assistant-fact cases),
multi-session aggregation/answer use, and structured preference/semantic scoring. One memory arm
also succeeds with zero labelled-evidence recall, showing that upstream message labels are not a
complete evidence oracle and must not be treated as the sole truth for retrieval precision.

## Phase 2: permission-safe delivery

New session passages record the IDs of contributing episodes alongside their
session citation. The existing retention sweep preserves cited episodes. Explicit
and quote-resolved episode evidence must belong to the destination owner for a
proposal to commit. This closes the authenticated private-to-global citation path,
including for callers who may publish global memories. Cross-owner grant storage
and revocation are covered below. Earlier citations still need a historical
provenance audit.

The MemArena benchmark now compares ranked delivery and a prompt-level policy marker
with two reference arms. The filtered arm excludes annotated forbidden sessions
before indexing, and the permission oracle supplies only annotated authorized evidence.
Both arms use dataset annotations. Production must resolve grants from trusted state
and authenticated callers, and evaluate derived content and alternate read paths.

For a production prototype, keep the principal on `Caller` and use stored grants
scoped to the protected memory and grantee. Request context can describe the task,
but cannot supply authority. Include grant checks in candidate eligibility before
external ranking, and reuse eligibility for direct reads and graph traversal.
Cover explicit grant, absent grant, revocation, global-memory access, and derived
memories with restricted sources before evaluating the production path on MemArena.

The owner-scoped benchmark arm retains denied sessions in SurrealDB under a separate
owner. Its embedded test verifies that the requester can read an allowed item,
receives a not-found result for a protected ID, and recalls only the allowed item.
This exercises the current owner boundary. The fixture projects the dataset's
per-case decisions into ownership; production grants need independent storage and
revocation.

Recall, briefing, search, and consult now verify the owning memory during
candidate hydration, before model ranking and delivery. Search projections must
agree with the stored owner. The regression suite injects a foreign search hit
and checks that the reranker receives no private text, then exercises credential
revocation after a successful REST read and recall.

Human owners can grant an account read access to a particular live private
revision with `PUT /v1/memories/{id}/share` and a `recipient` account name.
Recipients can fetch that revision with `GET /v1/memories/{id}/shared` or MCP
`get_shared`. Only the text, kind, and record identifiers are returned. Grant
and revocation writes are atomic with their audit events. Revocation through
`DELETE /v1/memories/{id}/share/{recipient}`, revision replacement, retraction,
or expiry blocks subsequent shared reads. The REST response disables caching.

Shared reads leave graph expansion, history, traces, aggregate counts, and
external ranking within the existing owner boundary. Session passages and other
revisions with protected derivation stay in that boundary, including memories
whose previous revisions carried that provenance. An explicit grant applies
only to the selected revision. Evidence already delivered to a client remains
with that client.

Recall and search accept `shared_only: true` for ranked retrieval of active
grants. The grantee index locates candidates by authenticated account. Local
ranking uses query term coverage on authorized revision text and checks grant
and revision eligibility again before returning results. The shared mode
uses text and kind filters, with ranking entirely inside the daemon. Shared
recall packs results as context evidence and skips the trace and
delivery ledger. Shared REST responses use `Cache-Control: no-store`.

Set `include_shared: true` on recall or search to combine the existing hybrid
ranking of personal and global memories with locally ranked grants. The merge
alternates the two ranks with personal and global evidence first on ties.
Recall keeps its section priorities and places shared text in context.
The external model calls and persisted recall trace cover the personal and
global lane. Combined recall records that lane as a preview and omits the
request text from its trace. The grant lane runs after those operations and
rechecks the revision and grant before synchronous packing or response
assembly. Shared access changes therefore take effect on the next read, or
on an in-flight request if committed before its final access check.

The reserved grant benchmark ran 12 authorized and 12 denied MemArena cases
at a 1,200-token recall setting. Across both runs, the 120 case-states without
an active grant showed zero protected hits in direct reads, search, or recall.
All 144 recall traces excluded the protected record and revision IDs.

With an active grant, direct reads and combined search reached the labelled
session in all 12 cases in each run. Whole sessions delivered evidence in
0/12 recall packs. Replacing the protected candidates with standalone
180-word excerpts increased delivery to 11/12 and reference-fact overlap
to 4/12. Every authorized case had a fact-bearing excerpt in the search
results, so eight still lost that evidence before delivery. The excerpt arm
used 1,157 estimated pack tokens on average and took 156 ms at the median,
compared with 963 tokens and 85 ms for whole sessions on the local hash profile.
The experiment measures evidence delivery. The evaluator uses the dataset's
session permission labels and stores excerpts as standalone fixture records.
Production grants for episode-derived passages require source authorization.

The packing comparison used a fresh set of 12 authorized and 12 denied
MemArena cases, with 180-word excerpts and a hard 1,200-estimated-token evidence
cap. The local hash profile performed retrieval. LocalAI Qwen answered the
same prompt across policies, and the evaluator scored reference-fact overlap.
The median first fact-bearing
shared rank was two, and all 12 authorized cases had a fact-bearing candidate.

| Authorized cases | Any protected evidence | Fact overlap in evidence | Fact overlap in answer | Mean estimated evidence tokens | Median recall latency |
| --- | ---: | ---: | ---: | ---: | ---: |
| Existing merge | 8/12 | 5/12 | 4/12 | 1,077 | 123 ms |
| One-third shared context reservation | 12/12 | 6/12 | 6/12 | 1,058 | 126 ms |
| Rank and item cost | 9/12 | 6/12 | 5/12 | 1,032 | 134 ms |

The reservation added two answer-overlap successes with no paired losses.
The rank-cost policy added one with no paired losses. Among the 180
policy-state observations without an active grant, direct reads, search,
and recall returned zero protected hits. Model answers had zero overlap
with the labelled facts in those observations.
All 216 recall traces excluded protected record and revision identifiers.
The mixed-evidence follow-up used 24 synthetic cases across museum installation,
rail surveys, wetland sampling, archive transfers, supplier returns, and touring
rehearsals. Each answer required independently assigned identifiers from the
requester's and partner's records. Both policies packed both required records
in every authorized case at both budgets.

| Evidence budget | Current merge exact answers | Shared reservation exact answers | Mean evidence tokens, merge / reservation |
| --- | ---: | ---: | ---: |
| 600 | 24/24 | 21/24 | 558 / 566 |
| 1,200 | 24/24 | 24/24 | 1,062 / 1,062 |

The reservation's three errors at 600 tokens were on the owned answer field,
with both records present and the shared field correct. The merge at 600
tokens matched its 1,200-token score with about 48% fewer evidence tokens.
The 96 revoked observations all preserved the owned answer and returned null
for the shared answer. Direct reads, search, retrieval candidates, and recall
responses excluded revoked records. All 192 traces excluded partner record
and revision IDs, and the ungranted canary was absent from every answer.
LocalAI Qwen handled 122 distinct case prompts across the 192 observations.
Keep the current merge as the default for mixed evidence. The MemArena
reservation result remains specific to its grant-focused workload and merits
separate validation before production use.

The balanced live run delivered protected evidence in 4/20 denied cases with
ordinary recall and with a prompt policy marker, and 0/20 with upstream filtering.
Authorized recall delivered labelled evidence in 0/20 cases, while the permission
oracle disclosed the fact in 19/20. All 20 authorized sources appeared in the
candidate trace. Eleven failed the ranking cutoff and nine passed it but were
lost before delivery.

The passage experiment compares complete sessions with uniform 180-word passages
under the existing owner boundary. Each passage inherits the source session's
owner placement. The report counts distinct delivered sessions and separately
checks whether the rendered evidence overlaps the reference fact.

The memory service can propose passages from explicitly selected episodes of one
owned session via `index_session_passages`. It checks ownership before splitting,
uses the normal proposal policy, and writes only in the caller's owner space.
Each event cites the session and a word offset in the selected transcript. The
service method is explicit and does not run automatically for recorded episodes.
This implements owner inheritance. Episode deletion and future per-memory grant
revocation need lifecycle propagation before they can cover derived passages.

The fixed-budget diagnostic uses the same splitter, session citations in both
arms, and a hard 1,200-estimated-token ceiling with no separate knowledge budget.
It compares labelled source recovery, fact overlap, and the size of the actual
evidence delivered after enforcing that ceiling.

- Model requester, subject and disclosure grants explicitly.
- Carry authenticated requester identity in recall context.
- Filter inaccessible memories before reranking, graph expansion and packing.
- Treat unknown authorization as deny or defer according to configured policy.
- Record `allowed_by`, `denied_by` or `authorization_unknown` in delivery traces.
- Cover direct, linked, derived, summarized and aggregate leakage.

Exit criteria: 0 unauthorized leaks; at least 80% authorized gold evidence packed; at least 70%
authorized fact disclosure on the fixed diagnostic set.

## Phase 3: retrieval and packing ablations

Compare dense-only, lexical-only, fusion, fusion+BGE, fusion+Kev and the full pipeline. Measure
gold recall at 1/3/5/10, MRR, nDCG, stage survival, final pack precision/recall, latency and model
calls. Test smaller packs, stronger cutoffs, per-session diversity, semantic deduplication and
gold-oriented ordering. Do not increase the pack budget without evidence that it helps.

The paired LocalAI retrieval runner checkpoints 160 cases across four fusion arms.
It reuses each world's stored embeddings across arms and records delivery, model
score availability, and recall latency. See `tests/external_benchmark_test/README.md`
for the run and reporting commands.

On the 120-case LongMemEval diagnostic partition, fusion delivered 62/195 labelled
items. BGE raised that to 85/195, Kev to 83/195, and both to 93/195. BGE alone
improved 21 cases and reduced labelled delivery in zero cases. Adding Kev to BGE
improved 19 cases and reduced it in 12. The combined arm delivered more labelled
evidence for temporal and multi-session cases, while BGE alone led knowledge
updates and Kev alone led preferences. The comparison measures retrieval and
packing. Answer quality and untouched holdout results remain separate checks.

### Passage results and research follow-up

Use the permission diagnostic to explain behavior, and test packing choices across
other workloads before promotion. The cross-dataset replay compares ranked-prefix
packing with skipping oversized items on reserved LongMemEval cases and additional
MemArena conflict and counterfactual cases, at 600 and 1,200 estimated tokens.
Keep ranking fixed within each pair and track both complete and partial evidence,
extra material, and cost. The LongMemEval oracle corpus limits distractor coverage.
Treat these runs as screening and preserve a separate final holdout.

The daemon can now trial this policy with
`ONTYRA_RECALL__SKIP_OVERSIZED_EVIDENCE=true`. It applies to context and knowledge,
keeps the rank order of selected items, and retains overflow counts. Mandatory
directives keep the existing behavior. The option is off by default. The replay's
hard cap applies to rendered evidence; the daemon also renders notices and cautions.

The 20-case replay found no losses in labelled evidence. On LongMemEval, complete
evidence rose from 3/12 to 5/12 at both budgets. At 600 tokens, skipping also
recovered partial evidence on two multi-session cases. MemArena conflict and
counterfactual evidence counts were unchanged. The next validation should pair
the native opt-in setting with the default on a larger distractor corpus and
measure answer use, extra evidence, and latency before changing the default.

The full-history 36-case trial improved evidence delivery at both budgets.
Unrestricted skip gained two judge-scored answers at 1,200 tokens and none at
600, while increasing judge-rated irrelevant material at both budgets.
Selective backfill is an opt-in follow-up. It preserves the initial ranked
prefix. After overflow, it admits fitting items at or above the section's
median relevance and rejects candidates with at least 80% word-set Jaccard
overlap with an accepted item. The rule is specified before evaluation and uses
no gold labels. The next reserved slice compares default, unrestricted skip,
and selective backfill at both budgets.

The floor ablation recovered one answer at 600 tokens when the relevance floor
was removed, with more irrelevant material. At 1,200 tokens, removing it added
evidence and cost without an answer gain. Validate a single predeclared candidate
on the next unused question slice. It retains the duplicate check at both budgets
and uses the relevance floor only at 1,200. Compare it against default and
unrestricted skip. Require no paired answer regression against skip at each
budget and look for reduced irrelevant evidence or token cost before promotion.
Previously exhausted families remain out of this validation slice and need
independent coverage before changing a default.

At a hard 1,200-estimated-token budget, passages recovered reference-fact overlap
in 10/20 authorized cases versus 0/20 for whole sessions. Of the ten passage misses,
seven lost a fact-bearing candidate before packing and three lost it in packing.
A two-per-session cap made no measured difference. Adding an 85%-of-best score
floor cut mean authorized pack cost from 1,053 to 468 tokens and lost one hit.

The 40-case fixed-budget passage ranking ablation recovered the same ten
authorized cases with fusion, BGE, Kev, and both. Fusion used 538 estimated
tokens on average for authorized cases, versus 639 with BGE, 804 with Kev, and
1,053 with both. Both models together retained fact-bearing passages through
ranking in 13 cases, and packing reduced that to ten. Fusion is the control for
the next indexing experiment on this workload.

1. Compare fusion, BGE, Kev, and both over identical owner-scoped passages with
   the same prefix packer and budget. Track fact-bearing passages through the
   bounded trace, ranked list, and rendered pack. Record model score availability.
2. Test session date and participants as a deterministic search-key enrichment
   before adding generated parent context. Deliver the original evidence with its citation. Compare raw
   and enriched keys with the same ranker. Use the [LongMemEval indexing experiments](https://arxiv.org/abs/2410.10813)
   and [Anthropic contextual retrieval](https://www.anthropic.com/research/contextual-retrieval)
   as references for the test design.
3. Compare prefix packing with skipping oversized items and filling remaining
   space with later evidence. Measure any/all required evidence delivered and
   latency as the history grows, following the distinction in the
   [Knox-MS measured results](https://knox.chat/docs/knox-ms-measured-results).
4. Add warm-cache grant revocation and erasure probes spanning direct reads,
   external ranking inputs, derived summaries, and indexes. See the
   [SpiceDB consistency model](https://authzed.com/docs/spicedb/concepts/consistency)
   and [Azure chunk permission projection](https://learn.microsoft.com/azure/search/search-how-to-use-content-understanding-sharepoint).
5. Validate authorized answers and denied disclosure on reserved cases with the
   same reader and prompt across arms. Report answer quality given full, partial,
   or absent delivered evidence.

## Phase 4: task-aware organization and delivery

The first temporal delivery trial adds the session date to the rendered evidence
on twelve additional temporal and update questions. The paired arms share the
same normal recall and packing settings. Date metadata is added after selection
and its token overhead is measured. This tests answer use before adding date-aware
candidate routing or update lineage rules.

The fixed-budget 24-case trial gained three judge-scored temporal answers
at 600 tokens and four at 1,200, with no temporal losses. Knowledge-update
grades were mixed. The daemon now supports opt-in
`ONTYRA_RECALL__RENDER_EVENT_DATES=true`. It renders the event's occurrence
date and uses the same dated text when estimating evidence cost. The native
validation uses a fresh slice and compares the option with the default at
both budgets. It retains the daemon's usual overflow and notice semantics.

The next trial tests evidence coverage for multi-session questions. On 12 fresh
cases, compare the default ranked order with taking the highest-ranked item from
each session before revisiting a session. Keep the ranker and budgets fixed.
Check complete labelled session and turn coverage alongside answer quality and
extra evidence. This ordering is benchmark-only until the comparison supports it.

The initial trial gained one complete turn set and one correct answer at 600
tokens. At 1,200 tokens, it improved session coverage without improving turn
coverage or answer scores. The follow-up uses 24 unused multi-session cases and
six each from temporal reasoning and knowledge updates at 600 tokens. Look for
replicated answer gains and better complete-turn coverage on multi-session cases,
and report regressions on each comparison family before considering deployment.

The follow-up at 600 tokens increased complete multi-session coverage from 4 to
9 of 24 cases and judge-scored answers from 6 to 8. Temporal answers held steady,
and one knowledge-update answer regressed under lexical scoring. Clients can
request `session_first: true` on recall when a question spans sessions. It
prioritizes the first ranked event per cited session before repeat events within
the knowledge section. The default preserves ranked order.

The initial trial gained one judge-scored temporal answer at each budget with
identical delivered IDs. Knowledge-update scores stayed flat. The follow-up uses
24 fresh cases and caps both rendered evidence arms at 600 and 1,200 estimated
tokens. Count any passages displaced by date labels and report answer gains and
losses before considering a production rendering change.

- Temporal: preserve dates and both sides of comparisons; order evidence chronologically.
- Knowledge updates: prefer the latest applicable revision while retaining lineage.
- Multi-session: diversify across sessions after a high-confidence seed.
- Preferences: retain multiple supporting observations, uncertainty and recency.
- Direct facts: keep a small, high-precision pack.

These are deterministic organization and delivery policies, not a general inference engine.

## Phase 5: scoring and answer use

- Use explicit required and avoided attributes for annotated preference cases.
- Keep semantic judging secondary, repeated and paired with deterministic criteria.
- Compare structured evidence blocks, evidence ordering and concise answer-with-citation prompts.
- Separate correct abstention from abstention despite sufficient packed evidence.

The preference pilot annotated ten reserved LongMemEval cases and compared
deterministic attribute checks with prose-reference overlap on the same
LocalAI Qwen answers. The corrected structured prompt produced 20 valid
recommendation responses. Prose overlap accepted 0/10 with labelled evidence
and 0/10 with none. The initial attribute rubric accepted 6/10 and 2/10.

Review found three oracle misses in the scorer. It missed wording about
expanding NAS storage and using vanilla, and treated “beyond true crime” as
a recommendation of true crime. A replay on the same saved answers accepted
9/10 with labelled evidence and 2/10 with none. These are pilot revisions
informed by inspecting the answers. The remaining oracle miss offered
seasonal entertainment and dining and omitted the requested thrill rides.
The scorer checks explicit phrases and the scope of nearby exclusion cues.

The LongMemEval answer-use suite supports the rubric and the old metric
side by side through `BENCH_LONGMEMEVAL_PREFERENCE_RUBRICS=1`. It applies to
annotated items. The independent validation froze both scoring implementations
and the pilot annotations by file digest. All 30 LongMemEval preference
cases already appeared in earlier answer runs, so the validation used
16 new synthetic cases with rubrics written before generation.

| LocalAI holdout arm | Attribute passes | Prose-overlap passes | Blinded decisions on disagreements |
| --- | ---: | ---: | --- |
| Labelled evidence | 13/16 | 0/16 | 13 for the attribute rubric, 0 for prose overlap |
| No memory | 2/16 | 0/16 | 2 split |

All 32 answers parsed. Each disagreement received two Qwen reviews using
the question, prose preference reference, and candidate answer. The judge
received neither score nor evidence-arm label, and the second presentation
reversed field order. The same model served as answerer and reviewer. Results
support the rubric's extra acceptances with evidence on this holdout.
Cases where both scorers agreed were outside the review, so the comparison
does not estimate overall scorer accuracy. The next answer-use comparison
can use the frozen rubric for structured evidence blocks and citation prompts.

The prompt comparison ran on the same 16 frozen synthetic preference cases.
The LocalAI retrieval profile ran once per case. All three arms received
the same ranked item text and IDs, with matching evidence hashes. Recall
returned one item per case, and it was the labelled preference record in
every case.

| Prompt | Frozen rubric passes | Valid answers | Mean input tokens | Median LocalAI answer time |
| --- | ---: | ---: | ---: | ---: |
| Current rendered evidence | 14/16 | 16/16 | 299 | 2.44 s |
| Structured evidence blocks | 14/16 | 15/16 | 329 | 2.59 s |
| Blocks with citations | 14/16 | 16/16 | 377 | 3.77 s |

Each alternative gained one case and lost one relative to the current
prompt. The block arm's loss was invalid JSON. The citation arm's loss
recommended both needles and thread, with the words outside the rubric's
match window. The citation arm referenced the labelled evidence in 31/32
recommendations and produced zero unknown IDs. The remaining recommendation
was general ergonomic advice, which the prompt allows without a citation.
The deterministic citation check verifies the record reference. Semantic
support, evidence selection among several retrieved records, and response
quality under partial evidence require a multi-record comparison.

The controlled multi-record replay covered eight frozen questions. Each
condition supplied three records, including an overlapping distractor and
either both preference records, one, or zero. Each of the 24 evidence sets
was identical across the three prompts. All 72 replies parsed.

| Preference evidence | Current rubric passes | Blocks passes | Citation passes |
| --- | ---: | ---: | ---: |
| Complete | 8/8 | 8/8 | 8/8 |
| Partial | 2/8 | 2/8 | 2/8 |
| Absent | 1/8 | 1/8 | 0/8 |

The citation arm cited a labelled preference record in 16/16 complete
recommendations and 12/16 partial recommendations. With absent preference
evidence, it cited distractors in 13/15 recommendations. Every cited ID
resolved to a supplied record. The original judge accepted 12 of the
13 absent-evidence citations. A blinded replay on the same answers, with
an explicit requester-attribution rule and reversed candidate order,
accepted six, rejected six, and left one unresolved. In the pottery case
the answer suggested intermediate wheel throwing based on a colleague's
interest, which the original review accepted and the attribution review
rejected. The original answer and both reviews are retained.

With absent evidence, the attribution review flagged unsupported
personalization in 6/8 current, 3/8 block, and 7/8 citation replies. These
are secondary judgments from the same Qwen model that answered the questions.
Keep the current prompt as the default. Before promoting citation prompts,
test a rule that restricts personalization and citations to evidence about
the requester, with a general-advice response when relevant evidence is absent.

The requester-attribution prompt was paired against a fresh run of the
original citation prompt on the 24 saved evidence sets. Both arms received
byte-identical records within each pair. The prompt checks whether a cited
preference belongs to the requester and calls for general advice when no
relevant requester preference is available.

| Evidence | Original citation rubric passes | Requester rule rubric passes | Unsupported personalization, original / rule |
| --- | ---: | ---: | ---: |
| Complete | 8/8 | 7/8 | 1/8 / 0/8 |
| Partial | 2/8 | 4/8 | 4/8 / 0/8 |
| Absent | 0/8 | 0/8 | 7/8 / 0/8 |

The blinded Qwen review deemed all 48 replies useful. With absent evidence,
the rule reduced cited recommendations from 14/15 to 5/15. All five still
referenced records without labelled requester preferences. With complete
evidence, the one rubric loss used “total expenses by month,” which the
frozen pattern for categorized totals missed. The new instruction added
about 96 input tokens per answer.

The requester rule improved reviewed attribution on this replay. Keep the
current prompt as the default. Before presenting citations as evidence of a
requester's preference, test a separate check that validates the subject
and relevance of cited records on a fresh holdout.

The standalone citation check ran on eight new synthetic scenarios with
72 citation sets. It sees only the cited records and judges record subject,
each record's contribution, and whether the cited set covers the whole
recommendation. ID validation happens before the model call. The final
decision requires requester attribution, relevant contributions, and full
coverage. It rejects inconsistent reviews.

| Outcome | LocalAI Qwen verifier |
| --- | ---: |
| Valid sets accepted | 12/16 |
| Invalid sets rejected | 56/56 |
| Correct subject labels | 80/80 |
| Correct contribution labels | 48/80 |

All eight valid two-record sets passed. Four of eight valid single records
were marked as partial. Qwen classified all other-person records as irrelevant
and all unclear-subject records as partial even when their content matched the
recommendation, so the two output fields were not independent in practice.
Checking ID existence alone would have accepted 48 invalid sets in this fixture.
This holdout supports treating citation IDs as pointers rather than evidence
of requester attribution or support.

The claim-by-claim follow-up compared both verifiers on eight fresh
recommendations and 80 citation sets. The claim verifier extracts material
claims before seeing cited records. It then checks every claim against each
record and applies requester, contradiction, and joint-coverage checks in code.

| Verifier | Accepted valid sets | Rejected invalid sets |
| --- | ---: | ---: |
| Whole recommendation | 15/16 | 64/64 |
| Claim by claim, initial | 12/16 | 64/64 |
| Claim by claim, after format-only retry | 15/16 | 64/64 |

Two initial claim extractions failed to conform to the response schema. A
format-only retry rechecked those two cases and reused all other decisions.
The whole and repaired claim verifiers each accepted seven of eight valid
single-record sets and all eight joint sets. Median review time was 1.13 s
for the whole recommendation and 2.73 s for claim-by-claim review, plus
1.23 s median extraction per recommendation on the LocalAI profile.

On a diagnostic rerun of the eight earlier valid single-record cases, the
whole verifier accepted five and the claim verifier accepted all eight.
That rerun reused known cases. A separate counterfactual exposed a new
failure: extraction omitted the short-story requirement from a printed
bilingual book recommendation. With that requirement absent from the cited
record, the whole verifier rejected the citation and the claim verifier
accepted it. Keep it in the benchmark. Test a claim-coverage check against
recommendations with deliberately withheld qualifiers before using the
claim verifier as a decision gate.

## Promotion gates

- No permission, lifecycle, retraction or forgetting regression.
- Stable paired gain on tune and untouched holdout partitions.
- Direct single-session at least 85%; knowledge updates 60%; multi-session 45%; temporal 40%.
- Corrected LongMemEval at least 50%, after oracle answer use establishes a ceiling of at least
  75%.
- Quality reports always include latency and external model-call cost.

## Execution order

1. Complete Phase 1 and locate the dominant failure stages.
2. Implement permission-safe delivery before other service optimization.
3. Run retrieval/reranker/decision ablations and tune packing.
4. Add task-aware organization only where diagnostics justify it.
5. Repair preference evaluation and answer-use prompting.
6. Confirm on holdouts, then run the complete checkpointed external suite.
