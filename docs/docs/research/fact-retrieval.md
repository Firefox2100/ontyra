---
title: When to retrieve a fact by name
---

## Decision

Use [hybrid recall](./hybrid-retrieval.md) for open questions. When the caller
knows the subject and fields, it can request an exact lookup. For a named
subject in a question, it can opt into matching visible fields and ontology
aliases. Ordinary recall keeps its existing ranking and packing defaults.

Consider a question about a venue and start time. Two current notices disagree
about the time but agree on the venue. An agent can cite the venue and ask
which schedule is current. Picking the highest-ranked notice would silently
decide which time to trust.

## Where the evidence went

[LongMemEval](https://arxiv.org/abs/2410.10813) separates indexing, retrieval
and reading. We used that distinction to [measure where evidence was lost](./measuring-changes.md).
The numbers below are Ontyra experiments with LocalAI. They use our scoring
rules and are not scores reported by the dataset authors.

* **Indexing.** One input of 5,069 tokens overflowed a 4,096-token embedding
  endpoint even when sent alone. Reducing batch size could not fix that case.
  The adapter now embeds bounded windows and pools their vectors by source byte
  count, preserving the source text and offsets. All 76 oversized turns in a
  23,697-turn scan produced vectors. Pooling can dilute a small detail. Follow
  the [context and reindexing guidance](../guides/embeddings.md#limiting-embedding-inputs).
* **Ranking.** On the 500-question reference run, the reader passed 39 questions
  without memory, 211 with recall and 354 with supplied evidence. Of the 155
  cases where supplied evidence won, 112 lost a labelled record at the ranking
  cutoff. That made the cutoff worth testing. Widening it on a separate
  24-question full-history holdout added candidates on 12 questions and no
  labelled evidence. Both strategies passed 12/24 at both budgets.
  The [repeat run](https://github.com/Firefox2100/ontyra/blob/main/docs/benchmark-refresh-research.md#final-assessment)
  scored 38, 210 and 352 respectively. Of 160 wins with supplied evidence,
  115 lost a labelled record at the cutoff. Both runs precede opt-in fact lookup.
* **Packing.** In a 36-case trial, skipping oversized records gained two
  judge-scored answers at 1,200 tokens and none at 600. It also increased
  irrelevant material at both budgets. Skipping and selective backfill remain
  opt-in. The rendered evidence budget and the embedding input limit apply
  at different stages.
* **Shared evidence.** In a separate 24-case mixed-access test, a common
  ranking of owned and shared evidence answered 24/24 at both budgets.
  Reserving space for shared records scored 21/24 and 23/24. All 96 revoked
  variants passed checks including model inputs, traces and delivered records.
  Keep the common ranking. Exact fact lookup only supports owned and global facts.

See the [optimisation log](https://github.com/Firefox2100/ontyra/blob/main/docs/benchmark-optimization-plan.md)
and [experiment notes](https://github.com/Firefox2100/ontyra/blob/main/docs/benchmark-context-results.md)
for the splits, controls and limitations.

## Why exact lookup and excerpts are separate options

The storage query narrows candidates by visible owner, subject and predicate.
The service checks revision state and applicability again. For a single-valued
field it applies precedence, then withholds distinct remaining values **before**
checking previous delivery or fitting the pack. Otherwise a small budget could
make a conflict disappear. An omitted record may already have been shown.
A missing field has no applicable match. Those require different follow-ups.

In 30 synthetic questions with reliable subject IDs and fields, a pass required
the answer and supporting record. Each column shows whole answers out of 30.

| Route | 600 evidence tokens | 1,200 evidence tokens |
| --- | ---: | ---: |
| Ordinary recall | 4 | 10 |
| Exact, full records | 12 | 30 |
| Exact, source-linked excerpts | 24 | 30 |

Excerpts recovered 12 long or revised pairs at 600. At 1,200 the full records
already fit. This is why the option preserves source offsets and falls back to
full text when the match is uncertain. Check the full revision if a condition
elsewhere could change the answer.

On 42 separate questions with ontology aliases, inferred excerpts returned the
expected record set 42 times but the reader produced only 34 strictly correct
answers. The agent interface now indexes delivered revisions by field in
`fact_resolution.evidence`. In a subsequent 32-case trial, reading the indexed
values preserved the independent value in all eight single-conflict cases.
A field-keyed model prompt preserved six. A copied value still needs its source,
qualifications and vetting status.

See [the lookup interface](../guides/knowledge.md) and
[the limits of conversational inference](./conversational-context.md).

## What happens before and after lookup

**Session passages.** `index_session_passages` checks that every selected
episode belongs to the caller and the same session. It proposes passages
with a session offset and references to the contributing episodes. In a
40-case test at 1,200 tokens, passages retained a reference fact in 10/20
authorised cases, whole sessions in 0/20. Fusion alone, BGE, Kev and both
models recovered the same ten cases. Mean evidence cost ranged from 538
tokens with fusion to 1,053 with both. This is a measure of fact overlap.
It gives no assurance that the reader used the fact correctly.

**Authorisation.** In the larger MemArena trial, overflow skipping raised
fact-bearing delivery from 11/71 to 29/71 authorised cases. Both policies
passed 361 denied, ungranted or revoked states each. Even the better policy
missed most authorised evidence. Keep checking positive delivery alongside
[denial and revocation](../guides/sharing.md).

**Time and revisions.** Recall passed 27/133 temporal questions and 34/78
knowledge updates in the reference run. With supplied evidence the scores
were 69/133 and 64/78. The temporal comparison changed the question clock,
dated evidence and output limit together. The benchmark now includes a
dated reference. Default date rendering stays unchanged.

**Citation support.** With identical preference evidence and a fixed rubric,
plain text, structured blocks and blocks with citations each passed 14/16.
Checking a citation ID verifies that the reader named a record. It cannot
verify that every relevant condition survived. In 23 manually reviewed
claim lists, an exact-quote audit found none of five omissions. The original
audit identified three but flagged 16 of 18 complete lists. The benchmark
keeps the whole-recommendation verifier. Neither audit is a reliable gate.
See the [prompt and citation trials](https://github.com/Firefox2100/ontyra/blob/main/docs/benchmark-optimization-plan.md#phase-5-scoring-and-answer-use).
