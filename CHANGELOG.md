# Changelog

All notable changes to this project are written here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project follows
[semantic versioning](https://semver.org/). Every artifact of a release (the daemon image
`firefox2100/ontyra`, the DeepSeek Harness plugin `dsh-ontyra-memory` on npm, the Claude Code and
Codex plugins installed from this repository, the ingest client) carries the same version, even
when its own code did not change.

## [Unreleased]

## [1.3.0] - 2026-12-28

### Added

- Recall can look up exact facts by subject and field or match a question against ontology names
  and aliases. Opt in with `fact_lookup` or `infer_facts`. Results identify source excerpts,
  missing fields, conflicting values and questions the agent should ask.
- Optional `subject_tracking` carries a concept across related fact requests in one session.
  Set `ONTYRA_RECALL__SUBJECT_WINDOW_SECONDS` to change the 30-minute window.
- Resumable comparisons for evidence retrieval, access checks and conversational clarification,
  including a download and validation script for CANARD.
- **Document library** (`/v1/documents`): upload files as versioned documents, private to the
  account. Server databases keep them in a folder or S3 bucket, embedded ones beside the database.
  Migration 0011.
- **Document parsing and cited search**: `ontyra ingest-worker` (the `ingest` extra; a service in
  `compose.yaml`) reads uploads into passages, which `consult` and `search` return under
  `passages` with their document version and locator. Set `ONTYRA_AUTH__WORKER_TOKEN` when
  authentication is on. Migration 0012.
- **Facts from documents**: the worker proposes facts from an upload when given a chat model
  (`ONTYRA_INGEST_WORKER__LLM_*`), and a memory citing `ontyra:document/<id>/<version>` must quote
  text that occurs in that version. `ontyra-ingest run` now uploads each file (`--no-upload` for the
  earlier behaviour) and `--extract` chooses whose model reads it. Migration 0013.
- Deleting a document opens a `review_source` task for each memory that cites it. A memory can
  cite only a document of its own owner, job results carry finding codes without the text of other
  memories, and a disabled account's documents go to no worker.
- A version whose passages the client read keeps them when facts are asked for again
  (`parse=client` on `/v1/documents/<id>/parse`).
- **Memory sharing**: share one revision of a private memory with another account
  (`/v1/memories/{id}/share`, `get_shared`, `include_shared` / `shared_only`). The recipient accepts
  it before it is recalled (`/v1/shares`), and `ONTYRA_LIMITS__MAX_GRANTS` caps how many an account
  shares out. Migrations 0008 to 0010.
- **Single sign-on (OIDC) and MCP OAuth** (`ONTYRA_AUTH__OIDC__*`). The console signs in
  through your identity provider (authorization code with PKCE); the API and MCP accept the
  provider's JWT access tokens (asymmetric signatures only, issuer, audience and expiry checked,
  JWKS cached, fail closed when the provider is unreachable); protected-resource metadata
  (RFC 9728) and a `WWW-Authenticate` challenge let an MCP client find the provider and sign the
  person in by itself. Admission is by `ALLOWED` rules, permissions are never read from token
  claims, a provider token is an agent unless its client is listed in `HUMAN_CLIENTS`, and an
  identity is never linked to an existing account by name or e-mail.
- Account lifecycle: credentials can expire (`expires_in_days`, `ONTYRA_AUTH__CREDENTIAL_MAX_DAYS`)
  and be rotated atomically; a person manages their own agent credentials and exports their data
  (`/v1/account`); administrators retire accounts (`POST /v1/admin/users/{name}/retire`), export an
  account, and link identities. A console **Account** page covers all of it.
- An audit trail of account and access changes (`GET /v1/admin/audit`, console Account page,
  `ONTYRA_AUTH__AUDIT_RETENTION_DAYS`). Failed sign-ins are logged, not stored.
- Per-account limits (`ONTYRA_LIMITS__*`): memories, episodes, waiting proposals, credentials and a
  cooldown on the heavy scans; on by default for public deployments, answered with HTTP 429.
