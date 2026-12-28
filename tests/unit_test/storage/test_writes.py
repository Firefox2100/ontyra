from ontyra.models import RecordId
from ontyra.ports import Create, ExpectFields, Update
from ontyra.storage.repository import compile_writes


def test_field_guard_precedes_update_and_uses_bound_values() -> None:
    task = RecordId("task", "one")
    statements, params = compile_writes(
        [
            ExpectFields(task, {"status": "pending", "claimed_by": None}),
            Update(task, {"status": "claimed"}),
        ]
    )
    assert statements[0].startswith("LET $g0 = (SELECT * FROM ONLY $i0)")
    assert "$g0.status != $e0_0" in statements[0]
    assert "$g0.claimed_by != $e0_1" in statements[0]
    assert statements[1] == "UPDATE $i1 MERGE $c1"
    assert params["i0"] == task
    assert params["e0_0"] == "pending" and params["e0_1"] is None


def test_passage_batches_preserve_order_and_stop_at_other_writes() -> None:
    rows = [Create(RecordId("passage", f"p{i}"), {"ordinal": i}) for i in range(20_000)]
    statements, params = compile_writes(
        [*rows, Update(RecordId("ingest_job", "j"), {"state": "done"}), rows[0]]
    )
    assert len(statements) == 42
    assert statements[-2].startswith("UPDATE")
    assert statements[-1].startswith("INSERT INTO passage")
    assert [row["id"] for batch in params.values() if isinstance(batch, list) for row in batch] == [
        *[r.id for r in rows],
        rows[0].id,
    ]
