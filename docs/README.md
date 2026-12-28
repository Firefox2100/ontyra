# Ontyra documentation

Start with the [English site sources](docs/) or the
[Simplified Chinese translation](i18n/zh-Hans/docusaurus-plugin-content-docs/current/).
The [optimisation plan](benchmark-optimization-plan.md) links the full benchmark
results, experiments and decisions. The [document library plan](shared-document-library-plan.md)
covers storage, ingestion and access checks.

## Preview and build

Run from this directory with the pnpm version specified in `package.json`.

```bash
pnpm install --frozen-lockfile
pnpm start
pnpm start --locale zh-Hans
pnpm build
```

Each start command runs a development server. The build checks both locales
and writes static files to `build/`. The [Pages workflow](../.github/workflows/deploy-docs.yml)
deploys documentation changes on the main branch.

## Keep references and translations in sync

Edit the English page and its matching path under
`i18n/zh-Hans/docusaurus-plugin-content-docs/current/`. Keep commands, setting
names and links consistent. Give translated headings explicit IDs such as
`## 标题 {/* #heading */}` when other pages link to the English anchor.
Run `pnpm write-translations --locale zh-Hans` to refresh navigation strings.

Generate configuration, MCP and integration references from the repository
root in the project environment.

```bash
uv run --no-sync python scripts/export_settings_docs.py
uv run --no-sync python scripts/export_mcp_docs.py
uv run --no-sync python scripts/export_contract.py
```

## Reproduce measurements

See the [CANARD guide](docs/guides/canard.md) for conversational recall and
the [external benchmark README](../tests/external_benchmark_test/README.md)
for the other experiments. Keep downloaded data, profiles with credentials
and local checkpoints in the ignored `.benchmark-data/` directory.
