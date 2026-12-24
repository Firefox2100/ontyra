"""Embedding spaces: several embedding models' vectors side by side, and switching between them.

A space is one model's vectors (its name, dimension and document prefix), held in a table of
their own (`vec_<id>`) with its own vector index. Recall searches the *active* space only, so
vectors of different models are never compared, and filling one space never touches another
(a write to a row re-indexes its vectors, which is slow at thousands of dimensions).

Switching models (plans: see `docs` guide Embeddings):
- **Prepared**: `ontyra index prepare`, run with the new model's settings while the daemon keeps
  serving, fills a `building` space. Restarting the daemon with the new settings makes that
  space active at once; the few memories written in between are embedded in the background.
- **Not prepared**: the new space becomes active empty and fills in the background. Until a
  memory has a vector there it is found by text and concepts only.

Either way the previous space is kept as `retired` until the active one has a vector for every
live revision, so switching back meanwhile is instant; then it is dropped.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from ontyra.models import RecordId
from ontyra.models.search import EmbeddingSpace
from ontyra.ports import Create, Delete, Embedder, Store, Update

log = logging.getLogger(__name__)


def space_table(model: str, dimension: int, document_prefix: str = "") -> str:
    """The table (and space id) of a model's vectors: the same model, dimension and document
    prefix always give the same table. Migration 0002 froze a copy of this; keep them equal."""
    key = f"{model}\n{dimension}\n{document_prefix}".encode()
    return "vec_" + hashlib.sha256(key).hexdigest()[:12]


@dataclass(frozen=True)
class SpaceStatus:
    space: str
    model: str
    dimension: int
    state: str
    vectors: int  # live revisions with a vector in this space
    documents: int  # live revisions


class EmbeddingSpaces:
    """The configured embedder's space: created and activated on first use (idempotent)."""

    def __init__(
        self,
        store: Store,
        embedder: Embedder | None,
        now: Callable[[], datetime],
        *,
        document_prefix: str = "",
    ) -> None:
        self.store = store
        self.embedder = embedder
        self.now = now
        self.document_prefix = document_prefix
        self.configured = (
            space_table(embedder.name, embedder.dimension, document_prefix) if embedder else None
        )
        self._ready = False
        self._lock = asyncio.Lock()

    async def active(self) -> str | None:
        """The active space (the configured embedder's), or None without an embedder."""
        if self.configured is None:
            return None
        if not self._ready:
            async with self._lock:
                if not self._ready:
                    await self._activate()
                    self._ready = True
        return self.configured

    async def _spaces(self) -> list[EmbeddingSpace]:
        rows = await self.store.select("embedding_space", limit=1000)
        return [r for r in rows if isinstance(r, EmbeddingSpace)]

    async def _ensure(self, state: str) -> EmbeddingSpace | None:
        """Define the configured space's table and index and its record (in `state` when new);
        returns the record as it was, or None when it is new."""
        assert self.embedder is not None and self.configured is not None
        await self.store.define_space(self.configured, self.embedder.dimension)
        mine = next((s for s in await self._spaces() if str(s.id) == self._id_str), None)
        if mine is None:
            now = self.now()
            await self.store.apply(
                [
                    Create.of(
                        RecordId("embedding_space", self.configured),
                        EmbeddingSpace(
                            model=self.embedder.name,
                            dimension=self.embedder.dimension,
                            document_prefix=self.document_prefix,
                            state="active" if state == "active" else "building",
                            created_at=now,
                            activated_at=now if state == "active" else None,
                        ),
                    )
                ]
            )
        return mine

    @property
    def _id_str(self) -> str:
        return f"embedding_space:{self.configured}"

    async def _activate(self) -> None:
        mine = await self._ensure("active")
        writes: list[Create | Update] = []
        now = self.now()
        if mine is not None and mine.state != "active":
            writes.append(
                Update(
                    RecordId("embedding_space", self.configured or ""),
                    {"state": "active", "activated_at": now},
                )
            )
            log.info("embedding space %s (%s) is now active", self.configured, mine.model)
        for other in await self._spaces():
            if other.state == "active" and str(other.id) != self._id_str and other.id is not None:
                writes.append(Update(other.id, {"state": "retired"}))
                log.info(
                    "embedding space %s (%s) retired: kept until %s has every vector",
                    other.id.id,
                    other.model,
                    self.configured,
                )
        if writes:
            await self.store.apply(writes)

    async def prepare(self) -> EmbeddingSpace | None:
        """Make the configured space ready to switch to, without activating it: `building`
        unless it exists already. Returns its record as it was (None when new)."""
        return await self._ensure("building")

    async def drop(self, space: str) -> None:
        """Remove a space that is not active: its table (vectors and index) and its record."""
        id = RecordId("embedding_space", space)
        found = await self.store.get(id)
        if isinstance(found, EmbeddingSpace) and found.state == "active":
            raise ValueError("the active embedding space cannot be dropped")
        await self.store.apply([Delete(id)])
        await self.store.drop_space(space)
        if space == self.configured:
            self._ready = False

    async def drop_retired_when_complete(self) -> list[str]:
        """Drop retired spaces once the active one has a vector for every live revision."""
        if (
            self.configured is None
            or await self.store.unembedded(self.configured, limit=1)
            or await self.store.unembedded_passages(self.configured, limit=1)
        ):
            return []
        dropped: list[str] = []
        for space in await self._spaces():
            if space.state == "retired" and space.id is not None:
                await self.drop(str(space.id.id))
                dropped.append(str(space.id.id))
                log.info("dropped retired embedding space %s (%s)", space.id.id, space.model)
        return dropped

    async def status(self) -> list[SpaceStatus]:
        documents = await self.store.count_docs()
        out: list[SpaceStatus] = []
        for space in await self._spaces():
            assert space.id is not None
            table = str(space.id.id)
            out.append(
                SpaceStatus(
                    table,
                    space.model,
                    space.dimension,
                    space.state,
                    await self.store.count_vectors(table),
                    documents,
                )
            )
        return out
