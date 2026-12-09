"""The row key a pair verdict is stored under."""

from __future__ import annotations

from ontyra.models.base import RecordId
from ontyra.models.consolidation import pair_verdict_id


def test_the_same_pair_gets_the_same_row_whatever_the_order() -> None:
    a, b = RecordId("revision", "1"), RecordId("revision", "2")
    assert pair_verdict_id(a, b, "kev-9b") == pair_verdict_id(b, a, "kev-9b")


def test_the_model_is_part_of_the_key() -> None:
    a, b = RecordId("revision", "1"), RecordId("revision", "2")
    assert pair_verdict_id(a, b, "kev-9b") != pair_verdict_id(a, b, "another-model")


def test_the_key_is_a_short_hex_fingerprint_in_the_pair_verdict_table() -> None:
    key = pair_verdict_id(RecordId("revision", "1"), RecordId("revision", "2"), "kev-9b")
    assert key.table == "pair_verdict"
    assert len(str(key.id)) == 24
    assert all(character in "0123456789abcdef" for character in str(key.id))
