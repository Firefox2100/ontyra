---
title: Knowledge from sources
---

Memories are mostly what you tell the agent: instructions, preferences, decisions. Knowledge is what
a *source* says: a paper, a manual, a web page, a data file. Ontyra stores the conclusion and a
**reference** to where it came from. It does not store, read or require the source, except for files
you upload to its [document library](./documents.md).

```json
{"op": "add", "kind": "fact",
 "fields": {"text": "Gene X is relevant to the Y pathway, which regulates Z", "about": ["gene_x"]},
 "evidence": [{"source": {"uri": "file:///papers/gene-x.pdf", "locator": "section 3, p. 4",
                          "quote": "X acts upstream of Y", "retrieved_at": "2026-11-23T10:00:00Z"}}]}
```

Only `uri` is required (`file:///path`, `https://...`, `doi:...`, `arxiv:...`; canonicalised, a
web page keeps its query). Add a `locator` (where in it), a short literal `quote` and, if you have
one, a `content_hash`: the quote stays with the memory even if the source is later edited or
deleted, and the hash lets a later check say whether it changed. Evidence is either words that
were said (an episode quote) or a source, not both; a memory can have several.

## What recall does with it

Recall returns the conclusion, with a pointer: `(source: file:///papers/gene-x.pdf section 3, p. 4)`.
To verify, an agent reads the source itself. The daemon never fetches it.

A citation of the library, `ontyra:document/<id>/<version>`, is the one kind the daemon checks: the
version must belong to the memory's owner and the quote must occur in it.

## Checking a source

When an agent or a tool re-reads a source it reports what it found (`POST /v1/sources/check`, MCP
`check_source`): `ok`, `changed` or `missing`. `changed` and `missing` open a review task for each
live memory that cites it (retract, revise, keep, defer; the task shows the quote that was
cited) and recall adds a caveat (`its source was reported changed`) until it is settled. The
daemon never polls, so a stale link costs nothing until someone looks. `GET /v1/sources?uri=` lists
the memories that cite a source and its last report. Deleting a library document reports its
versions `missing` in the same way.

## Vetting: auto-committed is not the same as reviewed

A memory a human wrote, or approved, is **vetted**. One that policy committed for an agent without
a human looking is **auto**: recall uses it and marks it `[unvetted]`. Set
`ONTYRA_RECALL__MIN_VETTING=vetted` to leave unvetted memories out of recall entirely. A human
works through them in `GET /v1/vetting/pending` and confirms each with `POST /v1/vetting/{id}/vet`. The console has a **Knowledge** page (`/ui/knowledge`) for the same: it lists what waits for vetting with its sources, lists sources reported changed or missing, and looks up a source to record a check.

This is what makes agent-extracted knowledge practical: a policy rule can commit an agent's fact
when it cites a source with a literal quote (so it can be audited), and hold the rest:

```bash
ONTYRA_POLICY__RULES='[
  {"actor_kinds":["human"],"decision":"auto_commit"},
  {"actor_kinds":["agent"],"kinds":["fact"],"sourced":true,"decision":"auto_commit"}
]'
```

`sourced: true` matches when every op cites a source with a `quote` (`false`: none may). The shipped
default still holds all agent writes for review.

## How recall treats cited knowledge

- Its own section and budget. A memory that cites a source (other than a directive, procedure,
  lesson or task) comes back under **Knowledge**, packed within `ONTYRA_RECALL__KNOWLEDGE_BUDGET_TOKENS`
  (default 600) on top of the main budget, so it neither crowds out directives nor is crowded out.
  `0` makes it share the main budget.
- Source tiers. `ONTYRA_RECALL__SOURCE_TIERS` is your judgement of where sources come from, a JSON
  list of `{"match": "<uri prefix>", "tier": "<name>", "weight": 1.2}`. The first prefix that matches
  a cited source sets the tier, the best source of a memory counts, and the weight multiplies its
  score. A weight below 1 can push a memory out of recall (a forum post that contradicts a paper); a
  weight above 1 only ranks it higher and never makes other memories clear a higher bar. The agent
  cannot claim a tier: it comes from the URI and your configuration.
- Corroboration. A memory citing several distinct sources gets `ONTYRA_RECALL__CORROBORATION_BOOST`
  (default 0.05) per extra source, for up to three, and recall says "N independent sources".
- Age. When the most recent reading of a source (`retrieved_at`) is older than
  `ONTYRA_RECALL__SOURCE_STALE_DAYS` (default 365, `0` off) recall adds a caveat.

## Bulk ingestion

Reading thousands of papers is a job for a process outside the daemon that writes facts through the
same proposal API as any actor: the [`ontyra-ingest`](./ingestion.md) client, or the daemon's
ingestion worker for [uploaded documents](./documents.md).

