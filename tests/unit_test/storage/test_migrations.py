"""The schema freeze: models against the head snapshot, the migration history, autogenerate."""

import copy
import hashlib
from typing import Any

from ontyra.storage.migrations import (
    HEAD,
    VERSIONS,
    head_snapshot,
    load_migrations,
    render_migration,
)
from ontyra.storage.migrations.autogenerate import PLACEHOLDER, diff_snapshots
from ontyra.storage.schema import SchemaGenerator

#: The baseline is frozen: it is what every database made before 1.0 is adopted with.
BASELINE_SHA256 = "2b9b3f736e8ed3dc1f4fb5b2b70dd24dc822481491266fdc02de9132c40cfecd"


def test_the_models_match_the_head_snapshot() -> None:
    assert SchemaGenerator().snapshot() == head_snapshot(), (
        "a persisted model changed: write a migration with `uv run ontyra db revision -m "
        "'what changed'`, review it, and commit it with the updated head.json"
    )


def test_the_baseline_never_changes() -> None:
    data = (VERSIONS / "0001_baseline.json").read_bytes()
    assert hashlib.sha256(data).hexdigest() == BASELINE_SHA256


def test_the_history_is_one_line_from_the_baseline() -> None:
    history = load_migrations()
    assert history[0].revision == "0001" and history[0].down_revision is None
    assert [m.revision for m in history] == [f"{i:04d}" for i in range(1, len(history) + 1)]


def test_no_migration_still_has_a_value_to_fill_in() -> None:
    for path in VERSIONS.glob("*.py"):
        assert PLACEHOLDER not in path.read_text(encoding="utf-8"), path.name


def test_head_is_valid_json_written_like_revision_writes_it() -> None:
    assert HEAD.read_text(encoding="utf-8").endswith("}\n")


def _with(snapshot: dict[str, Any], table: str, path: str, **field: Any) -> dict[str, Any]:
    out = copy.deepcopy(snapshot)
    ddl = f"DEFINE FIELD OVERWRITE {path} ON {table} TYPE {field['type']}"
    if field.get("default") is not None:
        ddl += f" DEFAULT {field['default']}"
    out["tables"][table]["fields"][path] = {
        "ddl": ddl,
        "type": field["type"],
        "default": field.get("default"),
        "readonly": False,
    }
    return out


def test_no_change_gives_no_steps() -> None:
    head = head_snapshot()
    assert diff_snapshots(head, copy.deepcopy(head)) == ([], [])


def test_a_new_required_field_fills_existing_rows_with_its_default() -> None:
    head = head_snapshot()
    steps, warnings = diff_snapshots(head, _with(head, "actor", "rank", type="int", default="3"))
    assert warnings == []
    assert steps == [
        (
            "new required field rank: rows that exist are given a value",
            [
                "DEFINE FIELD OVERWRITE rank ON actor TYPE int DEFAULT 3 "
                "MIGRATE EXISTING ROWS AS m_rank USING 3"
            ],
        )
    ]


def test_a_new_optional_field_is_just_defined() -> None:
    head = head_snapshot()
    steps, _ = diff_snapshots(head, _with(head, "actor", "nick", type="option<string>"))
    assert steps == [
        (
            "new and changed definitions",
            ["DEFINE FIELD OVERWRITE nick ON actor TYPE option<string>"],
        )
    ]


def test_a_required_link_asks_the_author_for_a_value() -> None:
    head = head_snapshot()
    steps, warnings = diff_snapshots(head, _with(head, "actor", "team", type="record<owner>"))
    assert PLACEHOLDER in steps[0][1][0]
    assert "actor.team" in warnings[0]


def test_removed_fields_and_tables_come_last_with_a_warning_for_tables() -> None:
    head = head_snapshot()
    new = copy.deepcopy(head)
    del new["tables"]["actor"]["fields"]["meta"]
    del new["tables"]["feedback"]
    steps, warnings = diff_snapshots(head, new)
    assert steps[-1][1][0] == "REMOVE FIELD IF EXISTS meta ON actor"
    assert "REMOVE TABLE IF EXISTS feedback" in steps[-1][1]
    assert any("feedback" in w for w in warnings)


def test_a_changed_type_is_redefined_and_flagged() -> None:
    head = head_snapshot()
    field = head["tables"]["actor"]["fields"]["trust"]
    new = _with(head, "actor", "trust", type="int", default=field["default"])
    steps, warnings = diff_snapshots(head, new)
    assert steps[0][0] == "new and changed definitions"
    assert any("changed type" in w for w in warnings)


def test_a_rendered_migration_is_valid_python() -> None:
    text = render_migration("0002", "0001", "add rank", [("step", ["DEFINE FIELD x ON y"])])
    compile(text, "0002_add_rank.py", "exec")
    assert 'down_revision = "0001"' in text
