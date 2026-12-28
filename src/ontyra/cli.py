"""Process entry point: start the daemon and administer the schema.

Not a memory interface: memory operations go through the transports only.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import uvicorn

from ontyra import __version__
from ontyra.app import create_rest_app
from ontyra.config import Settings, load_settings
from ontyra.storage import Database, SchemaGenerator, SchemaManager


async def _backup_command(
    settings: Settings, command: str, path: str | None, *, keep: int | None, yes: bool
) -> int:
    """`db export` (a SurrealQL file of the whole database) and `db import` (into an empty one)."""
    from datetime import UTC, datetime

    from ontyra.storage import backup, blob_backup

    cfg = settings.db
    creds = {
        "namespace": cfg.namespace,
        "database": cfg.database,
        "username": cfg.username,
        "password": cfg.password.get_secret_value(),
    }
    target = f"{cfg.url} ns={cfg.namespace} db={cfg.database}"
    if command == "export":
        file = Path(path or "backups")
        if file.suffix != ".surql":
            file = file / backup.default_name(datetime.now(UTC))
        await _copy_files(settings, file.parent, restore=False)
        text = await backup.export_sql(cfg.url, timeout=600, **creds)
        await _copy_files(settings, file.parent, restore=False)
        backend = settings.blobs.backend
        if backend is not None and backend.get_secret_value().startswith("file:"):
            await blob_backup.verify_export(text, file.parent)
        await asyncio.to_thread(backup.write_private, file, text)
        print(f"exported {target} to {file} ({len(text) // 1024} KiB)")
        if keep is not None:
            for old in await asyncio.to_thread(backup.prune, file.parent, keep):
                print(f"  removed older export {old}")
        return 0
    if not path:
        print("db import needs the file to import", file=sys.stderr)
        return 2
    db = await Database.connect(
        cfg.url,
        namespace=cfg.namespace,
        database=cfg.database,
        username=cfg.username,
        password=cfg.password.get_secret_value(),
        timeout=cfg.timeout,
    )
    try:
        try:
            rows: list[Any] = (await db.query("SELECT count() FROM memory GROUP ALL"))[0]
        except Exception:  # no schema yet: an empty database
            rows = []
        if rows and rows[0].get("count"):
            print(
                f"{target} already holds memories: import only into an empty database",
                file=sys.stderr,
            )
            return 2
    finally:
        await db.close()
    if not yes:
        print(f"refusing to import {path} into {target} without --yes", file=sys.stderr)
        return 2
    text = await asyncio.to_thread(Path(path).read_text, "utf-8")
    await backup.import_sql(cfg.url, text, timeout=600, **creds)
    print(f"imported {path} into {target}")
    await _copy_files(settings, Path(path).parent, restore=True)
    return 0


async def _copy_files(settings: Settings, directory: Path, *, restore: bool) -> None:
    """Uploaded files of a folder bucket travel in `blobs/` beside the export."""
    from ontyra.storage import blob_backup
    from ontyra.storage.blobs import open_blob_store

    backend = settings.blobs.backend.get_secret_value() if settings.blobs.backend else ""
    present = (directory / blob_backup.FOLDER).is_dir()
    if not backend.startswith("file:"):
        if restore and present:
            print(f"{directory}/blobs holds files: set ONTYRA_BLOBS__BACKEND to restore them")
        return
    if restore and not present:
        return
    cfg = settings.db
    db = await Database.connect(
        cfg.url,
        namespace=cfg.namespace,
        database=cfg.database,
        username=cfg.username,
        password=cfg.password.get_secret_value(),
        timeout=cfg.timeout,
    )
    try:
        blobs = await open_blob_store(db, backend=backend, directory=None)
        assert blobs is not None
        if restore:
            print(f"  restored {await blob_backup.copy_in(blobs, directory)} file(s)")
        elif await db.query("INFO FOR TABLE document_version"):
            print(f"  copied {await blob_backup.copy_out(db, blobs, directory)} new file(s)")
    finally:
        await db.close()


def _ingest_worker(settings: Settings, *, once: bool) -> int:
    import logging

    try:
        from ontyra.worker import ingest
    except ImportError as exc:
        print(f"the ingestion worker needs the `ingest` extra: {exc}", file=sys.stderr)
        return 2
    logging.basicConfig(level=settings.log_level.upper(), format="%(levelname)s %(message)s")
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(ingest.run(settings.ingest_worker, once=once))
    return 0


def _revision_command(message: str | None, *, empty: bool) -> int:
    """Write the next migration from the models' difference to the head snapshot (no database)."""
    from ontyra.storage import migrations
    from ontyra.storage.migrations.autogenerate import diff_snapshots

    if not message:
        print("a message is needed: ontyra db revision -m 'what changed'", file=sys.stderr)
        return 2
    if not migrations.VERSIONS.is_dir() or not os.access(migrations.VERSIONS, os.W_OK):
        print(f"{migrations.VERSIONS} is not writable: run this from a source checkout")
        return 2
    new = SchemaGenerator().snapshot()
    steps, warnings = diff_snapshots(migrations.head_snapshot(), new)
    if not steps and not empty:
        print("the models match the head snapshot: nothing to migrate (--empty for a data change)")
        return 0
    history = migrations.load_migrations()
    previous = history[-1].revision
    revision = f"{int(previous) + 1:04d}"
    path = migrations.VERSIONS / f"{revision}_{migrations.slug(message)}.py"
    path.write_text(
        migrations.render_migration(revision, previous, message, steps), encoding="utf-8"
    )
    migrations.HEAD.write_text(json.dumps(new, indent=1, ensure_ascii=False) + "\n", "utf-8")
    print(f"wrote {path} ({sum(len(s) for _, s in steps)} statement(s)) and updated head.json")
    for warning in warnings:
        print(f"  review: {warning}")
    return 0


