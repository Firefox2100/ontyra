"""`ontyra ingest-worker`: reads uploaded files into passages, outside the daemon.

It claims a job over the daemon's API, parses the file with the shared ingestion engine, and
sends the passages back. Parser crashes and load stay in this process; if it dies, the lease
runs out and another worker takes the job.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

import httpx
from ontyra_ingest_core.chunking import chunk
from ontyra_ingest_core.daemon import ApiError
from ontyra_ingest_core.llm import Llm
from ontyra_ingest_core.options import Options
from ontyra_ingest_core.parsers import Parser, ParserError, choose

from ontyra.config import IngestWorkerSettings
from ontyra.models.documents import JobClaim, PassageIn
from ontyra.worker.extract import Extraction

log = logging.getLogger(__name__)

MAX_PASSAGES = 20_000


class Unreadable(Exception):
    """This file cannot be read, however often it is tried."""


def options(settings: IngestWorkerSettings) -> Options:
    return Options(
        parser=settings.parser,
        mineru_url=settings.mineru_url,
        mineru_tier=settings.mineru_tier,
        mineru_timeout=settings.mineru_timeout,
        grobid_url=settings.grobid_url,
        grobid_timeout=settings.grobid_timeout,
    )


def _parse_in_thread(parser: Parser, path: Path) -> Any:
    # its own event loop: a parser that works without yielding must not stop the lease renewal
    return asyncio.run(parser.parse(path))


async def read_passages(
    data: bytes, filename: str, settings: IngestWorkerSettings
) -> tuple[str, list[PassageIn]]:
    """The processing configuration used, and the file's passages."""
    suffix = PurePosixPath(filename).suffix.lower()
    if not suffix.isascii() or not suffix[1:].isalnum():
        suffix = ""
    with tempfile.TemporaryDirectory(prefix="ontyra-ingest-") as directory:
        path = Path(directory) / f"file{suffix}"
        await asyncio.to_thread(path.write_bytes, data)
        try:
            parser = choose(options(settings), path)
            parsed = await asyncio.to_thread(_parse_in_thread, parser, path)
        except httpx.HTTPError:
            raise  # a parsing service that is down: worth another try
        except ParserError as exc:
            raise Unreadable(str(exc)) from exc
        except Exception as exc:
            raise Unreadable(f"{type(exc).__name__}: {exc}") from exc
    chunks = chunk(parsed.blocks, max_chars=settings.passage_chars, overlap=0)
    if len(chunks) > MAX_PASSAGES:
        raise Unreadable(f"over {MAX_PASSAGES} passages")
    # a table's chunk holds only its rows: mark it, so extraction reads it as one
    rows = {b.text for b in parsed.blocks if b.table}
    tables = {c.index for c in chunks if rows and c.text.split("\n\n", 1)[0] in rows}
    config = f"{parser.name}:{getattr(parser, 'version', '?')};chars={settings.passage_chars}"
    return config, [
        PassageIn(
            text=c.text[:8000],
            page=c.page if c.page and c.page > 0 else None,
            section=[s[:300] for s in c.section[:12]],
            table=c.index in tables,
        )
        for c in chunks
    ]


async def _renew(
    client: httpx.AsyncClient, claim: JobClaim, extraction: Extraction | None = None
) -> None:
    while True:
        await asyncio.sleep(claim.lease_seconds / 3)
        try:
            response = await client.post(f"/v1/jobs/{claim.job}/renew", json={"lease": claim.lease})
            response.raise_for_status()
            if extraction is not None:  # what was read so far survives this worker
                await extraction.flush()
        except (httpx.HTTPError, ApiError) as exc:
            log.warning("could not renew job %s: %s", claim.job, exc)


async def _fail(client: httpx.AsyncClient, claim: JobClaim, error: str, *, retry: bool) -> None:
    log.warning("job %s (%s) failed: %s", claim.job, claim.filename, error)
    told = await client.post(
        f"/v1/jobs/{claim.job}/fail",
        json={"lease": claim.lease, "error": error[:2000], "retry": retry},
    )
    told.raise_for_status()


async def _extract(
    client: httpx.AsyncClient,
    claim: JobClaim,
    settings: IngestWorkerSettings,
    llm: Llm | None,
) -> None:
    extraction = Extraction(client, claim, settings, llm)
    heartbeat = asyncio.create_task(_renew(client, claim, extraction))
    try:
        result = await extraction.run()
        sent = await client.post(
            f"/v1/jobs/{claim.job}/done", json={"lease": claim.lease, "result": result}
        )
        sent.raise_for_status()
        log.info("job %s: %s: %s", claim.job, claim.filename, result)
    except (ApiError, httpx.HTTPError) as exc:
        await _fail(client, claim, str(exc), retry=True)
    finally:
        heartbeat.cancel()
        if llm is None:
            await extraction.llm.close()


async def _work(client: httpx.AsyncClient, claim: JobClaim, settings: IngestWorkerSettings) -> None:
    base = f"/v1/jobs/{claim.job}"
    response = await client.get(f"{base}/content", headers={"X-Ontyra-Lease": claim.lease})
    response.raise_for_status()
    data = response.content
    heartbeat = asyncio.create_task(_renew(client, claim))
    try:
        if hashlib.sha256(data).hexdigest() != claim.digest.removeprefix("sha256:"):
            raise httpx.TransportError("the file arrived damaged")
        config, passages = await read_passages(data, claim.filename, settings)
        sent = await client.post(
            f"{base}/passages",
            json={
                "lease": claim.lease,
                "config": config,
                "passages": [p.model_dump(exclude_none=True) for p in passages],
            },
        )
        sent.raise_for_status()
        log.info("job %s: %s read into %d passage(s)", claim.job, claim.filename, len(passages))
    except (Unreadable, httpx.HTTPError) as exc:
        await _fail(client, claim, str(exc), retry=not isinstance(exc, Unreadable))
    finally:
        heartbeat.cancel()


async def work_once(
    client: httpx.AsyncClient, settings: IngestWorkerSettings, llm: Llm | None = None
) -> bool:
    """Claim and finish one job; False when none is waiting. `llm` replaces the configured
    model's client (tests)."""
    response = await client.post(
        "/v1/jobs/claim",
        json={"worker": settings.name, "extract": settings.llm_model is not None},
    )
    response.raise_for_status()
    if response.status_code == 204:
        return False
    claim = JobClaim.model_validate(response.json())
    if claim.stage == "extract":
        await _extract(client, claim, settings, llm)
    else:
        await _work(client, claim, settings)
    return True


def client_for(settings: IngestWorkerSettings) -> httpx.AsyncClient:
    headers = (
        {"Authorization": f"Bearer {settings.token.get_secret_value()}"} if settings.token else {}
    )
    return httpx.AsyncClient(base_url=settings.url, headers=headers, timeout=300)


async def run(settings: IngestWorkerSettings, *, once: bool = False) -> None:
    """Work until stopped; with `once`, until nothing is waiting."""
    async with client_for(settings) as client:
        while True:
            try:
                if await work_once(client, settings):
                    continue
            except httpx.HTTPError as exc:
                if once:
                    raise
                log.warning("the daemon at %s did not answer: %s", settings.url, exc)
            if once:
                return
            await asyncio.sleep(settings.poll_seconds)
