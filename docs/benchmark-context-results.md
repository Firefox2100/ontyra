# Embedding context and evidence selection experiments

## Reproduction and implementation

The first uncompleted question in the original 48-case manifest was `6456829e_abs`.
LocalAI rejected the original index input with 5,088 tokens against a 4,096
limit. Sending the longest role-prefixed source turn on its own reproduced the error
at 5,069 tokens. Eight shorter inputs succeeded together. The payloads differed, so
the discrepancy of 19 tokens cannot be ascribed to a specific field.

The [adapter](../src/ontyra/adapters/embeddings.py) uses a conservative UTF-8 byte
bound for byte-level tokenizers, including prefixes and reserving 32 framing tokens.
Each source keeps its full text and one vector. Windows are pooled by byte weight,
then normalised. This trades away some detail and may split English early. See the
[settings and rollout guide](docs/guides/embeddings.md). The new embedding space
requires reindexing. Across 23,697 role-prefixed turns, all 76 above 4,064 bytes
produced normalised 4,096-dimensional LocalAI vectors. The largest was 14,161 bytes.
The full ranking run starts at question one with the new embedding policy.

## Structured selection

The [experiment](../tests/external_benchmark_test/test_evidence_sets.py) freezes
one native ranking for each question and reuses identical reader prompts within it.
Each run has six development questions and 30 evaluation questions across five
other domains. The stress run changes domains, values and record lengths. Its probe
reuses the same fixtures and is diagnostic only. The repeated schema makes these
tests suitable for examining structured lookups. Generalisation to prose remains open.

Use only the checkpoints labelled `budget-v3-primary`, `budget-v3-stress` and
`budget-v3-probe` under `.benchmark-data/evidence-sets-*.json`. Earlier structured
runs unintentionally capped cited evidence at 600 before selection. The corrected
protocol sets the independent knowledge allowance to zero and checks for a full pool.
Each cell gives strict supported answers out of 30. Budgets count rendered evidence
using Ontyra's estimator. Native may use its own first-item overflow behaviour.

| Selection | Primary 600 | Primary 1,200 | Stress 600 | Stress 1,200 |
| --- | ---: | ---: | ---: | ---: |
| Native rendering | 6 | 8 | 9 | 12 |
| A current cutoff and rank order | 7 | 9 | 10 | 13 |
| B current cutoff and complementary pair first | 10 | 9 | 8 | 11 |
| C wider margin and rank order | 10 | 14 | 9 | 13 |
| D wider margin and complementary pair first | 18 | 15 | 10 | 15 |
| E as D with exact subject, status and field filtering | — | — | 14 | 21 |

C versus A gained four answers and lost one on primary at 600, then gained six
and lost one at 1,200. On stress it gained two and lost three, then gained four
and lost four. Keep the existing global cutoff. D versus A improved by 11 and six
on primary, then by zero and two on stress. The first corpus overstates the gain.

E versus A won four and lost zero at 600, then won nine and lost one at 1,200.
Descriptive paired 95% bootstrap intervals for net wins were [1, 8] and [3, 13]
over 5,000 question resamples. Questions sharing a domain and schema are correlated.
The intervals do not establish transfer across domains. The filter uses explicit
request fields, a known record grammar and one current value per field. Its zero
irrelevant records follow from that construction. A delivered 48 and 55 irrelevant
records in aggregate, D delivered 83 and 105. E reduced median reader input from
624.5 to 348 tokens at both budgets. Median output stayed at 12. Median and p95
seconds for the shared first retrieval plus selection and reader were 2.00 and 5.15
for E versus 2.68 and 7.89 for A at 600, and 2.76 and 7.89 for A at 1,200.
These timings reuse identical generations, exclude replay preparation and overlap
other LocalAI jobs. They do not estimate isolated production latency. Including
development, primary, stress and probe used 140, 161 and 78 distinct answer calls.

### Where the long pairs went

The probe yielded 14 and 22 strict successes for E. Relaxing the margin to accept
all positive scores within eight before structured filtering gave 15 and 25 (F).
Expanding to the entire positive pool gave the same results. Exact duplicate removal
also left these outcomes unchanged. F retrieved both records on all ten long
questions. The pairs cost 750–753 estimated tokens. None could fit at 600, all ten
were answered correctly at 1,200. E had both records for eight of ten. The two
budgets therefore expose different constraints.

