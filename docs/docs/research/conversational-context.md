---
title: When to ask for clarification
---

## Decision

Keep resolution of **who or what the question refers to** separate from
**which property it requests**. An agent can use established context to
identify a subject. Without enough evidence it should ask. The daemon matches
names and fields deterministically. The model experiments below run in the
benchmark client.

## Partial and ambiguous questions

When one field matches, retain its evidence and put unmatched parts of
a compound question in `fact_resolution.unmatched`. Offer a bounded list of
other visible field names. An agent can then ask a narrower question or try
one exact lookup. For example, a request for a tent's weight may refer to
packed weight or trail weight. Picking either without a qualifier is a guess.

A 60-case screening run exposed two errors. Capitalised connecting words
caused six unnecessary clarifications. Six lowercase name extensions matched
the shorter entity. Checking connectors and possible name extensions fixed
these examples. This English heuristic can still miss unfamiliar constructions.

The revised synthetic run included the original 60 and 40 questions in four
additional domains. Literal matching passed 80/100. A selector recovered all
20 partial paraphrases but guessed on seven ambiguous properties, scoring
93/100. A separate same-model check rejected all seven and passed 100/100.
The subjects were already resolved and the options came from that subject.
The additional domains used the same templates.

## Does checking help with conversational subjects?

[Elgohary, Peskov and Boyd-Graber (2019)](https://aclanthology.org/D19-1605/)
paired follow-up questions with human-written standalone rewrites. We selected
30 questions from 23 dialogues in the [CANARD test split](https://doi.org/10.13016/zcop-ns5d).
Ten ask about people, ten about works or events and ten about relationships or
interactions. We assigned subject and field labels to source answer spans.
A relationship is one joint concept in this test.

A pass means retrieving exactly the annotated record when the subject can
be identified, or explicitly asking for clarification when it cannot. Guessing
the right record still fails. The number of answerable questions changes with
the evidence available to the agent.

| Context supplied to the selector | Correct lookups | Correct clarifications | Total | With second check |
| --- | ---: | ---: | ---: | ---: |
| Question alone | — | 21/30 | 21/30 | 22/30 |
| Preceding exchange | 11/13 | 9/17 | 20/30 | 16/30 |
| All turns without headings | 18/21 | 2/9 | 20/30 | 12/30 |
| All turns with article and section headings | 28/30 | — | 28/30 | 22/30 |
| Human standalone rewrite | 29/30 | — | 29/30 | — |

Three controls explain the decision.

* Native inference asked for clarification on all 30 isolated questions.
  The model guessed seven times and delivered three wrong records.
* Exact annotated lookup retrieved 30/30. One selection error persisted even
  with a human rewrite. The model chose a generic release date when the
  record was indexed by debut album release date.
* Without headings the second check saved one decision and lost nine.
  With headings it rejected six correct choices, five involving pairs.
  The field experiment does not justify a universal veto on subject selection.

Eight invalid person selections were replayed with 384 output tokens instead
of 128. All parsed and five passed. The others guessed from insufficient
context. Repeat sampling also changed, so the cap alone cannot explain the gain.

## Limits

The catalogue was small and supplied by the benchmark. These results cover
record selection. They leave automatic fact extraction, joins, free-form
answer quality and open-world topic changes untested. The same questions
recur across conditions. Treat the differences as paired diagnostics.

## Following an explicitly named subject

We selected 20 additional CANARD questions outside the 30-question reference
set. Each followed a scripted turn naming the article subject. In isolation,
all 20 questions prompted clarification. With [tracking](../guides/knowledge.md),
Ontyra delivered six correct records, kept the correct subject and requested
a field on 13, and asked for the subject once. A separate LocalAI field selector
resolved all 13 field requests, bringing correct delivery to 19/20. The
remaining question contained a prepositional qualifier that the rule rejected.

All 120 scripted checks passed across six conditions covering switches,
returns, competing names, topic breaks, unknown names and resets. These
checks exercise explicit boundaries. They do not measure spontaneous topic
changes. The questions were selected by hand and four were added after
inspecting repeated pronouns. Use this as a regression diagnostic.

[Reproduce the comparison](../guides/canard.md) or read the
[experiment notes](https://github.com/Firefox2100/ontyra/blob/main/docs/benchmark-context-results.md).

### Repeating the reference run

A second LocalAI run with the same service code kept exact lookup at 30/30
and the human rewrite at 29/30. With headings, selection changed from 28 to
29 and checked selection from 22 to 20. Checked selection on just the last
exchange stayed at 16, hiding four gains and four losses. Inspect paired
cases and repeat a suspected regression before changing a default.

## Whole-dialogue replay

The scripted introductions made it unusually easy to establish a subject.
[Replaying eight complete dialogues](../guides/canard.md#replay-complete-dialogues)
exposed a different failure. A named person can be the employer in a question
about someone else. When a third-person pronoun precedes a name introduced
by a preposition, inferred lookup now asks for clarification. On the same
80 turns this removed two wrong routes without losing a correct one.

| Input | Correct routes including appropriate clarification | Wrong names | Missed subjects | Invalid |
| --- | ---: | ---: | ---: | ---: |
| Current question after guard | 21 | 2 | 57 | 0 |
| Tracked questions after guard | 23 | 4 | 53 | 0 |
| LocalAI with heading and last exchange | 64 | 16 | 0 | 0 |
| LocalAI with heading and all earlier exchanges | 59 | 20 | 0 | 1 |

The agent had access to answers the daemon never saw. Only compare history
length within each pair. The last-exchange selector guessed on all seven
open questions. Four of its seven gains over full history came from one
dialogue. These observations support keeping agent selection optional and
checking ambiguous requests before using a proposed subject. A relationship
or an object introduced in an answer may need a different subject even
when the user never names one.

## Subject roles and clarification

In [eight other conversations](../guides/canard.md#compare-subject-roles-and-clarification)
we held the heading, last exchange and catalogue fixed. Asking the agent
to distinguish the actor from other participants and to check whether
the user wanted a specific fact improved routing from 54 to 61 of 69.
Wrong subjects fell from 14 to six. The revised prompt clarified five of
eight open requests. It also declined one answerable question. Both
prompts produced one invalid response each.

The service now withholds an inferred name when it may be the object of
a pronoun-led action. It also requests an explicit subject on reciprocal
follow-ups. On these 69 turns tracked wrong names fell from five to two,
with 15 correct routes unchanged. The earlier 80-turn replay went from
four wrong names to one, preserving 23 correct routes. These checks reduce
misrouting by asking more questions. The agent still needs to establish
who is involved, especially when the subject shifts to someone's relative.

## Recovering after clarification

Resolve the latest user reply first. If it corrects the subject, use the
corrected identity with the original field and check the new lookup result.
If several subjects still fit, explain the ambiguity and withhold the fact.

After a 30-case pilot, we tested 20 fresh synthetic cases twice on LocalAI.
When the agent confirmed implicit selections, giving the reply priority
improved successful outcomes from 18 to 20 on both runs. The 20 successes
included 16 exact records and four justified abstentions. This took 16
questions, four unnecessary. Asking every time gave the same outcome at
higher cost. We kept the policy experimental because the replies were
scripted and the field and candidate list were supplied.

See [paired results and costs](https://github.com/Firefox2100/ontyra/blob/main/docs/benchmark-context-results.md#clarification-and-recovery)
and [reproduction commands](https://github.com/Firefox2100/ontyra/blob/main/tests/external_benchmark_test/README.md#clarification-and-recovery).
