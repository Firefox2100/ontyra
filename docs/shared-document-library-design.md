# Shared document library and scheduled maintenance

Status: partly implemented. The first two delivery stages are built (see the
[implementation plan](shared-document-library-plan.md)); team and project sharing and the scheduled
maintenance worker are proposals.

## Purpose

Give teams one place to manage technical documents, procedures, and papers, and give agents
searchable evidence with citations to the exact version they used. Add scheduled maintenance
so document processing, memory review, and consolidation can progress between recall requests.

## Service boundary

Ontyra owns the document catalogue, access policy, ingestion jobs, and provenance. Users and
agents access the library through Ontyra's API and UI. Reuse the existing ingestion client's
parsers and extraction profiles in a separately runnable worker. The worker claims jobs from
Ontyra and submits results through its API. A deployment can package both together. Parser
failures and model load stay outside the recall process, and operators can use local or hosted
models independently of the reranker worker.

| Layer | Responsibility |
|---|---|
| Document library | Store original files and immutable versions, with team or project scope, content identity, and ingestion status. |
| Searchable evidence | Index passages for lexical and vector retrieval. Link each passage to an exact document version and its page, section, or offset. |
| Agent memory | Propose selected facts, procedures, and directives from evidence. Preserve citation, vetting, and the memory's own lifecycle. |

Store original bytes in a SurrealDB bucket and keep catalogue records, passage text, vectors,
and provenance links in SurrealDB. Start by verifying local filesystem buckets on the supported
deployment builds. Native S3-compatible bucket backends are available from SurrealDB 3.3.
Verify uploads, downloads, permissions, and recovery on the pinned build before adopting either
backend. Configure explicit bucket permissions. [SurrealDB bucket reference](https://surrealdb.com/docs/reference/query-language/statements/define/bucket)

## Upload, index, and retrieve

1. Register an upload with a stable document identity and an immutable version. Finalize the
   version after the file has been stored, then enqueue parsing.
2. Parse and segment the version in a worker. Preserve source locators and record parser and
   index configuration so a version can be reprocessed.
3. Publish the passage set once indexing succeeds. Make retries idempotent by document version
   and processing configuration. Track failed jobs and clean up abandoned uploads or partial
   indexes. Verify restoration of both catalogue records and file bytes.
4. Authorize downloads, direct passage reads, graph traversal, and recall against the same
   document policy. Apply eligibility before sending passage text to a reranker or model.
5. Let agents cite passages and propose memories through the existing review workflow.
   Uploaded text enters as evidence. An approved procedure or directive has its own vetting
   and provenance.

Use owner scopes for the first deployment. Project and team grants require explicit support.
Passages inherit the document policy. Test revocation and deletion across raw files, passages,
indexes, and derived memories or summaries before enabling sharing. A derivative with multiple
restricted sources must satisfy all applicable source restrictions.

## Scheduled review and consolidation

Start the maintenance worker in advisory mode with an owner-scoped credential. Give it readable
evidence and the ability to submit findings and proposals. Process new or changed items and
revisit due work on a schedule.

- **Memory review.** Flag missing evidence, contradictions, stale claims, and instructions
  embedded in untrusted source text. Prioritize directives, shared content, and supersessions.
- **Feedback review.** Use deterministic checks for bursts, conflicting verdicts, repeats, and
  unsupported judgments. Use recorded recall traces and task outcomes where available.
- **Consolidation.** Propose duplicates, supersessions, and pairs that should remain separate.
  A decision model can score bounded choices. An LLM can compare evidence and explain ambiguity.
- **Proposed feedback.** Store machine suggestions separately. Admit them to learning after
  human confirmation or independent outcome evidence, so model judgments cannot reinforce
  themselves through the ranking they influence.

Treat documents and retrieved text as untrusted data in review calls. Require evidence IDs and
structured outputs. Pass proposed mutations through the daemon's authorization and review
policy. Review high-impact actions before considering automatic promotion.

## Delivery sequence

1. Prototype one collection with upload, versioning, parsing, retryable indexing, and cited
   retrieval. Verify backup and restore on the chosen bucket backend.
2. Test access inheritance across downloads and every descendant read path, including
   revocation before external ranking. Add project sharing after these checks pass.
3. Run advisory maintenance on the existing poisoning and consolidation cases. Measure
   detection, false alarms, reviewer workload, and attempted high-impact changes.
4. Evaluate automatic actions individually using an independent trusted set and per-case
   regression checks. Keep proposed feedback separate from active learning throughout the trial.