def _history_command() -> int:
    from ontyra.storage.migrations import load_migrations

    for migration in load_migrations():
        print(f"{migration.revision}  {migration.message}")
    return 0


def _models_match_head() -> bool:
    from ontyra.storage.migrations import head_snapshot

    return SchemaGenerator().snapshot() == head_snapshot()


async def _db_command(settings: Settings, command: str, *, yes: bool) -> int:
    from ontyra.storage.migrations import MigrationError, Migrator

    db = await Database.connect(
        settings.db.url,
        namespace=settings.db.namespace,
        database=settings.db.database,
        username=settings.db.username,
        password=settings.db.password.get_secret_value(),
        timeout=settings.db.timeout,
    )
    try:
        manager = SchemaManager(db)
        migrator = Migrator(db)
        target = f"{settings.db.url} ns={settings.db.namespace} db={settings.db.database}"
        if command == "upgrade":
            try:
                ran = await migrator.upgrade(version=__version__)
            except MigrationError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            done = ", ".join(m.revision for m in ran) or "nothing to run"
            print(f"{target} is at schema revision {migrator.head} ({done})")
        elif command == "wipe":
            if not yes:
                print(f"refusing to wipe {target} without --yes", file=sys.stderr)
                return 2
            await manager.wipe()
            await db.query("REMOVE TABLE IF EXISTS schema_migration")
            print(f"wiped every Ontyra table in {target}")
        elif command in ("status", "check"):
            status = await migrator.status()
            drift = await manager.drift() if status.state == "current" else []
            print(f"{target}\n  server {await db.server_version()}  mode {db.capabilities.mode}")
            print(
                f"  schema revision {status.current or 'none'} ({status.state}), "
                f"head {status.head}, pending {len(status.pending)}"
            )
            for migration in status.pending:
                print(f"    {migration.revision}  {migration.message}")
            if drift:
                print(f"  not in the schema (write a migration to remove): {len(drift)}")
                for stmt in drift:
                    print(f"    {stmt}")
            if command == "check":
                if not _models_match_head():
                    print("  the models differ from head.json: run `ontyra db revision -m ...`")
                    return 1
                return 0 if status.state == "current" else 1
        return 0
    finally:
        await db.close()


