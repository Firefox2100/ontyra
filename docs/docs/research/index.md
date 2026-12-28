---
title: Design decisions and the research behind them
sidebar_position: 1
---

Each page in this section records one design decision of Ontyra: the problem it solves, what we
do, which published work supports it, and where that evidence is thin or points the other way.
The pages are the long-term reasoning behind the design. Before changing one of these behaviours,
read its page and check that the reason it was made no longer holds.

## What belongs here

A page is written only for a decision that has evidence behind it: a controlled study, an
ablation, a formal argument, or a measurement of our own that is described on the page. A choice
made for convenience or taste, with nothing to show it is better, is deliberately left out. Its
absence is not a statement that the choice is wrong, only that we cannot defend it with evidence.

Papers are linked by their publisher page (arXiv for preprints). No paper is copied into this
repository. Where we cite a number, it is the number the paper reports, on the paper's own
benchmark and setup; none of them was reproduced here, and most compare systems that differ from
Ontyra. Read them as supporting evidence, not as a measurement of Ontyra.

## Decisions

| Decision | In one line |
|---|---|
| [Memories are not summarised](./memories-are-not-summarised.md) | Records stay verbatim; digests and summaries are derived and disposable. |
| [Revisions are immutable and superseded](./immutable-revisions.md) | A change is a new revision, never an edit; the old one stays addressable. |
| [A write is a proposal, not a commit](./writes-are-proposals.md) | Agents propose; the service validates and commits. |
| [Trust comes from provenance](./trust-from-provenance.md) | Who wrote it and what it cites decide trust, never how confidently it is phrased. |
| [Lifecycle metadata on every memory](./lifecycle-metadata.md) | Validity, expiry and supersession are first-class fields. |
| [Hybrid retrieval](./hybrid-retrieval.md) | Lexical and dense signals are fused; neither alone. |
| [When to retrieve a fact by name](./fact-retrieval.md) | Why exact lookups, source excerpts and per-field conflict handling are opt-in. |
| [When to ask for clarification](./conversational-context.md) | A reliable field match can still refer to the wrong subject. |
| [Recall is small and may stay silent](./lean-recall.md) | A budgeted slice beats the full history; below threshold, say nothing. |
| [Duplicates are reported, not merged](./duplicates-reported-not-merged.md) | The daemon never merges memories by similarity. |
| [Measuring a change](./measuring-changes.md) | Find the stage where memory was lost; report changes with an interval, not one number. |

## Evidence not acted on yet

*Demystifying the Autoresearch Harness* ([arXiv 2611.28244](https://arxiv.org/abs/2611.28244))
found that deleting lessons an agent persistently never picks beat keeping them, merging them or
promoting them to standing rules. Ontyra has no equivalent signal today (a memory that is often in
scope but never delivered or never useful). It is a candidate for a review task, not a decision.
Its lessons are an agent's own notes, whereas ours are a user's statements, so the result may not
transfer.
