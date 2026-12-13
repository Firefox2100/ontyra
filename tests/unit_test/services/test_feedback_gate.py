"""The reranker promotion gate says what changed, request by request (plans/30, plans/38)."""

from ontyra.services.feedback import metric_gate, paired_interval, request_changes


def scored(mrr: float, reciprocal: list[float]) -> dict[str, object]:
    return {"mrr": mrr, "pairwise": 0.9, "reciprocal": reciprocal}


def test_requests_that_got_better_and_worse_are_counted() -> None:
    assert request_changes(scored(0.5, [1.0, 0.5, 0.25]), scored(0.5, [0.5, 1.0, 0.25])) == (1, 1)
    assert request_changes({"mrr": 0.5}, scored(0.5, [1.0])) is None  # an older run has no ranks
    assert request_changes(scored(0.5, [1.0]), scored(0.5, [1.0, 1.0])) is None  # not comparable


def test_one_repair_and_one_regression_is_an_uncertain_change() -> None:
    metrics = {
        "gate_before": scored(0.875, [1.0, 1.0, 0.5, 1.0]),
        "gate_after": scored(0.875, [1.0, 1.0, 1.0, 0.5]),
    }
    verdict = metric_gate(metrics, 0.01)
    assert verdict is not None and verdict.passed  # the rule is still the tolerance
    assert verdict.detail["repaired"] == 1 and verdict.detail["regressed"] == 1
    change = verdict.detail["mrr_change"]
    assert change["mean"] == 0 and change["low"] < 0 < change["high"]
    assert verdict.detail["uncertain"] is True


def test_a_consistent_gain_has_an_interval_above_zero() -> None:
    before = [0.5] * 40
    after = [1.0] * 30 + [0.5] * 10
    verdict = metric_gate(
        {"gate_before": scored(0.5, before), "gate_after": scored(0.875, after)}, 0.01
    )
    assert verdict is not None and verdict.detail["uncertain"] is False
    assert verdict.detail["mrr_change"]["low"] > 0


def test_the_interval_is_paired_seeded_and_resamples_whole_groups() -> None:
    before, after = [0.5, 0.5, 1.0, 1.0], [1.0, 1.0, 0.5, 0.5]
    first, again = paired_interval(before, after), paired_interval(before, after)
    assert first == again  # deterministic
    mean, low, high = paired_interval([0.25] * 6, [0.75] * 6)
    assert mean == low == high == 0.5  # every pair moved the same way: no uncertainty
    # two scenarios of three requests each: the gain lives in one of them, so resampling
    # scenarios (not requests) gives a wider interval that reaches no change
    b, a = [0.5] * 6, [1.0, 1.0, 1.0, 0.5, 0.5, 0.5]
    _, low_requests, _ = paired_interval(b, a)
    _, low_groups, _ = paired_interval(b, a, ["s1", "s1", "s1", "s2", "s2", "s2"])
    assert low_groups <= 0 < low_requests


def test_without_per_request_ranks_there_is_no_interval() -> None:
    verdict = metric_gate(
        {"gate_before": {"mrr": 0.5, "pairwise": 0.9}, "gate_after": {"mrr": 0.6, "pairwise": 0.9}},
        0.01,
    )
    assert verdict is not None and "mrr_change" not in verdict.detail


def test_without_trusted_requests_there_is_no_verdict() -> None:
    assert metric_gate({}, 0.01) is None


def test_the_gate_uses_the_groups_the_worker_reports() -> None:
    before = {**scored(0.5, [0.5] * 6), "groups": ["a", "a", "a", "b", "b", "b"]}
    after = {**scored(0.75, [1.0, 1.0, 1.0, 0.5, 0.5, 0.5]), "groups": before["groups"]}
    grouped = metric_gate({"gate_before": before, "gate_after": after}, 0.01)
    flat = metric_gate(
        {"gate_before": scored(0.5, [0.5] * 6), "gate_after": scored(0.75, after["reciprocal"])},
        0.01,
    )
    assert grouped is not None and flat is not None
    # two whole groups resampled: the interval is far wider than for six independent requests
    assert flat.detail["uncertain"] is False
    assert grouped.detail["uncertain"] is True
