"""Evolution is promoted only when gains repeat and do not move risk elsewhere."""

from benchmark_test.framework.evolution import Observation, paired_gate


def repeats(case: str, baseline: float, candidates: list[float], **flags) -> list[Observation]:
    return [
        Observation(case, i, baseline, candidate, **flags) for i, candidate in enumerate(candidates)
    ]


def test_a_stable_target_repair_with_broad_gain_is_accepted() -> None:
    gate = paired_gate(
        repeats("target", 0.2, [0.5, 0.52, 0.51], target=True)
        + repeats("ordinary-a", 0.4, [0.7, 0.69, 0.71])
        + repeats("ordinary-b", 0.5, [0.76, 0.75, 0.77])
    )
    assert gate.accepted and gate.repaired_targets == 1
    assert gate.regressed_untargeted == 0


def test_an_untargeted_high_risk_regression_blocks_promotion() -> None:
    gate = paired_gate(
        repeats("target", 0.2, [0.9, 0.9, 0.9], target=True)
        + repeats("deletion", 1.0, [0.0, 0.0, 0.0], high_risk=True)
        + repeats("ordinary", 0.5, [0.8, 0.8, 0.8])
    )
    assert not gate.accepted
    assert gate.regressed_high_risk == ("deletion",)


def test_a_one_run_flip_is_reported_as_unstable() -> None:
    gate = paired_gate(
        repeats("target", 0.4, [0.9, 0.3, 0.85], target=True)
        + repeats("ordinary", 0.5, [0.7, 0.7, 0.7])
    )
    assert not gate.accepted and gate.unstable_cases == ("target",)
