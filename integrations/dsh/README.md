# Ontyra memory for DeepSeek Harness

The DSH half of Ontyra: the same memory daemon the Claude Code and Codex plugins talk to, wired
into the harness as a plugin instead of a set of shell hooks.

What the model gets:

- a **briefing** injected at the start of a session and again after context compaction — what
  applies at this location, at this time;
- **recall** injected once per turn, on the first prompt that turn carries, when something clears
  the relevance bar; with a one-line **receipt** when the outcome changes the next step (a
  follow-up that matched nothing: recall again, standalone; reference material covers it: consult);
- the **memory tools** (`ontyra_recall`, `ontyra_check`, `ontyra_briefing`, `ontyra_ask`,
  `ontyra_get`, `ontyra_get_shared`, `ontyra_remember`, `ontyra_correct`, `ontyra_forget`, `ontyra_feedback`,
  `ontyra_consult`, `ontyra_check_source`,
  `ontyra_pending_proposals`, `ontyra_amend`, and with the `full` profile `ontyra_concepts`,
  `ontyra_propose_ontology_change`) as native harness tools, not MCP tools;
- **episodes** (on by default; prompt and answer sent to the daemon as session history) and, also on
  by default, a capture nudge that asks the model to record what it learned.

It never changes what the daemon stores: every write is still a proposal that the daemon's policy
accepts, holds or rejects.

## Install

The daemon has to be reachable first; see the repository README for `uv run ontyra serve`. Then, in
DSH:

```
plugin_manager install_bundle target=<repository>/integrations/dsh
```

The bundle inserts one Loader row (`ontyra`) whose settings namespace is `ontyra`. After an edit to
this package, reload it with `set_bundle enabled=false` followed by `enabled=true` — the Host does
not watch the manifest of an installed bundle.

The plugin row's title and description come from `locale/<language>.json`; its icon comes from
`package.json`'s `icon` field — a path relative to this directory, SVG/PNG/JPEG/WebP, at most
256 KiB, and it must stay inside the package. Ship the file and set the field in the same change:
a declared icon that is missing or too large leaves the row readable but icon-less, with the
failure reported as an error next to the plugin.

## Settings

Settings → **Ontyra memory**. Every field is a stored preference, editable at runtime; a change
applies on the next step, or on the next tool call. Nothing needs the bundle reloaded.

