---
title: Bulk ingestion
---

`ontyra-ingest` is a standalone command-line client (in `integrations/ingest/`, released apart from
the daemon). It reads documents, asks a language model for the statements they make, checks every
statement against the document's own words, and proposes the survivors to the daemon as facts that
cite their source. The daemon does not know it exists: it sees an ordinary agent writing sourced
proposals, so [policy](./knowledge.md), vetting and review apply as usual.

By default it also uploads each file to the daemon's [document library](./documents.md), which
keeps it and makes its text searchable; the facts then cite that version
(`ontyra:document/<id>/<version>`), and the daemon checks every quote against it. With `--no-upload`
nothing of the source is stored beyond the quote each fact cites, and the facts cite the local file.

## Install and run

```bash
cd integrations/ingest && uv sync
export ONTYRA_URL=http://127.0.0.1:8787 ONTYRA_TOKEN=...      # same names the plugins use
export ONTYRA_INGEST_LLM_URL=http://127.0.0.1:8081/v1          # any OpenAI-compatible endpoint
export ONTYRA_INGEST_LLM_MODEL=qwen4-35b-a3b-heretic

uv run ontyra-ingest run papers/ --dry-run        # extract and check, write nothing
uv run ontyra-ingest run papers/ -p claims -p datasets
uv run ontyra-ingest parse paper.pdf              # how a file is read and cut into chunks
uv run ontyra-ingest plugins                      # parsers, identity finders, profiles
```

Every setting is also an option (`--help`). Runs are safe to repeat: the model's answers per chunk
and the proposals already accepted are kept in `~/.local/state/ontyra-ingest/`, so an interrupted
run resumes and a finished one costs nothing (see "A document that changes" below). Statements that fail the quote check are logged in
`rejected/` there, never sent.

## Who proposes the facts

`--extract` decides, for an uploaded file:

| Value | Facts are proposed by |
|---|---|
| `auto` (default) | your model if you set `ONTYRA_INGEST_LLM_URL` or `..._MODEL` (or `--llm-url`, `--model`), else the daemon's worker if it has one, else nobody |
| `client` | your model, reading the passages the daemon holds. The worker's model never sees the text |
| `server` | the daemon's worker; the command returns after the upload, and the document's `ingest` list shows the result |
| `none` | nobody: the document is only searchable |

With `--parser mineru` or `--parser grobid` (or a MinerU URL for a PDF) you read the file and send
your passages, marked `parsed_by: client` since the daemon cannot check them against the file.

The worker proposes only facts that cite the document it was given. It adds no concepts for an
account in multi-user mode (the ontology is shared): subjects use existing concepts, or
`uploaded document`.

A file you ingested with `--no-upload`, or before the library existed, stays that way on later runs
unless you pass `--upload`; uploading it proposes its facts again under the new citation.

## Letting an agent run it

The memory skill shipped with the plugins tells an agent to run `ontyra-ingest` in its shell when the
user asks for a document to be ingested: it says what it will ingest, may try `--dry-run` first,
runs the command in the background, reports the per-file summary line and afterwards looks the
facts up with `consult`. The agent does not install the client or call the daemon itself, so the
command must be on its `PATH` with its environment set where the agent runs:

```bash
uv tool install ./integrations/ingest            # puts ontyra-ingest on the PATH
# ONTYRA_URL, ONTYRA_TOKEN and ONTYRA_INGEST_* in the agent's environment, as above
```

With multi-user authentication give the client its own agent credential, so its proposals are
attributed to it and reviewed like any agent's.

## Papers: GROBID

