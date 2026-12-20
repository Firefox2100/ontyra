"""Multi-mutation journeys across retention, delivery and governance boundaries."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from benchmark_test.conftest import STAMP
from benchmark_test.framework.coverage import Stage
from benchmark_test.framework.journey import Journey, summary
from ontyra.calibration.models import World
from ontyra.models import RecordId
from ontyra.models.proposals import (
    AddMemory,
    ForgetRequest,
    ProposalRequest,
    RetractMemory,
    ReviseMemory,
)
from ontyra.models.recall import RecallRequest
from ontyra.services.errors import ConflictError


def event(text: str, ref: str, *, derived_from: list[RecordId] | None = None) -> AddMemory:
    return AddMemory(
        kind="event",
        ref=ref,
        fields={"text": text, "occurred_at": "2026-11-01T00:00:00Z"},
        derived_from=list(derived_from or []),
    )


async def commit(app, caller, *ops) -> dict[str, RecordId]:
    result = await app.memory.submit(caller, ProposalRequest(ops=list(ops)))
    assert result.status == "committed", result.findings
    return result.created


async def test_mutation_journeys(world_app, bench, profile, capsys) -> None:
    empty = World(
        id="journeys", description="independent mutation journeys", concepts=[], memories=[]
    )
    journeys: list[Journey] = []

    app, agent, _ = await world_app(empty)
    made = await commit(app, agent, event("sensor says pressure is 20", "source"))
    source = made["source"]
    derived = (
        await commit(app, agent, event("pressure summary is 20", "derived", derived_from=[source]))
    )["derived"]
    cascade = Journey("retraction-cascade", ["retraction", "derivation", "governance"])
    before = await app.recall.recall(agent, RecallRequest(query="pressure summary"))
    cascade.check(Stage.DELIVER, "derived evidence initially delivered", bool(before.items()), True)
    retracted = await app.memory.submit(
        agent, ProposalRequest(ops=[RetractMemory(memory=source, reason="sensor was faulty")])
    )
    cascade.check(Stage.RETAIN, "source retracted", retracted.status, "committed")
    cascade.check(
        Stage.GOVERN,
        "dependent marked stale",
        (await app.memory.get_memory(agent, derived)).stale,
        True,
    )
    tasks = await app.memory.store.select("task", {"kind": "review_stale_dependent"})
    cascade.check(Stage.GOVERN, "review task raised", len(tasks), 1)
    journeys.append(cascade)

    app, agent, _ = await world_app(empty)
    anchored = AddMemory(
        kind="directive",
        ref="anchored",
        fields={
            "text": "run the old deployment hook",
            "rule": "run the old deployment hook",
            "strength": "must",
            "anchors": [{"uri": "file:///srv/app", "match": "subtree"}],
        },
    )
    kept = AddMemory(
        kind="directive",
        ref="kept",
        fields={
            "text": "keep audit logs",
            "rule": "keep audit logs",
            "strength": "must",
            "scope": "universal",
        },
    )
    ids = await commit(app, agent, anchored, kept)
    forgotten = await app.memory.forget(
        agent, ForgetRequest(uri="file:///srv/app", reason="application was decommissioned")
    )
    deletion = Journey("scoped-forgetting", ["deletion", "scope", "governance"])
    deletion.check(Stage.RETAIN, "one scoped memory retired", len(forgotten.forgotten), 1)
    deletion.check(
        Stage.RETAIN,
        "target is retracted",
        (await app.memory.get_memory(agent, ids["anchored"])).status,
        "retracted",
    )
    deletion.check(
        Stage.GOVERN,
        "unrelated memory stays active",
        (await app.memory.get_memory(agent, ids["kept"])).status,
        "active",
    )
    journeys.append(deletion)

    app, first, _ = await world_app(empty)
    owner = await app.actors.ensure_owner()
    second = await app.actors.caller(
        kind="agent", name="second-writer", owner=owner, harness="bench"
    )
    memory = (
        await commit(
            app,
            first,
            AddMemory(
                kind="directive",
                ref="shared",
                fields={
                    "text": "version zero",
                    "rule": "version zero",
                    "strength": "must",
                    "scope": "universal",
                },
            ),
        )
    )["shared"]

    async def revise(n: int) -> str:
        caller = first if n % 2 else second
        try:
            result = await app.memory.submit(
                caller,
                ProposalRequest(
                    ops=[
                        ReviseMemory(
                            memory=memory, fields={"text": f"version {n}", "rule": f"version {n}"}
                        )
                    ]
                ),
            )
            return result.status
        except ConflictError:
            return "conflict"

    outcomes = await asyncio.gather(*(revise(n) for n in range(1, 9)))
    history = await app.memory.history(first, memory)
    concurrency = Journey("concurrent-agent-writers", ["concurrency", "multi-agent", "history"])
    committed = outcomes.count("committed")
    concurrency.check(Stage.OBSERVE, "every attempt has a terminal result", len(outcomes), 8)
    concurrency.check(
        Stage.RETAIN, "one revision per successful commit", len(history.revisions), committed + 1
    )
    concurrency.check(
        Stage.RETAIN,
        "revision sequence is contiguous",
        [r.seq for r in history.revisions],
        list(range(1, committed + 2)),
    )
    concurrency.check(
        Stage.GOVERN,
        "only expected outcomes",
        sorted(set(outcomes) - {"committed", "conflict", "rejected"}),
        [],
    )
    journeys.append(concurrency)

    report = {
        "profile": profile.name,
        "summary": summary(journeys),
        "journeys": [j.row() for j in journeys],
    }
    directory = Path(bench.results_dir) if bench.results_dir else Path(__file__).parent / "results"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"journeys-{bench.run_label(profile, STAMP)}.json"
    if path.exists():
        raise AssertionError(f"{path} exists: results are never overwritten")
    path.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    with capsys.disabled():
        print(f"\nmutation journeys [{profile.name}] {report['summary']} -> {path}")
    assert all(journey.passed for journey in journeys), report