async def _index_command(settings: Settings, action: str, space: str | None, *, yes: bool) -> int:
    """`index status|prepare|drop`: the embedding spaces (see `services.spaces`)."""
    from datetime import UTC, datetime

    from ontyra.adapters.factory import build_embedder, embedder_name
    from ontyra.services.indexing import IndexService
    from ontyra.services.spaces import EmbeddingSpaces, space_table
    from ontyra.storage import SurrealStore
    from ontyra.storage.migrations import Migrator

    db = await Database.connect(
        settings.db.url,
        namespace=settings.db.namespace,
        database=settings.db.database,
        username=settings.db.username,
        password=settings.db.password.get_secret_value(),
        timeout=settings.db.timeout,
    )
    try:
        status = await Migrator(db).status()
        if status.state != "current":
            print(
                f"the database is at schema revision {status.current or 'none'} "
                f"({status.state}); run `ontyra db upgrade` first",
                file=sys.stderr,
            )
            return 1
        store = SurrealStore(db)
        cfg = settings.embedding
        name = embedder_name(cfg)
        configured = space_table(name, cfg.dimension, cfg.document_prefix) if name else None
        if action == "status":  # needs no model: the space follows from the settings
            rows = await EmbeddingSpaces(store, None, lambda: datetime.now(UTC)).status()
            if not rows:
                print("no embedding spaces")
            for row in rows:
                mark = "  (configured)" if row.space == configured else ""
                print(
                    f"{row.space}  {row.state:<8}  {row.model} ({row.dimension})  "
                    f"{row.vectors}/{row.documents} embedded{mark}"
                )
            if configured is not None and configured not in {r.space for r in rows}:
                print(
                    f"{configured}  (configured, not created yet: {name} ({cfg.dimension}); "
                    "`ontyra index prepare` fills it before a switch)"
                )
            return 0
        embedder = build_embedder(cfg) if action == "prepare" else None
        spaces = EmbeddingSpaces(
            store, embedder, lambda: datetime.now(UTC), document_prefix=cfg.document_prefix
        )
        if action == "prepare":
            if embedder is None or spaces.configured is None:
                print("no embedder is configured (ONTYRA_EMBEDDING__*)", file=sys.stderr)
                return 2
            print(
                f"preparing {spaces.configured}: every live memory is embedded with "
                f"{embedder.name} ({embedder.dimension} dimensions)"
            )
            if settings.embedding.provider != "hash" and not yes:
                print("Re-run with --yes to call the embedder (it may be billed).", file=sys.stderr)
                return 2
            before = await spaces.prepare()
            indexer = IndexService(store, embedder, lambda: datetime.now(UTC), spaces)
            total = await indexer.backfill(
                batch=64,
                max_batches=1_000_000,
                space=spaces.configured,
                progress=lambda n: print(f"  {n} embedded"),
            )
            state = before.state if before is not None else "building"
            print(
                f"{spaces.configured} ({state}) has a vector for every live memory "
                f"({total} new). Restart the daemon with these embedding settings to switch to it."
            )
            return 0
        # drop
        rows = {r.space: r for r in await spaces.status()}
        row = rows.get(space or "")
        if row is None:
            print(f"no embedding space {space!r} (see `ontyra index status`)", file=sys.stderr)
            return 1
        if row.state == "active":
            print("refusing to drop the active space", file=sys.stderr)
            return 1
        if not yes:
            print(f"refusing to drop {space} ({row.model}) without --yes", file=sys.stderr)
            return 2
        await spaces.drop(row.space)
        print(f"dropped {row.space} ({row.model})")
        return 0
    finally:
        await db.close()


async def _own_command(settings: Settings, *, yes: bool) -> int:
    from ontyra.calibration import own

    if settings.recall.engine != "fusion":
        print("The check needs ONTYRA_RECALL__ENGINE=fusion.", file=sys.stderr)
        return 2
    print(
        "The check reads your configured database (nothing is written) and embeds about 60 of its "
        f"memories' first words plus the benchmark's off-topic queries with "
        f"{settings.embedding.provider} {settings.embedding.name or ''}."
    )
    if settings.embedding.provider != "hash" and not yes:
        print("Re-run with --yes to call the embedder (it may be billed).", file=sys.stderr)
        return 2
    print("\n" + own.render(await own.probe(settings, progress=print)))
    return 0


