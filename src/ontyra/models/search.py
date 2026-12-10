"""Derived read models: the search index, embeddings, the delivery ledger and recall traces.

Everything here is rebuildable from revisions (except the ledger and traces, which record
what was delivered and why).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from ontyra.models.base import (
    ActorRef,
    ConceptRef,
    Indexed,
    MemoryRef,
    OwnerRef,
    Record,
    RevRef,
)
from ontyra.models.kinds import KindName, Scope
from ontyra.models.registry import registry


@registry.table("search_doc")
class SearchDoc(Record):
    """One row per *live* revision (current, committed, active); id equals the revision's id.

    Superseded and retracted revisions are removed from the index in the same atomic batch,
    so a lane can never return a stale item.
    """

    rev: Annotated[RevRef, Indexed(unique=True)]
    memory: Annotated[MemoryRef, Indexed()]
    kind: KindName
    owner: Annotated[OwnerRef, Indexed()]
    text: str  # full-text indexed (see storage.schema EXTRA_DDL)
    anchors: list[str] = []  # canonical anchor URIs; empty = unanchored
    sources: list[str] = []  # canonical URIs of the sources it cites
    about: list[ConceptRef] = []
    scope: Scope = "contextual"  # the revision's scope; reference rows stay out of recall lanes
    expires_at: datetime | None = None  # the revision's expiry (expiry checks use it)
    created_at: datetime


@registry.table("embedding_space")
class EmbeddingSpace(Record):
    """One embedding model's vectors: which model (name, dimension, document prefix), where they
    are and where the space stands. The vectors live in a table of their own, named like the
    record id (`vec_<id>`, one row per live revision, row id = revision id, with its own vector
    index); those tables are created and removed at run time, outside the frozen schema.

    `active`: what recall searches. `building`: being filled before a switch (`ontyra index
    prepare`). `retired`: the previous active space, kept until the new one has a vector for
    every live revision (so switching back is instant), then dropped.
    """

    model: str
    dimension: int
    document_prefix: str = ""
    state: Literal["building", "active", "retired"]
    created_at: datetime
    activated_at: datetime | None = None


@registry.table("delivery")
class Delivery(Record):
    """Recall ledger: what was already delivered to a session, and recently to a workspace."""

    owner: Annotated[OwnerRef, Indexed()]
    session: Annotated[str, Indexed()]
    # The working copy the delivery happened in. A second harness in the same workspace shares
    # these rows for a while, so it is not handed the briefing the first one already has.
    workspace: Annotated[str | None, Indexed()] = None
    memory: MemoryRef
    rev: RevRef
    delivered_at: datetime
    notified: bool = False  # a correction notice was already sent


@registry.table("recall_trace", immutable=True, prunable=True)
class RecallTrace(Record):
    """Why each item of a recall pack was (or was not) delivered, for debugging and evaluation."""

    owner: Annotated[OwnerRef, Indexed()]
    actor: ActorRef
    path: str
    session: str | None = None
    via: str | None = (
        None  # how it came in: `hook` (a push), `tool` (the agent's own call), `rest`,
        # `mcp`, or `console`
    )
    abstain: str | None = None  # why a silent answer was silent (`no_match`, ...)
    request: dict[str, Any]
    items: list[dict[str, Any]]
    dropped: list[dict[str, Any]] = []
    # What the engine saw: the best candidates' lane scores (the features calibration and
    # reranker training learn from), and whether the request stayed silent.
    scoring: dict[str, Any] | None = None  # None: recorded before scores were kept, or turned off
    created_at: datetime
