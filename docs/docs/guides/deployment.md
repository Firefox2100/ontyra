---
title: Deploying with Docker
---

Each release publishes the daemon as a Docker image, `firefox2100/ontyra` on Docker Hub (tags
`1.2.3`, `1.2`, `1` and `latest`). The repository's `compose.yaml` runs it together with SurrealDB,
with state in a bind-mounted `./data` directory.

## Run it

```bash
git clone https://github.com/Firefox2100/ontyra.git ontyra && cd ontyra
cp .env.example .env            # set ONTYRA_DB_PASSWORD
docker compose up -d            # pulls firefox2100/ontyra at this checkout's version
curl -s localhost:8787/health
```

The image itself listens on loopback by default. For bridge networking, explicitly set
`ONTYRA_SERVER__HOST=0.0.0.0` and publish the host port on `127.0.0.1`. When running without
authentication, also set `ONTYRA_SERVER__ALLOW_OPEN_NON_LOOPBACK=true`. For an internet-facing reverse
proxy deployment, use `ONTYRA_SERVER__DEPLOYMENT=public` and the multi-user settings described in
[Authentication and accounts](./authentication.md), which also covers single sign-on, MCP OAuth,
per-account limits and the audit trail.

Without authentication the daemon answers only requests whose `Host` header is `localhost` or a
loopback address, so that a web page cannot reach it through DNS rebinding; anything else gets `403`.
List further names in `ONTYRA_SERVER__ALLOWED_HOSTS` (a JSON list). With
`ALLOW_OPEN_NON_LOOPBACK=true` the check is off until that list is set: set it, for example to
`["localhost"]` when the port is published on loopback only.

The daemon refuses a request body above `ONTYRA_SERVER__MAX_BODY_BYTES` (default 2 MiB, `0` turns it
off) with `413`, and the request models cap text length and the number of operations in a proposal
(100). A reverse proxy should still set its own body, rate and connection limits: those belong to the
edge.