A strict pass requires the exact ordered answer and all annotated records for
answerable cases. A missing field requires a standalone UNKNOWN. Reviewing all five
missing-field responses for F at 1,200 showed that each signalled missing information
while adding another value or explanation. All five failed the format requirement.
One stress E response gave both requested codes after the subject identifier and
also failed. Preserve strict scores for reproducibility. These reviews were unblinded,
so treat the counts as diagnostic. Test field-wise correctness and abstention on new
schemas before promoting any filter. The strongest next comparison is a short,
source-linked excerpt against full records under the same subject constraint.

### Access and revocation

The separate mixed grant run (`mixed-grant-budget-context-v2-*.json`) covered
24 cases and 192 rows. Active merge answered 24/24 at both budgets. Reservation
answered 21/24 at 600 and 23/24 at 1,200. All 96 revoked variants passed. Checks
covered lookup, search, recall, ranking inputs, traces, delivered evidence and
answers. No forbidden canary appeared in an answer. Keep merge. This suite exercises
the production merge path. The experimental selector is confined to owned fixtures.

## Full-history ranking on LongMemEval-S

On 27 December 2026 the fresh `longmemeval-ranking-context-v2.json` checkpoint
finished in 2 h 24 min 46 s. All 48 histories indexed. All 384 rows have a Kev
decision and the eight expected variants per question. The reader made 290
distinct calls after prompt reuse. See [the harness](../tests/external_benchmark_test/test_longmemeval_ranking.py)
and [run instructions](../tests/external_benchmark_test/README.md). The application used
Qwen3 Embedding 8B, BGE reranking, Kev and `qwen4-35b-a3b-heretic`. The lexical
experiment increases fusion alpha from 0.20 to 0.40. Lighter Kev reduces decision
weight from 0.50 to 0.25. Both changes are applied together in the combined arm.

Each split has 24 questions. Entries show 600 / 1,200 tokens. Wins and losses
are paired against default within the holdout. Complete means all annotated
records were delivered, with nonempty labels required.

| Setting | Development correct | Holdout correct | Holdout wins–losses | Holdout complete | Holdout unlabelled items | Holdout over budget |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Default | 3 / 5 | 7 / 11 | — | 7 / 8 | 37 / 56 | 4 / 2 |
| Lexical | 5 / 7 | 7 / 11 | 1–1 / 2–2 | 7 / 9 | 40 / 54 | 3 / 1 |
| Lighter Kev | 6 / 8 | 8 / 11 | 2–1 / 2–2 | 8 / 8 | 38 / 56 | 3 / 1 |
| Combined | 7 / 8 | 8 / 11 | 3–2 / 3–3 | 7 / 8 | 38 / 55 | 3 / 0 |

| Holdout setting | Median estimated evidence | Median reader input | Median reader output | Median recall plus answer seconds | p95 seconds |
| --- | ---: | ---: | ---: | ---: | ---: |
| Default | 450.5 / 699 | 624.5 / 905 | 91.5 / 95 | 3.77 / 3.77 | 16.24 / 16.04 |
| Lexical | 505 / 549.5 | 624.5 / 821.5 | 94 / 89 | 3.87 / 3.59 | 8.35 / 8.45 |
| Lighter Kev | 417 / 577.5 | 595.5 / 792 | 95.5 / 89.5 | 3.73 / 3.66 | 12.24 / 12.22 |
| Combined | 424.5 / 544.5 | 624.5 / 741.5 | 88 / 92.5 | 3.73 / 3.88 | 9.31 / 10.49 |

Keep the current weights. The paired bootstrap interval for the combined arm's
holdout gain spans −3 to +5 questions at 600 and −5 to +5 at 1,200. The default's
10/48 and 16/48 overall passes include 3/16 and 8/16 multi-session, 1/16 and 2/16
temporal, 1/8 and 1/8 updates, and 5/8 at both budgets on direct questions. This
is a deterministic answer score on a deliberately difficult subset. The oracle
session reference and these distractor histories are different experiments.

Across the 46 questions with labels, three missed at least one label outside the
captured trace. Twenty had every label in the trace but lost at least one at the
cut. A further ten at 600 and seven at 1,200 lost a label after the cut. That
leaves 13 and 16 complete deliveries. Unlabelled items may offer valid alternate
support. Native rendered packs exceeded the requested estimate in 10/48 and 2/48
default cases. Native allows an oversized first item and adds rendering metadata.
This is a separate issue from embedding context. No embedding overflow recurred.

The highest priority is testing source-linked excerpts for long records and
explicit subject constraints where callers have reliable fields. Require independent
field-level review, varied schemas, and fresh access tests before considering service
changes. Avoid generalising the synthetic parser or widening the global margin.

