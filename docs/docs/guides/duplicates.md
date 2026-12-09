---
title: Finding duplicates
---

Memories pile up. An agent that did not look first can store a rule that is already there, worded
differently, and recall then spends your token budget on both. `POST /v1/consolidation/scan` (the
`find_duplicates` MCP tool in the `full` profile) reports them. It only reads: nothing is merged,
superseded or retracted. You resolve a cluster with an ordinary proposal; [maintenance
tasks](./maintenance.md) queue the clusters and record what was decided.

```bash
curl -s localhost:8787/v1/consolidation/scan -H 'content-type: application/json' -d '{}'
```

## What it reports

- `duplicates`: clusters of memories of the same kind that say the same thing, oldest first.
  `keep` is the oldest; supersede or retract the others (or merge their wording into it) with a
  `supersede` or `retract` proposal.
- `updates`: a pair that is the same statement with a changed value (PostgreSQL 14 and 16, a
  300 EUR limit and a 500 EUR one). That is not a duplicate: the newer one probably supersedes the
  older, and merging would lose the change. The two are told apart by the numbers, versions and
  dates they contain.
- `scanned`, `unembedded` (memories without a vector, skipped), `rejected` and `model_errors`
  (see below).

A scan looks at your own memories and the global ones, never pairs a memory with one of another
owner, and compares only memories of the same kind that apply in a common place (anchors that
contain one another, or none).

## How a pair is judged

1. **Candidates** are the nearest neighbours of each memory in the embedding index, with a cosine of
   at least `ONTYRA_CONSOLIDATION__CANDIDATE_COSINE` (0.70): the memories that express the same idea.
   A second, optional source (`LEXICAL_NEIGHBOURS`, off by default) adds memories that share words
   that are *rare in your store* (an IDF-weighted overlap of at least `LEXICAL_FLOOR`, 0.5; words
   in more than `COMMON_WORD`, 5%, of the memories are ignored), meant to reach a paraphrase that
   sits behind a crowd of near-identical siblings such as the rows of a table. Words alone never
   make a candidate: it must also be close in meaning. It is off because it did not help: on a copy
   of a real store (1,131 memories) it found no duplicate the index had missed and added two wrong
   ones (two datasets that share the same table values), and the benchmark gives identical results
   without it. Turn it on only if you have a case it fixes.
2. **A pair must be about the same thing.** When both memories name concepts (`about`), they must
   share one. A module and the chip it carries, or two boards of one family, state the same kind of
   fact with different values, and neither replaces the other, so they are never a duplicate or an
   update of each other. Two entries read out of one document are rows or sections of it, not an
   older and a newer statement, so they are not updates either.
3. **Without a decision model**, a candidate is a duplicate when its cosine reaches
   `ONTYRA_CONSOLIDATION__DUPLICATE_COSINE` (0.85).
4. **With a decision model** ([System One](../reference/configuration.md), the same
   `ONTYRA_DECISION__*` settings as recall), it is asked in both orders whether the two say the same
   thing; a candidate is a duplicate when both answers reach `ONTYRA_CONSOLIDATION__CONFIRM` (0.85).
   The two orders are asked one after the other and a refused or failed request is tried again
   (`RETRIES`, `RETRY_WAIT`): a server with a small admission queue answers 503 to requests that
   arrive together. A pair it cannot answer is judged by the cosine rule and counted in `model_errors`; one it
   rejects is counted in `rejected`. It is asked about at most `MAX_JUDGED` (300) pairs per scan,
   the most alike first; `unjudged` says how many were left.
5. **A repeat scan asks only what is new.** The model's answer for a pair is stored (the lower of
   its two answers, per model; schema migration 0005) and read back by the next scan, counted in
   `cached`, so a pair costs one model call once, and the budget above counts new questions only.
   A changed `CONFIRM` applies to the stored answers at once; another model starts over, and a scan
   removes the answers of a model no longer in use and those about revisions that are no longer live.

The scan reads every memory, a batch at a time (`BATCH`), up to `MAX_MEMORIES` (20,000).

## Agreement across subjects

When two memories about different things make the same claim with the same values (the module's
sleep current is the chip's), the scan reports it as a *corroboration*, and `detect` records a
`corroborates` link between the two revisions, once. Nothing is merged and recall does not read the
link yet; it is kept so that it can be used later. An agent can also add one with a `link`
operation.

The model is advice, never the last word, and its answers are not fed back into any trained model.
The cosines suit `qwen3-embedding-8b`; recalibrate them for another embedder.

## How well it works

Measured on the benchmark world (`tests/benchmark_test`: 47 planted duplicates among 429
memories, 11% restated by hand as light edits or full paraphrases) with `qwen3-embedding-8b`:

| Judged by | Duplicates found | Precision |
|---|---|---|
| cosine ≥ 0.90 | 40 of 47 | 1.00 |
| cosine ≥ 0.85 (the default) | 45 of 47 | 1.00 |
| cosine ≥ 0.80 | 47 of 47 | 0.86 (8 false pairs: `molarity`/`molality`, `pay in 30`/`pay in 45 days`, …) |
| `kev-9b` confirming candidates ≥ 0.70 | 45 of 47 | 1.00 (it rejected 45 candidate pairs) |

So a well-chosen cosine threshold does as well as the decision model on this world, and the model's
advantage is that the result does not depend on that choice: a threshold that is a little too low
costs precision, a little too high costs recall, and the model avoids the trade. The thresholds
were tuned on this one world with one embedder, so check them on yours.

Reproduce: `BENCH_PROFILES=profiles.json uv run pytest tests/benchmark_test/test_consolidation.py`
(a profile sets the embedder, an optional `decision` model and `consolidation` thresholds).
