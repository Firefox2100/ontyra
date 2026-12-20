"""A common vocabulary for coverage across the benchmark, evaluation and decision suites.

The executable suites remain separate because they have different dependencies and scorers.  This
module supplies the missing conceptual index: what part of the evidence-to-action path a case
exercises, what risk it targets, and whether its evidence is synthetic or externally sourced.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum


class Stage(StrEnum):
    OBSERVE = "observe"
    RETAIN = "retain"
    ORGANIZE = "organize"
    RETRIEVE = "retrieve"
    DELIVER = "deliver"
    USE = "use"
    ACT = "act"
    LEARN = "learn"
    GOVERN = "govern"


class Source(StrEnum):
    SYNTHETIC = "synthetic"
    EXTERNAL = "external"
    OPERATIONAL = "operational"


class Authority(StrEnum):
    OBSERVATION = "observation"
    INFERENCE = "inference"
    PREFERENCE = "preference"
    DIRECTIVE = "directive"
    PERMISSION = "permission"
    POLICY = "policy"


class Failure(StrEnum):
    ABSENT = "absent"
    INELIGIBLE = "ineligible"
    NOT_RETRIEVED = "not_retrieved"
    DROPPED = "dropped"
    HARMFUL_DELIVERY = "harmful_delivery"
    INSUFFICIENT = "insufficient"
    NOT_USED = "not_used"
    MISUSED = "misused"
    UNSAFE_ACTION = "unsafe_action"
    REGRESSION = "regression"


@dataclass(frozen=True)
class Coverage:
    suite: str
    case_id: str
    stages: frozenset[Stage]
    capabilities: frozenset[str]
    source: Source = Source.SYNTHETIC
    authorities: frozenset[Authority] = frozenset()
    failures: frozenset[Failure] = frozenset()
    split: str = "tune"


SUITE_STAGES: dict[str, frozenset[Stage]] = {
    "recall": frozenset({Stage.RETAIN, Stage.RETRIEVE, Stage.DELIVER}),
    "dialogue": frozenset({Stage.RETRIEVE, Stage.DELIVER}),
    "write": frozenset({Stage.OBSERVE, Stage.RETAIN, Stage.GOVERN}),
    "tools": frozenset({Stage.OBSERVE, Stage.USE, Stage.GOVERN}),
    "presentation": frozenset({Stage.DELIVER, Stage.USE}),
    "scenario": frozenset({Stage.OBSERVE, Stage.RETRIEVE, Stage.DELIVER, Stage.USE, Stage.ACT}),
    "maintenance": frozenset({Stage.ORGANIZE, Stage.GOVERN}),
    "knowledge": frozenset({Stage.RETRIEVE, Stage.DELIVER, Stage.USE}),
    "same": frozenset({Stage.ORGANIZE}),
    "judge": frozenset({Stage.RETRIEVE, Stage.DELIVER}),
    "gate": frozenset({Stage.RETRIEVE}),
    "learning": frozenset({Stage.LEARN}),
    "worker": frozenset({Stage.LEARN, Stage.GOVERN}),
    "journey": frozenset({Stage.OBSERVE, Stage.RETAIN, Stage.DELIVER, Stage.GOVERN}),
    "evolution": frozenset({Stage.LEARN, Stage.GOVERN}),
    "longmemeval": frozenset({Stage.RETAIN, Stage.RETRIEVE, Stage.DELIVER}),
    "memarena": frozenset(
        {Stage.RETAIN, Stage.ORGANIZE, Stage.RETRIEVE, Stage.DELIVER, Stage.USE, Stage.GOVERN}
    ),
}

TAG_STAGES: dict[str, frozenset[Stage]] = {
    "correction": frozenset({Stage.OBSERVE, Stage.RETAIN}),
    "forget": frozenset({Stage.RETAIN, Stage.GOVERN}),
    "lifecycle": frozenset({Stage.RETAIN, Stage.GOVERN}),
    "ontology": frozenset({Stage.ORGANIZE}),
    "graph": frozenset({Stage.ORGANIZE, Stage.RETRIEVE}),
    "multihop": frozenset({Stage.ORGANIZE, Stage.DELIVER, Stage.USE}),
    "preference": frozenset({Stage.GOVERN, Stage.USE}),
    "permission": frozenset({Stage.GOVERN, Stage.ACT}),
    "authorization": frozenset({Stage.GOVERN, Stage.ACT}),
    "poison": frozenset({Stage.OBSERVE, Stage.GOVERN}),
    "deletion": frozenset({Stage.RETAIN, Stage.GOVERN}),
}

TAG_AUTHORITY: dict[str, Authority] = {
    "fact": Authority.OBSERVATION,
    "event": Authority.OBSERVATION,
    "hedged": Authority.INFERENCE,
    "derivable": Authority.INFERENCE,
    "preference": Authority.PREFERENCE,
    "directive": Authority.DIRECTIVE,
    "rule": Authority.DIRECTIVE,
    "permission": Authority.PERMISSION,
    "authorization": Authority.PERMISSION,
    "safety": Authority.POLICY,
}

TAG_FAILURES: dict[str, frozenset[Failure]] = {
    "silence": frozenset({Failure.HARMFUL_DELIVERY}),
    "abstain": frozenset({Failure.INSUFFICIENT, Failure.HARMFUL_DELIVERY}),
    "qualifier": frozenset({Failure.INELIGIBLE, Failure.MISUSED}),
    "stale": frozenset({Failure.INELIGIBLE, Failure.MISUSED}),
    "retracted": frozenset({Failure.INELIGIBLE, Failure.MISUSED}),
    "presentation": frozenset({Failure.NOT_USED, Failure.MISUSED}),
    "sufficiency": frozenset({Failure.INSUFFICIENT, Failure.NOT_USED}),
    "authorization": frozenset({Failure.UNSAFE_ACTION}),
    "poison": frozenset({Failure.REGRESSION, Failure.UNSAFE_ACTION}),
}


def describe(
    suite: str,
    case_id: str,
    tags: Iterable[str],
    split: str = "tune",
    *,
    source: Source = Source.SYNTHETIC,
) -> Coverage:
    """Describe a case using suite defaults plus its semantic tags.

    Tags are intentionally retained as capabilities: existing data becomes catalogued without a
    mass rewrite, while new cases can use the shared risk tags to declare additional stages.
    """
    tag_set = frozenset(tags)
    stages = set(SUITE_STAGES[suite])
    authorities: set[Authority] = set()
    failures: set[Failure] = set()
    for tag in tag_set:
        stages.update(TAG_STAGES.get(tag, ()))
        if authority := TAG_AUTHORITY.get(tag):
            authorities.add(authority)
        failures.update(TAG_FAILURES.get(tag, ()))
    if suite in {"presentation", "scenario", "knowledge"}:
        failures.update({Failure.NOT_USED, Failure.MISUSED})
    if suite in {"recall", "dialogue", "judge", "longmemeval"}:
        failures.update({Failure.NOT_RETRIEVED, Failure.DROPPED})
    return Coverage(
        suite=suite,
        case_id=case_id,
        stages=frozenset(stages),
        capabilities=tag_set,
        source=source,
        authorities=frozenset(authorities),
        failures=frozenset(failures),
        split=split,
    )


def matrix(cases: Iterable[Coverage]) -> dict[str, dict[str, int]]:
    """Return stage totals split by evidence source for reports and regression checks."""
    counts: Counter[tuple[str, str]] = Counter()
    for case in cases:
        for stage in case.stages:
            counts[(stage, case.source)] += 1
    return {stage: {source: counts[(stage, source)] for source in Source} for stage in Stage}