async def _calibrate_command(
    settings: Settings, saved: dict[str, Any] | None, out: str | None, *, yes: bool
) -> int:
    from ontyra.calibration import runner

    if saved is not None:
        recording = saved["recording"]
    else:
        need = runner.estimate(settings)
        print(
            f"Calibration will embed up to {need['embedding_texts_at_most']} texts "
            f"({need['memories']} memories, {need['recall_requests']} requests, "
            f"{need['pair_texts']} statement pairs) with {settings.embedding.provider} "
            f"{settings.embedding.name or ''}."
        )
        if need["rerank_requests"]:
            print(f"It will also make {need['rerank_requests']} rerank requests.")
        if need["decision_requests"]:
            print(f"It will also make {need['decision_requests']} decision-model requests.")
        paid = (
            settings.embedding.provider != "hash"
            or need["rerank_requests"]
            or need["decision_requests"]
        )
        if paid and not yes:
            print("Re-run with --yes to call the models (they may be billed).", file=sys.stderr)
            return 2
        recording = await runner.record(settings, progress=print)
        print(
            f"{recording['embedding_requests']} embedding requests "
            f"({recording['embedding_texts']} texts) in {recording['seconds']} s"
        )
    report = runner.analyse(recording)
    print("\n" + runner.render(report))
    if out:
        await asyncio.to_thread(runner.save, Path(out), recording, report)
        print(f"\nsaved to {out} (re-read with --from, no model calls)")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ontyra", description="Ontyra memory daemon")
    parser.add_argument("--version", action="version", version=f"ontyra {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="start the REST daemon")
    serve.add_argument("--host", help="bind address (default: ONTYRA_SERVER__HOST)")
    serve.add_argument("--port", type=int, help="port (default: ONTYRA_SERVER__PORT)")
    db = sub.add_parser("db", help="schema administration")
    db.add_argument(
        "action",
        choices=["upgrade", "status", "check", "history", "revision", "wipe", "export", "import"],
        help="upgrade: run pending migrations; status: revision and drift; check: exit 1 unless "
        "the database and models are at head; history: list migrations; revision -m MSG: write "
        "the next migration from the model changes (source checkout); wipe --yes (dev only); "
        "export/import",
    )
    db.add_argument("-m", "--message", help="revision: what the migration changes")
    db.add_argument("--empty", action="store_true", help="revision: write one with no steps")
    db.add_argument(
        "path", nargs="?", help="export: file or directory (default ./backups); import: file"
    )
    db.add_argument(
        "--keep", type=int, help="export: keep only this many newest exports in the directory"
    )
    db.add_argument("--yes", action="store_true", help="confirm destructive actions (wipe)")
    index = sub.add_parser(
        "index",
        help="embedding spaces: prepare a new embedding model before switching to it",
        description="status: the spaces, their state and how many memories each has a vector "
        "for. prepare: with the NEW embedding settings in the environment, embed every live "
        "memory into that model's space while the daemon keeps serving the old one; then "
        "restart the daemon with the new settings to switch at once. drop SPACE --yes: remove a "
        "space that is not active (a prepared one you will not use).",
    )
    index.add_argument("action", choices=["status", "prepare", "drop"])
    index.add_argument("space", nargs="?", help="drop: the space (vec_..., see status)")
    index.add_argument(
        "--yes", action="store_true", help="prepare: call the embedder; drop: confirm"
    )
    cal = sub.add_parser(
        "calibrate",
        help="suggest recall and duplicate-scan thresholds for the configured embedder",
        description="Runs the bundled labelled benchmark through the configured embedder (this "
        "calls it, once; embedding requests are listed first) and prints suggested settings. "
        "Nothing is changed; the deployed database is not touched.",
    )
    cal.add_argument("--yes", action="store_true", help="run, calling the configured embedder")
    cal.add_argument("--out", help="write the recording and report here (JSON)")
    cal.add_argument(
        "--own",
        action="store_true",
        help="instead: check the abstention threshold on your own store (read-only)",
    )
    cal.add_argument("--from", dest="source", help="analyse a saved recording: no model calls")
    worker = sub.add_parser(
        "worker",
        help="start the reranker worker (a separate process that owns the GPU)",
        description="Serves a standard /rerank API from a Hugging Face or local safetensors "
        "model (ONTYRA_WORKER__*). Needs the `worker` extra. Point the daemon at it with "
        "ONTYRA_RERANK__PROVIDER=http and ONTYRA_RERANK__URL.",
    )
    worker.add_argument("--host", help="bind address (default: ONTYRA_WORKER__HOST)")
    worker.add_argument("--port", type=int, help="port (default: ONTYRA_WORKER__PORT)")
    ingest = sub.add_parser(
        "ingest-worker",
        help="start the ingestion worker (reads uploaded documents into passages)",
        description="Takes parsing jobs from a running daemon over its API "
        "(ONTYRA_INGEST_WORKER__*). Needs the `ingest` extra.",
    )
    ingest.add_argument("--once", action="store_true", help="stop when nothing is waiting")
    args = parser.parse_args(argv)

    settings = load_settings()
    if args.command == "serve":
        host = args.host or settings.server.host
        port = args.port or settings.server.port
        settings = settings.for_bind(host, port)
        uvicorn.run(
            create_rest_app(settings), host=host, port=port, log_level=settings.log_level.lower()
        )
        return 0
    if args.command == "worker":
        from ontyra.worker.runtime import build

        host = args.host or settings.worker.host
        port = args.port or settings.worker.port
        settings = settings.for_worker_bind(host, port)
        uvicorn.run(build(settings), host=host, port=port, log_level=settings.log_level.lower())
        return 0
    if args.command == "ingest-worker":
        return _ingest_worker(settings, once=args.once)
    if args.command == "index":
        return asyncio.run(_index_command(settings, args.action, args.space, yes=args.yes))
    if args.command == "calibrate" and args.own:
        return asyncio.run(_own_command(settings, yes=args.yes))
    if args.command == "calibrate":
        saved = json.loads(Path(args.source).read_text("utf-8")) if args.source else None
        return asyncio.run(_calibrate_command(settings, saved, args.out, yes=args.yes))
    if args.action == "revision":
        return _revision_command(args.message, empty=args.empty)
    if args.action == "history":
        return _history_command()
    if args.action in ("export", "import"):
        return asyncio.run(
            _backup_command(settings, args.action, args.path, keep=args.keep, yes=args.yes)
        )
    return asyncio.run(_db_command(settings, args.action, yes=args.yes))


if __name__ == "__main__":
    raise SystemExit(main())
