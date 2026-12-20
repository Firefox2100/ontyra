"""Stage-by-stage outcomes for mutation journeys.

Recall cases describe one request. A journey records what happened across writes, mutations,
delivery and downstream governance so a final failure does not erase its provenance.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any

from benchmark_test.framework.coverage import Stage


@dataclass(frozen=True)
class Check:
    stage: Stage
    name: str
    passed: bool
    expected: Any
    observed: Any


@dataclass
class Journey:
    id: str
    tags: list[str]
    checks: list[Check] = field(default_factory=list)

    def check(self, stage: Stage, name: str, observed: Any, expected: Any) -> None:
        self.checks.append(Check(stage, name, observed == expected, expected, observed))

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)

    def row(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tags": self.tags,
            "passed": self.passed,
            "checks": [asdict(check) for check in self.checks],
        }


def summary(journeys: list[Journey]) -> dict[str, Any]:
    stages: Counter[str] = Counter()
    failed: Counter[str] = Counter()
    for journey in journeys:
        for check in journey.checks:
            stages[check.stage] += 1
            if not check.passed:
                failed[check.stage] += 1
    return {
        "journeys": len(journeys),
        "passed": sum(journey.passed for journey in journeys),
        "checks_by_stage": dict(sorted(stages.items())),
        "failed_by_stage": dict(sorted(failed.items())),
    }
