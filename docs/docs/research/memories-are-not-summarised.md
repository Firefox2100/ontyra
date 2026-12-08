---
title: Memories are not summarised
---

## Decision

A memory is stored as the statement that was written, with its evidence. Ontyra does not rewrite
a set of memories into a summary and keep the summary instead. Anything shorter than the record
(a digest in a recall pack, a heading in an overview) is derived from it, points back to it, and
can be thrown away and rebuilt.

## The problem

An agent's memory grows faster than its context window. The usual answers are to drop the oldest
items or to compress many items into one running summary. Dropping loses facts. A summary loses
the individual facts too, and cannot be corrected: once ten statements are one paragraph, you can
no longer retract or supersede just one of them, or show where it came from.

## What we do

Records are authoritative; recall returns short items and the full record is one call away
(`get` with `expand`, or `consult`). Search documents, embeddings and any digest are derived and
rebuildable. The daemon never produces a summary of memories. This is why a summarising
maintenance task does not exist.

## Evidence

- Tam et al., [*Demystifying the Autoresearch Harness*](https://arxiv.org/abs/2611.28244) (2026)
  compared ways of fitting a long history into a fixed 32K window. A rolling summary
  ("compaction") gave +0.3% on average over simply dropping the oldest attempts. Keeping a short
  digest of every attempt, with any of them expandable in full ("folding"), gave +8.6% and was
  best in all six model and benchmark settings. It kept records of 42 past attempts in view
  against 6 for truncation, at the same token cost as compaction. The authors conclude that
  reducing context is not enough: the representation must keep individual records reachable.
- Wang, [*Less Context, More Accuracy*](https://arxiv.org/abs/2606.09900) (2026) writes episodes
  losslessly and derives facts from them afterwards. Its ablation found that a facts-only read path
  loses recall and that adding retrieved raw chunks recovers the detail.
- Qin et al., [*Episodic-to-Semantic Consolidation Without Identity Drift*](https://arxiv.org/abs/2607.01988)
  (2026) treats the semantic layer as a deterministic function of an append-only log, so it can be
  recomputed and audited.

## Where the evidence is thin

The first paper studies an agent's own repeated attempts at coding tasks, not a user's long-term
statements, and it did not test interactive agents such as Claude Code or Codex. The second is a
single-author preprint evaluated on LongMemEval. None tests this on a store like Ontyra's.

## Revisit if

A benchmark on our own store shows a summary of a cluster answering questions that the individual
records, retrieved, do not.
