---
title: Revisions are immutable and superseded
---

## Decision

A memory is a sequence of revisions. A revision is never edited. A change makes a new revision,
and a small mutable pointer says which one is current. A revision that is replaced is
*superseded*; one that is withdrawn is *retracted*. Both stay readable, and `ask` with `as_of`
shows what was in force at a past moment.

## The problem

If a fact is overwritten, you cannot say what the agent believed when it acted, why it changed, or
what depended on the old value. If it is deleted, a mistaken retraction cannot be undone and a
dependent memory is left citing something that is gone.

## What we do

Revisions are write-once; status, pointers and history are separate records. Superseding or
retracting a memory flags the memories that depend on it for review. A fact is replaced when it
changes, not decayed over time.

## Evidence

- Park, [*Graph-Native Cognitive Memory for AI Agents*](https://arxiv.org/abs/2603.17244) (2026)
  builds memory from immutable revisions and mutable tag pointers, and proves that this satisfies
  the basic AGM belief-revision postulates. It rejects the Recovery postulate on purpose,
  because immutable versioning means a retracted belief is not silently restored. The formal
  result is for a deliberately simple logic over triples.
- Wang, [*Less Context, More Accuracy*](https://arxiv.org/abs/2606.09900) (2026) resolves
  contradictions by invalidating, never deleting, so every fact keeps a supersession chain.
- The *MOOSEDev* paper (["Ontology-Grounded Project Memory for Coding Agents"](https://arxiv.org/abs/2608.13662),
  2026) keeps lifecycle status and supersession links on records. On questions about
  supersession, set completeness and negation it returned the expected answers 0.98 to 1.00 of the
  time, where a production vector-memory tool's top-k retrieval returned 6% to 27%. On plain
  relevance and token cost the two were about equal.

## Where the evidence is thin

Singh, [*When Does Belief-Based Agent Memory Help?*](https://arxiv.org/abs/2606.22030) (2026) found
that on the LoCoMo conversation benchmark, plain last-write-wins did as well as a Bayesian belief
update, because ordinary conversation rarely contradicts itself. Versioning pays off where
contradictions and corrections happen, which is the case for agent rules and project decisions,
and less so for chat recall. The MOOSEDev engine is proprietary and its corpus is its own.

## Revisit if

Storage of old revisions becomes a cost problem. Archiving them is a different decision from
editing them.
