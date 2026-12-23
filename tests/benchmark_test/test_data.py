"""The benchmark data is consistent: worlds are valid and every case names real things."""

from __future__ import annotations

import pytest

from benchmark_test.framework.dialogue import Dialogue, load_dialogues
from benchmark_test.framework.validate import (
    case_problems,
    coverage_report,
    dialogue_problems,
    matrix,
    trap_counts,
    world_problems,
)
from ontyra.calibration.models import Case, World, load_cases, load_world, world_ids


@pytest.fixture(scope="module")
def all_worlds() -> dict[str, World]:
    return {w: load_world(w) for w in world_ids()}


@pytest.fixture(scope="module")
def recall_cases() -> list[Case]:
    return load_cases("recall")


@pytest.fixture(scope="module")
def recall_worlds(all_worlds: dict[str, World], recall_cases: list[Case]) -> dict[str, World]:
    """The worlds recall is measured on; a world without cases exists for the duplicate scan."""
    used = {c.world for c in recall_cases}
    return {w: world for w, world in all_worlds.items() if w in used}


def test_worlds_are_consistent(all_worlds: dict[str, World]) -> None:
    assert all_worlds
    problems = [p for w in all_worlds.values() for p in world_problems(w)]
    assert not problems, "\n".join(problems)


def test_recall_cases_are_consistent(
    recall_cases: list[Case], all_worlds: dict[str, World]
) -> None:
    assert recall_cases
    problems = case_problems(recall_cases, all_worlds)
    assert not problems, "\n".join(problems)


def test_every_memory_is_used_by_some_case(
    recall_cases: list[Case], recall_worlds: dict[str, World]
) -> None:
    report = {w: coverage_report(recall_cases, world) for w, world in recall_worlds.items()}
    unused = {w: r["unused"] for w, r in report.items() if r["unused"]}
    assert not unused, f"memories no case includes, excludes or allows: {unused}"


def test_every_tag_has_enough_cases(
    recall_cases: list[Case], recall_worlds: dict[str, World]
) -> None:
    report = {w: coverage_report(recall_cases, world) for w, world in recall_worlds.items()}
    thin = {w: r["thin_tags"] for w, r in report.items() if r["thin_tags"]}
    assert not thin, f"tags with fewer than two cases: {thin}"
    thin_holdout = {w: r["thin_holdout"] for w, r in report.items() if r["thin_holdout"]}
    assert not thin_holdout, f"risk tags short of their holdout minimum: {thin_holdout}"


def test_the_world_covers_every_kind_in_every_domain_group(
    recall_worlds: dict[str, World],
) -> None:
    kinds = {"fact", "directive", "decision", "event", "procedure", "task", "lesson"}
    for world in recall_worlds.values():
        table = matrix(world)
        totals = {k: sum(row.get(k, 0) for row in table.values()) for k in kinds}
        assert all(n >= 8 for n in totals.values()), f"too few memories of some kind: {totals}"
        thin = {g: sorted(kinds - set(row)) for g, row in table.items() if len(row) < 5}
        assert not thin, f"domain groups missing too many kinds: {thin}"
        assert len(table) >= 5, f"too few domain groups: {sorted(table)}"


def test_every_planted_trap_is_present_often_enough(recall_worlds: dict[str, World]) -> None:
    from ontyra.calibration.models import TRAPS

    for world in recall_worlds.values():
        counts = trap_counts(world)
        assert all(counts.get(t, 0) >= 3 for t in TRAPS), (
            f"traps with fewer than 3 memories: {counts}"
        )


def test_paraphrase_cases_exist_in_every_domain_group(recall_cases: list[Case]) -> None:
    groups = {t for c in recall_cases if "paraphrase" in c.tags for t in c.tags}
    assert {"dev", "office", "research", "daily"} <= groups


def test_tuning_and_holdout_splits_both_exist(recall_cases: list[Case]) -> None:
    splits = {c.split for c in recall_cases}
    assert splits == {"tune", "holdout"}


@pytest.fixture(scope="module")
def dialogues() -> list[Dialogue]:
    return load_dialogues()


def test_dialogues_are_consistent(dialogues: list[Dialogue], all_worlds: dict[str, World]) -> None:
    assert dialogues
    problems = dialogue_problems(dialogues, all_worlds)
    assert not problems, "\n".join(problems)


def test_dialogues_are_spread_over_realms_kinds_and_shapes(
    dialogues: list[Dialogue], all_worlds: dict[str, World]
) -> None:
    world = all_worlds["commons"]
    kind = {m.key: m.kind for m in world.memories}
    expected = {kind[k] for d in dialogues for t in d.turns for k in t.include}
    assert expected == {"fact", "directive", "decision", "event", "procedure", "task", "lesson"}
    tags = {t for d in dialogues for t in d.tags}
    assert {"dev", "office", "research", "daily", "hobby"} <= tags
    shapes = {"anaphora", "ellipsis", "confirm", "topic-switch", "pasted", "correction", "session"}
    assert shapes <= tags, shapes - tags
    turns = [t for d in dialogues for t in d.turns if t.scored]
    assert len(turns) >= 60
    assert sum(t.needs_history for t in turns) >= 15
    assert {d.split for d in dialogues} == {"tune", "holdout"}


def test_the_scan_world_plants_every_kind_of_finding_and_its_hard_negatives(
    all_worlds: dict[str, World],
) -> None:
    """The look-alike world must keep what makes it a test: an update, an agreement across
    subjects, a restated row hidden among sibling rows, and siblings that must stay apart."""
    world = all_worlds["families"]
    assert sum(1 for m in world.memories if m.update_of) >= 1
    assert sum(1 for m in world.memories if m.agrees_with) >= 2
    assert sum(1 for m in world.memories if m.sibling_of) >= 10
    assert sum(1 for m in world.memories if m.duplicate_of) >= 1
    about = {m.key: set(world.fields_of(m).get("about", [])) for m in world.memories}
    # siblings and agreements are about different things; a row's siblings share a source
    assert all(about[m.key] != about[m.agrees_with] for m in world.memories if m.agrees_with)
    rows = [m for m in world.memories if m.key.startswith("pin-") and m.source]
    assert len({m.source for m in rows}) == 1  # one document: rows, not versions


def test_scan_worlds_have_enough_labelled_pairs_per_split(
    all_worlds: dict[str, World],
) -> None:
    """A scan world needs enough distinct pairs for recall and precision to mean something:
    at least 20 updates (chains count transitively), 20 corroborations and 20 sibling pairs in
    each split."""
    from benchmark_test.framework.duplicates import (
        corroboration_pairs,
        sibling_pairs,
        update_pairs,
    )

    scan = {
        w.id: w
        for w in all_worlds.values()
        if w.split == "holdout"
        or any(m.update_of or m.agrees_with or m.sibling_of for m in w.memories)
    }
    assert {w.split for w in scan.values()} == {"tune", "holdout"}
    for name, world in scan.items():
        counts = {
            "updates": len(update_pairs(world)),
            "corroborations": len(corroboration_pairs(world)),
            "siblings": len(sibling_pairs(world)),
        }
        assert all(n >= 20 for n in counts.values()), f"{name}: {counts}"
