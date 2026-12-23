---
title: Document library
---

Ontyra can keep files (procedures, papers, data sheets) as versioned documents. Each account sees
only its own.

Text extraction, passage search and citations are not built yet: today the library stores files
and gives them back.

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

With authentication on, add `Authorization: Bearer <token>`. Only a human may delete: it erases
every version and its file.

## Limits

- One file: `ONTYRA_BLOBS__MAX_UPLOAD_BYTES`, 50 MiB by default, 120 MiB at most. Over an
  `http://` database connection SurrealDB accepts only 4 MiB; use `ws://`.
- All versions of one account: `ONTYRA_LIMITS__MAX_DOCUMENT_BYTES` (1 GiB on a public
  deployment, unlimited locally).

## Backup

A database export holds the document records, **not the files**.

- **Folder bucket:** scheduled backups and `ontyra db export` copy the files into `blobs/` beside
  the exports; `ontyra db import` puts them back.
- **S3-compatible storage:** back up the object store itself.
- **Embedded:** copy the files directory together with the database directory.
