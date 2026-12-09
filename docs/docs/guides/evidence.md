---
title: Evidence and episodes
---

A memory can cite either a conversation episode or an external source. This page covers episodes:
one raw message of a conversation, stored word for word and never changed. For documents, web
pages and other external material, see [Knowledge from sources](./knowledge.md).

The Claude Code, Codex and DSH plugins log
every prompt and reply to `POST /v1/episodes` for you (`ONTYRA_LOG_EPISODES=0`, or the `episodes`
setting in DSH, turns that off).

## Citing what was said

An agent that writes a memory cites the words behind it with a **quote**. It needs no id:

```json
{"op": "add", "kind": "directive", "fields": {"...": "..."},
 "evidence": [{"quote": "from now on, always use pytest"}]}
```

The daemon looks for the quote in the caller's recent episodes, newest first, ignoring case and
spacing. What a person said wins over what was said back to them. The proposal then stores the
episode it found, so a review days later still points at the same message. A quote that occurs
nowhere is a `grounding_failed` error and the proposal is rejected: a memory cannot claim a
sentence nobody said. An explicit `episode` id is still accepted, and the quote must then occur
in that episode.

## Claims that work succeeded

Agents tend to overstate how their own work went. When an agent writes an `event` or `fact` whose
text says something succeeded (passed, fixed, deployed, completed, merged, verified, ...) and the
only evidence is its own reply, or none, the proposal carries a `work_claim_unverified` warning.
It is advice, nothing is rejected: cite something that can be checked (a source such as a test run, a
commit or a tool output) or something the person said, or state it as what was done rather than as a
result. A person's own writes and claims backed by a cited source or a user's message get no warning.
The wording is a plain word list, not a judgement of whether the claim is true.

## How long episodes are kept

The harness keeps its own transcript; the daemon's log exists to check quotes. An episode that no
memory cites is deleted after `ONTYRA_EPISODES__RETENTION_DAYS` (default 14; 0 keeps everything).
The sweep runs at most once per `ONTYRA_EPISODES__PRUNE_INTERVAL_MINUTES`, when an episode is
written. A cited episode is kept for as long as the memory it supports exists.

| Setting | Default | Meaning |
|---|---|---|
| `ONTYRA_EPISODES__MATCH_WINDOW_HOURS` | `72` | how far back a quote is looked up |
| `ONTYRA_EPISODES__MATCH_LIMIT` | `500` | most recent episodes examined |
| `ONTYRA_EPISODES__RETENTION_DAYS` | `14` | age at which an uncited episode is deleted |
| `ONTYRA_EPISODES__PRUNE_INTERVAL_MINUTES` | `60` | minimum time between sweeps |
