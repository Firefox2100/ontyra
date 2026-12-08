---
title: Recall is small and may stay silent
---

## Decision

A recall result is packed to a token budget, with directives first and a count of what was left
out. When nothing is relevant enough it returns nothing, and it never repeats what the session
already received.

## The problem

Handing the model everything it might need makes it worse at using what it does need, and costs
tokens on every turn. Padding a weak answer is worse than saying nothing.

## What we do

Candidates must pass an abstain threshold, then fall within a margin of the best score. A session
ledger suppresses redelivery. A briefing carries the complete applicable directives and not more.

## Evidence

- Wang, [*Less Context, More Accuracy*](https://arxiv.org/abs/2606.09900) (2026) answers from a
  retrieved slice of about 9.6k tokens and scores 83.6% on the 500-question LongMemEval-S, against
  73.2% for replaying the full 79k-token history, with about 8 times fewer tokens. The authors also
  warn that memory benchmarks are reported on inconsistent harnesses.
- Singh, [*When Does Belief-Based Agent Memory Help?*](https://arxiv.org/abs/2606.22030) (2026)
  documents a 27.5-point gap between strict token F1 and a generous LLM judge on identical LoCoMo
  outputs, a reason to distrust any single accuracy figure.
- [*Agent Zero Memory*](https://arxiv.org/abs/2608.29606) (2026) abstains rather than guesses and
  gives an intent gate so self-contained turns add no retrieval latency.

## Where the evidence is thin

The accuracy gain comes from one single-author engine on a conversation benchmark. The abstain
threshold in Ontyra is calibrated per embedder and is only as good as that calibration. We
measured that a score threshold cannot separate near-miss absent questions from answers, so the
agent loop, not a threshold, is what says "not stated".

## Revisit if

A new embedder or reranker changes the score distribution. Re-run calibration first.
