"""Looking things up in your documents' passages: lexical and vector hits, fused by rank.

Only the caller's own searched passages are ever read, so nothing else can reach a model. The
results are quoted reference material with their citation; recall and briefing never use them.
"""

from __future__ import annotations

import logging

from ontyra.models.documents import (
    Document,
    Passage,
    PassageHit,
    document_uri,
    passage_locator,
)
from ontyra.ports import Embedder, Hit, Store
from ontyra.services.context import Caller
from ontyra.services.spaces import EmbeddingSpaces
from ontyra.services.text import content_tokens, coverage

log = logging.getLogger(__name__)

_RRF_K = 60


class PassageSearch:
    def __init__(
        self,
        store: Store,
        embedder: Embedder | None = None,
        spaces: EmbeddingSpaces | None = None,
        *,
        min_cosine: float = 0.0,
    ) -> None:
        self.store = store
        self.embedder = embedder
        self.spaces = spaces
        self.min_cosine = min_cosine  # a vector-only match below this says nothing

    async def _vector(self, caller: Caller, query: str, pool: int) -> list[Hit]:
        space = await self.spaces.active() if self.spaces is not None else None
        if self.embedder is None or space is None:
            return []
        try:
            vector = await self.embedder.embed_query(query)
        except Exception as exc:
            log.warning("embedder unavailable, passages are searched by text: %s", exc)
            return []
        return await self.store.search_passages_vector(
            vector, caller.owner, space=space, limit=pool
        )

    async def search(self, caller: Caller, query: str, limit: int) -> list[PassageHit]:
        if not content_tokens(query):  # nothing to look up
            return []
        pool = max(limit * 4, 40)
        lexical = await self.store.search_passages_text(query, caller.owner, limit=pool)
        vector = await self._vector(caller, query, pool)
        rows = await self.store.get_many([h.rev for h in (*lexical, *vector)])
        passages = {
            k: p
            for k, p in rows.items()
            if isinstance(p, Passage) and p.owner == caller.owner and p.current
        }
        scores: dict[object, float] = {}
        # The full-text index keeps words like "the": a hit must share a content word.
        words = [
            h
            for h in lexical
            if h.rev in passages and coverage(query, passages[h.rev].search_text) > 0
        ]
        near = [h for h in vector if h.rev in passages and h.score > self.min_cosine]
        for lane in (words, near):
            for rank, hit in enumerate(lane, start=1):
                scores[hit.rev] = scores.get(hit.rev, 0.0) + 1.0 / (_RRF_K + rank)
        ranked = sorted(
            (p for k, p in passages.items() if k in scores),
            key=lambda p: (-scores[p.id], str(p.id)),
        )[:limit]
        documents = await self.store.get_many(list({p.document for p in ranked}))
        out: list[PassageHit] = []
        for p in ranked:
            document = documents.get(p.document)
            if not isinstance(document, Document) or document.owner != caller.owner:
                continue
            out.append(
                PassageHit(
                    document=p.document,
                    version=p.version,
                    ordinal=p.ordinal,
                    title=document.title,
                    text=p.text,
                    locator=passage_locator(p.page, p.section),
                    source=document_uri(p.document, p.version),
                    parsed_by=p.parsed_by,
                    score=round(scores[p.id] * (_RRF_K + 1) / 2, 4),
                )
            )
        return out