For scholarly papers, `--parser grobid` reads a PDF through [GROBID](https://github.com/kermitt2/grobid),
which segments it the way a reader would: title, abstract, numbered sections, paragraphs, formulas,
figure and table captions, footnotes and the appendix, with the bibliography, acknowledgements and
funding set apart so they are never ingested as content. The paper's DOI or arXiv id comes from its
header, so with `--identity basic` the source is `arxiv:2507.04127` (or `doi:...`) whatever the file
is called and whichever version of the paper it is. Run it on CPU with the CRF-only image:

```bash
docker run -d --name grobid -p 127.0.0.1:8070:8070 grobid/grobid:0.8.2-crf
uv run ontyra-ingest run paper.pdf --parser grobid --grobid-url http://127.0.0.1:8070 \
    --identity basic
```

GROBID gets a page number for each block, and the client re-files figures and tables at the end of
their own page (GROBID lists them after the text). Its table reading is weaker than MinerU's, so for
a table-heavy document use MinerU; the numbers a paper's text states are still extracted. A
camera-ready PDF often prints no arXiv id; name it with `--as arxiv:2507.04127` to keep it with the
arXiv version. Header consolidation (`ONTYRA_INGEST_GROBID_CONSOLIDATE`) asks Crossref about the
paper and is off by default, so nothing leaves the machine.

## What happens to a document

1. **Parse** with the chosen parser into blocks with headings and pages.
2. **Identify** (with `--no-upload`): the source URI is the file, or a DOI or arXiv id found in its
   first page with `--identity basic`. An uploaded file is identified by its library version.
3. **Chunk** along sections (`--chunk-chars`), each chunk keeping its heading chain. A table (its
   caption and rows) is a chunk of its own: next to prose the model skips the rows, alone it makes a
   claim of each row.
4. **Extract** per chunk and profile. The model must give a quote copied from the chunk.
5. **Ground**: the quote must occur in the chunk, word for word (whitespace aside). A statement
   that fails gets one rework round, then is dropped. The stored quote is the document's own text.
   A statement that states a number its excerpt never contains (a value the model invented or
   miscopied) is dropped too, and logged in `rejected/`; this also applies to results saved earlier.
6. **Propose**: one `add` op per statement, evidence = the source (uri, locator, quote, title,
   content hash), then the overview. Concepts for subjects are resolved first (below).

## A document that changes

The client keeps its notes per **source** (the URI), not per file, so a new version of a document
costs only what changed.

- **Unchanged chunks are not asked again.** A chunk's saved answer is found by its section and
  words, not by position or page, so an edit, or pages added ahead of it, redoes only the chunks
  whose text changed. A new extraction prompt, model or `--min-usefulness` redoes only what it
  affects: a reworded `datasets` prompt re-reads for datasets and leaves the claims alone. A parser
  fix changes the text and is picked up the same way.
- **Statements already sent are not sent again.** New ones are proposed with the new content hash.
  A chunk read again is worded again by the model; a claim from the same passage (the same quote, or
  one quote inside the other), stating the same numbers from it and sharing enough words with one
  already sent, is that statement and keeps its memory (it is not retired and sent a second time).
  A table row restated as a sentence, or a table number dropped, still counts. Each earlier
  statement keeps at most one new wording, the closest. A changed number or a different passage is
  a different statement.
  Chunk boundaries move when text is added ahead of them, so about a third of a paper's chunks are
  read again for a new version.
- **Only statements the document no longer makes go to review.** The client reports the source as
  `changed` (`/v1/sources/check`) naming exactly those statements (`texts`), so each gets one
  `review_source` task (retract, revise or keep) and the statements that still hold get none. It is
  raised once. An earlier statement that one still held restates (an earlier reading kept both
  wordings as two memories) is not sent for review: the client proposes one `supersede` of it by the
  wording that remains (`restated` in the report), which waits for review like any agent supersede.
- **A moved file is the same source.** The URI follows the content: a file read before, found
  under another name or folder, keeps its source (`sources.json` records hash, URI and path). A DOI
  or arXiv id (`--identity basic`) is independent of the path altogether.
- **A file that moved and was edited** matches nothing, so it would start a new source. Name the
  old one: `ontyra-ingest run new/path.pdf --as file:///old/path.pdf` (the URI is in `sources.json`).

`ontyra-ingest check` shows where every source read so far is now: `ok`, `changed` (same path,
other content: run the ingest again), `moved` or `missing`. With `--search DIR` (repeatable) a file
that is gone from its path but found there by content is re-linked. With `--report`, sources that
are gone are reported to the daemon as `missing`, which opens a review for each memory citing them.

Where an old reading's results are not found in the new one (for example after a parser fix), the
old statements come up for review the same way.

## Reference material, and a pointer to it

A datasheet's hundreds of entries are documentation, not memory. A fact that cites a source is
therefore **reference material** (`scope: reference`): recall, briefing and check never deliver it,
so it cannot crowd out what you told the agent. It is looked up on demand:

```bash
curl -X POST $ONTYRA_URL/v1/consult -H "Authorization: Bearer $ONTYRA_TOKEN" \
  -H 'content-type: application/json' \
  -d '{"query": "light sleep current", "topic": "esp32-s3-wroom-1"}'
```

(the `consult` tool of the MCP server and the plugins). Hits carry their source, locator and quote.

For each document the client also writes one short **overview** memory, `topical` and `about` the
document's *topic* (a concept, named by the model from the title and opening, or given with
`--topic` and `--alias`; aliases are what a message can name it by). It says what the document
covers and that its entries can be looked up. It is delivered only when the work ties to the topic:

- the message names the topic (or an alias): "what current does the ESP32-S3-WROOM-1 draw in sleep";
- the work happens in a place registered as using it:

```bash
curl -X POST $ONTYRA_URL/v1/resources -H "Authorization: Bearer $ONTYRA_TOKEN" \
  -H 'content-type: application/json' \
  -d '{"uri": "file://myhost/home/me/firmware", "instance_of": ["esp32-s3-wroom-1"]}'
```

Elsewhere neither the overview nor the entries appear. `--scope contextual` makes the entries
recallable by their text again, which is rarely what you want for documentation.

## Choices

| Choice | Options |
|---|---|
| Parser (`--parser`) | `builtin` (txt, md, html, text-layer PDF; no service), `mineru` (layout-aware PDF through the API of MinerU 4.1 or later, `--mineru-url`; `ONTYRA_INGEST_MINERU_TIER` picks flash, basic, standard or advanced), `grobid` (scholarly papers through a GROBID service, `--grobid-url`; see below), `auto` (MinerU for PDFs when configured). More register through the `ontyra_ingest.parsers` entry-point group. |
| Profiles (`-p`) | `claims` (self-contained statements), `datasets` (datasets a document introduces or uses, scored 0-5 for reuse, `--min-usefulness`) |
| Identity (`--identity`) | `file`, `basic` (DOI / arXiv from the text); more via the `ontyra_ingest.identity` group |
| Concepts (`--concepts`) | `existing` (reuse a concept the ontology already has, else the document's own concept) or `create` (define new subjects). Datasets always get a concept of their own, under `dataset`. |
| Model | `--model`, `--llm-url`: any OpenAI-compatible chat endpoint |

Without `global_write` the client cannot define concepts, and files subjects under
`uploaded document` or an existing concept. The default policy holds every agent write in the review queue; a rule with `sourced: true` can
commit sourced facts at once, marked unvetted (see [vetting](./knowledge.md)).
