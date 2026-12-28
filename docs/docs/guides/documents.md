---
title: Document library
---

Ontyra can keep files (procedures, papers, data sheets) as versioned documents. Each account sees
only its own.

An **ingestion worker** reads each upload into passages, which `consult` and `search` return with
the version they came from. Passages are reference material: recall and briefing never deliver
them. The worker (or your own client) can also propose facts from them.

## Turn it on

| Database | Where files are kept | Setting |
|---|---|---|
| SurrealDB server | a bucket: a folder on the database host, or S3-compatible storage | `ONTYRA_BLOBS__BACKEND` |
| Embedded | a directory beside the database | on by default; `ONTYRA_BLOBS__DIR` moves it |

`compose.yaml` configures a folder. For a server you run yourself:

- **A folder:** `ONTYRA_BLOBS__BACKEND=file:/data/blobs`, and start SurrealDB with
  `SURREAL_BUCKET_FOLDER_ALLOWLIST=/data/blobs`.
- **S3-compatible storage** (for example SeaweedFS):
  `ONTYRA_BLOBS__BACKEND=s3+http://seaweedfs:8333/ontyra`, with `AWS_ACCESS_KEY_ID` and
  `AWS_SECRET_ACCESS_KEY` set on the SurrealDB server, not in the URL.

The daemon refuses to start if the setting no longer matches where the database keeps its files.

## Start the worker

The worker is a separate process, so parsing cannot slow or crash recall. `compose.yaml` runs one.
To run it yourself, install the `ingest` extra and point it at the daemon:

```bash
ONTYRA_INGEST_WORKER__URL=http://127.0.0.1:8787 ontyra ingest-worker
```

With authentication on, give the daemon `ONTYRA_AUTH__WORKER_TOKEN` (32 characters or more) and the
worker the same value as `ONTYRA_INGEST_WORKER__TOKEN` (`ONTYRA_WORKER_TOKEN` in compose). It opens
only the job routes. The worker reads every account's uploads, so run it where you run the daemon.

The built-in parser reads plain text, Markdown, HTML and PDFs with a text layer. For scanned or
complex PDFs, set `ONTYRA_INGEST_WORKER__MINERU_URL` (or `__GROBID_URL` with `__PARSER=grobid`).

Embeddings are computed by the daemon, with its configured embedder; without one, passages are
searched by text only.

## Facts from a document

Give the worker a chat model (`ONTYRA_INGEST_WORKER__LLM_URL`, `__LLM_MODEL`, `__LLM_KEY`;
`ONTYRA_EXTRACT_*` in compose) and upload with `?extract=server`. It proposes facts as an agent, so
your [review policy](./knowledge.md) applies. A memory may cite a document only as
`ontyra:document/<id>/<version>` with a quote that occurs in that version; the daemon checks it.
[`ontyra-ingest`](./ingestion.md) uploads and can use your own model instead.

## Use it

```bash
# a new document
curl -X POST "http://127.0.0.1:8787/v1/documents?filename=spec.pdf&title=Spec" \
  -H "Content-Type: application/octet-stream" --data-binary @spec.pdf
# its next version, the list, one document, a download
curl -X POST "http://127.0.0.1:8787/v1/documents/<id>/versions?filename=spec.pdf" \
  -H "Content-Type: application/octet-stream" --data-binary @spec.pdf
curl http://127.0.0.1:8787/v1/documents
curl http://127.0.0.1:8787/v1/documents/<id>
curl -OJ "http://127.0.0.1:8787/v1/documents/<id>/content?version=1"
curl -X DELETE http://127.0.0.1:8787/v1/documents/<id> -H "X-Ontyra-Actor-Kind: human"
```

A document's `ingest` list shows each version's state: `waiting` (for passages from your client),
`queued`, `running`, `done` or `failed` (with the reason), and its stage, `parse` or `extract`.
Search covers the newest version that has been read.

To read a file with your own parser, upload it with `?parse=client` and send the passages with
`PUT /v1/documents/<id>/passages?version=1`. The daemon cannot check them against the file, so they
and their citations are marked `parsed_by: client`. `GET /v1/documents/capabilities` says whether a
worker with a model has been seen lately.

```bash
# look something up: hits are under "passages", each with its source and locator
curl -X POST http://127.0.0.1:8787/v1/consult -H "Content-Type: application/json" \
  -d '{"query": "maximum inlet pressure"}'
# the passages of a version, and reading it again (after a failure or a parser change)
curl "http://127.0.0.1:8787/v1/documents/<id>/passages?version=1"
curl -X POST "http://127.0.0.1:8787/v1/documents/<id>/parse?version=1"
```

A document uploaded before the worker existed has no job: `parse` creates one.

With authentication on, add `Authorization: Bearer <token>`. Only a human may delete: it erases
every version, its file and its passages. Memories drawn from it stay, **with the words they
quoted**, and each gets a `review_source` task (the source is reported `missing`): retract the ones
that should not outlive the document. Database backups made earlier still hold it.

### Interrupted operations

A reparse replaces the passages and updates the job in one transaction.
An embedding computed for older passage text cannot overwrite a changed passage.

The daemon groups inserts into batches of 500 within the same transaction.
The database still receives the whole request. Check the transport's message
size limit and allow time for both removal and insertion. In a local SurrealDB
WebSocket test with 20,000 synthetic passages of about 1,500 characters each,
initial publication took 18.7 seconds and replacement took 28.3 seconds.
These timings exclude parsing and completion of background embedding. Measure on
your own server and increase `ONTYRA_DB__TIMEOUT` (default 30 seconds) if needed.

Migration 0014 records pending file cleanup. When storage is configured, the
daemon retries cleanup at startup and every five minutes. It keeps a file
while any version in the same account still references its digest.

## Who can read a document

Only its account: download, passages, `consult` and `search` answer no one else, and a memory can
only quote a document that belongs to the memory's own owner (so shared, global memory cannot quote
a private one). Sharing a memory shares its text, not its citations. An extraction job sees one
version of one document and learns nothing about your other memories. A disabled account's
documents are not given to any worker.

## Limits

- One file: `ONTYRA_BLOBS__MAX_UPLOAD_BYTES`, 50 MiB by default, 120 MiB at most. Over an
  `http://` database connection SurrealDB accepts only 4 MiB; use `ws://`.
- All versions of one account: `ONTYRA_LIMITS__MAX_DOCUMENT_BYTES` (1 GiB on a public
  deployment, unlimited locally).

## Backup

A database export holds the document records, **not the files**.

- **Folder bucket:** scheduled backups, automatic pre-upgrade backups and `ontyra db export`
  copy files into `blobs/` beside the exports. Ontyra checks each saved file against
  its SHA-256 digest and replaces damaged copies from the bucket. If verification
  fails, the export and any pending automatic upgrade stop. Keep the `blobs/` directory with the
  export for `ontyra db import`.
- **S3-compatible storage:** back up the object store itself.
- **Embedded:** copy the files directory together with the database directory.
