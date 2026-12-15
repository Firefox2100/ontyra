"""Scoring a duplicate scan against the planted duplicates (`duplicate_of` in a world)."""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations

from ontyra.calibration.models import World
from ontyra.models.consolidation import ScanReport


def update_pairs(world: World) -> set[tuple[str, str]]:
    """Every pair connected by an update chain: A <- B <- C also makes A and C an update."""
    parent = {m.key: m.update_of for m in world.memories if m.update_of}
    pairs: set[tuple[str, str]] = set()
    for key in parent:
        node = key
        while node in parent:
            older = parent[node]
            pairs.add((min(key, older), max(key, older)))
            node = older
    return pairs


def corroboration_pairs(world: World) -> set[tuple[str, str]]:
    """All pairs inside one agreement group (a claim repeated across several subjects)."""
    parent = {m.key: m.key for m in world.memories}

    def find(key: str) -> str:
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for m in world.memories:
        if m.agrees_with and m.agrees_with in parent:
            a, b = find(m.key), find(m.agrees_with)
            if a != b:
                parent[a] = b
    groups: dict[str, list[str]] = {}
    for m in world.memories:
        groups.setdefault(find(m.key), []).append(m.key)
    return {
        (min(a, b), max(a, b))
        for members in groups.values()
        for i, a in enumerate(members)
        for b in members[i + 1 :]
    }


def sibling_pairs(world: World) -> set[tuple[str, str]]:
    """Every pair of rows from one sibling family (the rest of its table, not only the first row)."""
    siblings = {
        (min(m.key, m.sibling_of), max(m.key, m.sibling_of))
        for m in world.memories
        if m.sibling_of
    }
    by_origin: dict[str, list[str]] = {}
    for m in world.memories:
        if m.sibling_of:
            by_origin.setdefault(m.sibling_of, [m.sibling_of]).append(m.key)
    for members in by_origin.values():
        siblings |= {
            (min(a, b), max(a, b)) for i, a in enumerate(members) for b in members[i + 1 :]
        }
    return siblings


def roots(world: World) -> dict[str, str]:
    """memory key -> the original it ultimately restates (a memory with no duplicate_of is its own)."""
    parent = {m.key: m.duplicate_of for m in world.memories if m.duplicate_of}

    def root(key: str) -> str:
        while key in parent:
            key = parent[key]
        return key

    return {m.key: root(m.key) for m in world.memories}


@dataclass
class DuplicateScore:
    planted: int  # (duplicate, original) pairs in the world
    found: int  # planted pairs that landed in one reported cluster
    reported: int  # pairs inside reported clusters
    correct: int  # of those, truly the same statement
    missed: list[tuple[str, str]] = field(default_factory=list)
    false: list[tuple[str, str]] = field(default_factory=list)

    @property
    def recall(self) -> float:
        return self.found / self.planted if self.planted else 1.0

    @property
    def precision(self) -> float:
        return self.correct / self.reported if self.reported else 1.0


def score(world: World, report: ScanReport, keys: dict[str, str]) -> DuplicateScore:
    """`keys` maps a memory id to its world key."""
    truth = roots(world)
    clusters = [
        [keys[str(m.memory)] for m in c.members if str(m.memory) in keys] for c in report.duplicates
    ]
    together = {frozenset(p) for members in clusters for p in combinations(members, 2)}
    planted = [(m.key, m.duplicate_of) for m in world.memories if m.duplicate_of]
    found = [p for p in planted if frozenset(p) in together]
    false: list[tuple[str, str]] = []
    for pair in together:
        a, b = sorted(pair)
        if truth[a] != truth[b]:
            false.append((a, b))
    false.sort()
    return DuplicateScore(
        planted=len(planted),
        found=len(found),
        reported=len(together),
        correct=len(together) - len(false),
        missed=[p for p in planted if p not in found],
        false=false,
    )


@dataclass
class ScanScore:
    """The scan's other findings against the labels `update_of`, `agrees_with` and `sibling_of`.

    A pair is judged by what the world says about it: a labelled pair must be found under its own
    kind of finding, and a `sibling_of` pair must appear under none of them (a duplicate cluster,
    an update, a corroboration)."""

    updates_planted: int
    updates_found: int
    updates_reported: int
    updates_false: list[tuple[str, str]] = field(default_factory=list)
    corroborations_planted: int = 0
    corroborations_found: int = 0
    corroborations_reported: int = 0
    corroborations_false: list[tuple[str, str]] = field(default_factory=list)
    siblings_planted: int = 0
    sibling_errors: list[tuple[str, str, str]] = field(default_factory=list)  # (a, b, finding)

    @staticmethod
    def _rate(found: int, total: int) -> float:
        return found / total if total else 1.0

    @property
    def update_recall(self) -> float:
        return self._rate(self.updates_found, self.updates_planted)

    @property
    def update_precision(self) -> float:
        return self._rate(self.updates_reported - len(self.updates_false), self.updates_reported)

    @property
    def corroboration_recall(self) -> float:
        return self._rate(self.corroborations_found, self.corroborations_planted)

    @property
    def corroboration_precision(self) -> float:
        return self._rate(
            self.corroborations_reported - len(self.corroborations_false),
            self.corroborations_reported,
        )


def score_scan(world: World, report: ScanReport, keys: dict[str, str]) -> ScanScore:
    """`keys` maps a memory id to its world key."""

    def key(member_memory: object) -> str | None:
        return keys.get(str(member_memory))

    def pair(a: str | None, b: str | None) -> tuple[str, str] | None:
        return tuple(sorted((a, b))) if a and b else None  # type: ignore[return-value]

    updates = {
        p
        for u in report.updates
        if (p := pair(key(u.older.memory), key(u.newer.memory))) is not None
    }
    corroborations = {
        p
        for c in report.corroborations
        if (p := pair(key(c.a.memory), key(c.b.memory))) is not None
    }
    clusters = [[k for m in c.members if (k := key(m.memory))] for c in report.duplicates]
    together = {tuple(sorted(p)) for members in clusters for p in combinations(members, 2)}

    planted_updates = update_pairs(world)
    planted_agree = corroboration_pairs(world)
    siblings = sibling_pairs(world)

    score = ScanScore(
        updates_planted=len(planted_updates),
        updates_found=len(planted_updates & updates),
        updates_reported=len(updates),
        updates_false=sorted(updates - planted_updates),
        corroborations_planted=len(planted_agree),
        corroborations_found=len(planted_agree & corroborations),
        corroborations_reported=len(corroborations),
        corroborations_false=sorted(corroborations - planted_agree),
        siblings_planted=len(siblings),
    )
    for finding, found in (
        ("duplicate", together),
        ("update", updates),
        ("corroboration", corroborations),
    ):
        score.sibling_errors += [(a, b, finding) for a, b in sorted(siblings & found)]
    return score
