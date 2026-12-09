"""Telling a restatement from an update, without a model."""

from __future__ import annotations

import pytest

from ontyra.services.dedupe import anchors_compatible, conflicting_values, is_update, values


def test_values_are_normalised() -> None:
    assert values("The budget is 450,000 EUR") == values("Budget: 450k euros")
    assert values("on 3rd March") == values("March 3")
    assert values("a seven-minute connection") == {"7"}
    assert values("Use pytest") == set()


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Tidewatch production runs PostgreSQL 14.", "Tidewatch production runs PostgreSQL 16."),
        (
            "Expense claims above 300 EUR need approval.",
            "Expense claims above 500 EUR need approval.",
        ),
        ("The refund window is 14 days.", "The refund window is 30 days."),
    ],
)
def test_a_changed_value_in_the_same_wording_is_an_update(a: str, b: str) -> None:
    assert conflicting_values(a, b)
    assert is_update(a, b)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        # the same statement, one side only adds or spells out a number
        (
            "A seven-minute train connection was missed.",
            "Changing trains with 7 minutes failed twice.",
        ),
        (
            "Pixel gets one tablet at breakfast until 8 November.",
            "Until November 8th Pixel takes an antibiotic.",
        ),
        # no values at all
        ("Use pytest for tests.", "Tests are written with pytest."),
    ],
)
def test_a_restatement_is_not_an_update(a: str, b: str) -> None:
    assert not is_update(a, b)


def test_different_facts_with_different_numbers_are_not_an_update() -> None:
    a = "Main LocalAI listens on port 8081 with the cuda-12 image."
    b = "The second instance on port 8083 serves decision models only."
    assert conflicting_values(a, b)  # both have a value the other lacks...
    assert not is_update(a, b)  # ...but the rest of the wording differs


def test_anchors_apply_in_a_common_place() -> None:
    assert anchors_compatible([], ["file:///a"])  # unanchored applies everywhere
    assert anchors_compatible(["file:///a/b"], ["file:///a"])  # containment by path
    assert anchors_compatible(["file:///a"], ["file:///a"])
    assert not anchors_compatible(["file:///a/tidewatch"], ["file:///a/lanternkit"])
    assert not anchors_compatible(
        ["file:///a/tide"], ["file:///a/tidewatch"]
    )  # not a prefix of a segment


def test_a_comma_separates_unless_it_groups_thousands() -> None:
    from ontyra.services.dedupe import values

    assert values("a limit of 450,000 per year") == {"450000"}
    assert values("versions 1,2,3 are affected") == {"1", "2", "3"}


def test_memories_about_different_things_are_not_told_apart_by_a_value() -> None:
    from ontyra.services.dedupe import same_subject

    assert same_subject([], ["concept:a"]) and same_subject(["concept:a"], [])
    assert same_subject(["concept:a", "concept:b"], ["concept:b"])
    # a module and the chip it carries: the same kind of fact, different subjects
    assert not same_subject(["concept:esp32_s3_wroom_1"], ["concept:esp32_s3_soc"])


def test_rows_read_from_one_document_are_not_versions_of_one_claim() -> None:
    from ontyra.services.dedupe import one_document

    assert one_document(["file:///a.pdf"], ["file:///a.pdf"])
    assert not one_document(["file:///a.pdf"], ["file:///b.pdf"])
    assert not one_document([], [])  # no source: nothing says they come from one document


def test_lexical_pairs_follow_rare_words_and_ignore_common_ones() -> None:
    from ontyra.models import RecordId
    from ontyra.services.dedupe import lexical_pairs

    def rid(n: int) -> RecordId:
        return RecordId("fact_rev", str(n))

    crowd = [(rid(i), f"the board has a pin number {i} for the sensor") for i in range(30)]
    texts = [
        *crowd,
        (rid(100), "quartzline firmware updates are signed with a vendor key"),
        (rid(101), "firmware for quartzline is signed by the vendor with a key"),
        (rid(102), "the board has a pin for the sensor"),
    ]
    pairs = lexical_pairs(texts, neighbours=3, floor=0.4, common=0.05)
    keyed = {frozenset((str(a), str(b))) for a, b, _ in pairs}
    # the paraphrase is reached through its rare word
    assert frozenset(("fact_rev:100", "fact_rev:101")) in keyed
    # a word everybody shares pairs nothing with the crowd it hides in
    assert not any("fact_rev:100" in k and "fact_rev:0" in k for k in keyed)


def test_a_products_own_name_is_not_a_value_of_its_claim() -> None:
    from ontyra.services.dedupe import claim_values

    chip = claim_values(
        "In ESP32-S3 modem-sleep mode at 40 MHz the current is 19.9 mA.", ["concept:esp32_s3_soc"]
    )
    module = claim_values(
        "In ESP32-S3-WROOM-1 modem-sleep mode at 40 MHz the current is 19.9 mA.",
        ["concept:esp32_s3_wroom_1"],
    )
    assert chip == module == {"40", "19.9"}
    # a bare number stays a value even when the name has one, and another number still differs
    assert "1" in claim_values("The module has 1 UART.", ["concept:esp32_s3_wroom_1"])
    assert claim_values("It draws 7 uA.", ["concept:q3"]) != claim_values(
        "It draws 9 uA.", ["concept:m3"]
    )
