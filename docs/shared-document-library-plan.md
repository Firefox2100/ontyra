# Shared document library: implementation plan

Status: draft for review. Implements the first two delivery stages of the
[design](shared-document-library-design.md): upload through cited retrieval, then access checks.

## Decisions taken

- One ingestion engine, used by both the daemon's worker and the `ontyra-ingest` client.
- The worker is a separate process (`ontyra ingest-worker`), so parsers and models stay out of
  recall. It talks to the daemon over its API.
- A central daemon needs no extraction model. A user can run extraction with their own provider.
- Accounts see only their own documents. Project sharing and scheduled maintenance come later.

## Shape

```text
packages/ingest-core/     parsers, chunking, grounding, profiles, prompts, LLM client, pipeline
      ^            ^
      |            |
src/ontyra/worker/   integrations/ingest/
(ingest-worker)      (ontyra-ingest)
      \            /
       REST: documents, jobs, passages, proposals
              |
         Ontyra daemon: catalogue, file bytes, passages, index, access, review
```

`ingest-core` imports neither `ontyra` nor an integration, and reads no environment variables:
each program builds its settings and passes them in. Both use it as a path dependency, so the
client keeps its own lockfile and never imports `ontyra`. The daemon process does not import it;
only the worker does. An architecture test enforces both rules.

The engine reaches the outside through two interfaces: where results go (the daemon API) and where
incremental state lives (chunk answers and sent claims). The client keeps that state on disk as
today; the worker keeps it with the job, so any worker can resume it.

## Who does what

| Step | Needs a model | Runs in |
|---|---|---|
| Store the file, create a version | no | daemon |
| Parse into passages | no | worker |
| Index passages (lexical, vector) | embedding only | daemon |
| Extract facts and propose them | chat model | worker **or** client, chosen per upload |

A daemon with no chat model still gives a searchable, cited library.

Each upload states `extract: server | client | none`. The client picks `client` when a model is
explicitly configured for it, otherwise `server` if the daemon offers one, otherwise `none`. With
`client`, the document's text is never sent to the server's model.

Client extraction reads the passages the daemon holds, not its own parse, so both paths cite the
same text and the daemon can check every quote against the cited passage.

A client may have a better parser than the server (MinerU, GROBID). It may then submit its own
passages for a version. The daemon cannot verify these against the file, so it records them as
`parsed_by: client` and shows that with every citation.

## Data

New records, each with an owner: `document` (stable identity), `document_version` (immutable:
content hash, size, media type, file pointer), `passage` (version, ordinal, page or section,
text), `ingest_job` (stage, lease, attempts, processing configuration, state).

A memory drawn from a document cites `ontyra:document/<id>/<version>` with the passage as locator.
Today a source is a pointer the daemon never reads. For these URIs it verifies that the caller can
read the version and that the quote occurs in the passage.

Passages are reference material: `consult` and `search` return them with their citation. Recall
and briefing never deliver them.

## File storage and backup

Decided: one content-addressed storage interface (`ports/blobs.py`), chosen by deployment.

| Database | Files are kept in | Setting |
|---|---|---|
| Embedded | a directory beside the database | `ONTYRA_BLOBS__DIR` (optional) |
| Server | a bucket: a folder on the database host, or S3-compatible storage | `ONTYRA_BLOBS__BACKEND` |

Embedded mode cannot use a folder bucket: the engine refuses it and reads no environment
variables. Verified on server `v4.1.5` with a folder backend and with S3 (SeaweedFS 4.59). One
write is limited to 120 MiB, and to 4 MiB if the daemon connects over `http://`.

**The database export does not include file contents.** With a folder bucket the scheduled backup
copies the files beside each export; with S3, back up the object store itself.

## Worker authority

Parsing serves every account, so the worker has its own credential that reaches only the job
routes. A claimed job grants access to that one document version until the lease ends. Proposals
made through a job go to the document owner's space, as an agent, under the normal review policy.
The worker cannot list documents, read memories or act outside a lease.

## Stages

Each stage is a reviewable change that leaves the tests passing.

0. **Storage spike.** File backend on embedded and server; files of 50 MB and more through the SDK;
   copy and restore. Done; results above. The storage interface is built.
1. **Extract `ingest-core`.** Move code and tests; the client behaves as before.
2. **Catalogue.** Upload, versions, download, delete, quotas, file backup, migration.
   Uploads get their own size limit (the general request limit is 2 MiB).
3. **Parse and retrieve.** Done. Jobs, worker, passages, indexing, cited `consult` and `search`.
   Retries are idempotent by version and configuration; abandoned uploads are cleaned up.
4. **Extract.** Done. Server and client runners. `ontyra-ingest` becomes upload plus optional
   extraction. Update the memory skill in all four copies, the DSH plugin, guides (English and
   Chinese), Dockerfile, compose and release checks in the same stage.
5. **Access checks.** Done. A second account tries every read path: download, passage, search, consult,
   derived memory, job routes. Eligibility applies before text reaches a reranker or model.
   Deleting a document erases its bytes, passages and index entries, and flags memories drawn
   from it as stale.

## To confirm

1. **Client-parsed passages** are allowed and labelled, as above. The alternative is server
   parsing only.
2. **Upload by default.** `ontyra-ingest run` will send the original file to the daemon.
   `--no-upload` would keep today's behaviour (only sourced facts leave the machine).
3. **Package location** `packages/ingest-core`.

## Not in this plan

Project or team sharing, scheduled review and consolidation, S3 bucket backends, and a console
page beyond listing documents and job state.
