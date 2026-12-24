---
title: Authentication and accounts
---

Ontyra has three ways to run, from simplest to most controlled. Whichever you pick, **the owner
of a memory is never a request parameter**: it is the global memory when accounts are off, and
the authenticated account when they are on.

| Mode | Settings | Who can call | Owner |
|---|---|---|---|
| Open (default) | nothing | anyone who can reach the port | the global memory |
| Single token | `ONTYRA_AUTH__TOKEN` | requests carrying that token | the global memory |
| Multi-user | `ONTYRA_AUTH__MULTI_USER=true` + `ONTYRA_AUTH__ADMIN_TOKEN` | requests carrying an account's credential | the account |

A token is sent as `Authorization: Bearer <token>`, on REST, on MCP and (as a sign-in) in the
console. `/health` stays open, and so do the API docs unless the deployment is public (see below).
With [single sign-on](#single-sign-on-oidc) a person signs in through your identity provider
instead, and an MCP client can sign in by itself.

:::caution Public deployments need the complete boundary
Open and single-token modes are not multi-tenant internet modes. For a public deployment, enable
`ONTYRA_SERVER__DEPLOYMENT=public`, enable multi-user auth, and place Ontyra behind a reverse
proxy or load balancer that terminates TLS,
applies HSTS, rate and body-size limits, and controls trusted forwarded headers. Keep SurrealDB and
model adapters private. If the console is enabled, set
`ONTYRA_AUTH__UI_ALLOWED_ORIGINS='["https://memory.example.com"]'`; public mode makes the cookie
Secure automatically. Explicitly setting `ONTYRA_AUTH__UI_COOKIE_SECURE=false` is refused.
:::

A public deployment also refuses the settings that would let one account affect another:
`ONTYRA_RERANK__POOL=all` and `ONTYRA_RERANK__LIVE` (the reranker would learn from everyone's
feedback, so one account could poison or leak into another's ranking), and an
`ONTYRA_AUTH__ADMIN_TOKEN` made of few distinct characters. It serves no `/docs`, `/redoc` or
`/openapi.json` (set `ONTYRA_AUTH__DOCS=true` to bring them back), and it applies per-account
[limits](#limits) by default.

Local mode is the default. It supports loopback, plain HTTP, and open or single-token use. An open
listener on a non-loopback address is refused unless
`ONTYRA_SERVER__ALLOW_OPEN_NON_LOOPBACK=true` explicitly acknowledges it. This is intended for a
bridge-network container whose host publication is still restricted to `127.0.0.1`, not for public
exposure.

## Open and single-token mode

With no token anyone who can reach the port is trusted, so keep it on loopback. Callers still
label themselves with `X-Ontyra-Actor`, `X-Ontyra-Actor-Kind` and `X-Ontyra-Harness`, which the
daemon uses to apply the review policy (a `human` may auto-commit, an `agent` waits). These
labels are not authenticated.

To require a token (at least 32 characters):

```bash
export ONTYRA_AUTH__TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

Give clients the same value as `ONTYRA_TOKEN` (the Claude Code and Codex plugins read it directly;
the DSH plugin reads the credential named by `tokenRef`). There is exactly one token, and it opens
everything. Its actor kind is fixed by
`ONTYRA_AUTH__SINGLE_USER_KIND=human|agent` (default `human`); request headers cannot elevate it.

### A separate token for agents

One token cannot tell you from your agents: both present the same value, so both get the same kind,
and with the default `human` an agent's writes commit without review and its feedback weighs as
yours. A header cannot fix that, because any agent with a shell can send whatever header it likes.
Set a second token for the harnesses instead:

```bash
export ONTYRA_AUTH__AGENT_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

A request carrying `ONTYRA_AUTH__AGENT_TOKEN` is an `agent` whatever its headers claim: its writes
go through the agent policy (held for review unless a rule says otherwise), its feedback counts as an
agent's, and it cannot sign in to the console. Give that value to the plugins and to `ontyra-ingest`
as their `ONTYRA_TOKEN`, and keep `ONTYRA_AUTH__TOKEN` for yourself and the console. An agent that
reads its own environment then finds only the agent token. The two must differ; the agent token
needs the main one and is refused in multi-user mode, where an agent credential does the same job
per account.

### The ingestion worker's token

The [document library](./documents.md)'s worker has a credential of its own, in every mode that
requires one:

```bash
export ONTYRA_AUTH__WORKER_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

Give the worker the same value as `ONTYRA_INGEST_WORKER__TOKEN`. It opens the job routes
(`/v1/jobs/…`) and nothing else, no other token opens them, and it must differ from every other
token. A claimed job reaches one version of one document.

## Multi-user mode

Each person has an **account**, which owns a private memory. An account holds any number of
**credentials**, one per thing that acts for them: themselves in the console, their Codex, their
Claude Code, their DSH profile, or a script. Each credential has its own token, its own name and a
kind:

- `human`: the person. May review proposals, and commits at once if your policy lets humans.
- `agent`: an agent acting for the person. Its writes follow the policy for agents (by default,
  held for the person to approve).

What an account may see and do:

- It reads **its own memories and the global memory**, never anyone else's.
- It writes its own memory freely (policy permitting). Writing the **global memory** (and
  changing the shared ontology and resources) needs the `global_write` permission. To put a memory
  there, send `"space": "global"` on the proposal; without permission it is rejected.
- Proposals are reviewed by a human credential of the same account; global proposals by a human
  with `global_write`. An agent credential never reviews.
- `admin` manages accounts and credentials (and retrains the reranker). Only a human credential
  of an admin can use it.

Start the daemon with a bootstrap token for the built-in `admin` account:

```bash
export ONTYRA_AUTH__MULTI_USER=true
export ONTYRA_AUTH__ADMIN_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
uv run ontyra serve
```

Then create accounts and credentials over the API (`ADMIN` is that token). The token of a new
credential appears in the response **once**; only a hash is stored.

```bash
A="Authorization: Bearer $ADMIN"
curl -s -X POST localhost:8787/v1/admin/users -H "$A" -H 'content-type: application/json' \
  -d '{"name": "alice", "permissions": []}'
curl -s -X POST localhost:8787/v1/admin/users/alice/credentials -H "$A" \
  -H 'content-type: application/json' -d '{"name": "me", "kind": "human"}'
curl -s -X POST localhost:8787/v1/admin/users/alice/credentials -H "$A" \
  -H 'content-type: application/json' -d '{"name": "codex", "kind": "agent", "harness": "codex"}'
```

Other admin calls: `GET /v1/admin/users`, `PATCH /v1/admin/users/{name}` (permissions, `disabled`),
`POST /v1/admin/users/{name}/retire`, `GET /v1/admin/credentials`,
`POST /v1/admin/credentials/{id}/revoke`, `POST /v1/admin/credentials/{id}/rotate`. A revoked
credential or a disabled account is refused immediately. Change the admin token by changing the
setting.

**The bootstrap token is a master key**: a human credential with `admin` and `global_write`. Once
you have your own administrators (by hand, or through single sign-on with
`ONTYRA_AUTH__OIDC__ADMINS`), remove `ONTYRA_AUTH__ADMIN_TOKEN` and restart: the bootstrap
credential is revoked at start and stops working; setting it again brings it back.

Give each client its own credential token as `ONTYRA_TOKEN`: the human one for the console, the
agent ones for the plugins.

In multi-user mode the `X-Ontyra-*` headers are ignored. The caller's name is `account.credential`
(for example `alice.codex`).

### Credential lifetime, rotation and self-service

A credential can expire: send `"expires_in_days": 30` when issuing it, or set
`ONTYRA_AUTH__CREDENTIAL_MAX_DAYS` to cap every new credential (it then also becomes the default
lifetime). An expired credential is refused like a revoked one. **Rotating** a credential
(`POST /v1/admin/credentials/{id}/rotate`, or the Rotate button in the console) replaces its token
with a new one in a single write: the old token stops working the moment the new one exists, and
the name, kind, harness and lifetime carry over.

A signed-in person manages their own account without an administrator, with a human credential:

| Call | What it does |
|---|---|
| `GET /v1/account` | who you are: account, permissions, the credential in use, linked identities |
| `GET /v1/account/credentials` | your credentials (never their tokens) |
| `POST /v1/account/credentials` | issue yourself an **agent** credential (for Claude Code, Codex...). Human credentials are issued by an administrator |
| `POST /v1/account/credentials/{id}/revoke` and `/rotate` | only your own; someone else's looks like it does not exist |
| `GET /v1/account/export` | everything your account owns, as one JSON document |

The console's **Account** page does the same, and shows an administrator the accounts and the
audit trail.

### Retiring an account, and what it keeps

`POST /v1/admin/users/{name}/retire` disables the account and revokes every credential. Its
memories stay: revisions are immutable, and a hard purge was deliberately not built (see the
deletion audit in the research notes). Before retiring, hand the person their data:
`GET /v1/admin/users/{name}/export` (administrator) or `GET /v1/account/export` (the person).
The export holds the memories with every revision, proposals, episodes, feedback, source checks,
tasks and document records, plus the account's credentials (without secrets) and linked identities.
It does not hold the uploaded files: download those from the
[document library](./documents.md).

### The audit trail

Account and access changes are recorded: accounts created, updated and retired, credentials issued,
revoked and rotated, identities linked, single sign-ins, exports, and the bootstrap credential
being switched off. `GET /v1/admin/audit` (filter with `action` and `user`) and the console list
them, newest first. An event never holds a token. Failed sign-ins are written to the daemon's log
only, not to the database, so that someone without a credential cannot fill it. Events are pruned
after `ONTYRA_AUTH__AUDIT_RETENTION_DAYS` (default 365).

### Limits

Per-account limits keep one authenticated account from piling up or costing more than its share
(the edge limits request rates; these limit what is stored and what is expensive). Unset, they are
off locally and default to the values below on a public deployment; `0` means unlimited.

| Setting (`ONTYRA_LIMITS__…`) | Public default | When exceeded |
|---|---|---|
| `MAX_MEMORIES` | 20000 | a write that would add memories is refused (HTTP 429) |
| `MAX_EPISODES` | 50000 | an episode is refused |
| `MAX_PENDING_PROPOSALS` | 500 | a proposal that would wait for review is refused |
| `MAX_CREDENTIALS` | 20 | issuing a credential is refused |
| `MAX_GRANTS` | 1000 | sharing another memory is refused |
| `MAX_DOCUMENT_BYTES` | 1 GiB | an upload is refused |
| `SCAN_COOLDOWN_SECONDS` | 30 | a duplicate scan, task detection or overview run again within that time is refused (429 with `Retry-After`) |

The scheduler is never held back, and the shared global memory is for administrators, so it has
no memory limit.

## Single sign-on (OIDC)

Ontyra can use your identity provider (Keycloak, Authentik, Google, Entra...) for people, and
lets an MCP client sign in by itself. Ontyra is only a **relying party** for the console and a
**resource server** for the API and MCP: it never issues tokens, holds passwords, or does MFA.
That stays with the provider. It needs multi-user mode.

```bash
export ONTYRA_AUTH__MULTI_USER=true
export ONTYRA_AUTH__OIDC__ISSUER=https://id.example.com/realms/main
export ONTYRA_AUTH__OIDC__CLIENT_ID=ontyra
export ONTYRA_AUTH__OIDC__CLIENT_SECRET=...            # the console's confidential client
export ONTYRA_AUTH__OIDC__PUBLIC_URL=https://memory.example.com
export ONTYRA_AUTH__OIDC__AUDIENCE=https://memory.example.com/mcp
export ONTYRA_AUTH__OIDC__ALLOWED='["domain:example.com"]'
export ONTYRA_AUTH__OIDC__ADMINS='["email:you@example.com"]'
```

**Who gets in.** `ALLOWED` is the admission list and an empty list admits nobody. A rule is
`sub:<subject>`, `email:<address>`, `domain:<example.com>` or `group:<name>` (the groups come from
the `GROUPS_CLAIM` claim, default `groups`). E-mail and domain rules count only when the token says
`email_verified: true`. An admitted subject without an account gets a new one with **no
permissions** (`AUTO_PROVISION=false` stops that: an administrator then links identities by hand
with `POST /v1/admin/users/{name}/identities`, using the subject the audit log shows for the refused
sign-in).

**Permissions are Ontyra's own.** Nothing in a token (roles, scopes, groups) grants `admin` or
`global_write`, so a misconfigured provider cannot make someone an administrator. The one
exception is your own list: whoever matches `ADMINS` (same rule syntax) has both permissions while
they match it. They are not saved on the account, so taking someone off the list and restarting
removes them, and credentials issued to that account do not carry them (grant permissions to the
account itself for that).
An identity is never matched to an existing account by name or e-mail, because that would let
whoever controls a claim take the account over; linking an existing account is an administrator's
explicit call. A disabled account is refused whatever the provider says.

**Console.** With `CLIENT_ID`, `CLIENT_SECRET` and `PUBLIC_URL` set, the sign-in page offers
single sign-on: authorization code flow with PKCE (S256), `state` bound to the browser by a cookie,
the ID token checked (signature from the provider's key set, issuer, audience, expiry, nonce). Register
`https://memory.example.com/ui/login/oidc/callback` as the redirect URI at the provider. The session
is the usual console cookie. Pasting a token stays available for the bootstrap admin and for
opaque credentials, but a provider's access token is refused there.

**API and MCP.** With `AUDIENCE` set, `Authorization: Bearer <jwt>` accepts an access token from the
issuer: asymmetric signature only (`ALGORITHMS`; never `none` or HMAC), `iss`, `aud` equal to
`AUDIENCE`, `exp` required, a small leeway, and an ID token is refused as an access token. Keys come
from the provider's JWKS, cached, and refreshed (at most every 30 seconds) when a token names a key
that is not cached. If the provider cannot be reached, cached keys keep working for one more
period and then everything is refused: **a provider outage never opens anything**. Opaque tokens
from the provider are not supported (there is no per-request introspection), and your opaque Ontyra
credentials keep working beside it, the right choice for scripts, hooks and the plugins.

A provider token is an **agent** unless its client (`azp` or `client_id`) is listed in
`HUMAN_CLIENTS`: its writes follow the agent policy, it cannot review, and it never administers,
even for an account that is an administrator. That is what makes it safe to let an MCP client such
as Claude Code or Codex sign in through the provider.

**MCP sign-in.** With `AUDIENCE` and `PUBLIC_URL` (or `RESOURCE_URL`, the exact URL clients
connect to) set, Ontyra publishes protected-resource metadata (RFC 9728) at
`/.well-known/oauth-protected-resource`, and answers an unauthenticated request with
`WWW-Authenticate: Bearer resource_metadata="…"`. An MCP client that supports MCP authorization
follows that to your provider, runs the browser sign-in and comes back with a token. The provider
must let such clients register (dynamic client registration) or you pre-register them, and it must
issue access tokens as JWTs whose `aud` is your `AUDIENCE`; both are provider settings, outside
Ontyra. Ontyra itself does not act as an authorization server, so clients are not told about
`/authorize` or `/token` here.

**What has been tested.** The console sign-in, bearer tokens on the API and MCP, and the
protected-resource metadata were checked against Keycloak 26. Keycloak puts `account` in a token's
`aud` by default, so add an audience mapper to the client that sets it to your `AUDIENCE`. An MCP
client's own browser sign-in, other providers and a public deployment behind TLS have not been
checked yet; try them on a scratch instance before relying on them.

Put the e-mail and group claims you rely on in the ID token (console) and in the access token (API
and MCP); a rule that needs a claim the token lacks does not match.

## The console

With any token required, `/ui/login` asks for a token (or offers single sign-on) and starts a cookie session (HttpOnly,
same-site strict, `ONTYRA_AUTH__UI_SESSION_HOURS`, default 12; a restart signs everyone out).
Only a human credential (or the single token, never the agent token) can sign in. Every state-changing form requires an
allowed `Origin` or `Referer`, and multi-user sessions re-check credential revocation, account
disablement and permissions on each request. Public HTTPS deployments must enable the secure
cookie and configure the exact external origin as shown above.

Ontyra does not fetch anchor URIs supplied in requests. The only outbound HTTP destinations are
operator-configured embedding, reranking and decision adapters; do not point those settings at
untrusted services.

## MCP tools and permission prompts

Every MCP tool carries annotations that clients such as Claude Code and Codex use to decide
whether to ask first:

| Tool | Read-only | Destructive | Notes |
|---|---|---|---|
| `recall`, `check`, `briefing`, `ask`, `consult`, `get`, `concepts`, `search`, `overview`, `neighbors`, `list_memories`, `pending_proposals`, `pending_ontology_changes`, `find_duplicates`, `feedback_outliers`, `pending_tasks` | yes | no | `recall` and `briefing` also note what they delivered in the session |
| `check_source` | no | no | stores what a client found when it re-read a cited source; `changed` and `missing` open review tasks, no memory is changed |
| `remember`, `propose_ontology_change` | no | no | records a proposal; memories change only if the policy commits it, and history is kept |
| `detect_tasks`, `claim_task`, `complete_task`, `resolve_task` | no | no | queue and close maintenance tasks; `resolve_task` also submits a `supersede` proposal as you (it commits or waits for review under the usual policy) |
| `reject`, `reject_ontology_change` | no | no | closes a held item, commits nothing |
| `approve`, `approve_ontology_change` | no | yes | commits a held item, which can supersede or retract memories or change the shared ontology |

None of them reach outside the daemon (`openWorldHint` is false), and each has a plain-language
title.
