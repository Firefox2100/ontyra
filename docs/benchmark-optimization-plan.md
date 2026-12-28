# Benchmark-driven optimization plan

## Status for 1.3

The scheduled experiments are complete. General retrieval remains below the
[promotion gates](#promotion-gates). Keep the current ranking, merge and packing defaults.
The [500-question refresh](benchmark-refresh-research.md#final-assessment) scored
210/500 with recall, 352/500 with supplied evidence and 38/500 without memory.
That comparison predates the optional fact and conversation paths.

The [research handoff](benchmark-next-stage.md) led to the
[embedding fix, selection trials and conversational tests](benchmark-context-results.md).
The service now supports exact lookup, ontology matching, source excerpts,
field-level conflict reporting and opt-in subject tracking. Agents handle
corrections. The clarification policies remain experimental.

Open work includes independent review of scoring disagreements, an integrated
benchmark of routing and retrieval, more complete multi-session and temporal
evidence, and better delivery of authorised shared facts. The phase notes
below preserve the original hypotheses and decisions in chronological order.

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

The qualifier holdout paired three approaches on eight new recommendations.
Each had a complete-evidence citation and a citation with one material
qualification withheld. The coverage arm audited the extraction before
seeing evidence and reused the claim matrix from the ungated arm.

| Verifier | Accepted complete sets | Rejected withheld sets | Median review time |
| --- | ---: | ---: | ---: |
| Whole recommendation | 5/8 | 8/8 | 0.86 s |
| Claim matrix | 2/8 | 8/8 | 4.52 s |
| Claim matrix with coverage check | 1/8 | 8/8 | 6.32 s |

Claim timings include extraction once per evaluated recommendation. In the
seeded diagnostic the coverage check identified all eight deliberate omissions
and accepted only one of eight fixture-authored complete claim lists. The
fixtures sometimes used wording that introduced an inference or left a reason
implicit, which limits the interpretation of that acceptance rate. Several
reviews also treated ordinary paraphrases as scope changes. For example, the
audit flagged “with the bench folded” against “when closed” despite preserving
the 12 cm limit in both versions. Two complete-evidence matrix reviews returned
invalid schemas.

A second LocalAI holdout used eight new recommendations with paired
faithful paraphrases and missing or weakened qualifications. It compared
the original coverage prompt with a prompt that accepts equivalent wording
and requires an exact quote for each flagged gap.

| Coverage prompt | Accepted faithful paraphrases | Rejected missing or weakened qualifiers | Median review time |
| --- | ---: | ---: | ---: |
| Original | 4/8 | 8/8 | 1.60 s |
| Exact quote | 8/8 | 8/8 | 0.93 s |

The exact-quote arm quoted real source text for all eight rejections, but
its quotations included the labelled qualification in six cases, and its
explanation identified the right qualification in five.
For the studio case it reversed the meaning of the optional recording
booth. For the drive enclosure it described the lack of a mains outlet
instead of the missing single-drive condition. Exact quote matching alone
therefore does not validate the explanation.

Keep the whole verifier as the benchmark reference. Use the exact-quote
prompt for the next offline comparison. Evaluate whether its gap addresses
the labelled qualification, then measure end-to-end accuracy with generated
claims and cited records before considering it a decision gate.

The end-to-end citation holdout covered eight fresh fixed recommendations.
LocalAI selected citations from four candidate records per recommendation and
extracted claims without seeing those records. The selector picked the two
labelled supporting records in all eight cases. Each generated citation set
was reused with the same IDs across complete evidence and three counterfactuals.
The counterfactuals replaced the qualification with an earlier note about the
base requirement, someone else's qualification, or a contradiction.

| Verifier | Accepted complete sets | Rejected withheld qualifiers | Rejected wrong subject | Rejected contradictions | Median seconds | Median input / output tokens |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Whole recommendation | 8/8 | 8/8 | 8/8 | 8/8 | 1.09 | 352 / 41 |
| Claim matrix | 6/8 | 8/8 | 8/8 | 8/8 | 5.19 | 498 / 289 |
| Claim matrix with exact-quote audit | 6/8 | 8/8 | 8/8 | 8/8 | 5.79 | 717 / 295 |

Latencies and provider-reported tokens measure verification, with extraction
and audit charged per candidate citation set in their respective arms.
The shared citation-selection call is excluded from all three. The exact-quote
audit found no omissions in the eight generated claim lists and changed no
decisions. Both matrix arms rejected the venue-map set after an invalid review
and the cross-stitch set because neither record explicitly established that
the printed chart used colour. The latter fixture supports colour-coded
stitches and symbols, but the distinction between chart colours and thread
colours makes its complete-evidence label debatable. Excluding that case leaves
7/7 accepted by the whole verifier and 6/7 by each matrix arm.

The whole-recommendation verifier remains the reference. This holdout measured
the complete pipeline on fixed recommendations and controlled evidence changes.
It produced no natural claim omissions, so whether the audit catches such
omissions with real citation inputs remains open. A future comparison should
include naturally generated recommendations and independently labelled
claim-extraction failures.

The natural-omission follow-up generated 28 recommendations from synthetic
preference briefs across a general cohort and a compound-constraint cohort.
The recommendations were written freely by LocalAI. The claim extractor saw
only the generated recommendation and reason. Seventeen claim lists initially
passed validation. A format retry recovered six in the compound cohort by
stating the existing eight-claim limit and allowing related constraints to be
grouped. Five first-cohort lists were excluded after extraction failed
validation. The retry left the generated recommendations unchanged.

An independent manual pass labelled the 23 usable recommendations and claim
lists before auditing each cohort. It found five material omissions or
weakenings, all in initially valid extractions. It treated the generated
recommendation as the source, so a preference already lost during answer
generation was outside the extraction score. The two audits saw identical
unmodified inputs and did not receive these labels.

| Coverage audit | Identified the labelled omission | Flagged a complete claim list | Median audit time |
| --- | ---: | ---: | ---: |
| Original | 3/5 | 16/18 | 2.61 s |
| Exact quote | 0/5 | 0/18 | 0.76 s |

The original audit flagged all five affected cases, but described the wrong
issues in two. Its correct diagnoses included a departure condition for the
small dog area, a clear-weather exception to using a waterproof camera case,
and the exception for an openly published weekly sampler. The exact-quote
audit returned an empty gap list for all 23 inputs, including those three
clear omissions. It is unsuitable as a decision gate on this evidence. Keep
the whole-recommendation verifier. These are results from one LocalAI model and
one manual labelling pass on a small synthetic holdout, with only five natural
omissions.

The source-first replay used the same 23 labelled cases. LocalAI first
enumerated requirements with verbatim quotes, without seeing the claims.
A second call classified each requirement as preserved, missing, or weakened.
It identified 3/5 labelled omissions and flagged 9/18 complete claim lists.
Three other complete lists produced invalid reviews, leaving just 6/18
correctly cleared. The audit took a median of 13.93 seconds and used 1,010
input and 887 output tokens per case. It used up to 768 completion tokens per
call for the two structured responses, versus 384 in the earlier audit replay.

The staged audit identified the dog-park exit rule, the weather exception
for the camera case, and the limits on Bluetooth for the drawing tablet.
It extracted both the rowing duration and the weekly sampler exception,
then marked them preserved. In the sampler case it recognized that the
sampler was an exception in the source but accepted a claim that mentioned
the sampler without linking it to the download-only rule. Several false
alarms came from treating suggested implementations as requirements, such
as the fence's illustrative overlap design and the slides' two-pass
processing method even though the claims already covered the master and
preview steps.

The three replay variants do not justify an additional production audit.
Keep the current whole-recommendation verifier and use the staged reports
for offline diagnosis when new omission types appear.

## Current default and remaining validation

The 500-case LocalAI rerun used the established BGE/Kev fusion profile, the
current packing defaults, and the frozen preference rubric on its ten annotated
cases. A scoring replay credits an explicit abstention on the corpus's 30
designated abstention cases. Nine of those cases carry labelled evidence, so an
empty gold set is an insufficient indicator. The replay changes only those cases.

| Question family | No memory | Current recall | Gold evidence |
| --- | ---: | ---: | ---: |
| Single-session user | 6/70 | 58/70 | 60/70 |
| Single-session assistant | 5/56 | 31/56 | 36/56 |
| Single-session preference | 2/30 | 3/30 | 7/30 |
| Knowledge update | 6/78 | 35/78 | 56/78 |
| Multi-session | 12/133 | 45/133 | 104/133 |
| Temporal | 6/133 | 17/133 | 45/133 |
| Overall | 37/500 | 189/500 | 308/500 |

The saved uncorrected checkpoint remains immutable. Its three scores were
7, 162 and 278 of 500. Preference scores still mix the frozen rubric for ten
annotated cases with prose matching for twenty, so report the subsets separately
when comparing preference changes.

For the 61 multi-session cases that gold evidence answered and recall missed
under the original scoring, the bounded trace contained all the missing gold
records in 56 cases. In 47, at least one failed the ranking cutoff. In nine,
the missing records passed that cutoff and were lost before delivery. Four
cases had a missing record outside the captured candidates, and one delivered
all labelled records. This places the cutoff ahead of the packer for the next
paired comparison.

A trace-only screen allows up to two candidates within 0.10 of the existing
cutoff, using the recorded final scores. On 125 labelled multi-session cases,
complete gold inclusion in the recorded candidate shortlist was 40 with the
current cut, 52 with the first two eligible additions, and 48 when additions
had to introduce new sessions. The two alternatives added 200 and 49 candidate
occurrences respectively. This approximate replay uses rounded, truncated
traces; it measures candidate inclusion and cannot establish delivered coverage
or answer gains. The paired native-packing screen uses the same live ranking
within a case and compares the three strategies at 600 and 1,200 tokens.

The temporal calibration keeps gold text and the answerer fixed across plain
text, record dates, and record dates plus the question date. The dated oracle
is an answer-use diagnostic. A date-rendering change for ordinary recall needs a
separate budgeted comparison on fresh eligibility and delivered evidence.

### Oracle timing, cutoff selection, and grant ranking

LocalAI completed the 36-case date calibration and a disjoint 36-case
validation. The reader saw the same gold messages within each pair.

| Slice | Plain temporal | Dated temporal with question clock | Plain update | Dated update with question clock |
| --- | ---: | ---: | ---: | ---: |
| Calibration | 10/24 | 12/24 | 9/12 | 10/12 |
| Disjoint validation | 6/24 | 11/24 | 7/12 | 10/12 |

Record dates alone scored 8/24 temporal and 10/12 updates in calibration.
Adding only a structured answer field to the dated validation matched 11/24
and 10/12, with one invalid output. The dates together enabled three-week
and elapsed-month answers that plain evidence could not reliably support.
The answer matcher can also award a pass when a wrong lead answer mentions
the reference later, so retain the raw outputs for adjudication. Use the
dated oracle protocol for temporal and update cases in the next full run.
The question clock is supplied to every answer arm for those families.

The cutoff screen completed 32 cases with the same native fusion ranking
and evidence budget within each pair.

| Strategy | Passes at 600 | Passes at 1,200 | Complete multi-session evidence at 600 / 1,200 |
| --- | ---: | ---: | ---: |
| Current cut | 14/32 | 15/32 | 1/16 / 3/16 |
| Two near-cutoff additions | 15/32 | 16/32 | 1/16 / 3/16 |
| Additions must introduce a new session | 17/32 | 18/32 | 2/16 / 4/16 |

The new-session strategy gained four answers and lost one at 600 tokens,
and gained three with zero losses at 1,200. Mean rendered tokens were
373 vs 363 at 600 and 578 vs 562 at 1,200. The small oracle-history screen
used dataset session identity. The follow-up uses a disjoint set with full
distractor histories and explicit session citations, and only the default
and new-session arms.

For authorized delivery, a 24-case MemArena trial re-ranked only already
eligible shared matches. It broke ties using query-term concentration within
a 24-word window. The plain merge and proximity tie-break each delivered
authorized material in 7/12, delivered a fact-bearing excerpt in 4/12,
and supported 4/12 model answers. No denied or revoked observation among
the 120 arm-state observations disclosed the protected fact in evidence or
answers. The fact-bearing excerpt appeared in search in all 12 cases. All
four rank-one fact excerpts reached the pack; the eight at rank two or three
did not. Retain the ordinary merge. The same-case 90-word screen increased authorized
delivery from 7/12 to 8/12, but dropped fact-bearing delivery and answer
overlap from 4/12 to 0/12. The shorter records shifted most fact-bearing
matches down to ranks six through nine, or eliminated an individual
fact-bearing match. Keep 180 words as the diagnostic input and test
overflow skipping with that representation.

The benchmark fixture now uses a human credential on the recipient account
to accept a share, followed by retrieval through that account's agent
credential. The daemon's human-acceptance rule is exercised unchanged.

### Preference coverage and final runs

The twenty previously unannotated preference cases now have reference-derived
rubrics written before looking at their generated answers. The original ten
rubrics remain frozen. Across all thirty cases on the same structured answers,
the rubric scored 5/30 without memory, 14/30 with recall, and 21/30 with gold
evidence. Prose overlap scored 0/30 in every arm. This measures a changed rubric
and answer format, so compare it as evaluation coverage rather than recall
improvement over the earlier aggregate.

A score-blind LocalAI review of the sixty extension answers accepted 6/20,
15/20, and 17/20 across the three arms. The attribute rubric agreed with
43/60 reviews, compared with 22/60 for prose overlap. The reviewer sometimes
credited useful partial personalization that the rubric required in full.
Retain both scores and the raw judgments. The same model family generated
and reviewed the answers, so judge agreement is a diagnostic.

Task-specific instructions on a separate 36-case gold-evidence slice scored
11/12 vs 9/12 on multi-session questions, 3/12 vs 5/12 on temporal questions,
and tied at 10/12 on updates. Keep the current answer prompt in the final
reference. There is a multi-session signal to test after retrieval coverage
is established, without applying these instructions across families.

Restoring 180-word excerpts and enabling overflow skipping raised granted
delivery from 7/12 to 9/12, fact-bearing delivery from 4/12 to 6/12, and
answer overlap from 4/12 to 5/12 on the same cases. Mean evidence cost rose
from 807 to 1,112 tokens. The absolute utility remains below the plan's
promotion threshold. The complete MemArena comparison holds the grant
lifecycle and excerpt size fixed, and tests both policies at the same budget.

The final LongMemEval reference run keeps retrieval defaults and uses the
corrected abstention scorer, dated oracle protocol, and complete preference
rubric. Its working label is `localai-optimisation-final-reference-v1`.
The final MemArena grant label is `grant-full-excerpts-localai-v1`. The
separate full-history candidate cutoff comparison uses
`validation-contextual-localai-v2`. Keep all three checkpointed outputs
separate from the earlier baseline and screening files.

The final report checks the declared case set and arm coverage before
evaluating promotion gates. On LongMemEval it also separates designated
abstentions from answerable queries and classifies gold-only wins by the
first observed delivery failure. A missing record outside the bounded trace
is reported as outside the captured candidates, without assuming that the
retriever never saw it.

The full grant comparison became decisive for promotion after 43 authorized
cases. Even if all remaining 28 authorized cases succeeded, merge could
reach at most 33/71 fact-bearing packs and 32/71 answer overlaps. Overflow
skipping could reach at most 44/71 and 38/71. Both are below the 57/71
delivery and 50/71 answer thresholds. This rules out promotion on utility
regardless of the remaining outcomes. Complete the run to measure the
final gap and the denied and revoked behavior. In those 43 cases all
fact-bearing excerpts appeared in the shared ranking, and the pack lost
them in 38 merge cases and 27 skip cases. The immediate bottleneck is
delivery of material the shared ranker already found.

### Full-history cutoff fixture correction

The first full-history cutoff validation
(`validation-batched-localai-v1`) attached session citations without stating
a recall scope. Ontyra correctly classified those sourced events as reference
material, and the first 17 cases returned no recall candidates in either arm.
Those results do not evaluate the cutoff and are excluded from promotion.

The replacement uses the same cases, full histories, and ranking policies.
It seeds the cited events with explicit contextual scope, checks that
recall-eligible records exist before each pair, and has a smoke test requiring
a cited event to reach native recall. The production source default remains
reference-only. Use only `validation-contextual-localai-v2` in the final
rollup.

The corrected holdout has finished all 12 multi-session cases. The
distinct-session cutoff added candidates in eight cases, but none of the
additions carried labelled evidence or reached the delivered pack. At both
budgets the two arms delivered identical evidence, with 5/12 answers passing
and complete labelled evidence in 1/12. The screening gain did not replicate
on the full-history multi-session slice. Keep the normal cutoff. The
knowledge-update, temporal, and direct controls remain in the run for the
final comparison.

The four full-history knowledge-update controls also finished with 2/4
passes in each arm at each budget. None of the additional selected records
contained labelled evidence. This control provides no evidence that the
same cutoff expansion addresses knowledge-update misses.

### Completed MemArena grant evaluation

The complete 144-case grant run evaluated 71 authorized cases and 361
denied, ungranted, or revoked case states per policy.

| Policy | Authorized material delivered | Fact-bearing evidence delivered | Answer fact overlap | Median evidence tokens | Median recall time |
| --- | ---: | ---: | ---: | ---: | ---: |
| Current merge | 46/71 | 11/71 | 10/71 | 1,104 | 181 ms |
| Overflow skipping | 56/71 | 29/71 | 23/71 | 1,118 | 181 ms |

Skipping added 18 fact-bearing packs and 13 overlapping answers with zero
paired losses on either measure. At rank one, fact-bearing delivery rose
from 11/22 to 17/22. At rank two it rose from 0/25 to 12/25. Neither policy
delivered the fact-bearing excerpt in any of the 24 cases where it ranked
third or lower. The ranker had a fact-bearing match in every authorized
case, so the most common observed loss was still in packing.

Both policies had zero protected direct hits, search hits, deliveries,
evidence overlaps, or answer overlaps across their 361 denied states.
The benchmark's trace checks also passed. That establishes the denial
result for this fixture. It does not extend sharing to session-derived
revisions. Skip remains opt-in because neither policy met the 80% gold
delivery or 70% answer-overlap gate. Keep the current merge as the default.

### Knowledge-update result from the final reference

All 78 knowledge-update cases have checkpointed. The current recall arm
passed 34/78 (43.6%), against the 60% promotion threshold. The dated oracle
passed 64/78 and the no-memory control passed 6/78. In the matched previous
reference with corrected abstention grading, the corresponding results were
35/78, 56/78 and 6/78. The new run changes the temporal answer context and
completion cap, so the comparison describes protocol outcomes rather than an
isolated retrieval improvement.

Of 31 oracle-only successes, 23 lost a labelled record at the ranking
cutoff, one lost it later, four delivered all labelled records, and three
had no labelled records. The largest measured gap is still getting
applicable evidence through selection. This family does not support a
production policy promotion.

### Preference family in the final reference

The final reference checkpoint now contains all 30 preference cases. The
attribute rubric passed 4/30 without memory, 19/30 with recall, and 21/30
with gold evidence. All 90 responses parsed, and prose overlap passed zero
in every arm. Against the isolated 30-case preference run under the same
rubrics, the recall arm gained six and lost one; the oracle gained two and
lost two. This is variation across executions of the same policy, with
different benchmark seeding and run context, rather than a paired evaluation
of a retrieval change. Keep both deterministic scores and the earlier
blinded semantic review in the final report.

### Direct single-session gate

The final reference had already recorded 19 failures after scoring 43
direct single-session cases. Across the complete 126-case direct family,
the best possible recall result at that point was 107/126, below the
108/126 required for an 85% pass. Finish the family to measure the final
gap and report user and assistant questions separately. Direct recall
cannot clear its promotion gate on this run.

The assistant-question slice then finished at 32/56 recall, 38/56 gold
evidence, and 5/56 no memory. The earlier matched results were 31/56,
36/56, and 5/56. This is a small run-to-run difference under the current
protocol and does not establish a recall policy gain.

The user-question slice also completed, with exactly the same outcomes
as the matched previous reference in all three arms: 58/70 recall,
60/70 gold evidence, and 6/70 no memory. The two direct slices together
are 90/126 recall (71.4%), 98/126 gold evidence (77.8%), and 11/126 no
memory. Five of seven assistant-question oracle-only wins lost evidence
at the ranking cutoff; the other two had all labelled evidence in the pack.
Both user-question oracle-only wins lost evidence at the cutoff.

### Gold-evidence ceiling

After 425 cases, the gold-evidence arm had 294 passes. Even a perfect
result on the remaining 75 would reach at most 369/500, below the
375/500 oracle gate. The overall promotion prerequisite is therefore
unreachable on this run under the declared scoring protocol. The final
run still measures the gap, including recall losses that gold evidence
does recover. This result constrains the tested answerer and scorer
protocol and does not by itself identify a retrieval regression.

After 455 cases, current recall had 193 passes. Its maximum of 238/500
also falls below the 250/500 overall recall threshold. The remaining
multi-session cases establish the final scores and evidence loss breakdown.

### Completed temporal family

All 133 temporal cases are complete. Recall passed 27/133 (20.3%),
below the 40% threshold. The dated oracle passed 69/133, and the
no-memory arm passed 6/133. The previous matched results with corrected
abstention scoring were 17, 45 and 6 respectively. The updated results
combine the question clock, dated oracle, and a different completion cap,
so the 10 extra recall passes are not an isolated retrieval gain.

Among the 44 oracle-only successes, 32 lost a labelled record at the
ranking cutoff, seven lost one after the cutoff, one lost a record
outside the captured candidate trace, and four delivered all labelled
records. Retain the dated oracle as the benchmark diagnostic and leave
production date rendering unchanged.

### Final checkpoint and promotion decisions

All three LocalAI runs exited successfully and the rollup verified their case manifests
and arm coverage. The full LongMemEval reference has 500 cases and 1,500 answers.

| Question family | No memory | Current recall | Gold evidence | Recall gate |
| --- | ---: | ---: | ---: | ---: |
| Single-session user | 6/70 | 58/70 | 60/70 | |
| Single-session assistant | 5/56 | 32/56 | 38/56 | |
| Direct single-session combined | 11/126 | 90/126 (71.4%) | 98/126 | 85% |
| Preference | 4/30 | 19/30 | 21/30 | |
| Knowledge update | 6/78 | 34/78 (43.6%) | 64/78 | 60% |
| Multi-session | 12/133 | 41/133 (30.8%) | 102/133 | 45% |
| Temporal | 6/133 | 27/133 (20.3%) | 69/133 | 40% |
| Overall | 39/500 (7.8%) | 211/500 (42.2%) | 354/500 (70.8%) | 50% |

Gold evidence won 155 paired cases and lost 12 versus recall. Of the 155 wins,
112 lost labelled evidence at the ranking cutoff, 19 after it, and five outside
the captured candidate trace. Recall delivered all labelled evidence in 16;
the other three had no evidence labels. Even gold evidence fell 21 passes short
of the 75% prerequisite. The earlier replay scored 189 recall and 308 gold passes
with different preference, timing and generation protocols, so the score
differences do not isolate a production change.

Median input/output tokens were 138/58 without memory, 831/91 with recall,
and 297/73.5 with gold evidence. Median generation time was 1.46, 2.37, and
1.81 seconds respectively. The recall arm also took a median 1.12 seconds
for retrieval and packing. The run made one answer request per case per arm.
It did not record separate totals for embedding, reranking, or decision requests.

The corrected full-history cutoff holdout finished all 24 cases. At both 600 and
1,200 tokens each strategy scored 12/24 with zero paired wins or losses and six
complete evidence packs. Per family, each scored 5/12 multi-session, 2/4 updates,
1/4 temporal and 4/4 direct. The wider cutoff added candidates in 12 cases and
none of those additions carried labelled evidence. Median evidence was 295.5
tokens in each arm. Identical answer inputs were reused across budgets.
Keep the current cutoff.

The completed 144-case grant holdout supports keeping merge as the default and
overflow skipping opt-in. Authorized answer input/output medians were 1,154/176
for merge and 1,203/204 for skip. Keep the existing citation verifier, native
packing defaults, and production date-rendering default. Keep the corrected
abstention, preference and dated-oracle protocols for evaluation.

The next retrieval experiment should change which evidence ranks near the top
for multi-session and temporal questions. Test complete labelled evidence
delivery on a fresh full-history holdout before spending answer calls. In
parallel, adjudicate a sample of gold-evidence misses to separate reader
errors from scorer errors before interpreting any higher recall ceiling.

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

## Conversational fact lookup closeout

Completed the question-to-fact, subject tracking, role ambiguity and
clarification experiments. See the [evidence and decision](benchmark-context-results.md#clarification-and-recovery)
and [reproduction commands](../tests/external_benchmark_test/README.md#clarification-and-recovery).
Keep deterministic tracking opt-in and resolve corrections in the agent.
Leave the higher-interaction confirmation policy experimental. The broader
retrieval promotion gates still apply independently of these routing results.
