"""Embedder implementations."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence
from itertools import pairwise
from typing import Any

from ontyra.ports.adapters import Embedder


class HashEmbedder:
    """Dependency-free feature-hashing embedder (words, word pairs, character trigrams).

    No model and no network: a deterministic baseline for tests, offline use and as the
    reference point benchmarks must beat. It captures lexical overlap (including inflection
    and typos through trigrams), not meaning.
    """

    def __init__(self, dimension: int = 256) -> None:
        if dimension < 16:
            raise ValueError("dimension too small")
        self._dim = dimension

    @property
    def name(self) -> str:
        return f"hash-{self._dim}"

    @property
    def dimension(self) -> int:
        return self._dim

    def _features(self, text: str) -> list[tuple[str, float]]:
        words = re.findall(r"\w+", text.casefold())
        feats: list[tuple[str, float]] = [(f"w:{w}", 1.0) for w in words]
        feats += [(f"b:{a}_{b}", 0.7) for a, b in pairwise(words)]
        for w in words:
            padded = f"^{w}$"
            feats += [(f"c:{padded[i : i + 3]}", 0.3) for i in range(len(padded) - 2)]
        return feats

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * self._dim
        for feat, weight in self._features(text):
            h = int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=8).digest(), "big")
            vec[h % self._dim] += weight if (h >> 63) & 1 else -weight
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        return [x / norm for x in vec]

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


class LangChainEmbedder:
    """Wraps any LangChain `Embeddings` object (OpenAI-compatible APIs, Ollama, local HF…)."""

    def __init__(
        self,
        embeddings: Any,
        *,
        name: str,
        dimension: int,
        query_prefix: str = "",
        document_prefix: str = "",
        max_context_tokens: int = 4096,
    ) -> None:
        self._limit = max_context_tokens - 32
        if any(
            len(prefix.encode()) + 4 > self._limit for prefix in (query_prefix, document_prefix)
        ):
            raise ValueError("embedding context too small for prefix and one Unicode character")
        self._emb = embeddings
        self._name = name
        self._dim = dimension
        self._query_prefix = query_prefix
        self._document_prefix = document_prefix

    @property
    def name(self) -> str:
        return self._name

    @property
    def dimension(self) -> int:
        return self._dim

    def _parts(self, text: str, prefix: str) -> list[str]:
        """Bound byte-level tokenizers conservatively, leaving room for model framing."""
        limit = self._limit - len(prefix.encode())
        raw = text.encode()
        start = 0
        parts: list[str] = []
        while len(raw) - start > limit:
            part = raw[start : start + limit].decode(errors="ignore")
            boundary = max(part.rfind(sep) for sep in ("\n", ". ", "! ", "? "))
            if boundary < len(part) // 2:
                boundary = part.rfind(" ")
            if boundary >= len(part) // 2:
                part = part[: boundary + 1]
            parts.append(part)
            start += len(part.encode())
        parts.append(raw[start:].decode())
        return parts

    def _pool(self, parts: list[str], vectors: list[list[float]]) -> list[float]:
        if len(parts) == 1:
            return vectors[0]
        weights = [len(part.encode()) for part in parts]
        pooled = [
            sum(w * x for w, x in zip(weights, column, strict=True))
            for column in zip(*vectors, strict=True)
        ]
        norm = math.hypot(*pooled)
        if not norm:
            raise ValueError("embedding windows cancelled to zero")
        return [x / norm for x in pooled]

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        groups = [self._parts(t, self._document_prefix) for t in texts]
        inputs = [self._document_prefix + part for group in groups for part in group]
        vectors: list[list[float]] = []
        for start in range(0, len(inputs), 16):
            batch = inputs[start : start + 16]
            result = self._checked(await self._emb.aembed_documents(batch))
            if len(result) != len(batch):
                raise ValueError("embedding response count mismatch")
            vectors.extend(result)
        offset = 0
        output: list[list[float]] = []
        for group in groups:
            output.append(self._pool(group, vectors[offset : offset + len(group)]))
            offset += len(group)
        return output

    async def embed_query(self, text: str) -> list[float]:
        parts = self._parts(text, self._query_prefix)
        vectors = [await self._emb.aembed_query(self._query_prefix + part) for part in parts]
        return self._pool(parts, self._checked(vectors))

    def _checked(self, vectors: list[list[float]]) -> list[list[float]]:
        for v in vectors:
            if len(v) != self._dim:
                raise ValueError(
                    f"embedding model returned {len(v)} dimensions, configured {self._dim}"
                )
        return vectors


_: type[Embedder] = HashEmbedder  # structural check
