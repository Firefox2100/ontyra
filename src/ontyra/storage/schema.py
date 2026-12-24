"""Generate SurrealQL DDL from the model registry; apply it; detect and fix drift.

Reference implementation: spikes/schema_gen.
"""

from __future__ import annotations

import re
import types
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel
from pydantic_core import PydanticUndefined

from ontyra.models import Indexed, LinksTo, RecordId, Registry, TableSpec
from ontyra.models import registry as default_registry
from ontyra.storage.database import Database

_SCALARS: dict[Any, str] = {
    str: "string",
    int: "int",
    float: "float",
    bool: "bool",
    datetime: "datetime",
}


@dataclass(frozen=True)
class FieldDef:
    path: str
    type: str
    flexible: bool = False
    default: str | None = None  # SurrealQL literal


def _lit(v: Any) -> str:
    return "'" + v.replace("\\", "\\\\").replace("'", "\\'") + "'" if isinstance(v, str) else str(v)


def _ident(path: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in path)


def _empty_value(surreal_type: str) -> str | None:
    """A neutral value of a required type, for rows written before the field existed."""
    if surreal_type.startswith("array<"):
        return "[]"
    if surreal_type.startswith("'"):  # a union of literals: the first
        return surreal_type.split(" | ")[0]
    return {
        "string": "''",
        "int": "0",
        "float": "0.0",
        "bool": "false",
        "datetime": "d'1970-01-01T00:00:00Z'",
        "object": "{}",
    }.get(surreal_type)


def _default_literal(default: Any) -> str | None:
    if default is PydanticUndefined or default is None:
        return None
    if isinstance(default, bool):
        return "true" if default else "false"
    if isinstance(default, (int, float)):
        return repr(default)
    if isinstance(default, str):
        return _lit(default)
    if isinstance(default, list) and not default:
        return "[]"
    if isinstance(default, dict) and not default:
        return "{}"
    return None


