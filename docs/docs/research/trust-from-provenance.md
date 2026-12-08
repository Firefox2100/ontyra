---
title: Trust comes from provenance
---

## Decision

How much a memory is trusted depends on who wrote it (the actor's kind, set in configuration, or
the credential used) and on what it cites. It never depends on how confident or authoritative the
text sounds.

## The problem

A system that infers reliability from wording can be talked into believing anything. A poisoned
memory only has to sound sure of itself.

## What we do

Actor trust comes from configuration. A write that cites a quote must have that quote literally
occur in the cited conversation or source. Sources are stored on the revision and checked later
(`ok`, `changed`, `missing`). Recall marks agent-committed memories as unvetted.

## Evidence

- Singh, [*When Does Belief-Based Agent Memory Help?*](https://arxiv.org/abs/2606.22030) (2026)
  estimated reliability from epistemic markers in text and then showed that it can be gamed: a
  confidently phrased poison earned a reliability of 0.96. Taking trust from source provenance
  instead, as the minimum of provenance and content, held attack success at 0% under a flood of
  poisoned writes where naive baselines reached 100%. The authors say the defence is bounded and
  needs taint tracking, which they describe but did not build.
- Li et al., [*MemTX*](https://arxiv.org/abs/2607.23929) (2026) keeps evidence, permissions,
  provenance and validity on every record and lists permission laundering (a private record
  paraphrased into a shared scope) as a failure family.
- [*Agent Zero Memory*](https://arxiv.org/abs/2608.29606) (2026) gives every learned item its
  origin, timestamp and evidence pointer, and abstains rather than guess when evidence is missing.

## Where the evidence is thin

The poisoning result comes from the paper's own synthetic benchmark. Provenance is only as good as
the identity behind it: with a single shared token every caller is the same actor.

## Revisit if

We add a signal that is not provenance (for example learned source reliability); the first paper
shows how that can be attacked.
