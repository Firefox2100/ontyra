# Integrations

Everything that connects a harness to the daemon. These live in this repository so a change to
the API and the code that uses it land together, but they are **separate artifacts** and never
import `ontyra` (a unit test enforces it): the only coupling is the contract.

| Folder | What | Language |
|---|---|---|
| `contract/` | OpenAPI + MCP tool schemas, generated: `uv run python scripts/export_contract.py` (CI fails if stale) | JSON |
| `claude-code/` | Claude Code plugin: hooks over REST, MCP config | shell, JSON |
| `codex/` | Codex plugin: hooks over REST, MCP config, skill (marketplace at `.agents/plugins/`) | shell, JSON |
| `dsh/` | DeepSeek Harness plugin | JavaScript |
| `ingest/` | `ontyra-ingest`: bulk-ingestion CLI (uploads documents and proposes sourced facts over REST) | Python (typer) |

The ingestion engine is `packages/ingest-core`, shared by `ingest/` and the daemon's ingestion
worker.

Rules: talk to the daemon over REST or MCP only; fail open (a dead daemon must never block the
harness); keep prompts and task cards in the daemon (served as MCP prompts/resources), not
copied here. The daemon and the integrations share one version: a `v<version>` tag releases them
together (`scripts/sync_versions.py`).