To keep the deployment outside the checkout, copy `compose.yaml` and `.env` to a directory of
your choice and run `docker compose up -d` there. `ONTYRA_VERSION` in `.env` chooses the image
version (a checkout's compose file defaults to its own). To run your own build instead,
`docker compose build` builds the image from the checkout.

## Upgrades

To upgrade, set `ONTYRA_VERSION` to the new release (or check out its tag) and run
`docker compose up -d`. The data stays in `./data`. When the new version's database schema is newer, the daemon
migrates it as it starts:

1. With scheduled exports on (`ONTYRA_BACKUP__DIR`, see below), it first exports the whole
   database to `upgrade-<from>-to-<to>-<time>.surql` in that directory. These files are never
   pruned, and restoring one is the way back.
2. It runs the pending migrations in order and records each one in the database.

Migrations only go forward. A database that a newer release has already migrated is refused by
an older one, which leaves it untouched. To go back, run the newer release again, or import the
export taken before the upgrade into an empty database. To migrate by hand instead, set
`ONTYRA_DB__MIGRATE=manual`. The daemon then refuses to start until you have run the migrations:

```bash
docker compose run --rm ontyra db status     # schema revision, pending migrations, anything stray
docker compose run --rm ontyra db upgrade    # run the pending migrations
docker compose run --rm ontyra db history    # every migration this version knows
```

The schema was frozen at 1.0 (revision `0001`). A database made before that is adopted by the
first migration: fields an older daemon had not defined yet are added, and nothing is removed.

### Upgrading to 1.3

Back up the database and [document files](./documents.md#backup) together.
Migration 0014 adds a table for pending file cleanup. The LangChain adapter
uses a new [embedding space](./embeddings.md#changing-the-embedding-model).
It fills in the background unless you prepare it before switching.

Set `ONTYRA_EMBEDDING__MAX_CONTEXT_TOKENS` in `.env` to the endpoint's input
limit. Its default of 4096 is independent of `ONTYRA_EMBED_DIM`.
For [opt-in subject tracking](./knowledge.md#following-a-subject-across-turns),
`ONTYRA_RECALL__SUBJECT_WINDOW_SECONDS` defaults to 1800. Set it to zero to
disable carry-over.

## What the compose file sets up

- SurrealDB 4 on `127.0.0.1:18787`, daemon on `127.0.0.1:8787` (`ONTYRA_PORT`,
  `ONTYRA_DB_PORT` in `.env`). Both use host networking and listen on loopback only, because
  authentication is off unless you set `ONTYRA_AUTH__TOKEN` or turn on multi-user mode
  ([Authentication](./authentication.md)). Do not publish the port to a network you do not trust.
- The MCP endpoint (`/mcp/`, lite tool profile) and the operator console (`/ui/`). The console is
  in English and Simplified Chinese: it follows the browser's language, and the language menu in its
  header keeps a choice in a cookie. Only the console's own words are translated; memories, concept
  labels and quotes appear as they were written.
- Agents' writes wait for review; a human's own writes commit at once
  ([Review and policy](./review.md)).
- The `fusion` recall engine, with embeddings from an OpenAI-compatible server.
- The [document library](./documents.md): uploaded files in a folder bucket under
  `./data/surrealdb/blobs`, and an `ingest-worker` service that reads them. It proposes facts only
  when `ONTYRA_EXTRACT_MODEL` names a chat model. With authentication on, set `ONTYRA_WORKER_TOKEN`.

## Pointing it at your embedding model

The compose file expects an embedding model at `ONTYRA_EMBED_URL` (default
`http://127.0.0.1:8081/v1`, model `ONTYRA_EMBED_MODEL` = `qwen3-embedding-8b`, dimension
`ONTYRA_EMBED_DIM` = 4096). Without one, embeddings fail quietly and recall falls back to text
search only. Set the three variables in `.env` to your own server and model, and set
`ONTYRA_ABSTAIN_COSINE` for it (see [Embeddings](./embeddings.md)). Changing the model later
keeps your memories. Set the new model in `.env`, run `docker compose run --rm ontyra index
prepare --yes` (a one-off container with the new settings; the running daemon keeps the old
ones), then `docker compose up -d` to switch at once (see
[Changing the embedding model](./embeddings.md#changing-the-embedding-model)).

## Backups

Export the database as one SurrealQL file (schema and every record) while the stack is running:

```bash
ontyra db export                       # ./backups/ontyra-YYYYmmdd-HHMMSS.surql, readable by you only
ontyra db export /srv/backups --keep 14    # into a directory, keeping the 14 newest exports
ontyra db import backups/ontyra-....surql --yes   # into an EMPTY database (refuses otherwise)
```

It reads the same `ONTYRA_DB__*` settings as the daemon and needs a SurrealDB server (not an
embedded database). Uploaded files are not inside the export: with a folder bucket, `db export`
and the scheduled exports copy them into `blobs/` beside it, and `db import` restores them (see
[Document library](./documents.md#backup)). The daemon takes one by itself before a schema upgrade when scheduled
exports are on; without them, take one yourself before upgrading.

**Scheduled exports** (create `./backups` first with `mkdir -p backups`, otherwise Docker creates it
owned by root and the daemon cannot write there): set `ONTYRA_BACKUP__DIR` and the daemon exports by itself every
`ONTYRA_BACKUP__EVERY_HOURS` (24), keeping the newest `ONTYRA_BACKUP__KEEP` (14). It waits out what is
left of the interval since the newest file, so restarts do not export again. The compose file mounts
`./backups` for this and runs the daemon as `ONTYRA_UID`/`ONTYRA_GID` (set them in `.env` to your own
user so the directory is writable and the files are yours; they are readable by you only). The files hold all your
memories: keep them as private as the database. Copying `./data/surrealdb` with the stack stopped
(`docker compose stop`) also works.

## Without Docker

[Quick start](../quick-start.md) runs the daemon straight from a checkout with an embedded
database; for a separate SurrealDB point `ONTYRA_DB__URL` at it (`ws://host:port/rpc`, with `ONTYRA_DB__USERNAME` and `ONTYRA_DB__PASSWORD`). The daemon creates
or migrates the schema when it starts (see [Upgrades](#upgrades); with an embedded database there
is no automatic export, so copy its directory first).