class SchemaGenerator:
    def __init__(self, reg: Registry | None = None) -> None:
        self.registry = reg or default_registry

    # ---- type mapping -------------------------------------------------

    def surreal_type(self, tp: Any, meta: tuple[Any, ...] = ()) -> tuple[str, bool]:
        """Return (SurrealQL type expression, is_flexible_object)."""
        origin = get_origin(tp)
        if origin is Annotated:
            base, *ann = get_args(tp)
            return self.surreal_type(base, meta + tuple(ann))
        if tp is Any:
            return "any", False
        if tp is RecordId:
            links = next((m for m in meta if isinstance(m, LinksTo)), None)
            if links is None:
                return "record", False
            return f"record<{'|'.join(self.registry.expand(links.tables))}>", False
        if origin in (Union, types.UnionType):
            members = list(get_args(tp))
            optional = type(None) in members
            parts: list[str] = []
            flex = False
            for m in members:
                if m is type(None):
                    continue
                t, f = self.surreal_type(m, meta)
                parts.append(t)
                flex = flex or f
            inner = " | ".join(parts)
            return (f"option<{inner}>" if optional else inner), flex
        if origin is Literal:
            return " | ".join(_lit(v) for v in get_args(tp)), False
        if origin in (list, set, tuple):
            t, f = self.surreal_type(get_args(tp)[0], meta)
            return f"array<{t}>", f
        if origin is dict or tp is dict:
            return "object", True
        if isinstance(tp, type) and issubclass(tp, BaseModel):
            return "object", False
        if tp in _SCALARS:
            return _SCALARS[tp], False
        raise TypeError(f"no SurrealDB mapping for {tp!r}")

    def _model_in(self, tp: Any) -> type[BaseModel] | None:
        origin = get_origin(tp)
        if origin is Annotated:
            return self._model_in(get_args(tp)[0])
        if origin in (Union, types.UnionType, list, set, tuple):
            for a in get_args(tp):
                m = self._model_in(a)
                if m:
                    return m
            return None
        return tp if isinstance(tp, type) and issubclass(tp, BaseModel) else None

    def _is_array(self, tp: Any) -> bool:
        origin = get_origin(tp)
        if origin is Annotated:
            return self._is_array(get_args(tp)[0])
        if origin in (Union, types.UnionType):
            return any(self._is_array(a) for a in get_args(tp) if a is not type(None))
        return origin in (list, set, tuple)

    # ---- fields -------------------------------------------------------

    def collect_fields(
        self, model: type[BaseModel], prefix: str = ""
    ) -> tuple[list[FieldDef], list[tuple[str, bool]]]:
        """Return (field definitions, [(path, unique)] indexes) for a model."""
        out: list[FieldDef] = []
        indexes: list[tuple[str, bool]] = []
        for name, info in model.model_fields.items():
            if name == "id":
                continue
            path = f"{prefix}{name}"
            t, flex = self.surreal_type(info.annotation, tuple(info.metadata))
            out.append(FieldDef(path, t, flex, _default_literal(info.default)))
            for m in info.metadata:
                if isinstance(m, Indexed):
                    indexes.append((path, m.unique))
            sub = self._model_in(info.annotation)
            if sub is not None:
                child = f"{path}[*]." if self._is_array(info.annotation) else f"{path}."
                f2, i2 = self.collect_fields(sub, child)
                out += f2
                indexes += i2
        return out, indexes

    # ---- statements ---------------------------------------------------

    @staticmethod
    def field_ddl(spec: TableSpec, f: FieldDef, migrate_with: str | None = None) -> str:
        """One field definition; `migrate_with` says what rows that already exist hold."""
        flex = " FLEXIBLE" if f.flexible else ""
        dflt = f" DEFAULT {f.default}" if f.default is not None else ""
        migrate = (
            f" MIGRATE EXISTING ROWS AS m_{_ident(f.path)} USING {migrate_with}"
            if migrate_with is not None
            else ""
        )
        ro = " READONLY" if spec.immutable else ""
        return (
            f"DEFINE FIELD OVERWRITE {f.path} ON {spec.name} TYPE {f.type}{flex}{dflt}{migrate}{ro}"
        )

    def table_ddl(self, spec: TableSpec) -> list[str]:
        if spec.edge:
            ins = "|".join(self.registry.expand(spec.edge[0]))
            outs = "|".join(self.registry.expand(spec.edge[1]))
            stmts = [
                f"DEFINE TABLE OVERWRITE {spec.name} TYPE RELATION IN {ins} OUT {outs} "
                "ENFORCED SCHEMAFULL"
            ]
        else:
            stmts = [f"DEFINE TABLE OVERWRITE {spec.name} SCHEMAFULL"]
        fields, indexes = self.collect_fields(spec.model)
        stmts += [self.field_ddl(spec, f) for f in fields]
        for path, unique in indexes:
            idx = f"{spec.name}_{path.replace('.', '_').replace('[*]', '')}_idx"
            stmts.append(
                f"DEFINE INDEX OVERWRITE {idx} ON {spec.name} FIELDS {path}"
                f"{' UNIQUE' if unique else ''}"
            )
        if spec.prunable:  # was blocked before the table became prunable
            stmts.append(f"REMOVE EVENT IF EXISTS {spec.name}_no_delete ON TABLE {spec.name}")
        elif spec.immutable:
            stmts.append(
                f"DEFINE EVENT OVERWRITE {spec.name}_no_delete ON TABLE {spec.name} "
                f'WHEN $event = "DELETE" THEN {{ THROW "{spec.name} is immutable" }}'
            )
        return stmts

    def ddl(self) -> list[str]:
        stmts: list[str] = []
        for spec in self.registry.tables.values():
            stmts += self.table_ddl(spec)
        return stmts

    def snapshot(self) -> Snapshot:
        """The schema as data: every table with its fields, indexes and events, and the search
        definitions. A migration freezes one of these; `snapshot_ddl` turns it back into
        statements, and `diff_snapshots` compares two."""
        tables: dict[str, dict[str, Any]] = {}
        for name, spec in self.registry.tables.items():
            statements = self.table_ddl(spec)
            fields, _ = self.collect_fields(spec.model)
            by_path = {f.path: f for f in fields}
            entry: dict[str, Any] = {
                "define": statements[0],
                "fields": {},
                "indexes": {},
                "events": {},
                "cleanup": [],
            }
            for statement in statements[1:]:
                words = statement.split()
                if statement.startswith("DEFINE FIELD"):
                    f = by_path[words[3]]
                    entry["fields"][f.path] = {
                        "ddl": statement,
                        "type": f.type,
                        "default": f.default,
                        "readonly": statement.endswith(" READONLY"),
                    }
                elif statement.startswith("DEFINE INDEX"):
                    entry["indexes"][words[3]] = statement
                elif statement.startswith("DEFINE EVENT"):
                    entry["events"][words[3]] = statement
                else:
                    entry["cleanup"].append(statement)
            tables[name] = entry
        search = {f"{stmt.split()[1].lower()}:{stmt.split()[3]}": stmt for stmt in search_ddl()}
        return {"format": SNAPSHOT_FORMAT, "tables": tables, "search": search}

    def expected_field_names(self, spec: TableSpec) -> set[str]:
        names: set[str] = {"in", "out"} if spec.edge else set()
        fields, _ = self.collect_fields(spec.model)
        for f in fields:
            p = f.path.replace("[*]", ".*")
            names.add(p)
            if f.type.startswith(("array<", "option<array<")):
                names.add(p + ".*")
        return names

    def plan_drift(
        self, db_info: dict[str, Any], table_infos: dict[str, dict[str, Any]]
    ) -> list[str]:
        """REMOVE statements for tables/fields present in the DB but not in the registry."""
        stmts: list[str] = []
        for t in db_info.get("tables", {}):
            if t in self.registry.tables or t in INTERNAL_TABLES or SPACE_TABLE.fullmatch(t):
                continue  # embedding space tables are created at run time
            stmts.append(f"REMOVE TABLE {t}")
        for t, spec in self.registry.tables.items():
            info = table_infos.get(t)
            if not info:
                continue
            want = self.expected_field_names(spec)
            for f in info.get("fields", {}):
                if f in want or (f.endswith(".*") and f[:-2] in want):
                    continue
                stmts.append(f"REMOVE FIELD `{f}` ON {t}")
        return stmts