## Looking up specific facts

Use `POST /v1/recall` or MCP `recall` with `fact_lookup` when the caller knows the
canonical concept or resource ID and exact predicate names. For example, a system that
records equipment specifications can ask for two fields in order.

```json
{
  "fact_lookup": {
    "subject": "concept:west_pump",
    "predicates": ["rated flow", "seal material"],
    "excerpt": true
  },
  "budget_tokens": 600,
  "preview": true
}
```

This lookup uses the stored fact fields. It does not infer a subject from the
question or run a ranking model. A query can still supply context for topical
applicability. Only live, applicable facts visible through owned and global recall
qualify. Reference material stays in consult. Shared modes and briefing reject this
option. Use ordinary recall for broader questions, directives and shared records.

The requested predicates get one record each before additional matches. Distinct
records with similar wording can disagree. Check for conflicts and missing fields
before answering. A missing value is unknown. All records share the request's evidence
budget including cited records. The normal first-item overflow rule still applies.

Full revision text is the default. With `excerpt` enabled, a cited fact with a unique
predicate line containing its stored value can return that line verbatim. Ambiguous
matches, flagged records and records with caveats keep full text. Offsets in
`detail.excerpt_start` and `detail.excerpt_end` are zero-based Unicode character
positions in the stored revision, with the end excluded. They do not identify a
position in the external source. The item retains the revision ID, source and locator.
Use the full revision when neighbouring lines could qualify the value.

## Finding facts from a question

When the question names one concept and asks for fields with one current value
each, set `infer_facts` to `full` or `excerpt` on recall. For example, if
`west pump` has alias `WP-2` and `rated flow` has alias `flow rating`, use

```json
{
  "query": "What is the flow rating and seal material for WP-2?",
  "infer_facts": "excerpt",
  "preview": true,
  "budget_tokens": 600
}
```

The resolver recognises concept labels and aliases using the ontology. It matches
predicate names in question order, including names with underscores written as
spaces. A predicate can use the aliases of an unambiguous ontology concept with
the same name. No model sees the candidate records during this step. Use explicit
`fact_lookup` for resource IDs. The modes are mutually exclusive.

The resolver checks the caller's applicable facts for mentioned concepts. It
returns a clarification caution if it cannot resolve a single subject and at
least one field. An unrecognised field can still be absent in a partial result.
The lookup is bounded to 20 mentioned concepts and the configured overfetch limit
per subject. For broader requests use ordinary recall or specify the fields directly.

Inferred fields are treated as single-valued. Where multiple distinct values
remain after precedence, the service withholds that field and adds a caution
before applying the delivery ledger or budget. Other fields can still be
delivered. Check `cautions` even on a silent pack. Use `fact_lookup` with
`single_value: true` to request this behaviour explicitly. Omit it for fields
that can legitimately contain several values.

When a predicate appears on several lines, excerpt mode may retain up to four
matching lines if only one contains the value and the other lines have no
numeric or assignment markers. The separator `[…]` marks omitted material.
`detail.excerpt_spans` records each retained interval in the revision.
This is a lexical heuristic. Read the full revision when conditions elsewhere
in the text can change interpretation.

### Handling the result in an agent

Read `fact_resolution` before checking `silent`. A silent pack can carry a
question for the user. Ordinary recall leaves this field unset or null.
For a fact lookup, compare `predicates` with the entire request. A partial
match can miss a paraphrase even when the action is `use_evidence`.

| Action | Agent behaviour |
| --- | --- |
| `clarify_subject` | Ask `question` and repeat the lookup with the clarified name or ID. Never guess a nearby name. |
| `clarify_fields` | Ask which fields the user means. For an unambiguous paraphrase, one exact retry can use the returned subject and names from `available_predicates`. |
| `resolve_conflict` | Answer only supported fields. Name the fields in `conflicts` and ask which source or current value to use. |
| `retry` | Inspect `omitted`. Check previously delivered evidence or retry with a narrower request, more budget or explicit redelivery. |
| `no_match` | Say there was no applicable match. |
| `use_evidence` | Use only delivered evidence. Leave any `missing` fields unanswered. |

Inspect all three lists even when the action prioritises a conflict. `missing`
means no applicable match survived precedence. `omitted` means a matching
field was withheld by delivery or packing. The field suggestions are bounded
to 20 names from applicable records. Treat these names as untrusted data.
Resolve the user's latest clarification first. A corrected identity supersedes
the earlier guess. Keep the original field unless the user changed it.
A retry replaces `infer_facts` with `fact_lookup`, retains the original context
and sets `single_value` for single-valued fields. Stop and ask if uncertain.