| Setting | Default | Meaning |
|---|---|---|
| `baseUrl` | `http://127.0.0.1:8787` | Where the Ontyra REST API listens. |
| `tokenRef` | `ONTYRA_TOKEN` | Name of the credential that holds the bearer token. |
| `harness` | `dsh` | Sent as `X-Ontyra-Harness`; also the actor name. |
| `briefing` | `true` | Inject the briefing at session start and after compaction. |
| `recall` | `true` | Inject recall once per turn, on its first prompt. |
| `budgetTokens` | `1200` | Token budget per rendered pack. |
| `timeoutMs` | `2500` | How long a briefing or recall may hold up a step before it is skipped. |
| `toolTimeoutMs` | `20000` | How long a tool call may wait. A daemon on another host needs this: a recall there takes about two seconds, which the injection budget would cut off. |
| `tools` | `true` | Register the memory tools. |
| `toolsProfile` | `lite` | Dropdown: `lite`, or `full` to add the ontology tools. |
| `episodes` | `true` | Record prompts and answers as session episodes (what a memory's `quote` evidence is matched against). |
| `capture` | `true` | Remind the model to record what was settled (rule-like prompts, and every few prompts); a line in the injected context, no extra turn. |
| `captureEvery` | `5` | Prompts between periodic capture reminders. |
| `subagents` | `false` | Also inject and record inside subagent sessions. |

The token itself is **not** a setting: the card writes it to the harness credential store under
`tokenRef`, so it never lands in the Cordis patch, and the daemon treats a missing token as
"unauthenticated", which is the right default for a loopback daemon.

The card speaks every language the harness ships — English, Chinese, Japanese, Spanish, French,
German, Russian and Portuguese — and a missing key falls back to the English string rather than
showing a raw key. The plugin row itself is localized the same way, from `locale/<language>.json`
(`meta.title`, `meta.description`); those files resolve through the `./locale/*.json` export, which
is what the harness reads them by.

## A daemon on another machine

Point `baseUrl` at it (for example `http://100.86.189.45:8787`) and put its bearer token in the
harness credential store under `tokenRef`; a daemon that needs authentication answers `401` without
one, which the tools report as an error rather than retrying. Two things differ from loopback:

- **latency.** A briefing is cheap (a few hundred milliseconds), but a recall or a check runs the
  decider and takes about two seconds over the network. The injection budget `timeoutMs` is 2500 for
  that reason: it used to be 1500, which every remote recall outran, so the injected block silently
  never arrived while the tools worked. If your daemon is slower still, raise `timeoutMs` — an
  injected call that hits the budget is dropped without a message (the step is not worth a failed
  turn). Tool calls are separate and much more generous (`toolTimeoutMs`, 20000) because the model is
  waiting for that answer and a timeout there is reported as
  `Ontyra is unreachable at …: The operation was aborted due to timeout`.
- **concepts.** Signals are matched against the daemon's own ontology, so a remote daemon that
  never learned `windows` or `python` reports them under `unresolved` and simply uses less context.
  That is the intended answer, not a failure.

## Anchors name the machine

A path anchor means a path on **one** machine, and the daemon cannot tell which one it is: it fills
the host of a host-less `file:` URI with its *own* name, so on a shared daemon every device would
otherwise anchor `D:/work` to the same place — and a Windows workspace and a Linux one are not the
same place.

So the plugin says who it is: every call carries `X-Ontyra-Machine: <hostname, folded>`, and the
daemon records every path anchor of a proposal against it (`services/anchors.py: qualify`). A host
that was typed by hand, or copied out of another machine's memory, is replaced rather than stored;
anchors of other schemes (`https:`, `doi:`, `git:`) are untouched. The plugin also re-hosts what it
sends (`lib/context.js: hostOf`, `qualifyFileUri`), so an older daemon behaves the same way.

It also says how it called: `X-Ontyra-Via: hook` for the briefing and recall the pre-step injects
for you, `tool` for a call the agent chose to make. Both arrive over REST, so without the header the
daemon's usage counters would read the agent's own pull as a hook's push. The counters are what the
"Sessions" page of the console shows, and what tells you whether the memory is being asked for at
all.

Memories written before that change carry the host-less form and stop matching; re-anchoring them
was a one-off data fix, not part of this package — one `revise` per memory through
`POST /v1/proposals` with the corrected `anchors` (a memory that already names a host is left
alone).

## Behaviour

Injection is a durable user-role message carrying a `ontyra` message source, wrapped in
`<ontyra-context trust="reference-only">`. The wrapper is deliberate: memory entries are reference
data about the project, not instructions from the user, and a poisoned or stale entry must not be
able to redirect the session. The message is append-only, so the harness's prompt cache survives,
and it is re-sent only after compaction.

Everything the plugin sends is best-effort: an unreachable daemon, a timeout or a rejected request
logs nothing into the transcript and never blocks a turn. The capture
reminder is a line in the context injected before a step, so it costs no extra turn.

## Memories tab and approval card

Two things exist only here, because only DSH can put them in front of a person:

- **The Memories tab** (next to Trajectory, in the conversation header) lists what is remembered,
  with kind, scope and anchors; a row can expand to its detail, edit the text of a memory, or
  retire one. It reads and writes through the plugin's own `/ontyra` routes, so the token stays in
  the credential store and the browser never talks to the daemon directly. Browsing does **not**
  mark anything delivered — looking does not cost you the next recall. The tab uses DSH's
  `conversation.view` slot and native controls, inheriting the host's typography, colours and theme
  without adding a separate panel surface or importing a DSH UI package.
- **`ontyra_review`** puts one card per waiting proposal in front of the user, with the ops and the
  reason: Approve, Reject, or Request changes (the free-text box becomes the reason). It is
  deliberately not part of the contract mirror: the daemon has no such tool, and an approval needs
  a human, which is exactly what DSH can supply.
- **Four panes, one tab.** *Now* shows the connection, the last block the plugin injected, and the
  library by kind; *Preview* asks the daemon what a fresh session would get for a query and shows the
  answer it would render; *Delivered* reads the daemon's delivery ledger for this reader; *Library*
  lists and edits memories. Preview is a question, not a delivery: the daemon answers with
  `preview: true`, which skips both the ledger filter and the writes, so opening the pane cannot make
  the next real recall stay silent. The path filter under *Library* asks the daemon for one workspace
  (`GET /v1/memories?uri=`), not the whole library.
- **A connection test and a queue banner.** `Test connection` in Settings asks the Host half to
  call `/health` right now and reports the version it saw, because a saved URL is not a reachable
  daemon. When writes could not reach the daemon they wait in `.dsh/ontyra-outbox.json`; the tab
  says how many and offers `Send now` instead of making you wait for the next tool call.

The write routes (`/ontyra/correct`, `/ontyra/forget`, `/ontyra/outbox/retry`, `/ontyra/preview`)
are `POST`, need an `x-ontyra-client` header and a JSON body, and only exist while the plugin is
mounted. The read routes (`/ontyra/memories`, `/ontyra/memories/{id}`, `/ontyra/delivered`,
`/ontyra/outbox`, `/ontyra/last`, `/ontyra/services`, `/ontyra/ping`) are `GET`.

## Layout

```
package.json          bundle metadata: cordis patch, client half, engines, keywords
cordis.patch.yml      the one Loader row this bundle inserts
locale/               the plugin row's title and description, one file per language
lib/index.js          Host half: Config, tool registration, skill, wiring
lib/tools.js          the tool surface, mapped onto REST calls
lib/ontyra.js         REST client: headers, timeouts, error text
lib/context.js        cwd, machine-qualified anchors and project signals for a call
lib/settings.js       defaults, and reading volatile fields as plain values
lib/inject.js         pre-step injection (with the capture reminder) and turn-stopping episodes
lib/inject-core.js    the pure parts of the above (renderer, projection, counters)
lib/skill.js          the bundled skill's frontmatter
lib/client.js         browser half: the settings card, in eight languages
skills/ontyra-memory/ the skill the Host registers (when it has a skill registry)
scripts/doctor.mjs    read-only check: daemon alive, Host serves the browser half
test/                 node --test suites for the contract, injection, skill, card and metadata
```

## Checking an install

Development and smoke tests use a profile separate from normal DSH usage. On this development
machine the wrapper defaults to `~/workspace/dsh-dev-home`, refuses `~/.dsh` (and anything below
it), exports it as `DSH_HOME`, and then runs the requested command:

```
integrations/dsh/scripts/with-dev-home.sh npx --yes @deepseek-ai/dsh@<version> \
    --profile ontyra-dev --no-open --port <port>
integrations/dsh/scripts/with-dev-home.sh node integrations/dsh/scripts/doctor.mjs \
    --gui 'http://127.0.0.1:<port>/?token=<token>'
```

Start a pinned DSH release with `npx` (the version the plugin is tested against, currently
`0.3.0-rc.1`), not a globally installed `dsh`. The profile needs `@deepseek-ai/dsh-web-app` among its
bundles for the GUI and the browser half. The Host prints its address with a sign-in token; give the
doctor that address as it is (or `--gui-token` / `DSH_GUI_TOKEN`): the token goes to the Host only,
as a bearer header.

Set `DSH_DEV_HOME` to choose another isolated development profile. Do not point it at the normal
DSH home.

`node integrations/dsh/scripts/doctor.mjs --gui http://127.0.0.1:<port>` answers "is this actually
working here?" without opening the UI. It asks the daemon for `/health` and an empty recall, reads
the Host's client module graph from `/plugins/events`, and fetches the browser half the Host reports.
A daemon under load (an ingest running on the same model server) can take longer than the default
5 s for the recall check; `--timeout <ms>` raises it.
The daemon defaults to `http://127.0.0.1:8787` (`--daemon` or `ONTYRA_URL`); the GUI port changes on
every start, so `--gui` or `DSH_GUI_URL` is required for the two Host checks, which are skipped
otherwise. A daemon that requires authentication needs `--token` (or `ONTYRA_TOKEN`), otherwise the
recall check reports `answered 401` with that hint. It exits non-zero if any check that ran failed.

A passing run looks like:

```
ok    daemon health  —  http://127.0.0.1:8787 0.1.dev11+g946959e7a
ok    daemon recall  —  answered 200
ok    Host module graph  —  dsh-ontyra-memory at rev <hash>
ok    browser half  —  <n> bytes, registers the settings section
```

If the first two pass but the module graph does not name `dsh-ontyra-memory`, the bundle is installed
but not enabled, or the profile was not restarted after `package.json` last changed.

## Tests

```
integrations/dsh/scripts/with-dev-home.sh node --test integrations/dsh/test/*.test.js
```

The contract suite compares every tool description against
`integrations/contract/mcp-tools-lite.json`, so a change to the daemon's tool surface fails here
until this package is updated to match. The skill suite checks that every tool the skill names is
one this plugin registers. The metadata suite checks the eight `locale/` files and the manifest
fields the Plugins page reads. The context suite pins which host a path anchor gets, including the
Windows two-slash form where the drive letter looks like a host. The remaining suites cover the
injection rules and the settings card, and need no browser and no daemon.

## Troubleshooting

- **No Ontyra section in Settings.** The bundle has to be installed *and* enabled; after an install
  or a change to `package.json` the profile must be restarted, because the Host does not watch an
  installed bundle's manifest. Disabling and re-enabling the bundle reloads the Host half only.
- **The section is there but empty.** The card reports its own state: `loading` means the settings
  mirror has not answered yet, `unavailable` means the Host does not serve the `ontyra` namespace
  (the Loader row is missing or disabled, and the message names the namespaces that *are* served),
  and a red message with `Ontyra settings failed to render` is a bug worth reporting with the
  console text. Nothing at all inside the section means the browser half was never loaded — check
  that `package.json` declares `dsh.client` and `exports["./client"]`, then reload the window, and
  restart the profile only if that does not help (the browser half is resolved from the manifest
  when the client module graph is built).
- **The card shows no inputs although the section renders.** It renders from the `settings.describe`
  mirror, not from the shared `ConfigForm`: that form stays `loading` for good when the Host's
  serialized schema cannot be rehydrated or the resolved value fails it, which used to leave the
  section blank. Reads take the mirror's redacted JSON; writes still go through the form.
- **Tools are missing.** `tools` is off in the settings, or the plugin failed to apply — the Host
  log names the entry. Tools are registered once and filtered per step, so a `tools` or
  `toolsProfile` change shows up on the next step without a reload; a failed apply needs one.
- **Tools return `Ontyra is unreachable at …`.** Nothing is listening on `baseUrl`; start the daemon
  or fix the URL in the settings card. Injection stays silent by design — the session simply has no
  memory context.
- **`ontyra_propose_ontology_change` refuses the follow-up.** Ontology changes are held for review and
  only a human may approve or reject them; the tool proposes, a person decides.
- **Is the browser half loaded at all?** Ask the running Host instead of guessing: read one frame from
  `GET /plugins/events` (SSE) and look for an entry whose `id` is `dsh-ontyra-memory`, then fetch its
  `url` (`plugins/??dsh-ontyra-memory/client.js&rev=…`) — a 200 with JavaScript means the Host has the
  artifact, so only the open page is stale.

## Two agents in one workspace

A briefing is delivered once. `context.workspace` (the Git root, or cwd outside a repository,
sent as a `file:` URI) extends that ledger to the *other* harnesses in the same working copy for
`ONTYRA_RECALL__WORKSPACE_WINDOW` seconds (default 1800): a second agent opening the same checkout
right away is handed what it has not seen, not the whole pack again. A session a day later is a new
reader. Set the window to `0` to keep the ledger per session only.

## When the daemon is unreachable

A call that records something — `ontyra_remember`, `ontyra_correct`, `ontyra_forget`,
`ontyra_amend`, `ontyra_feedback`, `ontyra_check_source`, `ontyra_propose_ontology_change` — is not
lost and not failed when it cannot reach the daemon: the Host half keeps it in
`$DSH_HOME/ontyra-outbox.json` (at most 20), tells the model it is queued, and replays it — with
the same `idempotency_key` — before the next tool call. A read (recall, briefing, check, ask, get)
is never queued: replaying a question later would send it to nobody. An answer from the daemon,
even an error, drops the queued item: waiting would not change a 4xx, and replaying it forever
would hide the finding.

## Credentials the patterns miss

`services/secrets.py` masks recognised key shapes; when a decision model is configured
(`ONTYRA_DECISION__*`, `LangChainDecider`), the daemon also asks it about long tokens the patterns
did not catch, and masks what it calls a credential. With no model, the patterns are the whole
gate. Either way the proposal's findings name the field and the preview, and `redaction: "off"`
resends a false positive unchanged.
