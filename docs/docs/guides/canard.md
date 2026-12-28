---
title: Reproduce conversational recall tests
---

Use this test to check whether an agent can resolve a follow-up, find the
intended record and ask for clarification when context is missing. See
[the design decision and reference scores](../research/conversational-context.md)
before comparing runs.

## Fetch and verify the data

From a source checkout with Python 3.12 and uv, run these commands at the
repository root.

```bash
uv sync --locked --extra embedded --extra mcp --extra ingest
uv run --no-sync python scripts/canard.py fetch
uv run --no-sync python scripts/canard.py validate
```

The repository contains the test offsets and annotations. Fetch downloads the
[University of Maryland release](https://doi.org/10.13016/zcop-ns5d) locally.
The [CANARD authors](https://qanta-org.github.io/research/projects/canard.html)
list CC BY-SA 4.0. Keep the archive, results and local configuration in the
ignored `.benchmark-data/` directory.

Both commands check the pinned SHA-256 before reading the ZIP, the 5,571-row
test split and the source dialogue for each of 30 targets. Expect 24 subjects
and 18 fields. Validation works offline. A checksum error leaves the existing
file untouched. Check the upstream release and move the old file aside before
fetching again. Neither command starts model inference.

## Establish a local baseline

The live run uses an isolated embedded database. It sends dataset text to
your configured model endpoints. Use a server you trust and keep credentials
out of profiles and logs. The reference profile is a local example. Copy it
and edit the three endpoint URLs for a remote installation.

```bash
cp tests/external_benchmark_test/canard.profile.example.json .benchmark-data/canard-profile.json
export BENCH_PROFILES=.benchmark-data/canard-profile.json
export BENCH_LIVE=1 BENCH_LLM_URL=http://127.0.0.1:8081/v1
export BENCH_LLM_MODEL=qwen4-35b-a3b-heretic BENCH_LLM_TEMPERATURE=0
export BENCH_LLM_THINKING=0 BENCH_LLM_EFFORT_OFF=off
uv run --no-sync python scripts/canard.py run baseline
```

Use one profile. The runner fixes the output allowance at 128 tokens and
uses a 600-token evidence preview. It runs the main comparison, then repeats
selection on prior turns without article or section headings. Both modes save
a checkpoint after each complete question. Repeat the command with the same
label to resume an interruption. Use a fresh label after changing code, prompts
or model settings. A completed label reuses saved results.

## Check a change

Keep the same archive, profile, model builds, generation settings and prompts
for both runs. Record the code revision and any local edits. The script checks
the saved protocol, model and profile names, output cap, digest, case lists,
conditions and targets. A matching profile name cannot detect a server-side
model change.

```bash
uv run --no-sync python scripts/canard.py report baseline
# After the change, with the same benchmark environment
uv run --no-sync python scripts/canard.py run candidate
uv run --no-sync python scripts/canard.py compare baseline candidate
```

The report requires 270 main rows and 60 turns-only rows. Read each arm out of
30. A guess can hit the correct record without enough support. Inspect new
guesses and wrong deliveries even if the overall score rises. The comparison
lists zero-based test offsets for paired wins and losses. Check the original
turns locally to investigate a change.

Add `--fail-on-regression` to `compare` for exit code 1 on a net score loss in
any arm, a new unsupported lookup or a newly wrong delivery. Invalid inputs
give exit code 2. Run-to-run variation can trigger the gate. Repeat unexpected
changes before attributing them to code. The report and comparison work
offline from saved checkpoints.

## Check subject tracking

After fetching the release and exporting the live profile and model settings
above, run the separate 20-question diagnostic.

```bash
export BENCH_BATCH_SEED=1 BENCH_TRACKING_LABEL=tracking-baseline
export BENCH_CANARD_PATH=.benchmark-data/CANARD_Release.zip BENCH_RESULTS_DIR=.benchmark-data
export BENCH_LLM_MAX_TOKENS=128 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_canard_tracking.py -qs
```

Inspect `.benchmark-data/canard-tracking-tracking-baseline.json`. Reuse the label
to resume or change it for a fresh run. Compare delivered IDs, actions and
subject sources by case. The isolated control passes on clarification.
The tracked and assisted arms require the exact annotated record.

## Replay complete dialogues

Use the archive and live profile above. The eight dialogues use a separate
set of 80 test turns. The two agent arms send the original heading and
either the last exchange or all preceding exchanges to the configured model.

```bash
export BENCH_BATCH_SEED=1 BENCH_DIALOGUE_LABEL=natural-baseline
export BENCH_CANARD_PATH=.benchmark-data/CANARD_Release.zip BENCH_RESULTS_DIR=.benchmark-data
export BENCH_LLM_MAX_TOKENS=128 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_canard_dialogues.py -qs
uv run --no-sync python tests/external_benchmark_test/canard_report.py .benchmark-data/canard-dialogues-natural-baseline.json
```

Use a new label and export `BENCH_DIALOGUE_NATIVE_ONLY=1` for a deterministic
replay without chat calls. Unset it for the four-arm run. Resuming with the
same label replays prior tracked requests to reconstruct session state and
skips completed model calls. Use a fresh label after code or prompt changes.

Compare the same arms across runs. A missed subject means clarification on
a labelled target. A wrong subject includes guesses on open questions.
The previous-target column is a subset of wrong subjects where the choice
matches the preceding annotation, regardless of what the system actually
selected last time. Inspect `source` to distinguish inheritance from explicit
matches. See [results](../research/conversational-context.md#whole-dialogue-replay).

## Compare subject roles and clarification

Keep the environment from the complete dialogue run. This separate set
uses 69 questions in eight other conversations. The two agent arms receive
the same heading, last exchange and candidate names. Only the instructions
change. Compare `last` and `roles`, including the `open` rows and paired losses.

```bash
unset BENCH_DIALOGUE_NATIVE_ONLY
export BENCH_DIALOGUE_ROLES=1 BENCH_DIALOGUE_LABEL=roles-baseline
uv run --no-sync pytest -p pytest_asyncio.plugin tests/external_benchmark_test/test_canard_dialogues.py -qs
uv run --no-sync python tests/external_benchmark_test/canard_report.py .benchmark-data/canard-dialogues-roles-baseline.json
unset BENCH_DIALOGUE_ROLES
```

For a service-only replay set both `BENCH_DIALOGUE_ROLES=1` and
`BENCH_DIALOGUE_NATIVE_ONLY=1` with a new label. The native arms use the
current service code. Reproducing historical service scores requires
the corresponding code version.
