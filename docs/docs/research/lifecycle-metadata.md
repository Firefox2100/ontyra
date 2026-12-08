---
title: Lifecycle metadata on every memory
---

## Decision

Every memory carries validity, expiry, supersession and scope as first-class fields, and recall
applies them before it ranks. Facts are superseded when they change; relevance, not truth, decays
by kind (an old event matters less, an old directive does not).

## The problem

A store of flat records grows without bound, and retrieval precision falls as stale or replaced
statements compete with current ones.

## What we do

Each revision has a kind, validity window, expiry, scope (`contextual` or `universal`) and status.
Recall filters on them (valid now, not expired, not superseded) and the maintenance tasks flag
memories that are about to expire.

## Evidence

- Fortunate Recall, [*Ontology-Driven Memory Lifecycle Management*](https://arxiv.org/abs/2609.10413)
  (2026) applies lifecycle policies over extracted metadata and scores 76.9% on its own
  temporal-disambiguation benchmark against 61% to 70.5% for Mem0, A-MEM, Memory-R1 and MemoryOS.
  Its ablation is the useful part: replacing the typed behavioural ontology with three generic
  lifecycle primitives changed correctness by -1.7 points (not significant). Of the gain on the
  independent BEAM benchmark, +23 to +26 points came from generic lifecycle metadata and +10 to
  +13 from the ontology, mostly in contradiction resolution. The ontology's clearest effect was on
  calibration: confabulation fell from 24.2% to 12.0%.

## Where the evidence is thin

The result says generic lifecycle fields matter more than a fine-grained type system for
correctness. It does not show that our seven kinds, or our per-kind decay, earn their keep. The
paper's own benchmark and its extractor are LLM-based; Ontyra's metadata is written by agents and
people and validated by the service.

## Revisit if

An ablation on our benchmark shows that kind-specific weighting adds nothing over generic
validity and supersession.
