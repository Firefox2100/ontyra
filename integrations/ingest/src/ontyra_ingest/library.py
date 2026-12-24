"""Ingesting into the daemon's document library: the file is uploaded, the daemon keeps it and
makes it searchable, and facts are proposed from it by the worker's model, by yours, or not at
all. Your model reads the passages the daemon holds, so both cite the same text."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

from ontyra_ingest_core.daemon import ApiError, Daemon
from ontyra_ingest_core.llm import Llm
from ontyra_ingest_core.parsers import choose
from ontyra_ingest_core.pipeline import MEDIUM, Pipeline, Report, from_passages, to_passages
from ontyra_ingest_core.state import Store, file_hash

from ontyra_ingest.config import Settings

PREFIX = "ontyra:document/"
PASSAGE_CHARS = 1500
WAIT_SECONDS = 1800.0

Extract = Literal["auto", "server", "client", "none"]


def known(store: Store, path: Path) -> list[str]:
    """What this file was read as before."""
    return [uri for uri, entry in store.sources().items() if entry.get("path") == str(path)]


def read_locally_before(store: Store, path: Path) -> bool:
    """Read without the library, and not uploaded since."""
    uris = known(store, path.resolve())
    return bool(uris) and not any(uri.startswith(PREFIX) for uri in uris)


async def choose_extractor(settings: Settings, daemon: Daemon, asked: Extract) -> str:
    """`auto`: your model when you configured one, else the daemon's worker when it has one,
    else nobody (the document is only made searchable)."""
    if asked != "auto":
        return asked
    if settings.model_fields_set & {"llm_url", "llm_model"}:
        return "client"
    return "server" if await daemon.server_extraction() else "none"


def _status(detail: dict[str, Any], version: int) -> dict[str, Any]:
    jobs: list[dict[str, Any]] = detail["ingest"]
    empty: dict[str, Any] = {}
    return next((j for j in jobs if j["version"] == version), empty)


async def _passages_of(path: Path, settings: Settings) -> tuple[str, list[dict[str, Any]]]:
    """Read with your own parser, for a daemon whose worker has a weaker one."""
    parser = choose(settings, path)
    passages = to_passages(await parser.parse(path), max_chars=PASSAGE_CHARS)
    return f"{parser.name}:{getattr(parser, 'version', '?')};chars={PASSAGE_CHARS}", passages


async def _wait_for_passages(
    daemon: Daemon,
    document: str,
    version: int,
    wait: float,
    sleep: Callable[[float], Awaitable[object]],
) -> None:
    waited = 0.0
    while True:
        detail = await daemon.document(document)
        if detail is None:
            raise ApiError(404, "the document is gone")
        status = _status(detail, version)
        if status.get("passages"):
            return
        if status.get("state") == "failed":
            raise ApiError(0, f"the worker could not read it: {status.get('error')}")
        if waited >= wait:
            raise ApiError(0, "not read yet: is an ingestion worker running? Run this again later")
        await sleep(2.0)
        waited += 2.0


async def ingest(
    path: Path,
    settings: Settings,
    daemon: Daemon,
    llm: Llm,
    *,
    extract: Extract = "auto",
    wait: float = WAIT_SECONDS,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
) -> Report:
    path = await asyncio.to_thread(path.resolve)
    report = Report(path=str(path))
    store = Store(settings.state_dir)
    try:
        who = await choose_extractor(settings, daemon, extract)
        parser = choose(settings, path)  # fails here for a file no parser reads
        client_parsed = parser.name != "builtin"
        earlier = next((u for u in known(store, path) if u.startswith(PREFIX)), None)
        document = earlier.removeprefix(PREFIX) if earlier else None
        if document and await daemon.document(f"document:{document}") is None:
            document = None  # erased in the library: upload it as a new one
        data = await asyncio.to_thread(path.read_bytes)
        detail = await daemon.upload(
            data, path.name, extract=who, client_parsed=client_parsed, document=document
        )
        document = str(detail["document"]["id"]).removeprefix("document:")
        version = int(detail["document"]["latest"])
        report.uri = f"{PREFIX}{document}"
        content_hash = file_hash(path)
        store.remember(report.uri, content_hash, str(path))
        status = _status(detail, version)
        failed = status.get("state") == "failed"
        newly_asked = who == "server" and status["extract"] != who
        if client_parsed:
            # your passages are sent again, never replaced by what the worker's parser reads
            if newly_asked and status.get("passages"):
                await daemon.reparse(document, version, extract=who, client_parsed=True)
            if newly_asked or failed or not status.get("passages"):
                config, passages = await _passages_of(path, settings)
                await daemon.put_passages(document, version, config, passages)
        elif failed or newly_asked:
            await daemon.reparse(document, version, extract=who)
        if who != "client":
            then = "the worker proposes facts from it" if who == "server" else "searchable only"
            report.note = f"uploaded as version {version}; {then}"
            return report
        await _wait_for_passages(daemon, document, version, wait, sleep)
        held = await daemon.passages(document, version)
        title = str(detail["document"]["title"])
        await Pipeline(settings, llm, daemon, store).read(
            from_passages(held, title),
            report,
            title=title,
            medium=MEDIUM.get(path.suffix.lower(), "file"),
            content_hash=content_hash,
            cite=f"{report.uri}/{version}",
        )
    except ApiError as exc:
        report.errors.append(f"library: {exc}")
    except Exception as exc:  # no parser, or a parser's own failure: the batch goes on
        report.errors.append(f"{type(exc).__name__}: {exc}")
    return report