def search_ddl() -> list[str]:
    """Index definitions the model registry cannot express: full-text search. (The vector
    indexes belong to embedding spaces, defined at run time: `services.spaces`.)"""
    return [
        "DEFINE ANALYZER OVERWRITE ontyra_text TOKENIZERS class, punct "
        "FILTERS lowercase, ascii, snowball(english)",
        "DEFINE INDEX OVERWRITE search_doc_text_ft ON search_doc FIELDS text "
        "FULLTEXT ANALYZER ontyra_text BM25",
        "DEFINE INDEX OVERWRITE passage_text_ft ON passage FIELDS search_text "
        "FULLTEXT ANALYZER ontyra_text BM25",
    ]


SNAPSHOT_FORMAT = 1
Snapshot = dict[str, Any]
#: Tables the schema keeps for itself, never reported as drift.
INTERNAL_TABLES = frozenset({"schema_migration"})
#: An embedding space's table (see `services.spaces`): created at run time, not frozen.
SPACE_TABLE = re.compile(r"p?vec_[0-9a-f]{12}")


def space_ddl(table: str, dimension: int) -> list[str]:
    """An embedding space's table: one row per live revision (id = the revision's id), with the
    columns vector search filters on and a cosine HNSW index. Migration 0002 froze a copy."""
    return [
        f"DEFINE TABLE IF NOT EXISTS {table} SCHEMAFULL",
        f"DEFINE FIELD IF NOT EXISTS rev ON {table} TYPE record",
        f"DEFINE FIELD IF NOT EXISTS owner ON {table} TYPE record<owner>",
        f"DEFINE FIELD IF NOT EXISTS kind ON {table} TYPE string",
        f"DEFINE FIELD IF NOT EXISTS scope ON {table} TYPE string",
        f"DEFINE FIELD IF NOT EXISTS vector ON {table} TYPE array<float>",
        f"DEFINE FIELD IF NOT EXISTS created_at ON {table} TYPE datetime",
        f"DEFINE INDEX IF NOT EXISTS {table}_hnsw ON {table} FIELDS vector "
        f"HNSW DIMENSION {int(dimension)} DIST COSINE TYPE F32 EFC 150 M 12",
    ]


def passage_space_ddl(table: str, dimension: int) -> list[str]:
    """An embedding space's passage vectors (id = the passage's id)."""
    return [
        f"DEFINE TABLE IF NOT EXISTS {table} SCHEMAFULL",
        f"DEFINE FIELD IF NOT EXISTS passage ON {table} TYPE record<passage>",
        f"DEFINE FIELD IF NOT EXISTS owner ON {table} TYPE record<owner>",
        f"DEFINE FIELD IF NOT EXISTS vector ON {table} TYPE array<float>",
        f"DEFINE FIELD IF NOT EXISTS created_at ON {table} TYPE datetime",
        f"DEFINE INDEX IF NOT EXISTS {table}_hnsw ON {table} FIELDS vector "
        f"HNSW DIMENSION {int(dimension)} DIST COSINE TYPE F32 EFC 150 M 12",
    ]


