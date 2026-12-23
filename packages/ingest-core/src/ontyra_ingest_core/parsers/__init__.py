"""Parsers turn a file into blocks. Built-ins: `builtin`, `mineru`, `grobid`. More register
through the `ontyra_ingest.parsers` entry-point group (name -> factory taking the settings)."""

from __future__ import annotations

from collections.abc import Callable
from importlib.metadata import entry_points
from pathlib import Path
from typing import Protocol

from ontyra_ingest_core.models import ParsedDocument
from ontyra_ingest_core.options import Options


class Parser(Protocol):
    name: str
    suffixes: frozenset[str]
    # Identifies how the parser reads: bump it when a fix changes its output. It is part of a
    # run's key, so saved results made with an older reading are not reused. Optional.
    version: str

    async def parse(self, path: Path) -> ParsedDocument: ...


ParserFactory = Callable[[Options], Parser]


class ParserError(Exception):
    pass


def _builtin(settings: Options) -> Parser:
    from ontyra_ingest_core.parsers.builtin import BuiltinParser

    return BuiltinParser()


def _mineru(settings: Options) -> Parser:
    from ontyra_ingest_core.parsers.mineru import MinerUParser

    if not settings.mineru_url:
        raise ParserError("the mineru parser needs ONTYRA_INGEST_MINERU_URL (or --mineru-url)")
    return MinerUParser(settings.mineru_url, settings.mineru_tier, settings.mineru_timeout)


def _grobid(settings: Options) -> Parser:
    from ontyra_ingest_core.parsers.grobid import GrobidParser

    if not settings.grobid_url:
        raise ParserError("the grobid parser needs ONTYRA_INGEST_GROBID_URL (or --grobid-url)")
    return GrobidParser(settings.grobid_url, settings.grobid_timeout, settings.grobid_consolidate)


def factories() -> dict[str, ParserFactory]:
    found: dict[str, ParserFactory] = {"builtin": _builtin, "mineru": _mineru, "grobid": _grobid}
    for ep in entry_points(group="ontyra_ingest.parsers"):
        found[ep.name] = ep.load()
    return found


def choose(settings: Options, path: Path) -> Parser:
    """The parser named by the settings; `auto` takes MinerU for a PDF when it is configured and
    the built-in parser otherwise."""
    available = factories()
    name = settings.parser
    if name == "auto":
        name = "mineru" if path.suffix.lower() == ".pdf" and settings.mineru_url else "builtin"
    if name not in available:
        raise ParserError(f"unknown parser {name!r}; available: {', '.join(sorted(available))}")
    parser = available[name](settings)
    if path.suffix.lower() not in parser.suffixes:
        raise ParserError(f"parser {parser.name!r} does not read {path.suffix or 'this'} files")
    return parser
