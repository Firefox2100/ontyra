"""Embedding spaces: each embedding model's vectors in a table of their own.

Before, every vector sat in `embedding.vector` under one vector index whose dimension came from
the settings, so changing the model meant wiping the vectors. Now each model (name, dimension,
document prefix) has a space: a table `vec_<id>` with its own index, recorded in
`embedding_space`. Existing vectors are copied into their model's space, which becomes the
active one, and `embedding` is removed; nothing is re-embedded. Vectors written before this had
no document prefix in their space key (the setting was not part of it); if one was set, the
daemon finds no matching space and re-embeds into a new one in the background.

Safe to run again after a failure: every step is idempotent, and `embedding` is removed last.
"""

import hashlib
from datetime import UTC, datetime

from ontyra.storage.migrations import Operations

revision = "0002"
down_revision = "0001"
message = "embedding spaces: one vector table per model"

BATCH = 200  # rows copied per statement (4096 floats each: keep a statement well under a minute)


def _table(model: str, dimension: int) -> str:
    """A frozen copy of `services.spaces.space_table` with an empty document prefix."""
    return "vec_" + hashlib.sha256(f"{model}\n{dimension}\n".encode()).hexdigest()[:12]


def _space_ddl(table: str, dimension: int) -> tuple[list[str], str]:
    """A frozen copy of `storage.schema.space_ddl`: the table, then its index on its own (built
    after the copy: inserting into a built index is much slower than indexing once)."""
    fields = [
        f"DEFINE TABLE IF NOT EXISTS {table} SCHEMAFULL",
        f"DEFINE FIELD IF NOT EXISTS rev ON {table} TYPE record",
        f"DEFINE FIELD IF NOT EXISTS owner ON {table} TYPE record<owner>",
        f"DEFINE FIELD IF NOT EXISTS kind ON {table} TYPE string",
        f"DEFINE FIELD IF NOT EXISTS scope ON {table} TYPE string",
        f"DEFINE FIELD IF NOT EXISTS vector ON {table} TYPE array<float>",
        f"DEFINE FIELD IF NOT EXISTS created_at ON {table} TYPE datetime",
    ]
    index = (
        f"DEFINE INDEX IF NOT EXISTS {table}_hnsw ON {table} FIELDS vector "
        f"HNSW DIMENSION {int(dimension)} DIST COSINE TYPE F32 EFC 150 M 12"
    )
    return fields, index


async def upgrade(op: Operations) -> None:
    await op.execute(
        "DEFINE TABLE OVERWRITE embedding_space SCHEMAFULL",
        "DEFINE FIELD OVERWRITE model ON embedding_space TYPE string",
        "DEFINE FIELD OVERWRITE dimension ON embedding_space TYPE int",
        "DEFINE FIELD OVERWRITE document_prefix ON embedding_space TYPE string DEFAULT ''",
        "DEFINE FIELD OVERWRITE state ON embedding_space TYPE 'building' | 'active' | 'retired'",
        "DEFINE FIELD OVERWRITE created_at ON embedding_space TYPE datetime",
        "DEFINE FIELD OVERWRITE activated_at ON embedding_space TYPE option<datetime>",
    )
    tables = (await op.query("INFO FOR DB"))[0].get("tables", {})
    if "embedding" not in tables:
        return  # a new database, or this ran to the end before
    # every update re-indexes a row's vectors: drop the old index before reading it in batches
    await op.query("REMOVE INDEX IF EXISTS embedding_vector_hnsw ON embedding")
    groups = (
        await op.query(
            "SELECT model, array::len(vector) AS dimension, count() AS n FROM embedding "
            "GROUP BY model, dimension"
        )
    )[0]
    # the model with the most vectors becomes active; any other (a mixed table) is retired
    groups = sorted(groups, key=lambda g: (-int(g["n"]), str(g["model"])))
    now = datetime.now(UTC)
    for i, group in enumerate(groups):
        model, dimension = str(group["model"]), int(group["dimension"])
        table = _table(model, dimension)
        fields, index = _space_ddl(table, dimension)
        await op.execute(*fields)
        start = 0
        while True:
            ids = (
                await op.query(
                    "SELECT VALUE id FROM embedding WHERE model = $model "
                    "AND array::len(vector) = $dimension ORDER BY id LIMIT $limit START $start",
                    {"model": model, "dimension": dimension, "limit": BATCH, "start": start},
                )
            )[0]
            if not ids:
                break
            await op.query(
                f"INSERT IGNORE INTO {table} (SELECT record::id(id) AS id, rev, owner, kind, "
                "scope, vector, created_at FROM $ids) RETURN NONE",
                {"ids": ids},
            )
            start += len(ids)
        await op.query(index)
        await op.query(
            "UPSERT type::record('embedding_space', $table) CONTENT {model: $model, "
            "dimension: $dimension, document_prefix: '', state: $state, created_at: $now, "
            "activated_at: $activated}",
            {
                "table": table,
                "model": model,
                "dimension": dimension,
                "state": "active" if i == 0 else "retired",
                "now": now,
                "activated": now if i == 0 else None,
            },
        )
    await op.query("REMOVE TABLE IF EXISTS embedding")
