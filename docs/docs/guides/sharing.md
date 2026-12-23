---
title: Sharing memories
---

In multi-user mode one account can let another read a single memory. Sharing is per memory and per
revision: the recipient gets that text and nothing else, not its history, evidence or neighbours.
If you revise the memory, the share stops working until you share it again.

Only a person (a human credential) can share, accept or decline. Agents can read and, once a share
is accepted, retrieve it.

## Share and withdraw

```bash
curl -X PUT  -H "Authorization: Bearer $ALICE" -H 'content-type: application/json' \
  -d '{"recipient": "bob"}' http://127.0.0.1:8787/v1/memories/<id>/share
curl -X DELETE -H "Authorization: Bearer $ALICE" http://127.0.0.1:8787/v1/memories/<id>/share/bob
```

`GET /v1/shares/outgoing` lists who can read which of your memories. Memories in the shared
(global) space, session passages and memories derived from other memories cannot be shared.

## Accept or decline

A new share does not enter the recipient's recall or search. They see what was offered, without the
text, with `GET /v1/shares/incoming`, can read one with `GET /v1/memories/<id>/shared` (or the
`get_shared` tool), and accept the revision they saw:

```bash
curl -X POST -H "Authorization: Bearer $BOB" -H 'content-type: application/json' \
  -d '{"revision": "<revision>"}' http://127.0.0.1:8787/v1/shares/<id>/accept
curl -X DELETE -H "Authorization: Bearer $BOB" http://127.0.0.1:8787/v1/shares/<id>
```

The second call declines or drops it. An accepted share appears when a recall or search asks for it
(`include_shared` or `shared_only`), marked as shared evidence and never as a rule to follow.

## Limits and accounts

`ONTYRA_LIMITS__MAX_GRANTS` caps how many memories an account can share out (1000 on a public
deployment, unlimited locally). Retiring an account withdraws its shares; a disabled account's
shares cannot be read while it is disabled. The account export lists shares in both directions.