def snapshot_ddl(snapshot: Snapshot) -> list[str]:
    """Every statement of a snapshot, in the order they can be applied."""
    stmts: list[str] = []
    for table in snapshot["tables"].values():
        stmts.append(table["define"])
        stmts += [field["ddl"] for field in table["fields"].values()]
        stmts += list(table["indexes"].values())
        stmts += list(table["events"].values())
        stmts += list(table["cleanup"])
    return stmts + list(snapshot["search"].values())


def migrating_ddl(table: str, path: str, field: dict[str, Any], value: str) -> str:
    """A field definition that also says what rows written before the field existed hold."""
    clause = f" MIGRATE EXISTING ROWS AS m_{_ident(path)} USING {value}"
    ddl = str(field["ddl"])
    if field["readonly"]:
        return ddl.removesuffix(" READONLY") + clause + " READONLY"
    return ddl + clause


def fill_value(field: dict[str, Any]) -> str | None:
    """What existing rows get for a new required field: its default, or an empty value of its
    type; `None` when no value can be invented (a record link, say)."""
    if str(field["type"]).startswith("option<"):
        return None
    return field["default"] if field["default"] is not None else _empty_value(field["type"])


async def _is_empty(db: Database, table: str) -> bool:
    rows = (await db.query(f"SELECT count() AS n FROM {table} GROUP ALL LIMIT 1"))[0]
    return not rows or int(rows[0]["n"]) == 0


async def apply_snapshot(db: Database, snapshot: Snapshot) -> None:
    """Bring a database to a snapshot without losing data (idempotent).

    Required fields a table with rows lacks are added first, one by one, each saying what the
    existing rows hold; a field no value can be invented for is an error when the table has
    rows (write that migration by hand) and is simply defined when it has none. The rest then
    applies in one transaction (an index cannot be defined in the transaction that migrates its
    rows).
    """
    info = await db.info_db()
    present = {t: await db.info_table(t) for t in info.get("tables", {})}
    pending: list[tuple[int, str, str]] = []
    for name, table in snapshot["tables"].items():
        have = present.get(name)
        if have is None:
            continue
        defined = set(have.get("fields", {}))
        for path, field in table["fields"].items():
            if path.replace("[*]", ".*") in defined or str(field["type"]).startswith("option<"):
                continue
            value = fill_value(field)
            if value is None:
                if await _is_empty(db, name):
                    continue
                raise ValueError(f"cannot migrate {name}.{path}: no value for type {field['type']}")
            pending.append((path.count("[*]"), path, migrating_ddl(name, path, field, value)))
    for _, _, statement in sorted(pending):
        await db.run_atomic([statement])
    await db.run_atomic(snapshot_ddl(snapshot))


class SchemaManager:
    """Applies the generated schema to a database (tests and scratch databases; the daemon
    migrates: `storage.migrations`)."""

    def __init__(self, db: Database, reg: Registry | None = None) -> None:
        self.db = db
        self.generator = SchemaGenerator(reg)

    async def apply(self) -> None:
        """Bring the database to the current models directly, without migrations (tests,
        benchmarks and throwaway databases; the daemon uses `Migrator`)."""
        await apply_snapshot(self.db, self.generator.snapshot())

    async def drift(self) -> list[str]:
        info = await self.db.info_db()
        table_infos = {t: await self.db.info_table(t) for t in info.get("tables", {})}
        return self.generator.plan_drift(info, table_infos)

    async def sync(self, *, prune: bool = True) -> list[str]:
        """Apply, then (optionally) remove stale tables/fields. Returns the removals."""
        await self.apply()
        removals = await self.drift() if prune else []
        if removals:
            await self.db.run_atomic(removals)
        return removals

    async def wipe(self) -> None:
        """Dev only: remove every registered table and embedding space (data included)."""
        info = await self.db.info_db()
        spaces = [t for t in info.get("tables", {}) if SPACE_TABLE.fullmatch(t)]
        await self.db.run_atomic(
            [f"REMOVE TABLE IF EXISTS {t}" for t in [*self.generator.registry.tables, *spaces]]
        )
