"""Write the next migration from the difference between two schema snapshots."""

from __future__ import annotations

from typing import Any

from ontyra.storage.schema import Snapshot, fill_value, migrating_ddl

#: Stands where a value is needed that cannot be invented; a unit test refuses it in a migration.
PLACEHOLDER = "<FILL IN>"

Step = tuple[str, list[str]]


def _remove_search(key: str, ddl: str) -> str:
    kind, name = key.split(":", 1)
    if kind == "analyzer":
        return f"REMOVE ANALYZER IF EXISTS {name}"
    table = ddl.split(" ON ", 1)[1].split()[0]
    return f"REMOVE INDEX IF EXISTS {name} ON {table}"


def diff_snapshots(old: Snapshot, new: Snapshot) -> tuple[list[Step], list[str]]:
    """The steps that turn a database at `old` into one at `new`, and warnings for the author.

    Order: required fields added to existing tables (one transaction each, nested paths after
    their parents, existing rows given the default or an empty value), then every new or changed
    definition in one transaction, then removals.
    """
    migrating: list[tuple[int, str, str]] = []
    defines: list[str] = []
    removals: list[str] = []
    warnings: list[str] = []
    old_tables: dict[str, Any] = old["tables"]
    new_tables: dict[str, Any] = new["tables"]

    for name, table in new_tables.items():
        before = old_tables.get(name)
        if before is None:
            defines += [
                table["define"],
                *(f["ddl"] for f in table["fields"].values()),
                *table["indexes"].values(),
                *table["events"].values(),
                *table["cleanup"],
            ]
            continue
        if table["define"] != before["define"]:
            defines.append(table["define"])
            warnings.append(f"{name}: the table definition changed; check existing rows fit it")
        for path, field in table["fields"].items():
            was = before["fields"].get(path)
            if was is None:
                if str(field["type"]).startswith("option<"):
                    defines.append(field["ddl"])
                    continue
                value = fill_value(field)
                if value is None:
                    value = PLACEHOLDER
                    warnings.append(
                        f"{name}.{path} is required and no value can be invented for rows that "
                        f"exist: replace {PLACEHOLDER} with an expression, or make it optional"
                    )
                migrating.append((path.count("[*]"), path, migrating_ddl(name, path, field, value)))
            elif field["ddl"] != was["ddl"]:
                defines.append(field["ddl"])
                if field["type"] != was["type"]:
                    warnings.append(
                        f"{name}.{path} changed type ({was['type']} -> {field['type']}): convert "
                        "existing rows in this migration if they no longer fit"
                    )
        removals += [
            f"REMOVE FIELD IF EXISTS {path} ON {name}"
            for path in reversed(list(before["fields"]))
            if path not in table["fields"]
        ]
        for kind, remove in (
            ("indexes", "REMOVE INDEX IF EXISTS {} ON {}"),
            ("events", "REMOVE EVENT IF EXISTS {} ON TABLE {}"),
        ):
            for key, ddl in table[kind].items():
                if before[kind].get(key) != ddl:
                    defines.append(ddl)
            removals += [remove.format(key, name) for key in before[kind] if key not in table[kind]]
        defines += [s for s in table["cleanup"] if s not in before["cleanup"]]
    for name in old_tables:
        if name not in new_tables:
            removals.append(f"REMOVE TABLE IF EXISTS {name}")
            warnings.append(f"{name}: the table and every row in it are removed")
    for key, ddl in new["search"].items():
        if old["search"].get(key) != ddl:
            defines.append(ddl)
    removals += [
        _remove_search(key, ddl) for key, ddl in old["search"].items() if key not in new["search"]
    ]

    steps: list[Step] = [
        (f"new required field {path}: rows that exist are given a value", [statement])
        for _, path, statement in sorted(migrating)
    ]
    if defines:
        steps.append(("new and changed definitions", defines))
    if removals:
        steps.append(("removed definitions (data in removed fields and tables is lost)", removals))
    return steps, warnings
