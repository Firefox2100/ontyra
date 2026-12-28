"""The persistence port: everything services need from storage, and nothing more."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from ontyra.models import Record, RecordId
from ontyra.models.core import Episode, Memory
from ontyra.models.documents import Passage
from ontyra.models.search import RecallTrace, SearchDoc
from ontyra.ports.writes import Write


@dataclass(frozen=True)
class Hit:
    """A search lane result: the revision and the lane's raw score (BM25, or cosine)."""

    rev: RecordId
    score: float


class Store(Protocol):
    async def get(self, id: RecordId) -> Record | None:
        """One record, as the model registered for its table; `None` if absent."""
        ...

    async def select(
        self,
        table: str,
        where: Mapping[str, Any] | None = None,
        *,
        where_in: Mapping[str, Sequence[Any]] | None = None,
        where_any: Mapping[str, Any] | None = None,
        limit: int | None = 100,
        order_by: str | None = None,
        descending: bool = False,
    ) -> list[Record]:
        """Records matching equality/IN filters and an optional OR equality group."""
        ...

    async def count(self, table: str, where: Mapping[str, Any] | None = None) -> int:
        """How many records of a table match equality filters."""
        ...

    async def revisions(self, memory: RecordId) -> list[Record]:
        """Every revision of a memory, oldest first."""
        ...

    async def active_memories(
        self, kind: str, owners: Sequence[RecordId], limit: int = 500
    ) -> list[tuple[Memory, Record]]:
        """Active memories of a kind for the given owners, with their current revision."""
        ...

    async def dependents(self, rev: RecordId) -> list[RecordId]:
        """Revisions derived from `rev` (via `derived_from` edges)."""
        ...

    async def get_many(self, ids: Sequence[RecordId]) -> dict[RecordId, Record]:
        """Records by id (missing ids are absent from the result)."""
        ...

    async def search_text(
        self,
        query: str,
        owners: Sequence[RecordId],
        *,
        kinds: Sequence[str] = (),
        reference: bool | None = False,
        limit: int = 50,
    ) -> list[Hit]:
        """Full-text (BM25, any-term) hits over live revisions, best first. `reference`: False
        leaves out reference material (what recall wants), True keeps only it, None both."""
        ...

    async def search_vector(
        self,
        vector: Sequence[float],
        owners: Sequence[RecordId],
        *,
        space: str,
        kinds: Sequence[str] = (),
        reference: bool | None = False,
        limit: int = 50,
    ) -> list[Hit]:
        """Nearest live revisions in one embedding space by cosine similarity (`score` in
        [-1, 1]), best first. Revisions with no vector in that space are not found."""
        ...

    async def search_passages_text(
        self, query: str, owner: RecordId, *, limit: int = 50
    ) -> list[Hit]:
        """Full-text hits over the owner's searched passages; `Hit.rev` is the passage."""
        ...

    async def search_passages_vector(
        self, vector: Sequence[float], owner: RecordId, *, space: str, limit: int = 50
    ) -> list[Hit]:
        """The owner's nearest passages in one embedding space; `Hit.rev` is the passage."""
        ...

    async def unembedded_passages(self, space: str, limit: int = 64) -> list[Passage]:
        """Searched passages that have no vector in one space."""
        ...

    async def put_passage_vectors(
        self, space: str, rows: Sequence[tuple[Passage, Sequence[float]]], now: datetime
    ) -> None:
        """Store passages' vectors in one space."""
        ...

    async def define_space(self, space: str, dimension: int) -> None:
        """Create an embedding space's tables and vector indexes (idempotent)."""
        ...

    async def drop_space(self, space: str) -> None:
        """Remove an embedding space's table, vectors and index."""
        ...

    async def put_vectors(
        self, space: str, rows: Sequence[tuple[SearchDoc, Sequence[float]]], now: datetime
    ) -> None:
        """Store the vectors of live documents in one space."""
        ...

    async def vectors(self, space: str, revs: Sequence[RecordId]) -> dict[RecordId, list[float]]:
        """The vectors these revisions have in one space (absent ones are left out)."""
        ...

    async def count_vectors(self, space: str) -> int:
        """How many live revisions have a vector in one space."""
        ...

    async def count_docs(self) -> int:
        """How many live revisions the search index holds."""
        ...

    async def docs(
        self,
        owners: Sequence[RecordId],
        *,
        fact_subject: RecordId | None = None,
        fact_predicates: Sequence[str] = (),
        kinds: Sequence[str] = (),
        anchors: Sequence[str] | None = None,
        unanchored: bool = False,
        about: Sequence[RecordId] | None = None,
        sources: Sequence[str] | None = None,
        expires_before: datetime | None = None,
        reference: bool | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[SearchDoc]:
        """Live-revision index rows for the owners. A row is returned if it matches any given
        selector: anchored on one of `anchors`, unanchored (when `unanchored`), about one of
        `about`, or citing one of `sources`. With no selector given, every row of the
        owners/kinds (paged by `limit`). `expires_before` keeps only rows whose revision expires
        before that time (a filter, not a selector). `reference` filters by reference material
        as in `search_text`; the default (None) is every row."""
        ...

    async def doc_counts(self, owners: Sequence[RecordId]) -> dict[str, int]:
        """Live-revision index rows of the owners, counted per kind (exact, no paging)."""
        ...

    async def memory_edges(self, edge: str, memories: Sequence[RecordId]) -> list[dict[str, Any]]:
        """Edge rows touching any revision of the given memories, with `in_memory` and
        `out_memory` added. Links between revisions follow their memories across revisions."""
        ...

    async def recent_episodes(
        self, owners: Sequence[RecordId], since: datetime, limit: int
    ) -> list[Episode]:
        """Episodes of the owners at or after `since`, newest first."""
        ...

    async def uncited_episodes(self, before: datetime, limit: int) -> list[RecordId]:
        """Episodes older than `before` that no revision cites (`derived_from`)."""
        ...

    async def episodes_in_waiting_proposals(self, candidates: Sequence[RecordId]) -> set[RecordId]:
        """Candidate episodes cited by any proposal still waiting for review."""
        ...

    async def revision_states_at(self, at: datetime, limit: int) -> list[RecordId]:
        """Ids of the revisions that were committed and in force at `at` (valid, not yet
        superseded or retracted), as `rev_state` ids (equal to the revision ids)."""
        ...

    async def recent_turns(
        self, owner: RecordId, actor: RecordId, session: str
    ) -> list[RecallTrace]:
        """Last two actual recalls, so tied timestamps can be detected."""
        ...

    async def uncited_traces(self, before: datetime, limit: int) -> list[RecordId]:
        """Recall traces created before `before` that no feedback event cites."""
        ...

    async def unembedded(self, space: str, limit: int = 64) -> list[SearchDoc]:
        """Live index rows that have no vector in one space."""
        ...

    async def edges(
        self,
        edge: str,
        *,
        source: RecordId | None = None,
        target: RecordId | None = None,
        sources: Sequence[RecordId] | None = None,
        targets: Sequence[RecordId] | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """Rows of an edge table (`in`, `out`, and the edge's fields), record ids as `RecordId`."""
        ...

    async def apply(self, writes: Sequence[Write]) -> None:
        """Execute all writes as one atomic batch. Raises on any failure; nothing persists."""
        ...
