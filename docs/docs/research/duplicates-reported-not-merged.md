---
title: Duplicates are reported, not merged
---

## Decision

The duplicate scan reports clusters and queues them as tasks. It never merges, supersedes or
retracts anything. Resolving a cluster is an ordinary proposal by a person or an agent, and a
pair that differs only in a value is reported as an update, not as a duplicate.

## The problem

Two memories that look alike by embedding similarity may be duplicates, or may be the same
statement with a changed value (PostgreSQL 14 and 16, a limit of 300 and then 500). Merging the
second kind destroys the change.

## What we do

Candidates are found by embedding similarity, then pairs that differ only in numbers, versions or
dates are classed as updates. The scan is read-only; a task records what was decided, including
"distinct", which is remembered so the pair does not return.

## Evidence

- Tam et al., [*Demystifying the Autoresearch Harness*](https://arxiv.org/abs/2611.28244) (2026)
  compared merging near-duplicate lessons (cosine at least 0.8) with other ways to manage a
  lesson library. Merging gave +2.2% on average, less than deleting unused lessons (+4.1%). Their
  case studies show merging can weaken the conditions under which a lesson applies and drop
  specific details.
- Park, [*Graph-Native Cognitive Memory for AI Agents*](https://arxiv.org/abs/2603.17244) (2026)
  and Wang, [*Less Context, More Accuracy*](https://arxiv.org/abs/2606.09900) (2026) both keep
  earlier states and supersession chains instead of collapsing records into one.

## Where the evidence is thin

The merge result concerns an agent's own lessons in a coding loop, not a user's statements. The
updates-versus-duplicates rule is ours: an observation from our own scan data, not something a
paper tested. Duplicates are rare in the real store so far.

## Revisit if

Duplicates become common enough that review cost dominates, and a labelled set shows an automatic
merge that preserves conditions and values.
