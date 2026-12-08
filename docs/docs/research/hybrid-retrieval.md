---
title: Hybrid retrieval
---

## Decision

Recall scores candidates with a lexical signal (BM25) and a dense signal (embeddings), applies
lifecycle, location and qualifier rules, and optionally blends a reranker. Neither signal is used
alone, and neither is dropped when a real embedding model is configured.

## The problem

Embeddings find paraphrases but blur exact identifiers, versions and rare terms. Keyword search
does the opposite. A memory store contains both kinds of query.

## What we do

The `fusion` engine over-fetches each lane, filters, then scores
`alpha * lexical + (1 - alpha) * dense`. With the built-in hash embedder, which is lexical, the
`legacy` engine is used instead.

## Evidence

- Wang, [*Less Context, More Accuracy*](https://arxiv.org/abs/2606.09900) (2026) fuses dense,
  lexical, graph and recency signals and states that its accuracy gain depends on the read path
  being hybrid. Its facts-only path lost recall.
- [*Agent Zero Memory*](https://arxiv.org/abs/2608.29606) (2026) runs a tool-using loop over
  hybrid embedding and lexical search in each of its three memory systems and reports
  state-of-the-art results on LongMemEval and LoCoMo.

## Where the evidence is thin

Neither paper isolates "hybrid versus dense alone" on a store like ours. Our own benchmark
(hash embedder: legacy beat fusion, 179 against 144 of 362 cases; with a real embedder fusion is
the default) is what picked the engine per embedder, and the thresholds were calibrated for one
model.

## Revisit if

A calibration run on a new embedding model shows the lexical lane adding nothing.
