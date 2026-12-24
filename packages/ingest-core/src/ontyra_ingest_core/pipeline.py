"""Read a document, extract grounded statements, and propose them to the daemon."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ontyra_ingest_core import identity
from ontyra_ingest_core.chunking import chunk as make_chunks
from ontyra_ingest_core.concepts import Concepts
from ontyra_ingest_core.daemon import ApiError, Daemon, Outcome
from ontyra_ingest_core.grounding import find_quote, numbers, unsupported_numbers
from ontyra_ingest_core.llm import Llm, LlmError
from ontyra_ingest_core.models import (
    Block,
    Candidate,
    Chunk,
    Grounded,
    ParsedDocument,
    Rejected,
)
from ontyra_ingest_core.options import Options
from ontyra_ingest_core.parsers import Parser, choose
from ontyra_ingest_core.profiles import Profile, all_profiles, prompt
from ontyra_ingest_core.state import DocState, Store, file_hash, short

MEDIUM = {".pdf": "pdf", ".html": "web", ".htm": "web"}


@dataclass
class Report:
    path: str
    uri: str = ""
    chunks: int = 0
    extracted: int = 0
    grounded: int = 0
    rejected: int = 0
    committed: int = 0
    held: int = 0
    refused: int = 0
    failed: int = 0
    skipped: int = 0  # already submitted by an earlier run
    reused: int = 0  # chunks whose saved result still applied
    reworded: int = 0  # statements read again in other words that kept their memory
    retired: int = 0  # earlier statements the source no longer makes, sent for review
    restated: int = 0  # earlier statements superseded by one still held that says the same
    topic: str = ""
    overview: str = ""  # what became of the document's overview: committed, held, …
    changed_tasks: int = 0  # review tasks the daemon opened for them
    errors: list[str] = field(default_factory=list[str])
    note: str = ""  # said instead of the counts, when nothing was extracted here

    def line(self) -> str:
        if self.note:
            return f"{self.path}: {self.note}"
        return (
            f"{self.path}: {self.chunks} chunks, {self.grounded}/{self.extracted} grounded, "
            f"{self.committed} committed, {self.held} held, {self.refused} refused, "
            f"{self.failed} failed, {self.skipped} already sent"
        )


@dataclass(frozen=True)
class _Source:
    """What the evidence of this reading says about where it comes from."""

    cite: str
    title: str
    medium: str
    content_hash: str


def to_passages(parsed: ParsedDocument, *, max_chars: int) -> list[dict[str, Any]]:
    """The passages the daemon keeps for a parsed file, within its limits."""
    chunks = make_chunks(parsed.blocks, max_chars=max_chars, overlap=0)
    # a table's chunk holds only its rows: mark it, so extraction reads it as one
    rows = {b.text for b in parsed.blocks if b.table}
    return [
        {
            "text": c.text[:8000],
            "page": c.page if c.page and c.page > 0 else None,
            "section": [s[:300] for s in c.section[:12]],
            "table": bool(rows) and c.text.split("\n\n", 1)[0] in rows,
        }
        for c in chunks
    ]


def from_passages(passages: list[dict[str, Any]], title: str) -> ParsedDocument:
    """A document as the daemon holds it (`text`, `page`, `section`, `table` per passage), in the
    shape a parser gives: a heading wherever the section changes, then the text."""
    blocks: list[Block] = []
    previous: list[str] = []
    for passage in passages:
        named: list[str] = passage.get("section") or []
        section = list(named)
        page = passage.get("page")
        if section != previous and section:
            same = 0
            while same < min(len(section), len(previous)) and section[same] == previous[same]:
                same += 1
            for level in range(min(same, len(section) - 1), len(section)):
                blocks.append(Block(text=section[level], level=level + 1, page=page))
            previous = section
        blocks.append(Block(text=passage["text"], page=page, table=bool(passage.get("table"))))
    return ParsedDocument(blocks=blocks, title=title)


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", text.casefold()).strip()


def ground(candidates: list[Candidate], chunk: Chunk) -> tuple[list[Grounded], list[Rejected]]:
    good: list[Grounded] = []
    bad: list[Rejected] = []
    for cand in candidates:
        quote = find_quote(cand.quote, chunk.text)
        if quote is None:
            bad.append(Rejected(candidate=cand, chunk=chunk.index, reason="quote not in excerpt"))
        else:
            good.append(
                Grounded(candidate=cand, quote=quote, chunk=chunk.index, locator=chunk.locator)
            )
    return good, bad


def chunk_key(profile: Profile, chunk: Chunk, settings: Options) -> str:
    """Where a chunk's extraction is remembered: by what the chunk says and the section it is in,
    and by what asked for it (the profile's prompt, the model, the usefulness cut). Not by its
    position or page, so an edit, a parser fix or a new page ahead of it redoes only the chunks
    whose text changed, and a new prompt redoes only that profile."""
    asked = short(profile.system, settings.llm_model, str(settings.min_usefulness))
    return f"{profile.name}:{short(asked, ' > '.join(chunk.section), chunk.text)}"


def claim_key(uri: str, g: Grounded) -> str:
    return short(uri, g.candidate.text, g.quote)


def _profile_of(chunk_key_: str, profiles: list[Profile]) -> bool:
    """Whether a saved chunk result belongs to a profile this run asked for."""
    return chunk_key_.split(":", 1)[0] in {p.name for p in profiles}


SAME_STATEMENT = 0.6  # share of words two wordings of one claim have in common
SAME_QUOTE = 0.3  # ... when both quote exactly the same passage
MIN_CONTAINED = 20  # characters a quote needs before one inside another counts as the same passage


def _words(text: str) -> set[str]:
    return set(_norm(text).split())


def _stated_numbers(text: str, quote: str) -> set[str]:
    """The numbers a claim takes from its quote. A table or figure number it names ("listed in
    Table 17") is wording, not content, and differs between two wordings of one statement."""
    return set(numbers(text)) & set(numbers(quote))


def _same_passage(a: str, b: str) -> float | None:
    """The word overlap two wordings need to count as one statement, given their quotes: the same
    quote lets the wording change a lot (a row restated as a sentence, the module named or not);
    one quote inside the other (cut shorter or longer) needs more; different passages never."""
    a, b = _norm(a), _norm(b)
    if a == b:
        return SAME_QUOTE
    shorter, longer = sorted((a, b), key=len)
    if len(shorter) >= MIN_CONTAINED and shorter in longer:
        return SAME_STATEMENT
    return None


def restates(old: dict[str, Any], text: str, quote: str, profile: str) -> float | None:
    """Whether a claim (`text` from `quote`) says what an earlier one (`old`, as kept in the
    document's notes) said: the same profile, the same passage, the same numbers from it and
    enough words in common. Returns the share of words in common, or None."""
    if old.get("profile") != profile or not old.get("quote"):
        return None
    need = _same_passage(old["quote"], quote)
    if need is None or _stated_numbers(old["text"], old["quote"]) != _stated_numbers(text, quote):
        return None
    mine, theirs = _words(text), _words(old["text"])
    overlap = len(mine & theirs) / max(1, len(mine | theirs))
    return overlap if overlap >= need else None


def _rounds(
    ops: list[tuple[str, dict[str, Any]]], size: int = 100
) -> list[list[tuple[str, dict[str, Any]]]]:
    """Supersede ops grouped into proposals in which each surviving memory appears once (the
    daemon refuses a proposal that changes one memory twice), at most `size` ops each."""
    rounds: list[list[tuple[str, dict[str, Any]]]] = []
    used: list[set[str]] = []
    for item in ops:
        new = item[1]["new"]
        at = next((i for i, r in enumerate(rounds) if new not in used[i] and len(r) < size), None)
        if at is None:
            rounds.append([])
            used.append(set())
            at = len(rounds) - 1
        rounds[at].append(item)
        used[at].add(new)
    return rounds


def reconcile(run: DocState, uri: str, grounded: list[Grounded]) -> int:
    """A chunk read again (the text around it changed, it was cut differently, or the prompt
    changed) is worded again by the model. A claim that restates one already sent (`restates`)
    keeps that memory, instead of being sent again while the old one goes to review. A different
    number, or a different passage, is a different statement. Each old claim matches at most one
    new one, the closest pairs first. Returns how many were matched."""
    current = {claim_key(uri, g) for g in grounded}
    old = {k: c for k, c in run.claims.items() if k not in current and c.get("quote")}
    pairs: list[tuple[float, int, str]] = []
    for i, g in enumerate(grounded):
        if not old or claim_key(uri, g) in run.claims:
            continue
        for k, c in old.items():
            overlap = restates(c, g.candidate.text, g.quote, g.profile)
            if overlap is not None:
                pairs.append((overlap, i, k))
    matched = 0
    taken: set[int] = set()
    for _, i, k in sorted(pairs, reverse=True):
        if i in taken or k not in old:
            continue
        taken.add(i)
        run.claims[claim_key(uri, grounded[i])] = old.pop(k)
        del run.claims[k]
        matched += 1
    if matched:
        run.save()
    return matched


def overview_key(uri: str) -> str:
    """One overview per source, whatever its version: it names no counts, so an edit leaves it."""
    return short(uri, "overview")


class Pipeline:
    def __init__(
        self, settings: Options, llm: Llm, daemon: Daemon | None, store: Store | None = None
    ) -> None:
        self.settings = settings
        self.llm = llm
        self.daemon = daemon
        self.store = store or Store(settings.state_dir)
        available = all_profiles()
        unknown = [p for p in settings.profiles if p not in available]
        if unknown:
            raise ValueError(f"unknown profile {unknown[0]!r}; available: {', '.join(available)}")
        self.profiles = [available[p] for p in settings.profiles]
        self._lock = asyncio.Lock()
        self.concepts = Concepts(daemon, settings.concepts) if daemon else None

    # ---- extraction ------------------------------------------------------------

    async def _extract(
        self, profile: Profile, chunk: Chunk, title: str | None
    ) -> tuple[list[Grounded], list[Rejected], int]:
        payload = await self.llm.json(profile.system, profile.user(chunk, title))
        candidates = profile.read(payload, self.settings)
        good, bad = ground(candidates, chunk)
        total = len(candidates)
        for _ in range(self.settings.rework_rounds):
            if not bad:
                break
            payload = await self.llm.json(
                profile.system, profile.rework(chunk, title, [r.candidate for r in bad])
            )
            again = profile.read(payload, self.settings)
            total += len(again) - len(bad)  # the reworked entries replace the ones that failed
            fixed, bad = ground(again, chunk)
            good += fixed
        return [g.model_copy(update={"profile": profile.name}) for g in good], bad, total

    async def _chunk(
        self,
        profile: Profile,
        chunk: Chunk,
        title: str | None,
        run: DocState,
        report: Report,
        gate: asyncio.Semaphore,
    ) -> None:
        key = chunk_key(profile, chunk, self.settings)
        if key in run.chunks:
            report.reused += 1
            return
        async with gate:
            try:
                good, bad, total = await self._extract(profile, chunk, title)
            except LlmError as exc:
                report.errors.append(f"chunk {chunk.index} ({profile.name}): {exc}")
                return
        async with self._lock:
            run.chunks[key] = {
                "extracted": total,
                "ok": [g.model_dump(mode="json") for g in good],
                "rejected": [r.model_dump(mode="json") for r in bad],
            }
            run.save()

    async def _parse(self, parser: Parser, path: Path, content_hash: str) -> ParsedDocument:
        """The file read once per content and parser reading, whatever it is called or wherever."""
        key = short(content_hash, parser.name, getattr(parser, "version", ""))
        if (cached := self.store.parsed(key)) is not None:
            return ParsedDocument.model_validate(cached)
        parsed = await parser.parse(path)
        self.store.keep_parsed(key, parsed.model_dump(mode="json"))
        return parsed

    async def _summary(
        self, parsed: ParsedDocument, title: str, topic: str, run: DocState, content_hash: str
    ) -> str | None:
        """Two or three sentences on what the document covers, written once per version."""
        cached: dict[str, str] = run.data.get("summary") or {}
        if cached.get("hash") == content_hash:
            return cached["text"]
        outline = "\n".join(f"{'  ' * (b.level - 1)}- {b.text}" for b in parsed.blocks if b.level)
        opening = "\n".join(b.text for b in parsed.blocks if b.level == 0)[:1500]
        try:
            card = await self.llm.json(
                prompt("overview"),
                f"Title: {title}\nSubject: {topic}\n\nOutline:\n{outline[:3000]}"
                f"\n\nOpening:\n{opening}",
            )
        except LlmError:
            return None
        row: dict[str, Any] = card if isinstance(card, dict) else {}  # pyright: ignore[reportUnknownVariableType]
        summary = str(row.get("summary") or "").strip()
        if summary:
            run.data["summary"] = {"hash": content_hash, "text": summary}
            run.save()
        return summary or None

    async def _topic(
        self, parsed: ParsedDocument, title: str, run: DocState
    ) -> tuple[str, list[str]]:
        """What the document is about and what it is called: given, or named by the model once."""
        s = self.settings
        if s.topic:
            return s.topic, list(s.aliases)
        cached: dict[str, Any] | None = run.data.get("topic")
        if cached is None:
            opening = "\n".join(b.text for b in parsed.blocks if b.level == 0)[:1500]
            try:
                card = await self.llm.json(
                    prompt("topic"), f"Title: {title}\n\nOpening:\n{opening}"
                )
                label = str(card.get("topic") or "").strip()
                raw = card.get("aliases")
                names: list[Any] = raw if isinstance(raw, list) else []  # pyright: ignore[reportUnknownVariableType]
                cached = {
                    "topic": label or title,
                    "aliases": [str(a).strip() for a in names[:8]],
                }
            except (LlmError, AttributeError):
                cached = {"topic": title, "aliases": []}
            run.data["topic"] = cached
            run.save()
        known: list[str] = cached["aliases"]
        return str(cached["topic"]), [a for a in known if a] + list(s.aliases)

    # ---- one document ----------------------------------------------------------

    async def ingest(self, path: Path, *, dry_run: bool = False, uri: str | None = None) -> Report:
        """Read one file. `uri` says which source it is (a file that moved and changed no longer
        matches by content, so name its earlier source here); else the source is found from
        the document's DOI or arXiv id, from an earlier reading of the same content, or from the
        path."""
        path = await asyncio.to_thread(path.resolve)
        report = Report(path=str(path))
        content_hash = file_hash(path)
        s = self.settings
        try:
            parser = choose(s, path)
            parsed = await self._parse(parser, path, content_hash)
        except Exception as exc:  # no parser, or a parser's own failure: the batch goes on
            report.errors.append(f"parse: {exc}")
            return report
        finder = identity.finders().get(s.identity)
        if finder is None:
            raise ValueError(f"unknown identity finder {s.identity!r}")
        known = self.store.uri_of(content_hash) or path.as_uri()
        report.uri = uri or identity.uri_for(finder(parsed), known)
        if not dry_run:
            self.store.remember(report.uri, content_hash, str(path))
        return await self.read(
            parsed,
            report,
            title=parsed.title or path.stem,
            medium=MEDIUM.get(path.suffix.lower(), "file"),
            content_hash=content_hash,
            cite=report.uri,
            dry_run=dry_run,
        )

    async def read(
        self,
        parsed: ParsedDocument,
        report: Report,
        *,
        title: str,
        medium: str,
        content_hash: str,
        cite: str,
        dry_run: bool = False,
    ) -> Report:
        """Extract from an already parsed document and propose what is found. `report.uri`
        names the source across its versions (what was sent is remembered under it); `cite` is
        the URI the evidence names, which differs when each version has its own."""
        s = self.settings
        run = self.store.doc(report.uri)
        chunks = make_chunks(parsed.blocks, max_chars=s.chunk_chars, overlap=s.overlap_chars)
        report.chunks = len(chunks)
        skip = [re.compile(p, re.I) for p in s.skip_sections]
        chunks = [
            c for c in chunks if not any(r.search(h.strip()) for h in c.section for r in skip)
        ]

        topic, aliases = await self._topic(parsed, title, run)
        report.topic = topic
        gate = asyncio.Semaphore(max(1, s.concurrency))
        await asyncio.gather(
            *(self._chunk(p, c, title, run, report, gate) for c in chunks for p in self.profiles)
        )

        grounded: list[Grounded] = []
        seen: set[str] = set()
        rejected: list[Rejected] = []
        kept = {chunk_key(p, c, s): c for c in chunks for p in self.profiles}
        for key, entry in run.chunks.items():
            if (chunk := kept.get(key)) is None:
                continue
            report.extracted += int(entry["extracted"])
            rejected += [Rejected.model_validate(r) for r in entry["rejected"]]
            for raw in entry["ok"]:
                # where the entry sits now: a result kept from an earlier version may have moved
                item = Grounded.model_validate(raw).model_copy(
                    update={"locator": chunk.locator, "chunk": chunk.index}
                )
                # a value the excerpt never contains is dropped here, not when it was extracted,
                # so results saved before the check existed are held to it too
                wrong = unsupported_numbers(
                    item.candidate.text, " ".join([*chunk.section, chunk.text])
                )
                if wrong:
                    reason = f"number not in excerpt: {', '.join(wrong)}"
                    rejected.append(
                        Rejected(candidate=item.candidate, chunk=chunk.index, reason=reason)
                    )
                    continue
                if (norm := _norm(item.candidate.text)) not in seen:
                    seen.add(norm)
                    grounded.append(item)
        report.grounded, report.rejected = len(grounded), len(rejected)
        log_key = short(report.uri)
        self._log_rejected(log_key, rejected)
        if dry_run or self.daemon is None:
            self._dry_dump(log_key, grounded)
            return report

        report.reworded = reconcile(run, report.uri, grounded)
        source = _Source(cite, title, medium, content_hash)
        await self._submit(source, grounded, run, report, topic, aliases)
        await self._overview(parsed, source, topic, len(grounded), run, report)
        if not report.errors and report.failed == 0:
            current = {claim_key(report.uri, g) for g in grounded}
            if grounded:
                current.add(overview_key(report.uri))
            await self._retire(report, run, current, content_hash)
            for key in [k for k in run.chunks if k not in kept and _profile_of(k, self.profiles)]:
                del run.chunks[key]  # results for text that is no longer in the document
            run.save()
        return report

    def _log_rejected(self, key: str, rejected: list[Rejected]) -> None:
        log = self.store.rejected_log(key)
        if not rejected:
            return
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("w", encoding="utf-8") as handle:
            for r in rejected:
                handle.write(json.dumps(r.model_dump(mode="json"), ensure_ascii=False) + "\n")

    def _dry_dump(self, key: str, grounded: list[Grounded]) -> None:
        out = self.store.root / "dry" / f"{key}.jsonl"
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as handle:
            for g in grounded:
                handle.write(json.dumps(g.model_dump(mode="json"), ensure_ascii=False) + "\n")

    async def _retire(
        self, report: Report, run: DocState, current: set[str], content_hash: str
    ) -> None:
        """Statements sent earlier that this reading no longer makes. One that a statement still
        held restates (an earlier reading kept both wordings) is superseded by it, in one
        proposal; the others, and any whose memory cannot be found, go to review: the daemon
        opens a task for each memory with that text, so the statements that still hold are left
        alone. What was handled is forgotten here, so it is raised once."""
        assert self.daemon is not None
        active = {p.name for p in self.profiles} | {"overview"}
        gone = {
            k: c for k, c in run.claims.items() if k not in current and c.get("profile") in active
        }
        if not gone:
            return
        held = {k: c for k, c in run.claims.items() if k in current}
        superseded = await self._supersede(report, gone, held)
        holding = {c["text"] for c in held.values()}
        by_source: dict[str, list[str]] = {}
        for k, c in gone.items():
            if k not in superseded and c["text"] not in holding:
                by_source.setdefault(c.get("source", report.uri), []).append(c["text"])
        texts = list(dict.fromkeys(t for found in by_source.values() for t in found))
        try:
            for source, found in by_source.items():
                unique = list(dict.fromkeys(found))
                for i in range(0, len(unique), 200):
                    report.changed_tasks += await self.daemon.check_source(
                        source, "changed", content_hash, unique[i : i + 200],
                        "the source was edited: these statements are no longer found in it",
                    )  # fmt: skip
        except ApiError as exc:
            report.errors.append(f"source check: {exc}")
            return
        for key in gone:
            del run.claims[key]
        report.retired = len(texts)
        run.save()

    async def _supersede(
        self, report: Report, gone: dict[str, dict[str, Any]], held: dict[str, dict[str, Any]]
    ) -> set[str]:
        """Supersede each gone statement by the held one that restates it most closely. Returns
        the keys handled (proposal committed or waiting for review)."""
        daemon = self.daemon
        assert daemon is not None
        pairs: list[tuple[str, str]] = []
        for k, c in gone.items():
            scored = [
                (score, h)
                for h, n in held.items()
                if (score := restates(c, n["text"], n["quote"], n.get("profile", ""))) is not None
            ]
            if scored:
                pairs.append((k, max(scored)[1]))
        if not pairs:
            return set()
        memories: dict[str, dict[str, str]] = {}

        async def memory(claim: dict[str, Any]) -> str | None:
            proposal = str(claim.get("proposal", ""))
            if not proposal.startswith("proposal:"):
                return None
            if proposal not in memories:
                try:
                    memories[proposal] = await daemon.memories(proposal)
                except ApiError:
                    memories[proposal] = {}
            return memories[proposal].get(claim["text"])

        ops: list[tuple[str, dict[str, Any]]] = []
        for k, h in pairs:
            old, new = await memory(gone[k]), await memory(held[h])
            if old and new and old != new:
                ops.append((k, {
                    "op": "supersede", "new": new, "target": old, "reason_code": "merged",
                    "reason": f"the source states this again as: {held[h]['text']}",
                }))  # fmt: skip
        done: set[str] = set()
        for part in _rounds(ops):
            key = short(report.uri, "restated", *sorted(op["target"] for _, op in part))
            outcome = await daemon.submit(
                [op for _, op in part], key, f"restated statements from {report.uri}"
            )
            if outcome.status in ("committed", "held"):
                done |= {k for k, _ in part}
                report.restated += len(part)
            else:
                report.errors.append(
                    f"superseding restated statements: {outcome.status} {outcome.detail}".strip()
                )
        return done

    # ---- proposals -------------------------------------------------------------

    async def _op(self, g: Grounded, source: _Source, fallback: str) -> dict[str, Any]:
        assert self.concepts is not None
        cand = g.candidate
        subject = await self.concepts.subject(cand.subject, cand.parents, fallback)
        fields: dict[str, Any] = {
            "text": cand.text,
            "subject": subject,
            "predicate": cand.predicate,
            "object": cand.object,
            "about": [fallback],
        }
        if self.settings.scope:
            fields["scope"] = self.settings.scope
        return {
            "op": "add",
            "kind": cand.kind,
            "fields": fields,
            "evidence": [
                {
                    "source": {
                        "uri": source.cite,
                        "medium": source.medium,
                        "locator": g.locator or None,
                        "quote": g.quote,
                        "title": source.title[:300],
                        "content_hash": source.content_hash,
                        "retrieved_at": datetime.now(UTC).isoformat(),
                    }
                }
            ],
        }

    async def _submit(
        self,
        source: _Source,
        grounded: list[Grounded],
        run: DocState,
        report: Report,
        topic: str,
        aliases: list[str],
    ) -> None:
        assert self.daemon is not None and self.concepts is not None
        todo = [(claim_key(report.uri, g), g) for g in grounded]
        todo = [(key, g) for key, g in todo if key not in run.claims]
        report.skipped = len(grounded) - len(todo)
        if not todo:
            return
        try:
            about = await self.concepts.ensure(topic, [], aliases=aliases)
            built = [(key, await self._op(g, source, about)) for key, g in todo]
        except ApiError as exc:
            report.errors.append(f"concepts: {exc}")
            report.failed += len(todo)
            return
        held = dict(todo)
        size = max(1, self.settings.batch_size)
        for i in range(0, len(built), size):
            batch = built[i : i + size]
            outcomes = await self._send(batch, report.uri)
            for (key, _), outcome in zip(batch, outcomes, strict=True):
                g = held[key]
                record = {"text": g.candidate.text, "quote": g.quote, "profile": g.profile}
                if source.cite != report.uri:
                    record["source"] = source.cite
                self._tally(report, run, key, outcome, record)
            run.save()

    async def _overview(
        self,
        parsed: ParsedDocument,
        source: _Source,
        topic: str,
        entries: int,
        run: DocState,
        report: Report,
    ) -> None:
        """One topical memory per document that says the material exists, so an agent working on
        the topic knows to look it up. The detailed entries themselves are never delivered."""
        assert self.daemon is not None and self.concepts is not None
        key = overview_key(report.uri)
        if key in run.claims or not parsed.blocks or entries == 0:
            return
        title = source.title
        summary = await self._summary(parsed, title, topic, run, source.content_hash)
        if summary is None:
            report.errors.append("overview: the model gave no summary")
            return
        first = parsed.blocks[0]
        if source.cite.startswith("ontyra:document/"):
            # the daemon checks this quote against the passages, which hold no headings
            first = next((b for b in parsed.blocks if b.level == 0), first)
        quote = " ".join(first.text.split())[:200]
        text = (
            f'There are notes on {topic} from "{title}": {summary} The detailed '
            f"entries can be looked up with `consult` (topic: {topic})."
        )
        try:
            concept = await self.concepts.ensure(topic, [])
        except ApiError as exc:
            report.errors.append(f"overview: {exc}")
            return
        grounded = Grounded(
            candidate=Candidate(
                text=text, subject=topic, predicate="is documented in", object=title, quote=quote
            ),
            quote=quote,
            chunk=0,
            locator=f"p. {first.page}" if first.page else "",
        )
        op = await self._op(grounded, source, concept)
        op["fields"]["scope"] = "topical"
        outcome = (await self._send([(key, op)], report.uri))[0]
        report.overview = outcome.status
        if outcome.status in ("committed", "held"):
            run.claims[key] = {
                "proposal": outcome.proposal or outcome.status,
                "text": text,
                "quote": quote,
                "profile": "overview",
            }
            if source.cite != report.uri:
                run.claims[key]["source"] = source.cite
            run.save()
        else:
            report.errors.append(f"overview {outcome.status}: {outcome.detail}")

    async def _send(self, batch: list[tuple[str, dict[str, Any]]], uri: str) -> list[Outcome]:
        assert self.daemon is not None
        note = f"ingested from {uri}"
        whole = await self.daemon.submit(
            [op for _, op in batch], short(*(k for k, _ in batch)), note
        )
        if whole.status in ("committed", "held") or len(batch) == 1:
            return [whole] * len(batch)
        # One bad statement rejects a whole proposal: find which, send the rest.
        return [await self.daemon.submit([op], key, note) for key, op in batch]

    @staticmethod
    def _tally(
        report: Report, run: DocState, key: str, outcome: Outcome, record: dict[str, str]
    ) -> None:
        if outcome.status == "committed":
            report.committed += 1
        elif outcome.status == "held":
            report.held += 1
        elif outcome.status == "rejected":
            report.refused += 1
            codes = ", ".join(sorted({str(f.get("code")) for f in outcome.findings}))
            report.errors.append(f"refused: {codes or 'validation'}")
            return
        else:
            report.failed += 1
            report.errors.append(f"failed: {outcome.detail}")
            return
        run.claims[key] = {"proposal": outcome.proposal or outcome.status, **record}