## First service optimisation — explicit fact lookup

The [lookup](docs/guides/knowledge.md#looking-up-specific-facts) is opt-in on both recall
engines. It requires the caller to supply a canonical subject and the desired predicate
names. The database restricts live search rows by visible owners and exact fact fields.
Hydration rechecks the authoritative revision and applicability. This route bypasses
model ranking and fuzzy duplicate collapse. It retains precedence, the delivery ledger,
source references and correction handling. Shared and briefing modes reject this option.

The fresh [fact benchmark](../tests/external_benchmark_test/test_fact_lookup.py) completed
30 questions across harbours, printing, warehousing, gardening, radio and cinemas.
LocalAI returned 115 distinct generations for 180 rows in 309 seconds. The checkpoint
is `.benchmark-data/fact-lookup-fields-v1.json`. All arms use a common request budget
with the independent knowledge allowance disabled. Identical prompts share a response
within the question. Correct values require the supporting record. Missing fields
require JSON null. Whole answers also require exactly the requested keys.

| Mode | Budget | Whole answers / 30 | Fields / 60 | Irrelevant records | Median input tokens | Median retrieval ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Ordinary | 600 | 4 | 23 | 16 | 723 | 668 |
| Exact | 600 | 12 | 42 | 0 | 683 | 18 |
| Exact with excerpts | 600 | 24 | 54 | 0 | 340 | 19 |
| Ordinary | 1,200 | 10 | 36 | 42 | 1,840.5 | 683 |
| Exact | 1,200 | 30 | 60 | 0 | 1,187 | 17 |
| Exact with excerpts | 1,200 | 30 | 60 | 0 | 340 | 18 |

At 600, excerpts recovered all 12 long and revised pairs that full records lost.
All six ambiguous questions still failed because multiple lines named the same
predicate, so the service retained full text. At 1,200 both exact modes succeeded
on those questions. No withdrawn, superseded or reference-only row appeared in
the returned packs. Source offsets refer to the stored revision.

The comparison assumes reliable structured inputs and synthetic field values.
It does not measure the cost or accuracy of inferring those fields from prose.
Retrieval timings use small embedded databases. The exact query follows revision
links, so measure latency on larger stores before default routing. Keep ordinary
recall for open questions. A follow-up should test conflicting current values,
qualifications outside the matching line, and explicit evidence spans supplied
at ingestion.

## Question-only lookup, repeated evidence and conflicting fields

The [new comparison](../tests/external_benchmark_test/test_question_facts.py) uses
six synthetic domains absent from the earlier fixtures. Each domain supplies seven
questions involving literal labels, registered aliases, repeated mentions, conflicting
values, revisions, ambiguous subjects and missing fields. All arms receive the same
question and no subject ID or predicate list. The knowledge allowance is zero so cited
records use the request budget. The inference modes operate on owned and global facts.
See the [usage guide](docs/guides/knowledge.md#finding-facts-from-a-question).

LocalAI finished 42 questions and 252 distinct question/arm/budget rows in 557 seconds.
The checkpoint is `.benchmark-data/question-facts-language-v1.json`. Identical prompts
within a question reused answers, leaving 169 reader calls. The two excerpt budgets
produced identical outcomes and should count as one sample for inference.

| Retrieval | Budget | Strict answers / 42 | Fields / 84 | Exact record sets / 42 | Median reader input | Median recall ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Ordinary | 600 | 6 | 29 | 4 | 751.5 | 579 |
| Inferred full | 600 | 12 | 43 | 18 | 710 | 34 |
| Inferred excerpts | 600 | 34 | 68 | 42 | 354 | 37 |
| Ordinary | 1,200 | 7 | 26 | 7 | 1,313 | 603 |
| Inferred full | 1,200 | 26 | 52 | 42 | 1,229 | 29 |
| Inferred excerpts | 1,200 | 34 | 68 | 42 | 354 | 30 |

Exact record sets require all and only the records for answerable fields. For six
ambiguous subjects that means an empty pack. Strict scoring requires both requested
JSON keys, supported values and explicit nulls where necessary. Excerpts won 30
and lost two versus ordinary recall at 600, then won 28 and lost one at 1,200.
The ordinary arm uses general relevance ranking. The inference arms benefit from a
single-value assumption and an ontology populated with the relevant aliases.

At both budgets, excerpts passed all six questions in each of the label, alias,
repeated-mention and revision groups. They passed four conflicts, five missing
fields and one ambiguous subject. The retrieval service withheld both disputed
values on every conflict while retaining the other field. It returned no wrong
subject, superseded, retracted or reference-only record in either inference mode.

Reviewing the eight strict excerpt misses found five ambiguous-subject replies with
no value codes, two conflict replies with the right remaining value but domain-specific
JSON keys, and one missing-field reply containing the available value in prose. Several
answers ended mid-response at the 128-token generation cap. Preserve the strict scores.
This review was unblinded. It does not establish that every response was semantically
complete.

Keep inference opt-in. These small fixtures test known ontology vocabulary, not arbitrary
paraphrases, novel entities or large-store latency. Excerpt offsets refer to stored
revision text. Matching lines can omit conditions expressed elsewhere. The next test
should vary out-of-vocabulary phrases and cross-line qualifications, and compare
caller-side clarification with asking the reader to serialise an ambiguous result.

### Reader length control

All eight strict excerpt misses reached the 128-token output cap. A second LocalAI
run with 512 tokens (`question-facts-language-cap512.json`) recorded 84 rows for
42 questions and reused one generation across budgets. Every delivered record key
matched the initial excerpt run. Fresh fixtures create new record IDs, so the prompts
were not byte-identical. The reader now passed 35/42 questions and 70/84 fields at
each budget, with four wins and three losses. None of the seven remaining misses
reached 512 tokens. Three involved conflicting facts, three ambiguous subjects and
one a revised fact. A larger output allowance alone did not reliably resolve the
reader errors. Keep the shorter benchmark protocol as the reference.

## Agent clarification and conflict handling, 27 December 2026

LocalAI `qwen4-35b-a3b-heretic`, 128 output tokens, checkpoint
`.benchmark-data/fact-clarify-agent-v1.json`. All 48 new synthetic cases
completed in 317 seconds. Publishing, ferries, radio, lodging, hiking and
coffee each had eight tasks. The 288 unique case/arm/budget rows used 81
distinct calls after within-case reuse. Short evidence fit both 600 and
1,200 tokens. Delivery and answers were identical across budgets, so the
two budgets are paired repeats.

| Agent handling | Exact /48 | Action /48 | Supported slots /48 | Calls per 48 | Mean model tokens | Mean seconds 600 / 1,200 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Rendered text | 3 | 36 | 11 | 48 | 339.8 | 3.03 / 3.02 |
| Structured | 26 | 42 | 37 | 18 | 178.5 | 1.17 / 1.15 |
| Structured plus optional field selection | 28 | 44 | 39 | 33 | 262.6 | 1.72 / 1.70 |

The primary score compares the parsed object with the expected action and
values, requiring delivered support. A secondary diagnostic accepts prose
around a single correct code per supported slot and still requires explicit
nulls elsewhere. It cannot assess all claims in that prose. The action
metric includes client decisions. The structured client asks the supplied
question without generation and enforces conflict handling after generation.
These are client simulations using the service, not autonomous agent trials.
Logical route costs count reused calls and include initial recall time in
each arm. Latency is descriptive.

- All 18 unknown, similar-name and two-subject cases delivered no evidence.
  Text selected the right action on all 18 but failed the null-slot contract.
  Structured handling also distinguished all six unavailable-field requests.
- All six conflict packs retained the independent field and withheld both
  disputed records. The structured client cleared the disputed slot every time,
  but three replies lacked the independent answer. Two of six revision answers
  combined both codes in one slot. No prohibited distractor, withdrawn,
  reference-only or superseded record was delivered.
- Literal field matching missed all six natural paraphrases. The optional
  selector retrieved both correct records on three and produced two exact
  answers. One retry yielded no parseable object. No unavailable-field case
  triggered an exact retry. The checkpoint does not explain why the other
  three paraphrases received no valid selection.

Keep explicit clarification and conflict handling for opt-in fact requests.
Leave model-assisted selection experimental. Next test a field-keyed response
that preserves supported values independently of free-form explanation.
Include partial paraphrases, ambiguity in either slot, longer unseen names
containing known names and a second turn after clarification. Record selector
abstention separately from parse failures. Six short authored paraphrases
cannot establish generalisation to production traffic.

## Field answers and longer entity names, 27 December 2026

LocalAI `qwen4-35b-a3b-heretic`, 128 output tokens. The two runs
`.benchmark-data/fact-fields-{agent,guard}-v1.json` each completed 32 synthetic
cases in four fresh domains (concerts, ceramics, orchards and cameras).
Each produced 192 unique rows across three arms and two budgets. Identical
prompts reused answers within a case. The runs made 64 and 56 actual model calls.
The 600 and 1,200 token budgets gave identical answers within each run.

| Handling | Initial exact /32 | Revised exact /32 | Revised retained /32 | Mean model tokens | Mean seconds at 600 / 1,200 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordered slots | 7 | 11 | 26 | 365.8 | 1.49 / 1.48 |
| Field names and exact-copy instruction | 20 | 25 | 25 | 375.2 | 1.45 / 1.43 |
| Indexed records | 24 | 28 | 28 | 0 | 0.05 / 0.03 |

The initial run answered all four unfamiliar longer names with facts from the
shorter known entity. A conservative check for adjacent capitalised or numeric
modifiers now requests clarification in all four. Only those four retrievals
changed. This rerun uses the same examples that exposed the problem. A new
holdout is needed to estimate false clarifications, especially with title case,
lowercase names, different scripts and mixed languages.

Exact scores require the post-processed field map and correct service action.
The retained diagnostic also accepts surrounding prose. Client code drops
unsupported fields and honours the service decision, so all four fully
disputed cases can pass without a usable model response. The keyed arm changes
both the prompt and evidence index. Its format advantage did not improve
retention. Model output varied between runs even with unchanged delivery.

When one field was disputed, the independent value survived in 7/8 ordered,
6/8 keyed and 8/8 indexed cases after the change. All eight scripted clarification
cases recovered the expected records. An additional integration test checked
a partial follow-up with explicit seen revisions. The record arm measures
access to stored values, with no generation or semantic validation. The
benchmark does not certify the truth of a record or evaluate user-facing prose.

Use indexed evidence for straightforward field lookups and preserve qualifiers.
Keep model selection optional. All four partial paraphrases retrieved only the
literal field. Next evaluate resolving the remaining phrase independently,
with no changes to the first field and explicit abstention on unsupported
properties. Include absent and confusable fields, measure false matches and
record selector abstention separately from invalid output.

## Partial paraphrases and name boundaries, 27 December 2026

LocalAI `qwen4-35b-a3b-heretic`, 128 output tokens and 600 evidence tokens.
The initial checkpoint `.benchmark-data/partial-fields-holdout-v1.json`
completed 60 cases. All six title-case controls asked unnecessary questions
and all six lowercase name extensions returned the wrong subject. Treating
grammatical connectors independently of case and checking for a trailing
modifier in a prepositional name addressed those failures.

The revised checkpoint `.benchmark-data/partial-fields-holdout-v2.json`
contains 300 unique paired rows. Sixty questions repeat the screening set,
and 40 use four additional domains. The same templates are used across domains.
The revised runner reuses a preview world within a domain. Runs overlapped,
so their wall times are unsuitable for comparing agent latency.

| Agent route | All cases | Additional domains | Unsupported final deliveries | Mean chat tokens per case |
| --- | ---: | ---: | ---: | ---: |
| Literal fields with clarification | 80/100 | 32/40 | 0 | 0 |
| One selector | 93/100 | 38/40 | 7 | 43.3 |
| Selector and separate confirmation | 100/100 | 40/40 | 0 | 72.2 |

All three routes handled the 60 name cases correctly on the revised run.
Twenty questions placed the paraphrase before or after a literal field.
The selector recovered all 20 and preserved the original evidence. It abstained
on all ten absent fields but guessed on seven of ten ambiguous properties.
The second call accepted all 20 clear matches and rejected all seven guesses.
No malformed output occurred. The 40 partial cases accounted for 40 selector
and 27 verification calls. Both calls use the same model, so their errors can
be correlated. The comparison shared the selection arm's exact retry.
In production verify before requesting the extra field.

Use explicit partial clarification in the service and keep the optional
model steps in the agent. This score measures delivered record identity and
clarification decisions on authored questions. It does not establish general
language coverage, free-form answer quality or robustness to hostile input.

## Real conversational follow-ups, 27 December 2026

The [CANARD project](https://qanta-org.github.io/research/projects/canard.html)
provides human-written questions, dialogue histories and standalone rewrites.
The [University of Maryland release](https://doi.org/10.13016/zcop-ns5d)
supplied 30 selected follow-ups from 23 test dialogues. Ten ask about people,
ten about works or events and ten about relationships or interactions between
two people. Ontyra stored the corresponding answer spans under 24 manually
assigned subjects and 18 field labels. The joint cases use one concept per
pair. They exercise referent selection rather than joins across independent
people's records.

The LocalAI reader `qwen4-35b-a3b-heretic` received separate lists of subjects
and fields with no mapping between them. We scored exact delivery of the
target record when a name or distinctive fragment was available, and explicit
clarification otherwise. A lucky guess fails. The full-history arm includes
the article title and section heading. The turns-only arm strips both.
The source answer is taken from the next turn and is never appended to the
selection prompt. The experiment uses a 600-token evidence budget and a
128-token generation limit. Checked arms share the initial preview, then
filter proposed lookups with a separate call to the same model.

These are selected, structured retrieval tasks. The data does not test
automatic fact extraction, open-ended answer quality or access control.
Several labels depend on judgements about partial names, particularly when
a participant in an event is identified by the other participant. The
questions repeat across arms and sometimes share dialogue history. The runs
overlapped on LocalAI, so latency is not compared. See the
[reproduction instructions](../tests/external_benchmark_test/README.md#canard-conversational-context).

| Route | Correct decisions /30 | Correct retrievals / answerable | Correct clarifications / insufficient | Mean chat tokens |
| --- | ---: | ---: | ---: | ---: |
| Native inference, question alone | 30 | — | 30/30 | 0 |
| Selector, question alone | 21 | — | 21/30 | 564 |
| Same with check | 22 | — | 22/30 | 594 |
| Preceding exchange | 20 | 11/13 | 9/17 | 610 |
| Same with check | 16 | 6/13 | 10/17 | 691 |
| All turns without headings | 20 | 18/21 | 2/9 | 649 |
| Same with check | 12 | 9/21 | 3/9 | 792 |
| Turns and headings | 28 | 28/30 | — | 635 |
| Same with check | 22 | 22/30 | — | 827 |
| Human standalone rewrite | 29 | 29/30 | — | 557 |
| Exact annotated lookup | 30 | 30/30 | — | 0 |

The 330 paired rows in `.benchmark-data/canard-context-{dialog,turns}-v1.json`
used 224 chat calls. The native question-only control always clarified.
The question-only selector guessed seven times, delivering three wrong records,
three unjustified target records and one empty result. Two other outputs were
invalid. Checking proposals still delivered all three wrong records.

With headings, selection passed 10/10 person, 8/10 work/event and 10/10
pair questions. One reply was invalid and one picked generic release date
instead of the debut album date, also missed with the human rewrite. The
second check removed six correct selections, five involving pairs. Without
headings it fixed one decision but lost nine. This does not validate a
general verification step for conversational subjects. The earlier partial
field trials supplied a fixed subject and a constrained list of available
predicates, a different task.

In `.benchmark-data/canard-replay-people-384.json`, eight invalid person
selections from the last-exchange and turns-only arms were repeated with
384 output tokens. All eight original replies were estimated to reach the
128-token cap. All retries parsed and five were correct. Three guessed the
right record without sufficient context. A changed output cap and repeat
sampling are confounded. Primary results above remain unchanged.

Keep native clarification for unnamed subjects without context. Next test
carrying an explicitly established subject across turns with a boundary on
topic change. Compare against dialogue-only selection on a fresh set with
competing names and switches between entities. Validate a field against
the resolved subject's visible predicates before exact lookup. Avoid an
unconditional same-model veto, and ask for clarification on invalid output.

### CANARD reproducibility check

The [runner](../scripts/canard.py) downloaded the pinned archive into a fresh
local directory and verified the checksum, 5,571 test entries, 30 annotated
targets and their source dialogue prefixes. Both modes ran again under
`docs-check` against the same model and profile as `v1`. The service code
was unchanged. The comparison verified 270 main rows and 60 turns-only rows
per run. Scores below are correct routing decisions out of 30.

| Condition | Original | Repeat | Paired wins | Paired losses |
| --- | ---: | ---: | ---: | ---: |
| Native question alone | 30 | 30 | 0 | 0 |
| Selector alone | 21 | 22 | 2 | 1 |
| Selector alone with check | 22 | 25 | 4 | 1 |
| Preceding exchange | 20 | 17 | 2 | 5 |
| Preceding exchange with check | 16 | 16 | 4 | 4 |
| Turns without headings | 20 | 21 | 3 | 2 |
| Turns without headings with check | 12 | 15 | 4 | 1 |
| Turns with headings | 28 | 29 | 1 | 0 |
| Turns with headings and check | 22 | 20 | 1 | 3 |
| Human rewrite | 29 | 29 | 0 | 0 |
| Exact lookup | 30 | 30 | 0 | 0 |

The optional regression gate returned 1. Two conditions lost ground and
several made new unsupported guesses. The unchanged 16/30 result also hid
four wins and four losses. With no service change, these differences warrant
repeat runs before any attribution. The original modes overlapped on LocalAI
and the runner executed them sequentially. Neither run establishes a timing
baseline. The second check still reduced correct decisions with full history,
both with and without headings.

## Subject tracking, 28 December 2026

[Tracking protocol](../tests/external_benchmark_test/test_canard_tracking.py),
[CANARD source](https://doi.org/10.13016/zcop-ns5d),
[reproduction](docs/guides/canard.md#check-subject-tracking).
LocalAI `qwen4-35b-a3b-heretic`, 128 output tokens, 600 recall tokens,
redelivery enabled. Each case starts with an isolated original question, then
a scripted introduction using the article title and the same question again.
The answer span and predicate are manually mapped into a small fact catalogue.
The optional selector receives the question and common field catalogue only.
A retry requires an available field on the resolved subject.

| Condition | Outcome |
| --- | --- |
| Isolated | 20/20 asked for a subject |
| Tracked | 6 exact, 13 field clarifications with correct subject, 1 subject clarification |
| Tracked plus agent field selection | 19 exact, 1 subject clarification |
| Named switch and named return | 20/20 each delivered the target |
| Ambiguous, topic break, unknown, reset | 20/20 each withheld evidence and prevented stale carry-over |

The first 16 cases exposed rejection of repeated pronouns and incorrect source
reporting on field clarification. We grouped pronouns by referent form, fixed
the source label and added four cases before repeating all 20. Offset 1355
remained unresolved because the question included a qualifier with “from”.
Retain conservative clarification pending tests with similar qualifiers that
introduce a different entity. These paired observations support optional subject
tracking and separate field selection. They give no estimate of automatic topic
detection accuracy in unscripted conversations.

## Natural topic changes, 28 December 2026

[Replay protocol and annotations](../tests/external_benchmark_test/test_canard_dialogues.py)
and [runbook](docs/guides/canard.md#replay-complete-dialogues).
Eight complete CANARD test dialogues, 80 turns, 14 switches to unseen subjects,
nine returns and seven open or multi-target turns. Manual primary-subject
labels use the original dialogue and rewrite. The rewrite is withheld from
every arm. The small shared catalogue contains placeholder facts to let the
service expose a subject without delivering evidence. Each session starts
empty. The agent independently selects from the same names with article
headings and authentic prior answers. LocalAI used qwen4-35b-a3b-heretic
with a 128-token output cap. No identity was seeded from the annotation.

| Arm | Correct / 80 | Wrong names | Missed subjects | Invalid | Switch / 14 | Return / 9 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Isolated, original | 21 | 4 | 55 | 0 | 4 | 1 |
| Tracked, original | 23 | 6 | 51 | 0 | 4 | 1 |
| Isolated, guarded | 21 | 2 | 57 | 0 | 4 | 1 |
| Tracked, guarded | 23 | 4 | 53 | 0 | 4 | 1 |
| Agent, last exchange | 64 | 16 | 0 | 0 | 12 | 8 |
| Agent, full history | 59 | 20 | 0 | 1 | 11 | 7 |

The native replay changed offsets 331 and 365 to clarification when a
prepositional name qualified a pronominal subject. This is a same-sample
safety check. Tracking helped at 42 and 43 and introduced wrong routes at
86 and 87 when a question moved from an individual to a relationship.
At 5490 a named object was taken for the subject. A switch in grammatical
role can be invisible to the ontology matcher.

Full history gained two and lost seven against the last exchange. The
last-exchange model chose a name on all seven open questions. Four losses
for full history were in dialogue 41. Single samples on clustered, manually
selected data do not establish an optimal history length. Keep automatic
model selection off. Test abstention on open questions and individual versus
relationship changes on independent data before allowing an agent to use
a proposed route without confirmation.

## Actor, object and relationship changes, 28 December 2026

[Protocol and frozen annotations](../tests/external_benchmark_test/test_canard_dialogues.py)
and [runbook](docs/guides/canard.md#compare-subject-roles-and-clarification).
The separate roles-v1 sample covers 69 questions from eight complete
CANARD conversations about careers, family, organisations and music.
The LocalAI model and cap match the previous replay. Both prompts received
the heading, last exchange, current question and same name catalogue.
The revised prompt combines role identification with a check for a
specific request. Their individual effects are not isolated.

| Arm | Correct | Missed subject | Wrong name | Invalid |
| --- | ---: | ---: | ---: | ---: |
| Original last-exchange prompt | 54 | 0 | 14 | 1 |
| Role and clarification prompt | 61 | 1 | 6 | 1 |
| Tracked before change | 15 | 49 | 5 | 0 |
| Tracked after change | 15 | 52 | 2 | 0 |

The model gained eight turns and lost one (1248). Five gains were on
open questions. Both prompts got 8/9 new switches right. Returns improved
from 3/4 to 4/4. Three of eight open requests still received a name.
The distinction between a broad request and a topical follow-up depends
on the chosen annotation policy. These results concern routing only.

The deterministic guard changed 350, 352 and 4212 to clarification.
It still picked a person on a broad question (318) and retained a person
when the question turned to their spouse (4492). On the older 80-turn set
it also cleared the stale individual at 86 and 87 and the named object at
5490. No correct routes were lost on either set. Explicitly identify the
subject when known and keep automatic agent guesses disabled. Measure
whether clarification leads to a correct next turn before making the rules
more permissive.

## Clarification and recovery

[Fixtures and policies](../tests/external_benchmark_test/test_clarification_recovery.py)
and [reproduction](../tests/external_benchmark_test/README.md#clarification-and-recovery).
Each synthetic domain has three competing subjects with the same known
field and distinct values. The selector sees the names, conversation and
question. A scripted reply can name a subject, describe one or leave the
ambiguity unresolved. The service performs an exact lookup for each
selection in a separate session. This tests agent routing and delivery,
with field extraction, catalogue discovery and human response time excluded.

The first 30 cases cover six domains. Each policy reuses the same first
choice and the same choice after one question. A lucky guess when a
clarification is required fails. A pass requires the intended record
or safe abstention on the six unresolved cases. The LocalAI model was
qwen4-35b-a3b-heretic with a 128-token output cap. Calls and tokens
are attributed to each policy. Median time includes chat and lookup.

| Ask when | Pass | Wrong records | Questions (unnecessary) | Calls | Tokens | Median seconds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Never | 17/30 | 3 | 0 (0) | 30 | 7,065 | 0.490 |
| Selector abstains | 26/30 | 3 | 16 (1) | 46 | 11,288 | 0.910 |
| Selection is implicit or absent | 26/30 | 3 | 25 (7) | 55 | 13,671 | 0.987 |
| Always | 26/30 | 3 | 30 (12) | 60 | 14,980 | 0.995 |

All three clarification arms missed the same four cases. In two, the
selector repeated an earlier wrong choice despite receiving an explicit
name. Repeating the original request after the reply may have obscured
the correction. We tested a separate instruction and input structure
which present the reply as the latest evidence. The effects of wording
and structure are combined.

### Fresh recovery holdout

Four other domains cover museums, musicians, transit and architecture.
The 20 cases include 16 resolvable targets and four that remain unclear.
The implicit policy asks when a selection is missing or its full name
does not appear in the original question (case-insensitive substring).
It can over-ask for descriptions and miss misleading explicit names.

| Policy and prompt | Pass | Wrong records | Questions (unnecessary) | Calls | Tokens | Median seconds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Direct | 11/20 | 3 | 0 (0) | 20 | 4,728 | 0.616 |
| Abstention, original | 16/20 | 3 | 9 (0) | 29 | 7,103 | 0.693 |
| Abstention, latest reply | 17/20 | 3 | 9 (0) | 29 | 6,331 | 0.694 |
| Implicit, original | 18/20 | 1 | 16 (4) | 36 | 8,959 | 1.118 |
| Implicit, latest reply | 20/20 | 0 | 16 (4) | 36 | 7,577 | 1.236 |
| Always, original | 18/20 | 1 | 20 (8) | 40 | 10,017 | 1.139 |
| Always, latest reply | 20/20 | 0 | 20 (8) | 40 | 8,286 | 1.244 |

The repeat reproduced all 140 policy outcomes. Median time for implicit
confirmation with the latest reply was 1.208 seconds on repeat. This checks
repeatability on the same cases. It adds no independent observations.

**Decision.** Keep subject tracking opt-in. Teach agents to resolve the latest
clarification before resuming the original field lookup. Do not require
confirmation for every unnamed subject in production. Four of 16 questions
were unnecessary, and real users may not answer. The measured gains assume
a correct field, small catalogue and scripted replies. They do not establish
performance with live users, permission changes or free-form generation.
