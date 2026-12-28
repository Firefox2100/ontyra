---
title: Measuring a change
---

## Decision

A change to retrieval, ranking or ingestion is judged by where the memories that should have
arrived were lost, not by one score. Every expected memory that did not arrive is labelled with
the first stage it failed: never written (*absent*), stored but not available to this request
(*ineligible*), not found by any lane (*not retrieved*), found and then cut by fusion or packing
(*dropped*), or delivered and not used by the reader (*not used*). A retrained reranker is
reported with a paired interval for its change on the trusted requests, not compared with a fixed
number.

## The problem

A recall or answer score mixes failures that need different fixes. A better ranker cannot return
what was never written, and better retrieval does not help a memory that a scope rule hides. Two
systems compared on one score can differ in several stages at once, and the comparison then says
nothing about any of them.

A single number for "how much a change has to move to count" has the same flaw. Ours was the
spread of three training seeds on one dataset. It described that experiment, not the uncertainty
of a later one.

## What we do

- **The recall benchmark** labels each missing memory with the stage it was lost at. Its probe
  records whether the engine's own lanes, at their normal candidate limits, found the memory. A
  run reports counts per stage.
- **The knowledge evaluation** does the same through the API for each answer it expected:
  - *absent*: no memory holds the answer;
  - *ineligible*: only a superseded or retracted memory holds it;
  - *not retrieved* or *dropped*: `consult` misses it at its largest limit, or returns it there
    but the budget cuts it;
  - *not used*: with an answering model, the model saw it and left it out.
- **A reranker retrain** records, for each trusted request, its reciprocal rank before and after.
  The gate's detail gives the mean change with a seeded 95% bootstrap interval. The before/after
  pairs are resampled together, and whole groups at a time when requests are grouped. The run note
  says when that interval includes no change.
- **The decision rule is unchanged.** A version still passes when it loses less than the tolerance.
  The interval tells the person activating it how sure the change is.

## Evidence

- *What Should an Agent Remember? Disentangling Retention from Retrieval in Bounded-Memory
  Evaluation* ([arXiv 2610.00366](https://arxiv.org/abs/2610.00366)) crosses retention rules with
  selection rules on the same seeded episodes:
  - no selection rule exceeded what its retention rule kept;
  - holding access fixed, query-aware selection gained about 15 points of recall, where the
    earlier mixed comparison had reported about 69;
  - the authors conclude that evaluations should hold access fixed and report retention and
    selection separately.

  Our stages make the same split inside one store.
- *Harness the Memory: A Holistic Evaluation of Memory Substrates in Memory Agents*
  ([arXiv 2608.15008](https://arxiv.org/abs/2608.15008)) finds that no single memory substrate
  dominates. Broad retrieval helps long-context factual QA, while excessive retrieval can harm
  sequential decision-making. A change has to be judged on the kind of task it serves, not on one
  aggregate.
- *Accounting for Variance in Machine Learning Benchmarks*
  ([arXiv 2103.03098](https://arxiv.org/abs/2103.03098)) shows that data sampling, initialisation and
  hyperparameter choice each move results markedly. Its first recommendation is to randomise as
  many of these sources as possible when comparing two methods. A fixed spread taken from one
  setup is not a substitute for that.

## Where the evidence is thin

- **Only one source of variation is covered.** Our interval resamples the test requests, so it
  covers how those requests were drawn. It does not cover the training seed or other training
  choices, which the variance paper counts as just as important. Training several seeds is done
  only when an interval sits on the promotion boundary, because each run costs minutes of GPU time.
- **The groups are approximate.** The trusted requests are the first query of each held-out
  benchmark case, which makes them roughly independent scenarios. They still share worlds, so the
  interval may be somewhat too narrow.
- **The stages are inferred, not traced.** The knowledge evaluation finds an answer in stored
  memories by substring, through the API. Wording that differs from the expected strings counts as
  absent. In a store too large to list, an answer no search finds is *unknown*, not *absent*.
- **The papers are not about Ontyra.** The retention paper's environment is synthetic streams with
  a fixed memory size, and the substrate paper compares whole agent systems. Neither measured a
  daemon like this one.

## Revisit if

- **Mostly one stage.** If, over many runs, nearly all losses fall into one stage, the labelling
  costs more than it tells.
- **Feedback retrains are routine.** Then the gate should also apply non-inferiority limits to
  must-follow cases.
- **Traces can say why.** If recall traces come to record why each candidate was dropped, the
  benchmark should read that rather than infer the stage.

[Reproduce the conversational recall test](../guides/canard.md) to compare paired gains, losses and unsupported lookups.
