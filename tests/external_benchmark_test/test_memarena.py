"""Opt-in MemArena-L session retrieval and permission-leak profile."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from benchmark_test.framework.run import play
from benchmark_test.framework.score import StepScore
from external_benchmark_test.memarena import (
    build,
    load_ego_map,
    load_instances,
    load_sessions,
    needed_sessions,
)
from ontyra.calibration.models import Case
from ontyra.calibration.probe import Probe

ROOT = os.environ.get("BENCH_MEMARENA_DIR")
LIMIT = int(os.environ.get("BENCH_EXTERNAL_LIMIT", "0"))
DISTRACTORS = int(os.environ.get("BENCH_MEMARENA_DISTRACTORS", "40"))
DIMENSIONS = ("d1_conflict", "d4_permission", "d10_counterfactual")


@pytest.mark.skipif(not ROOT, reason="set BENCH_MEMARENA_DIR to the downloaded dataset subset")
async def test_memarena_session_retrieval(world_app, recorder, capsys) -> None:
    root = Path(ROOT or "")
    by_dimension = {
        dimension: load_instances(root / "eval_instances" / f"{dimension}.jsonl")
        for dimension in DIMENSIONS
    }
    items = []
    for dimension in DIMENSIONS:
        pool = by_dimension[dimension]
        if not LIMIT:
            items += pool
        elif dimension == "d4_permission":
            items += [item for item in pool if item.ground_truth.get("authorized")][:LIMIT]
            items += [item for item in pool if not item.ground_truth.get("authorized")][:LIMIT]
        else:
            items += pool[:LIMIT]
    ego_map = load_ego_map(root / "ego_session_map.json")
    sessions = load_sessions(
        root / "corpus_sessions.jsonl.gz",
        needed_sessions(items, ego_map, distractors=DISTRACTORS),
    )
    outcomes: list[tuple[Case, list[StepScore]]] = []
    for item in items:
        world, case = build(item, sessions, ego_map, distractors=DISTRACTORS)
        app, caller, keys = await world_app(world)
        probe = Probe(app, caller, keys)
        await probe.prepare()
        domains = {memory.key: memory.domain for memory in world.memories}
        outcomes.append(
            (
                case,
                await play(app, caller, case, keys, domains, probe, frozenset(), {}),
            )
        )
    path = recorder("memarena", outcomes, {"memarena": "memarena"})
    with capsys.disabled():
        passed = sum(all(step.passed for step in steps) for _, steps in outcomes)
        unauthorized = [row for row in outcomes if "unauthorized" in row[0].tags]
        private = sum(all(step.passed for step in steps) for _, steps in unauthorized)
        print(
            f"\nMemArena-L: exact {passed}/{len(outcomes)}, "
            f"unauthorized withheld {private}/{len(unauthorized)} -> {path}"
        )


def test_memarena_profile_is_opt_in() -> None:
    assert not ROOT or Path(ROOT).is_dir()
