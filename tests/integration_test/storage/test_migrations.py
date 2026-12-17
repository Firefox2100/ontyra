"""Schema migrations against a real SurrealDB: from empty, from a database made before the
freeze, a database written by a newer version, and repeated runs."""

from typing import Any

import pytest

from ontyra.models import RecordId
from ontyra.storage import Database, SchemaManager
from ontyra.storage.migrations import TABLE, MigrationError, Migrator, Operations, Status


async def _schema(db: Database) -> dict[str, Any]:
    info = await db.info_db()
    return {
        "analyzers": info.get("analyzers"),
        "tables": {t: await db.info_table(t) for t in sorted(info["tables"]) if t != TABLE},
    }


async def test_migrating_an_empty_database_gives_the_models_schema(database: Database) -> None:
    migrator = Migrator(database)
    assert (await migrator.status()).state == "empty"
    ran = await migrator.upgrade(version="test")
    assert [m.revision for m in ran] == [m.revision for m in migrator.migrations]
    status = await migrator.status()
    assert status.state == "current" and status.current == migrator.head
    migrated = await _schema(database)
    manager = SchemaManager(database)
    await manager.apply()  # the models' own schema changes nothing
    assert await _schema(database) == migrated
    assert await manager.drift() == []


async def test_a_database_made_before_the_freeze_is_adopted_and_keeps_its_data(
    database: Database, schema: SchemaManager, seeded: RecordId
) -> None:
    del schema
    await database.query("REMOVE FIELD trust ON actor")  # an older daemon had not defined it
    migrator = Migrator(database)
    assert (await migrator.status()).state == "unversioned"
    seen: list[Status] = []

    async def before(status: Status) -> None:
        seen.append(status)

    await migrator.upgrade(version="test", before=before)
    assert [s.state for s in seen] == ["unversioned"]
    assert (await migrator.status()).state == "current"
    assert (await database.query("SELECT * FROM actor"))[0][0]["trust"] is not None
    assert (await database.query("SELECT * FROM $m", {"m": seeded}))[0]


async def test_upgrading_again_runs_nothing_and_calls_no_export(database: Database) -> None:
    migrator = Migrator(database)
    await migrator.upgrade(version="test")
    called: list[Status] = []

    async def before(status: Status) -> None:
        called.append(status)

    assert await migrator.upgrade(version="test", before=before) == []
    assert called == []
    rows = (await database.query(f"SELECT revision, ontyra FROM {TABLE}"))[0]
    assert [r["revision"] for r in rows] == [m.revision for m in migrator.migrations]
    assert {r["ontyra"] for r in rows} == {"test"}


async def test_a_database_written_by_a_newer_version_is_refused_untouched(
    database: Database,
) -> None:
    migrator = Migrator(database)
    await migrator.upgrade(version="test")
    await database.query(
        f"CREATE {TABLE}:⟨9999⟩ SET revision = '9999', message = 'future', "
        "applied_at = time::now(), ontyra = '9.0.0'"
    )
    assert (await migrator.status()).state == "ahead"
    before = await _schema(database)
    with pytest.raises(MigrationError, match="9999"):
        await migrator.upgrade(version="test")
    assert await _schema(database) == before


async def _at_0001_with_vectors(database: Database) -> Migrator:
    """A database as deployed before embedding spaces: revision 0001, vectors in `embedding`."""
    migrator = Migrator(database)
    await migrator.migrations[0].upgrade(Operations(database))
    await database.query(
        f"CREATE {TABLE}:⟨0001⟩ SET revision = '0001', message = 'baseline', "
        "applied_at = time::now(), ontyra = 'test'"
    )
    await database.query(
        "DEFINE INDEX embedding_vector_hnsw ON embedding FIELDS vector "
        "HNSW DIMENSION 3 DIST COSINE TYPE F32"
    )
    rows = [
        ("r0", "m", [1.0, 0.0, 0.0]),
        ("r1", "m", [0.0, 1.0, 0.0]),
        ("r2", "old", [1.0, 1.0, 0.0]),
    ]
    for id, model, vector in rows:
        await database.query(
            "CREATE type::record('embedding', $id) SET rev = type::record('fact_rev', $id), "
            "owner = owner:global, kind = 'fact', model = $model, vector = $v, "
            "created_at = time::now()",
            {"id": id, "model": model, "v": vector},
        )
    return migrator


async def test_vectors_written_before_spaces_move_into_their_model_s_space(
    database: Database,
) -> None:
    from ontyra.services.spaces import space_table

    migrator = await _at_0001_with_vectors(database)
    ran = [m.revision for m in await migrator.upgrade(version="test")]
    assert ran[:4] == ["0002", "0003", "0004", "0005"]  # later revisions follow, whatever they are
    main, other = space_table("m", 3), space_table("old", 3)
    spaces = (await database.query("SELECT * FROM embedding_space ORDER BY state"))[0]
    assert [(str(s["id"]), s["state"], s["dimension"]) for s in spaces] == [
        (f"embedding_space:{main}", "active", 3),
        (f"embedding_space:{other}", "retired", 3),  # a mixed table: the minority is retired
    ]
    tables = (await database.info_db())["tables"]
    assert "embedding" not in tables and main in tables and other in tables
    rows = (await database.query(f"SELECT rev, vector FROM {main} ORDER BY rev"))[0]
    assert [(str(r["rev"]), r["vector"]) for r in rows] == [
        ("fact_rev:r0", [1.0, 0.0, 0.0]),
        ("fact_rev:r1", [0.0, 1.0, 0.0]),
    ]
    hits = (await database.query(f"SELECT rev FROM {main} WHERE vector <|1,40|> [0.9, 0.1, 0.0]"))[
        0
    ]
    assert [str(h["rev"]) for h in hits] == ["fact_rev:r0"]
    assert await SchemaManager(database).drift() == []


async def test_spaces_migration_runs_again_after_stopping_half_way(database: Database) -> None:
    from ontyra.services.spaces import space_table

    migrator = await _at_0001_with_vectors(database)
    main = space_table("m", 3)
    # as if it stopped after copying one row: the table exists, partly filled, unrecorded
    await database.query(
        f"DEFINE TABLE {main} SCHEMALESS; CREATE {main}:r0 SET vector = [1.0, 0.0, 0.0]"
    )
    ran = [m.revision for m in await migrator.upgrade(version="test")]
    assert ran[:4] == ["0002", "0003", "0004", "0005"]  # later revisions follow, whatever they are
    rows = (await database.query(f"SELECT VALUE record::id(id) FROM {main} ORDER BY id"))[0]
    assert rows == ["r0", "r1"]
