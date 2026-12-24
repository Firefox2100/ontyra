"""`ontyra-ingest`: read documents, extract knowledge with sources, propose it to the daemon."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any

import typer
from ontyra_ingest_core import identity
from ontyra_ingest_core.chunking import chunk as make_chunks
from ontyra_ingest_core.daemon import ApiError, Daemon
from ontyra_ingest_core.llm import Llm
from ontyra_ingest_core.parsers import ParserError, choose, factories
from ontyra_ingest_core.pipeline import Pipeline, Report
from ontyra_ingest_core.profiles import all_profiles
from ontyra_ingest_core.state import Store

from ontyra_ingest import library
from ontyra_ingest.audit import Found, audit
from ontyra_ingest.config import Settings

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Bulk ingestion for Ontyra: documents in, sourced knowledge proposed to the daemon.",
)

SUFFIXES = frozenset({".txt", ".md", ".markdown", ".rst", ".html", ".htm", ".pdf"})


def _settings(**overrides: Any) -> Settings:
    return Settings(**{k: v for k, v in overrides.items() if v not in (None, [])})


def _files(paths: list[Path]) -> list[Path]:
    found: list[Path] = []
    for p in paths:
        if p.is_dir():
            found += sorted(f for f in p.rglob("*") if f.is_file() and f.suffix.lower() in SUFFIXES)
        elif p.is_file():
            found.append(p)
        else:
            raise typer.BadParameter(f"{p} does not exist")
    return found


@app.command()
def run(
    paths: Annotated[list[Path], typer.Argument(help="Files or folders (searched recursively).")],
    profile: Annotated[
        list[str] | None, typer.Option("--profile", "-p", help="claims, datasets (repeatable).")
    ] = None,
    parser: Annotated[
        str | None, typer.Option(help="auto, builtin, mineru, grobid or a plugin.")
    ] = None,
    mineru_url: Annotated[
        str | None, typer.Option(help="MinerU API, e.g. http://host:10010")
    ] = None,
    grobid_url: Annotated[
        str | None, typer.Option(help="GROBID service for papers, e.g. http://host:8070")
    ] = None,
    identity_finder: Annotated[
        str | None, typer.Option("--identity", help="file or basic (DOI/arXiv from the text).")
    ] = None,
    model: Annotated[str | None, typer.Option(help="Extraction model name.")] = None,
    llm_url: Annotated[str | None, typer.Option(help="OpenAI-compatible base URL.")] = None,
    topic: Annotated[
        str | None, typer.Option(help="What the documents are about (else the model names it).")
    ] = None,
    alias: Annotated[list[str] | None, typer.Option(help="Other names of the topic.")] = None,
    scope: Annotated[
        str | None,
        typer.Option(help="Scope of the detailed entries; unset: the daemon's (reference)."),
    ] = None,
    concepts: Annotated[
        str | None, typer.Option(help="existing: reuse concepts; create: define new subjects.")
    ] = None,
    url: Annotated[str | None, typer.Option(help="Ontyra daemon URL.")] = None,
    concurrency: Annotated[int | None, typer.Option(min=1)] = None,
    chunk_chars: Annotated[int | None, typer.Option(min=500)] = None,
    min_usefulness: Annotated[int | None, typer.Option(min=0, max=5)] = None,
    state_dir: Annotated[Path | None, typer.Option(help="Where progress is kept.")] = None,
    uri: Annotated[
        str | None,
        typer.Option(
            "--as",
            help="The source this file is, for one that moved and changed (the URI it was "
            "ingested as before, see sources.json).",
        ),
    ] = None,
    upload: Annotated[
        bool | None,
        typer.Option(
            "--upload/--no-upload",
            help="Upload the file to the daemon's document library (the default). --no-upload "
            "sends only the facts, citing the local file. A file ingested that way before stays "
            "so unless --upload.",
        ),
    ] = None,
    extract: Annotated[
        str,
        typer.Option(
            help="Who proposes facts from an uploaded file: auto, client (your model), server "
            "(the worker's) or none. auto: client when you configured a model, else server "
            "when the daemon has one."
        ),
    ] = "auto",
    dry_run: Annotated[bool, typer.Option(help="Extract and check only; write nothing.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="One JSON report per document.")] = False,
) -> None:
    """Ingest documents. Safe to repeat: finished work is not redone or resent."""
    settings = _settings(
        profiles=profile, parser=parser, mineru_url=mineru_url, grobid_url=grobid_url,
        identity=identity_finder,
        llm_model=model, llm_url=llm_url, concepts=concepts, topic=topic, aliases=alias,
        scope=scope, url=url, concurrency=concurrency,
        chunk_chars=chunk_chars, min_usefulness=min_usefulness, state_dir=state_dir,
    )  # fmt: skip
    files = _files(paths)
    if not files:
        typer.echo("nothing to ingest", err=True)
        raise typer.Exit(1)
    if uri and len(files) != 1:
        typer.echo("--as names one source: give exactly one file", err=True)
        raise typer.Exit(1)
    if extract not in ("auto", "client", "server", "none"):
        raise typer.BadParameter("--extract is auto, client, server or none")
    if uri and upload:
        raise typer.BadParameter("--as names a source read without upload")
    if dry_run or uri:
        upload = False
    reports = asyncio.run(_run(settings, files, dry_run, uri, upload, extract))
    for report in reports:
        typer.echo(json.dumps(asdict(report)) if as_json else report.line())
        for error in dict.fromkeys(report.errors):
            typer.echo(f"  ! {error}", err=True)
    if any(r.errors or r.failed for r in reports):
        raise typer.Exit(2)


async def _run(
    settings: Settings,
    files: list[Path],
    dry_run: bool,
    uri: str | None,
    upload: bool | None,
    extract: library.Extract,
) -> list[Report]:
    llm = Llm(settings)
    daemon = None if dry_run else Daemon(settings)
    try:
        if daemon:
            try:
                await daemon.health()
            except ApiError as exc:
                typer.echo(f"daemon: {exc}", err=True)
                raise typer.Exit(2) from exc
        pipeline = Pipeline(settings, llm, daemon)
        reports: list[Report] = []
        for f in files:
            uploading = upload
            if uploading is None:
                uploading = not library.read_locally_before(pipeline.store, f)
            if uploading and daemon:
                reports.append(await library.ingest(f, settings, daemon, llm, extract=extract))
            else:
                reports.append(await pipeline.ingest(f, dry_run=dry_run, uri=uri))
        return reports
    finally:
        await llm.close()
        if daemon:
            await daemon.close()


@app.command()
def parse(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    parser: Annotated[str | None, typer.Option()] = None,
    mineru_url: Annotated[str | None, typer.Option()] = None,
    grobid_url: Annotated[str | None, typer.Option()] = None,
    chunk_chars: Annotated[int, typer.Option(min=500)] = 3500,
) -> None:
    """Show how a file is read and cut into chunks (no model, no daemon)."""
    settings = _settings(parser=parser, mineru_url=mineru_url, grobid_url=grobid_url)
    try:
        parsed = asyncio.run(choose(settings, path).parse(path))
    except ParserError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    chunks = make_chunks(parsed.blocks, max_chars=chunk_chars, overlap=settings.overlap_chars)
    typer.echo(f"title: {parsed.title}\nblocks: {len(parsed.blocks)}\nchunks: {len(chunks)}")
    for c in chunks:
        typer.echo(f"\n--- chunk {c.index} [{c.locator}] {len(c.text)} chars\n{c.text[:300]}")


@app.command()
def check(
    search: Annotated[
        list[Path] | None,
        typer.Option("--search", help="Folders to look in for files that moved (repeatable)."),
    ] = None,
    report: Annotated[
        bool, typer.Option(help="Tell the daemon about sources that are gone (opens reviews).")
    ] = False,
    url: Annotated[str | None, typer.Option(help="Ontyra daemon URL.")] = None,
    state_dir: Annotated[Path | None, typer.Option(help="Where progress is kept.")] = None,
) -> None:
    """Where are the sources read earlier? A moved file (same content, found under --search) is
    re-linked; a gone one is reported to the daemon with --report, which opens a review for each
    memory that cites it. Nothing is read or changed otherwise: a file whose content changed is
    brought up to date by running `run` on it again."""
    settings = _settings(url=url, state_dir=state_dir)
    store = Store(settings.state_dir)
    findings = audit(store, search or [], SUFFIXES)
    if not findings:
        typer.echo("no sources read yet")
        return
    for f in findings:
        where = f"{f.path} -> {f.now}" if f.state == "moved" else f.path
        typer.echo(f"{f.state:8} {f.uri}  {where}")
        if f.state == "moved" and f.now:
            known = store.sources()[f.uri]
            store.remember(f.uri, known["hash"], f.now)
    # an uploaded file is kept by the daemon: losing the local copy changes nothing there
    gone = [f for f in findings if f.state == "missing" and not f.uri.startswith(library.PREFIX)]
    if report and gone:
        tasks = asyncio.run(_report_missing(settings, gone))
        typer.echo(f"reported {len(gone)} missing source(s): {tasks} review task(s) opened")
    elif gone:
        typer.echo(f"{len(gone)} missing; --report tells the daemon", err=True)
    if any(f.state == "changed" for f in findings):
        typer.echo("changed sources: run `ontyra-ingest run` on them to reconcile", err=True)


async def _report_missing(settings: Settings, gone: list[Found]) -> int:
    daemon = Daemon(settings)
    try:
        await daemon.health()
        return sum(
            [
                await daemon.check_source(
                    f.uri, "missing", None, None, "the file is no longer there"
                )
                for f in gone
            ]
        )
    except ApiError as exc:
        typer.echo(f"daemon: {exc}", err=True)
        raise typer.Exit(2) from exc
    finally:
        await daemon.close()


@app.command()
def plugins() -> None:
    """List what can be chosen: parsers, identity finders and profiles."""
    typer.echo("parsers:   " + ", ".join(sorted(factories())))
    typer.echo("identity:  " + ", ".join(sorted(identity.finders())))
    typer.echo("profiles:  " + ", ".join(all_profiles()))


def main() -> None:
    app()