- Removing `ONTYRA_AUTH__ADMIN_TOKEN` (when other administrators exist, or OIDC admins are set)
  revokes the bootstrap credential at start.

### Changed

- Long embedding inputs are split into bounded windows and pooled. Set
  `ONTYRA_EMBEDDING__MAX_CONTEXT_TOKENS` to the model's input limit (default 4096).
  The new LangChain embedding space fills in the background on startup. See the [embedding guide](docs/docs/guides/embeddings.md).
- Dependencies updated to their latest compatible releases (`orjson` is replaced by `meteorjson`
  through `langsmith`). The image is built on Debian trixie, and CI uses Node.js 26 and uv 0.14.
- `compose.yaml` configures a folder for uploaded files (`ONTYRA_BLOBS__BACKEND`).
- The ingestion engine moved to `packages/ingest-core`, which `ontyra-ingest` now depends on.
  Parser plugins keep their entry-point groups and may still import `ontyra_ingest.parsers` and
  `ontyra_ingest.models`.
- The SurrealDB server image is `v4.1.5`.
- Without authentication, the daemon and the reranker worker refuse a `Host` header that does not
  name this machine (`403`). A proxy or another name in front of an open daemon needs
  `ONTYRA_SERVER__ALLOWED_HOSTS`.
- A public deployment now refuses `ONTYRA_RERANK__POOL=all` and `ONTYRA_RERANK__LIVE` (one shared
  model learning from everyone's feedback), an admin token of few distinct characters, and serves
  no `/docs`, `/redoc` or `/openapi.json` unless `ONTYRA_AUTH__DOCS=true`.
- New persisted records: `identity`, `audit_event`, and `credential.expires_at` (migration 0007).
- New runtime dependency: `PyJWT[crypto]`.

### Fixed

- Interrupted document uploads and deletions leave a persistent cleanup task (migration 0014).
  Replacing passages and completing a parse now happen in one transaction.
- Folder-backed exports check for missing document files before saving a database snapshot.
- A web page could reach an open daemon through DNS rebinding, and the console accepted any host
  name starting with `127.`.
- Memories shared by a retired or disabled account stayed readable. Retiring now withdraws the
  grants.
- A mistyped expiry on the console's Account page issued a token that never expired.

## [1.2.0] - 2026-12-13

### Added

- `ONTYRA_AUTH__AGENT_TOKEN`: a second token for single-token mode. Whoever presents it is an
  agent, whatever its headers claim (agent review policy, agent feedback weight, no console
  sign-in), so harnesses can be told apart from the person without multi-user accounts. Unset,
  nothing changes.
- The operator console speaks Simplified Chinese as well as English. It follows the browser's
  `Accept-Language` and remembers a choice made in the header's language menu (cookie
  `ontyra_lang`). Only the console's own words, status names and notes are translated; memory
  text, concept labels and quotes never are. Translations live in a gettext catalogue maintained
  with `scripts/i18n.py`, and a test fails when a string is untranslated.
- The memory skill (all plugins) tells an agent how to ingest a whole document with the
  `ontyra-ingest` command in its shell when the user asks: dry run when unsure, run in the
  background, report the summary line, look the facts up with `consult`. The ingestion guide
  says how to put the client on the agent's `PATH`.

### Changed

- A reranker retrain's gate detail gives the change in MRR with a paired bootstrap interval over
  the trusted requests (`mrr_change`, `uncertain`) instead of comparing it with a fixed three-seed
  spread (`within_seed_variation` is gone); the run note says when the change cannot be told from
  none. Whether a version passes is decided as before.
- The recall benchmark and the knowledge evaluation label every expected memory or answer that did
  not arrive with the stage it was lost at: absent, ineligible, not retrieved, dropped, or (with an
  answering model) not used. The benchmark's probe records a `retrieved` column for this.
