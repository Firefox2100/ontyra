"""The five-stage failure taxonomy (plans/38): each lost item is labelled with its first failure."""

from ontyra.calibration.failures import first_failure, tally


def test_the_first_failed_stage_is_reported() -> None:
    assert first_failure(stored=False, eligible=True, retrieved=True) == "absent"
    assert first_failure(stored=True, eligible=False, retrieved=True) == "ineligible"
    assert first_failure(stored=True, eligible=True, retrieved=False) == "not_retrieved"
    assert first_failure(stored=True, eligible=True, retrieved=True, delivered=False) == "dropped"
    assert (
        first_failure(stored=True, eligible=True, retrieved=True, delivered=True, used=False)
        == "not_used"
    )


def test_an_unobserved_stage_stops_the_labelling() -> None:
    assert first_failure(stored=True) == "unknown"
    assert first_failure(stored=True, eligible=True, retrieved=None, delivered=False) == "unknown"
    assert first_failure(stored=False) == "absent"  # a failure before the gap is still known
    assert first_failure(stored=None, eligible=True) == "unknown"  # write stage not observed


def test_an_item_that_passed_every_stage_did_not_fail() -> None:
    assert (
        first_failure(stored=True, eligible=True, retrieved=True, delivered=True, used=True) is None
    )


def test_tally_keeps_stage_order_and_skips_successes() -> None:
    labels = ["dropped", None, "absent", "unknown", "dropped"]
    assert list(tally(labels).items()) == [("absent", 1), ("dropped", 2), ("unknown", 1)]
