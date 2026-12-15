"""Adapters that fail immediately, for the "unavailable" benchmark profile.

Using a dead HTTP endpoint would make every embedding call wait for the connection timeout
(hundreds of writes while a world loads), so the profile points at these instead: the same
code path as an unreachable model (an exception from the adapter), without the wait.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


class UnavailableEmbeddings:
    """A LangChain `Embeddings` whose service is down."""

    def __init__(self, **kwargs: Any) -> None:
        del kwargs

    async def aembed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        raise RuntimeError("embedding service unavailable")

    async def aembed_query(self, text: str) -> list[float]:
        raise RuntimeError("embedding service unavailable")


class UnavailableReranker:
    """A LangChain `BaseDocumentCompressor` whose service is down."""

    async def acompress_documents(self, documents: Sequence[Any], query: str) -> list[Any]:
        raise RuntimeError("rerank service unavailable")


class UnavailableModel:
    """A LangChain decision model whose service is down."""

    async def ainvoke(self, inputs: Any) -> Any:
        raise RuntimeError("decision service unavailable")