- Fusion recall no longer lets a reranker remove a memory that the deterministic fused cut already
  kept: the reranker can add candidates and reorder, a decision model, the owner's learned layer or a
  source demotion can still remove. (Retraining a reranker on `irrelevant` feedback therefore cannot
  push a memory below the fusion cut by itself.)
- Ingestion client: GROBID reading 4 marks a comparison table flattened into a paragraph as table
  material and the claims prompt asks for every visible row; the new reading version invalidates cached
  GROBID parses, so a re-ingest re-parses.
- DSH plugin: made for DSH 0.3.0-rc.1 (`engines.dsh` `^0.3.0-rc.1`). The `tools` switch and the tools profile now work through an agent tool registry, because 0.3.0 removed the per-step `when` condition; a session whose tool calls run on another machine reports no local paths or project signals to the daemon.

### Fixed

- The Claude Code and Codex hooks no longer treat the harness's own background-task events
  (`<task-notification>` blocks) as a prompt: no recall, no episode, no reminder. They were about
  a third of all recorded recall queries. The DSH plugin drops them from the prompt as well.
- The Claude Code and Codex hooks send `X-Ontyra-Via: hook`, so the recall counters file their
  pushes apart from the agent's own calls (the DSH plugin already did).

## [1.1.0] - 2026-12-09

### Added
- A `corroborates` link between two memories that make the same claim with the same values about different but related things (a module and its chip, two boards of one family). The duplicate scan reports them as corroborations, `detect` records the link once, and an agent can add one with `link`. Nothing is merged and recall does not read it yet (schema migration 0004).
- `GET /v1/recall/usage` and a table on the console's Deliveries page: recall, briefing and check calls by transport (a hook's push or the agent's own call), with how many were silent and why, how many repeated a query in the same session, and how many had no session. Traces now record the transport and the reason for silence (schema migration 0003).
- Documentation of what forgetting removes (recall, search, index, vectors) and keeps (the immutable revision, its proposal, recall traces, backups), with a test that fails when another table starts holding a forgotten memory's words.

- `GET /v1/recall/sessions/{session}` and a console page (reached from the Deliveries ledger): what one session was shown, call by call, with the text delivered, why a call was silent and what was reported about each memory. The usage table gains a `used` column (calls whose memory was later marked `applied` or `helpful`).
- A `work_claim_unverified` warning (advice only) on an agent's event or fact that says work passed, was fixed, deployed or completed when its only evidence is the agent's own reply, or none.
- A `derived_from_missing` warning (advice only) on a decision, lesson or event written without `derived_from` soon after memories sharing its words were recalled for the same caller, naming them. In the deployed store no conclusion yet cites another memory.

### Changed

- The reranker promotion gate also counts the trusted requests that got better and worse, and says when the change in MRR is within what another training seed gives (about 0.012); the run records its seed.
- A repeat duplicate scan asks the decision model only about pairs it has not judged before: the answer for each pair is stored per model (`pair_verdict`, schema migration 0005) stored as the scan goes (so a scan cut short keeps them) and reported as `cached`; pairs are put to the model a few at a time (`PARALLEL`); the 300-pair budget counts new questions only, so a large store is covered over a few scans.
- The duplicate scan reads every memory in batches (it stopped at the newest 2,000), can also find candidates through words that are rare in the store (`LEXICAL_NEIGHBOURS`, off by default: on a copy of the deployed store it found no missed duplicate and added two wrong ones), and asks the decision model about at most 300 pairs per scan, the most alike first, saying how many were left.
- The duplicate and update scan no longer pairs memories about different things (it needs a shared concept when both name one) and no longer calls two entries read from the same document updates of each other. Rows of one table (GPIO17 and GPIO1, a pin 44 and a pin 45) were reported as thousands of changed values, and a module datasheet's figures were set against the chip's as if one replaced the other.
- The ingest client and the evaluation suite default to the LocalAI model `qwen4-35b-a3b-heretic` (was `qwen3.6-35b-a3b-uncensored-1m`); the ingestion guide says so in both languages.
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
