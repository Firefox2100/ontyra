"""Compare packing policies across held-back conversations and distinct memory tasks."""

import os
from pathlib import Path

import pytest

from benchmark_test.conftest import Clock
from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test import longmemeval, memarena
from external_benchmark_test.diagnostic import partition
from external_benchmark_test.passage_packing import pack_passages
from ontyra.app import Application
from ontyra.models.recall import RecallRequest

LABEL = os.getenv("BENCH_DIVERSE_PACKING_LABEL")
BUDGETS = (600, 1200)
POLICIES = ("prefix", "skip-oversized")


@pytest.mark.skipif(not LABEL, reason="set BENCH_DIVERSE_PACKING_LABEL")
async def test_diverse_packing(world_app, profile, bench) -> None:
    _, held_back = partition(
        longmemeval.load(Path(os.environ["BENCH_LONGMEMEVAL_PATH"])),
        key=lambda item: item.question_id,
        stratum=lambda item: item.question_type,
    )
    questions = [
        item
        for kind in sorted({item.question_type for item in held_back})
        for item in [q for q in held_back if q.question_type == kind][:2]
    ]
    root = Path(os.environ["BENCH_MEMARENA_DIR"])
    instances = [
        item
        for dimension in ("d1_conflict", "d10_counterfactual")
        for item in memarena.load_instances(root / "eval_instances" / f"{dimension}.jsonl")[5:9]
    ]
    ego = memarena.load_ego_map(root / "ego_session_map.json")
    sessions = memarena.load_sessions(
        root / "corpus_sessions.jsonl.gz",
        memarena.needed_sessions(instances, ego, distractors=40),
    )
    cases = [(longmemeval.build(item), None) for item in questions] + [
        (memarena.build(item, sessions, ego), item.dimension) for item in instances
    ]
    checkpoint = ResultCheckpoint(
        "diverse-packing",
        f"{LABEL}-{profile.name}",
        {
            "budgets": list(BUDGETS),
            "policies": list(POLICIES),
            "case_ids": [case.id for (_, case), _ in cases],
        },
        Path(bench.results_dir) if bench.results_dir else None,
    )
    for (world, case), dimension in cases:
        if case.id in checkpoint.completed:
            continue
        if dimension:
            world, _, parents = memarena.passage_view(world, case)
        else:
            parents = {memory.key: memory.key for memory in world.memories}
        app, caller, keys = await world_app(world)
        settings = app.settings.model_copy(
            update={"recall": app.settings.recall.model_copy(update={"knowledge_budget_tokens": 0})}
        )
        recall = Application.from_database(app.db, settings, now=Clock()).recall
        ranked = await recall.recall(
            caller, RecallRequest(query=case.query, preview=True, budget_tokens=100_000)
        )
        assert not ranked.more, "Ranked candidate replay was truncated"
        sources = {memory_id: parents[key] for memory_id, key in keys.items()}
        gold = set(case.include)
        rows = []
        for budget in BUDGETS:
            for policy in POLICIES:
                pack = pack_passages(ranked.items(), sources, budget=budget, policy=policy)
                delivered = {sources[str(item.memory)] for item in pack.items()}
                hits = gold.intersection(delivered)
                rows.append(
                    {
                        "variant": f"{policy}-{budget}",
                        "id": case.id,
                        "tags": case.tags,
                        "passed": bool(gold) and hits == gold,
                        "gold": sorted(gold),
                        "hits": sorted(hits),
                        "ranked_gold": sorted(
                            gold.intersection(sources[str(item.memory)] for item in ranked.items())
                        ),
                        "delivered": sorted(delivered),
                        "pack_tokens": pack.tokens,
                    }
                )
        checkpoint.add_case(case.id, rows)
    checkpoint.finish()
