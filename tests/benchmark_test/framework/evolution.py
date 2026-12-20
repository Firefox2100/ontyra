"""Paired, repeated acceptance for evolving benchmarked components."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class Observation:
    case: str
    repeat: int
    baseline: float
    candidate: float
    target: bool = False
    high_risk: bool = False


@dataclass(frozen=True)
class Gate:
    accepted: bool
    mean_delta: float
    standard_error: float
    lower_bound: float
    repaired_targets: int
    regressed_untargeted: int
    regressed_high_risk: tuple[str, ...]
    unstable_cases: tuple[str, ...]


def paired_gate(
    observations: list[Observation],
    *,
    minimum_gain: float = 0.0,
    z: float = 1.96,
    instability: float = 0.25,
) -> Gate:
    """Accept only a repeated paired gain with no high-risk regression.

    A case is unstable when its repeated deltas span more than ``instability``. Target repairs and
    untargeted regressions are counted on each case's mean, not on individual noisy runs.
    """
    if not observations:
        raise ValueError("the evolution gate needs paired observations")
    by_case: dict[str, list[Observation]] = defaultdict(list)
    for observation in observations:
        by_case[observation.case].append(observation)
    case_deltas = {
        case: sum(item.candidate - item.baseline for item in items) / len(items)
        for case, items in by_case.items()
    }
    mean = sum(case_deltas.values()) / len(case_deltas)
    if len(case_deltas) == 1:
        se = 0.0
    else:
        variance = sum((delta - mean) ** 2 for delta in case_deltas.values()) / (
            len(case_deltas) - 1
        )
        se = math.sqrt(variance / len(case_deltas))
    unstable = tuple(
        sorted(
            case
            for case, items in by_case.items()
            if max(i.candidate - i.baseline for i in items)
            - min(i.candidate - i.baseline for i in items)
            > instability
        )
    )
    high_risk = tuple(
        sorted(
            case
            for case, delta in case_deltas.items()
            if delta < 0 and any(item.high_risk for item in by_case[case])
        )
    )
    repaired = sum(
        delta > 0 and any(item.target for item in by_case[case])
        for case, delta in case_deltas.items()
    )
    collateral = sum(
        delta < 0 and not any(item.target for item in by_case[case])
        for case, delta in case_deltas.items()
    )
    lower = mean - z * se
    return Gate(
        accepted=lower > minimum_gain and not high_risk and not unstable,
        mean_delta=mean,
        standard_error=se,
        lower_bound=lower,
        repaired_targets=repaired,
        regressed_untargeted=collateral,
        regressed_high_risk=high_risk,
        unstable_cases=unstable,
    )