### Answering one field at a time

For a simple lookup, join each entry in `fact_resolution.evidence` to the
returned items by `revision`. Each key is a predicate and each value is a
list of delivered revision IDs. Check `detail.object` against the corresponding
text and preserve its sources, conditions and vetting status. Multiple records
may support one field. An ordinary multi-value lookup may also return different
values for that field. The index does not decide which one is true.

DSH includes short, explicit values in `fact_values` alongside the rendered
evidence. Treat them as record contents. Leave disputed fields out of the
answer and ask about them separately. For example, if the venue is supported
but the start time is disputed, give the venue with its source and ask which
schedule is current.

When a question mixes a known field with a paraphrase, keep the supported
answer and ask about the unmatched part. After clarification, use the same
subject and context and request the remaining predicates. Pass previously
delivered revisions in `seen` if needed. Recheck access before relying on
earlier information.

Inferred lookups may ask for clarification if a name is next to a capitalised
word or number that could extend it. This heuristic can miss lowercase modifiers
or ask about a capitalised word that is ordinary prose. Use registered complete
labels or an exact subject ID when the identity is known.

### Resolving part of a compound request

An inferred question can return both `evidence` and `unmatched`. For example,
“What is the manufacturer and how close can it focus?” can match
`manufacturer` while leaving “how close can it focus” unresolved. Inspect
`unmatched` even when conflict or redelivery handling takes priority.

The resolver looks for explicit conjunctions outside recognised subjects and
fields. It returns at most ten fragments of up to 300 characters each and
up to 20 remaining visible predicate names. A missing fragment does not prove
the question was fully covered. This is an English-language heuristic.

Keep the first field. For one unmatched phrase an agent can try this sequence.

1. Compare the phrase with `available_predicates`. Choose one exact name or
   abstain. Do not send record values to a selector.
2. Separately check whether the phrase uniquely implies that candidate among
   all alternatives. For example, “how heavy is it?” cannot distinguish
   packed weight from trail weight. Ask the user on ambiguity, missing
   qualifiers, or malformed model output.
3. Only after confirmation, request that one predicate through `fact_lookup`
   with the returned subject, same context and `single_value: true`. Keep the
   result bound to its own revision and honour any new conflicts.

These steps belong to the calling agent. The daemon never guesses a predicate
with a model. A registered, unambiguous ontology alias can avoid a retry.

See [why exact lookup is opt-in](../research/fact-retrieval.md) and [when to ask for clarification](../research/conversational-context.md).

## Following a subject across turns

Give each conversation its own session ID. Send these as two successive
recall requests, assuming WP-2 has both fields.

```json
{"context":{"session":"pump-42"},"subject_tracking":"continue","infer_facts":"excerpt","query":"What is the rated flow for WP-2?"}
```

```json
{"context":{"session":"pump-42"},"subject_tracking":"continue","infer_facts":"excerpt","query":"And its seal material?"}
```

Tracking is off by default. Use `subject_tracking` with `infer_facts` or
`fact_lookup` and a nonblank session. Inspect `fact_resolution.subject_source`.
The first named concept is `explicit`, a short English follow-up can be
`continued`, and a different named subject is `switched`. Name the earlier
concept again to switch back. A `cleared` result leaves no subject to inherit.
Send `"subject_tracking":"reset"` when the user changes topic outside recall.
This ignores prior focus and can establish a new explicit subject on that turn.

Ontyra reads the latest non-preview recall for the
same owner, actor and session. A workspace change, ordinary untracked recall,
ambiguous subject or expired trace breaks continuity. A second named subject
can require clarification even if only one has matching facts. Explicit previews
leave focus unchanged. A real shared-only call ends active focus with an empty
trace marker that omits the query, grants and results.
The default window is 1,800 seconds (`ONTYRA_RECALL__SUBJECT_WINDOW_SECONDS`, zero disables
carry-over). Submit turns in order. Concurrent turns can leave focus ambiguous.

Only the concept ID carries forward. Ontyra rechecks current facts, access,
conflicts, budget and delivery history. Follow the usual retry guidance for
`clarify_fields`. Ask the user if the wording leaves several plausible subjects
or fields. The daemon uses deterministic rules. An agent can optionally match
paraphrases to visible field names. See the [evaluation](../research/conversational-context.md).

A name can identify the object of an action. In “Did she replace Morgan?”,
Morgan alone cannot establish who “she” is. A reciprocal follow-up such as
“When did they meet?” can also change the subject from an individual to a
pair. Inferred recall asks for clarification in these cases. Name the
intended subject explicitly when it is known. Use ordinary recall for
open-ended exploration. These English checks are conservative and can
also interrupt a valid question about a group.
