# Changelog

All notable changes to this project are written here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project follows
[semantic versioning](https://semver.org/). Every artifact of a release (the daemon image
`firefox2100/ontyra`, the DeepSeek Harness plugin `dsh-ontyra-memory` on npm, the Claude Code and
Codex plugins installed from this repository, the ingest client) carries the same version, even
when its own code did not change.

## [Unreleased]

### Added
- `GET /v1/recall/usage` and a table on the console's Deliveries page: recall, briefing and check calls by transport (a hook's push or the agent's own call), with how many were silent and why, how many repeated a query in the same session, and how many had no session. Traces now record the transport and the reason for silence (schema migration 0003).
- Documentation of what forgetting removes (recall, search, index, vectors) and keeps (the immutable revision, its proposal, recall traces, backups), with a test that fails when another table starts holding a forgotten memory's words.

### Changed

- Corroboration counts one web page once, whether cited as `http` or `https`, with or without `www.`.
- A universal `must` directive tied to no anchor, qualifier or concept now gets a `broad_directive` warning (advice only), on add and on revise: it is delivered in every project, which is wrong for a rule about one. The unscoped-directive hint now says to use `scope: universal` only for what holds in every project.
- Revising or superseding a memory now flags what was derived from it as stale and queues a review, as retraction already did; the flag follows conclusions of conclusions (up to three steps), and only live ones.
- The skill and the MCP instruction now say that, where a hook recalls on every prompt, a prompt with nothing injected means nothing matched, so the agent does not recall for it (it used to be told to recall when nothing was injected).
- A `keep` decision on a stale-dependent review now clears the stale flag (it stayed set before) unless another review of the same memory is open.

## [1.0.0] - 2026-12-06

The first release.

### Added

**Memory daemon**
- Typed memories (directive, fact, decision, lesson, procedure, event, task) with immutable revisions, supersession, retraction, expiry and a scope that says where each one applies (anchors, concepts, qualifiers).
- Writes are proposals. The daemon validates them, checks quoted evidence against the conversation, and either commits them or holds them for a human, by configurable policy. Held proposals can be amended, sent back, approved in part or rejected.
- Recall, briefing, check, consult, ask and search over REST and MCP (lite and full tool profiles), with a session ledger so nothing is delivered twice.
- The `fusion` recall engine with optional reranking (a local reranker worker that can be retrained from feedback, gated on a benchmark) and an optional decision model.
- A concept ontology with versioned concepts and change proposals reviewed by a human.
- Knowledge from sources: facts that cite a document, page or paper, with source checks and a vetting state.
- Maintenance tasks for duplicates, changed values, stale dependents, feedback and expiry.
- An operator console at `/ui`, optional bearer-token or multi-user authentication, and scheduled exports.

**Integrations**
- Plugins for Claude Code, Codex and DeepSeek Harness: a session briefing, recall on each prompt, the memory tools and a shared skill.
- `ontyra-ingest`, a bulk-ingestion client for documents and papers (MinerU, GROBID or built-in parsers).

**Operations**
- The schema is frozen at revision `0001`, and later changes ship as migrations. The daemon migrates at start, after an export when scheduled exports are on. It refuses a database written by a newer release. `ontyra db upgrade|status|check|history` administer migrations by hand (`ONTYRA_DB__MIGRATE=manual`). A database made before 1.0 is adopted without losing data.
- The daemon image is published to Docker Hub and the DeepSeek Harness plugin to npm.
- Embedding spaces: each embedding model keeps its vectors apart, so changing the model, its dimension or its document prefix no longer needs a wipe. `ontyra index prepare` embeds every memory with the new model while the daemon keeps serving the old one, and the switch at restart is instant. Without it, the new space fills in the background. The old space is kept until the new one is complete, then dropped. `ontyra index status` and `ontyra index drop` manage the spaces. Migration 0002 moves existing vectors into their model's space without re-embedding.

### Changed

- The default recall engine is now `auto`: `fusion` when a real embedding model is configured, which is the setup that was benchmarked best and deployed, and `legacy` with the built-in hash embedder, where it scores better (179 against 144 of 362 cases). Set `ONTYRA_RECALL__ENGINE` to choose one yourself.
- Under `fusion`, a silent recall now tells "nothing applies here" apart from "nothing matches", as `legacy` does.
- `ontyra db apply` and `ontyra db sync` are replaced by `ontyra db upgrade`. Removing something from the schema is now a migration.
