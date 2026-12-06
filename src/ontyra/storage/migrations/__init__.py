"""Versioned schema migrations (in the spirit of Alembic).

The schema was frozen at 0001 (the baseline): from then on every change to a persisted model
needs a migration. The pieces:

- `versions/NNNN_slug.py`: one migration each, with `revision`, `down_revision` (the one it
  follows: the history is a single line), `message` and `async def upgrade(op)`. A migration
  freezes its statements as text, so later model changes do not alter what it does.
- `head.json`: the schema snapshot that running every migration produces. A unit test fails when
  the models no longer match it: run `ontyra db revision -m "what changed"`, which writes the next
  migration from the difference (review it: a new required field on a table with rows needs a
  value, a changed type may need its rows converted) and updates `head.json`.
- The `schema_migration` table in the database: one row per migration applied.

Migrations only go forward. Before running any on a database that holds data, the daemon writes
an export when it can (see `Migrator.upgrade`); that export is the way back.
"""

from __future__ import annotations

import importlib
import json
import pkgutil
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, cast

from ontyra.storage.database import Database
from ontyra.storage.schema import (
    Snapshot,
    apply_snapshot,
)

HERE = Path(__file__).resolve().parent
VERSIONS = HERE / "versions"
HEAD = HERE / "head.json"
TABLE = "schema_migration"
_REVISION = re.compile(r"^\d{4}$")


class MigrationError(Exception):
    """The database cannot be brought to this version's schema as it stands."""


class Operations:
    """What a migration may do: run statements and read data."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def execute(self, *statements: str) -> None:
        """Run statements as one transaction. A field that migrates existing rows cannot share
        a transaction with an index on it: give each its own call."""
        await self.db.run_atomic(list(statements))

    async def query(self, sql: str, vars: dict[str, Any] | None = None) -> list[Any]:
        return await self.db.query(sql, vars)

    async def apply_snapshot(self, snapshot: Snapshot) -> None:
        """Bring the database to a frozen snapshot (the baseline uses this)."""
        await apply_snapshot(self.db, snapshot)

    @staticmethod
    def load(name: str) -> Snapshot:
        """A snapshot stored next to the migrations, such as `0001_baseline.json`."""
        return json.loads((VERSIONS / name).read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Migration:
    revision: str
    down_revision: str | None
    message: str
    upgrade: Callable[[Operations], Awaitable[None]]
    module: str


def load_migrations() -> list[Migration]:
    """Every migration, oldest first; refuses a history that is not one unbroken line."""
    found: list[Migration] = []
    for info in pkgutil.iter_modules([str(VERSIONS)]):
        module: ModuleType = importlib.import_module(f"{__name__}.versions.{info.name}")
        found.append(
            Migration(
                revision=str(module.revision),
                down_revision=cast("str | None", module.down_revision),
                message=str(module.message),
                upgrade=module.upgrade,
                module=info.name,
            )
        )
    found.sort(key=lambda m: m.revision)
    previous: str | None = None
    for migration in found:
        if not _REVISION.match(migration.revision) or not migration.module.startswith(
            migration.revision + "_"
        ):
            raise MigrationError(f"{migration.module}: revision must be its four-digit prefix")
        if migration.down_revision != previous:
            raise MigrationError(
                f"{migration.module} follows {migration.down_revision}, expected {previous}: "
                "two migrations were written in parallel; renumber one"
            )
        previous = migration.revision
    return found


def head_snapshot() -> Snapshot:
    return json.loads(HEAD.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Status:
    """Where a database stands: `current` is its revision (`None`: never migrated); `state` is
    `empty` (no tables), `unversioned` (made before the freeze), `behind`, `current` or `ahead`
    (written by a newer Ontyra)."""

    current: str | None
    head: str
    pending: list[Migration]
    state: str


class Migrator:
    """Reads and advances a database's schema revision."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.migrations = load_migrations()

    @property
    def head(self) -> str:
        return self.migrations[-1].revision

    async def applied(self) -> list[dict[str, Any]]:
        if TABLE not in (await self.db.info_db()).get("tables", {}):
            return []
        rows = (
            await self.db.query(
                f"SELECT revision, message, applied_at, ontyra FROM {TABLE} ORDER BY revision"
            )
        )[0]
        return cast("list[dict[str, Any]]", rows)

    async def status(self) -> Status:
        tables = set((await self.db.info_db()).get("tables", {}))
        applied = await self.applied()
        current = str(applied[-1]["revision"]) if applied else None
        known = [m.revision for m in self.migrations]
        if current is None:
            state = "empty" if not tables - {TABLE} else "unversioned"
            pending = list(self.migrations)
        elif current not in known:
            state, pending = "ahead", []
        else:
            pending = self.migrations[known.index(current) + 1 :]
            state = "behind" if pending else "current"
        return Status(current, self.head, pending, state)

    async def upgrade(
        self,
        *,
        version: str,
        before: Callable[[Status], Awaitable[None]] | None = None,
    ) -> list[Migration]:
        """Run every pending migration in order, recording each.

        `before` is called once when there is something to run on a database that is not empty
        (the daemon writes an export there). A database at a revision this version does not know
        was written by a newer Ontyra: refused, never touched.
        """
        status = await self.status()
        if status.state == "ahead":
            raise MigrationError(
                f"the database is at schema revision {status.current}, which this Ontyra "
                f"({version}, head {status.head}) does not know: it was written by a newer "
                "version. Run that version, or restore an export taken before the upgrade."
            )
        if status.pending and status.state != "empty" and before is not None:
            await before(status)
        ops = Operations(self.db)
        for migration in status.pending:
            await migration.upgrade(ops)
            await self.db.run_atomic(
                [
                    f"DEFINE TABLE IF NOT EXISTS {TABLE} SCHEMAFULL",
                    f"DEFINE FIELD IF NOT EXISTS revision ON {TABLE} TYPE string",
                    f"DEFINE FIELD IF NOT EXISTS message ON {TABLE} TYPE string",
                    f"DEFINE FIELD IF NOT EXISTS applied_at ON {TABLE} TYPE datetime",
                    f"DEFINE FIELD IF NOT EXISTS ontyra ON {TABLE} TYPE string",
                    f"CREATE type::record('{TABLE}', $revision) CONTENT "
                    "{revision: $revision, message: $message, applied_at: $at, ontyra: $version}",
                ],
                {
                    "revision": migration.revision,
                    "message": migration.message,
                    "at": datetime.now(UTC),
                    "version": version,
                },
            )
        return status.pending


def render_migration(
    revision: str, down_revision: str, message: str, steps: Sequence[tuple[str, list[str]]]
) -> str:
    """The text of a new migration module; `steps` are (comment, statements) run in order,
    each as one transaction."""
    lines = [
        f'"""{message}',
        "",
        "Generated by `ontyra db revision`. Review it before committing: a new required field on a",
        "table with rows needs a value for them, a changed type may need its rows converted.",
        '"""',
        "",
        "from ontyra.storage.migrations import Operations",
        "",
        f'revision = "{revision}"',
        f'down_revision = "{down_revision}"',
        f"message = {json.dumps(message, ensure_ascii=False)}",
        "",
        "",
        "async def upgrade(op: Operations) -> None:",
    ]
    if not steps:
        lines.append("    pass")
    for comment, statements in steps:
        lines.append(f"    # {comment}")
        lines.append("    await op.execute(")
        lines += [f"        {json.dumps(s, ensure_ascii=False)}," for s in statements]
        lines.append("    )")
    return "\n".join(lines) + "\n"


def slug(message: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", message.lower()).strip("_")[:40] or "change"
