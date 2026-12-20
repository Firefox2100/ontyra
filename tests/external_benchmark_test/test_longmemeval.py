"""Opt-in LongMemEval oracle retrieval profile."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from benchmark_test.framework.config import BenchSettings
from benchmark_test.framework.run import play
from benchmark_test.framework.score import StepScore
from external_benchmark_test.longmemeval import build, load
from ontyra.calibration.models import Case
from ontyra.calibration.probe import Probe

PATH = os.environ.get("BENCH_LONGMEMEVAL_PATH")
LIMIT = int(os.environ.get("BENCH_EXTERNAL_LIMIT", "0"))


@pytest.mark.skipif(not PATH, reason="set BENCH_LONGMEMEVAL_PATH to the oracle JSON")
async def test_longmemeval_oracle_retrieval(world_app, recorder, capsys) -> None:
    items = load(Path(PATH or ""))
    if LIMIT:
        # A stratified prefix makes quick runs cover every public question type.
        selected = []
        for kind in sorted({item.question_type for item in items}):
            selected += [item for item in items if item.question_type == kind][:LIMIT]
        items = selected
    outcomes: list[tuple[Case, list[StepScore]]] = []
    for item in items:
        world, case = build(item)
        app, caller, keys = await world_app(world)
        probe = Probe(app, caller, keys)
        await probe.prepare()
        domains = {memory.key: memory.domain for memory in world.memories}
        outcomes.append(
            (
                case,
                await play(
                    app,
                    caller,
                    case,
                    keys,
                    domains,
                    probe,
                    frozenset(),
                    {},
                ),
            )
        )
    path = recorder("longmemeval-oracle", outcomes, {"longmemeval": "longmemeval"})
    with capsys.disabled():
        passed = sum(all(step.passed for step in steps) for _, steps in outcomes)
        print(f"\nLongMemEval oracle retrieval: {passed}/{len(outcomes)} -> {path}")


def test_external_profile_is_opt_in() -> None:
    assert not PATH or Path(PATH).suffix == ".json"
    assert BenchSettings().profile_list()
