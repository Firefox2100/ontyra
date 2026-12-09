"""The reranker promotion gate says what changed, request by request (plans/30)."""

from ontyra.services.feedback import SEED_SPREAD, metric_gate, request_changes


def scored(mrr: float, reciprocal: list[float]) -> dict[str, object]:
    return {"mrr": mrr, "pairwise": 0.9, "reciprocal": reciprocal}


def test_requests_that_got_better_and_worse_are_counted() -> None:
    assert request_changes(scored(0.5, [1.0, 0.5, 0.25]), scored(0.5, [0.5, 1.0, 0.25])) == (1, 1)
    assert request_changes({"mrr": 0.5}, scored(0.5, [1.0])) is None  # an older run has no ranks
    assert request_changes(scored(0.5, [1.0]), scored(0.5, [1.0, 1.0])) is None  # not comparable


def test_the_verdict_names_repairs_regressions_and_whether_the_change_is_within_the_seed_spread() -> (
    None
):
    metrics = {
        "gate_before": scored(0.9506, [1.0, 1.0, 0.5, 1.0]),
        "gate_after": scored(0.9506 + SEED_SPREAD / 2, [1.0, 1.0, 1.0, 0.5]),
    }
    verdict = metric_gate(metrics, 0.01)
    assert verdict is not None and verdict.passed
    assert verdict.detail["repaired"] == 1 and verdict.detail["regressed"] == 1
    assert verdict.detail["within_seed_variation"] is True

    clear = metric_gate(
        {"gate_before": scored(0.90, [1.0]), "gate_after": scored(0.95, [1.0])}, 0.01
    )
    assert clear is not None and clear.detail["within_seed_variation"] is False


def test_without_trusted_requests_there_is_no_verdict() -> None:
    assert metric_gate({}, 0.01) is None
