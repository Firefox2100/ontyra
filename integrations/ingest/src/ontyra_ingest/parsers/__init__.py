"""Kept for parser plugins: the interface now lives in `ontyra_ingest_core.parsers`."""

from ontyra_ingest_core.parsers import Parser, ParserError, ParserFactory, choose, factories

__all__ = ["Parser", "ParserError", "ParserFactory", "choose", "factories"]
