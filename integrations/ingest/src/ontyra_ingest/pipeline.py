"""Read a document, extract grounded statements, and propose them to the daemon."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ontyra_ingest import identity
from ontyra_ingest.chunking import chunk as make_chunks
from ontyra_ingest.concepts import Concepts
from ontyra_ingest.config import Settings
from ontyra_ingest.daemon import ApiError, Daemon, Outcome
from ontyra_ingest.grounding import find_quote, numbers, unsupported_numbers
from ontyra_ingest.llm import Llm, LlmError
from ontyra_ingest.models import Candidate, Chunk, Grounded, ParsedDocument, Rejected
from ontyra_ingest.parsers import Parser, choose
from ontyra_ingest.profiles import Profile, all_profiles, prompt
from ontyra_ingest.state import DocState, Store, file_hash, short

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
    topic: str = ""
    overview: str = ""  # what became of the document's overview: committed, held, …
    changed_tasks: int = 0  # review tasks the daemon opened for them
    errors: list[str] = field(default_factory=list[str])

    def line(self) -> str:
        return (
            f"{self.path}: {self.chunks} chunks, {self.grounded}/{self.extracted} grounded, "
            f"{self.committed} committed, {self.held} held, {self.refused} refused, "
            f"{self.failed} failed, {self.skipped} already sent"
        )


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


def chunk_key(profile: Profile, chunk: Chunk, settings: Settings) -> str:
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


def _words(text: str) -> set[str]:
    return set(_norm(text).split())


def reconcile(run: DocState, uri: str, grounded: list[Grounded]) -> int:
    """A chunk read again (the text around it changed, or it was cut differently) is worded again
    by the model. A claim with the same quote, the same numbers and nearly the same words as one
    already sent is that statement: it keeps its memory, instead of being sent again while the old
    one goes to review. A different number, or a different passage, is a different statement.
    Returns how many were matched."""
    current = {claim_key(uri, g) for g in grounded}
    old = {k: c for k, c in run.claims.items() if k not in current and c.get("quote")}
    matched = 0
    for g in grounded:
        key = claim_key(uri, g)
        if key in run.claims or not old:
            continue
        mine = _words(g.candidate.text)
        best, score = None, SAME_STATEMENT
        for k, c in old.items():
            if c.get("profile") != g.profile or _norm(c["quote"]) != _norm(g.quote):
                continue
            if numbers(c["text"]) != numbers(g.candidate.text):
                continue
            theirs = _words(c["text"])
            overlap = len(mine & theirs) / max(1, len(mine | theirs))
            if overlap >= score:
                best, score = k, overlap
        if best is not None:
            run.claims[key] = old.pop(best)
            del run.claims[best]
            matched += 1
    if matched:
        run.save()
    return matched


def overview_key(uri: str) -> str:
    """One overview per source, whatever its version: it names no counts, so an edit leaves it."""
    return short(uri, "overview")


class Pipeline:
    def __init__(
        self, settings: Settings, llm: Llm, daemon: Daemon | None, store: Store | None = None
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
        run = self.store.doc(report.uri)
        title = parsed.title or path.stem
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
        await self._submit(path, title, content_hash, grounded, run, report, topic, aliases)
        await self._overview(parsed, title, content_hash, topic, len(grounded), run, report)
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
        """Statements sent earlier that this reading no longer makes (the passage was removed or
        reworded) go to review, and only those: the daemon opens a task for each memory with
        that text, so the statements that still hold are left alone. What was reported is
        forgotten here, so it is raised once."""
        assert self.daemon is not None
        active = {p.name for p in self.profiles} | {"overview"}
        gone = {
            k: c for k, c in run.claims.items() if k not in current and c.get("profile") in active
        }
        if not gone:
            return
        holding = {c["text"] for k, c in run.claims.items() if k in current}
        texts = list(dict.fromkeys(c["text"] for c in gone.values() if c["text"] not in holding))
        try:
            for i in range(0, len(texts), 200):
                report.changed_tasks += await self.daemon.check_source(
                    report.uri, "changed", content_hash, texts[i : i + 200],
                    "the source was edited: these statements are no longer found in it",
                )  # fmt: skip
        except ApiError as exc:
            report.errors.append(f"source check: {exc}")
            return
        for key in gone:
            del run.claims[key]
        report.retired = len(texts)
        run.save()

    # ---- proposals -------------------------------------------------------------

    async def _op(
        self, g: Grounded, uri: str, title: str, medium: str, content_hash: str, fallback: str
    ) -> dict[str, Any]:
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
                        "uri": uri,
                        "medium": medium,
                        "locator": g.locator or None,
                        "quote": g.quote,
                        "title": title[:300],
                        "content_hash": content_hash,
                        "retrieved_at": datetime.now(UTC).isoformat(),
                    }
                }
            ],
        }

    async def _submit(
        self,
        path: Path,
        title: str,
        content_hash: str,
        grounded: list[Grounded],
        run: DocState,
        report: Report,
        topic: str,
        aliases: list[str],
    ) -> None:
        assert self.daemon is not None and self.concepts is not None
        medium = MEDIUM.get(path.suffix.lower(), "file")
        todo = [(claim_key(report.uri, g), g) for g in grounded]
        todo = [(key, g) for key, g in todo if key not in run.claims]
        report.skipped = len(grounded) - len(todo)
        if not todo:
            return
        try:
            about = await self.concepts.ensure(topic, [], aliases=aliases)
            built = [
                (key, await self._op(g, report.uri, title, medium, content_hash, about))
                for key, g in todo
            ]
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
                self._tally(report, run, key, outcome, record)
            run.save()

    async def _overview(
        self,
        parsed: ParsedDocument,
        title: str,
        content_hash: str,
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
        summary = await self._summary(parsed, title, topic, run, content_hash)
        if summary is None:
            report.errors.append("overview: the model gave no summary")
            return
        quote = " ".join(parsed.blocks[0].text.split())[:200]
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
            locator=f"p. {parsed.blocks[0].page}" if parsed.blocks[0].page else "",
        )
        op = await self._op(
            grounded, report.uri, title, MEDIUM.get(Path(report.path).suffix.lower(), "file"),
            content_hash, concept,
        )  # fmt: skip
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
