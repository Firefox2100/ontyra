"""Embedding spaces: switching models without wiping, prepared or not, and switching back."""

from datetime import UTC, datetime

import pytest

from ontyra.adapters.embeddings import HashEmbedder
from ontyra.app import Application
from ontyra.models import RecordId
from ontyra.models.search import EmbeddingSpace
from ontyra.services import Caller
from ontyra.services.indexing import IndexService
from ontyra.services.spaces import EmbeddingSpaces, space_table

OWNERS = [RecordId("owner", "global")]


def now() -> datetime:
    return datetime.now(UTC)


def other_model(app: Application, dimension: int = 64) -> tuple[EmbeddingSpaces, IndexService]:
    """What a daemon (or `ontyra index prepare`) configured with another model would build."""
    embedder = HashEmbedder(dimension)
    spaces = EmbeddingSpaces(app.recall.store, embedder, now)
    return spaces, IndexService(app.recall.store, embedder, now, spaces)


async def states(app: Application) -> dict[str, str]:
    rows = await app.recall.store.select("embedding_space")
    return {str(r.id.id): r.state for r in rows if isinstance(r, EmbeddingSpace) and r.id}


def test_a_space_is_named_by_model_dimension_and_prefix() -> None:
    assert space_table("m", 8) == space_table("m", 8)
    assert len({space_table("m", 8), space_table("m", 16), space_table("m", 8, "doc: ")}) == 3
    assert space_table("m", 8).startswith("vec_") and len(space_table("m", 8)) == 16


async def test_the_configured_space_is_active_and_searched(
    app: Application, agent: Caller, remember
) -> None:
    await remember("fact", "the api listens on port 8080")
    field = await app.spaces.active()
    assert field is not None and field == space_table("hash-256", 256)
    assert await states(app) == {field: "active"}
    vector = await HashEmbedder(256).embed_query("api port")
    hits = await app.recall.store.search_vector(vector, OWNERS, space=field)
    assert len(hits) == 1 and hits[0].score > 0


async def test_a_prepared_space_is_filled_while_the_old_one_serves_then_switched_to(
    app: Application, agent: Caller, remember
) -> None:
    await remember("fact", "alpha is the first letter")
    old = await app.spaces.active()
    assert old is not None
    new_spaces, new_indexer = other_model(app)
    new = new_spaces.configured
    assert new is not None and new != old

    await new_spaces.prepare()
    assert await new_indexer.backfill(space=new) == 1
    assert await states(app) == {old: "active", new: "building"}
    # the old daemon keeps serving and writing into its own space only
    await remember("fact", "beta is the second letter")
    assert len(await app.recall.store.unembedded(new)) == 1
    assert await app.recall.store.unembedded(old) == []

    # restart with the new model: active at once, the gap is filled, the old space dropped
    assert await new_spaces.active() == new
    assert await states(app) == {old: "retired", new: "active"}
    assert await new_indexer.catch_up() == 1
    assert await states(app) == {new: "active"}
    assert await app.recall.store.count_vectors(new) == 2
    assert old not in (await app.db.info_db())["tables"]  # vectors and index went with it


async def test_switching_back_before_the_new_space_is_complete_is_instant(
    app: Application, agent: Caller, remember
) -> None:
    await remember("fact", "alpha")
    await remember("fact", "beta")
    old = await app.spaces.active()
    new_spaces, _ = other_model(app)
    assert await new_spaces.active() == new_spaces.configured  # switched, not prepared: empty
    assert await states(app) == {old: "retired", new_spaces.configured: "active"}

    back = EmbeddingSpaces(app.recall.store, HashEmbedder(256), now)
    assert await back.active() == old
    assert await states(app) == {old: "active", new_spaces.configured: "retired"}
    assert await app.recall.store.count_vectors(old or "") == 2  # nothing was re-embedded
    indexer = IndexService(app.recall.store, HashEmbedder(256), now, back)
    assert await indexer.backfill() == 0  # complete, so the abandoned space goes
    assert await states(app) == {old: "active"}


async def test_drop_refuses_the_active_space_and_removes_a_prepared_one(
    app: Application, agent: Caller, remember
) -> None:
    await remember("fact", "alpha")
    old = await app.spaces.active()
    assert old is not None
    with pytest.raises(ValueError, match="active"):
        await app.spaces.drop(old)
    new_spaces, new_indexer = other_model(app)
    await new_spaces.prepare()
    await new_indexer.backfill(space=new_spaces.configured)
    await app.spaces.drop(new_spaces.configured or "")
    assert await states(app) == {old: "active"}
    status = await app.spaces.status()
    assert [(s.space, s.vectors, s.documents) for s in status] == [(old, 1, 1)]
