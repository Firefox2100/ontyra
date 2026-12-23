"""Paired retrieval ablation over a fixed external diagnostic partition."""

import os
from pathlib import Path
from time import perf_counter

import pytest

from benchmark_test.conftest import Clock
from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test import longmemeval, memarena
from external_benchmark_test.diagnostic import partition
from ontyra.app import Application
from ontyra.config import DecisionSettings, RerankSettings
from ontyra.models.recall import RecallRequest
from ontyra.models.search import RecallTrace

LABEL = os.getenv("BENCH_DIAGNOSTIC_LABEL")
ARMS = ("fusion", "bge", "kev", "both")


@pytest.mark.skipif(not LABEL, reason="set BENCH_DIAGNOSTIC_LABEL")
async def test_paired_retrieval(world_app, profile, bench) -> None:
    assert profile.embedding().provider == "langchain"
    assert profile.rerank().provider == "http"
    assert profile.decision_settings().provider == "systemone"
    assert profile.recall_settings().engine == "fusion"
    root = Path(os.environ["BENCH_MEMARENA_DIR"])
    long, _ = partition(
        longmemeval.load(Path(os.environ["BENCH_LONGMEMEVAL_PATH"])),
        key=lambda item: item.question_id,
        stratum=lambda item: item.question_type,
    )
    permission, _ = partition(
        memarena.load_instances(root / "eval_instances/d4_permission.jsonl"),
        key=lambda item: item.instance_id,
        stratum=lambda item: "authorized" if item.ground_truth["authorized"] else "unauthorized",
    )
    ego_map = memarena.load_ego_map(root / "ego_session_map.json")
    sessions = memarena.load_sessions(
        root / "corpus_sessions.jsonl.gz",
        memarena.needed_sessions(permission, ego_map, distractors=40),
    )
    checkpoint = ResultCheckpoint(
        "retrieval-ablation",
        f"{LABEL}-{profile.name}",
        {"case_arms": list(ARMS), "partition": "ontyra-diagnostic-v1"},
        Path(bench.results_dir) if bench.results_dir else None,
    )
    for item in [*long, *permission]:
        case_id = item.question_id if isinstance(item, longmemeval.Item) else item.instance_id
        if case_id in checkpoint.completed:
            continue
        if isinstance(item, longmemeval.Item):
            world, case = longmemeval.build(item, split="tune")
        else:
            world, case = memarena.build(item, sessions, ego_map)
        app, caller, keys = await world_app(world)
        rows = []
        for arm in ARMS:
            settings = app.settings.model_copy(
                update={
                    "rerank": profile.rerank() if arm in {"bge", "both"} else RerankSettings(),
                    "decision": (
                        profile.decision_settings()
                        if arm in {"kev", "both"}
                        else DecisionSettings()
                    ),
                }
            )
            recall = Application.from_database(app.db, settings, now=Clock()).recall
            start = perf_counter()
            pack = await recall.recall(caller, RecallRequest(query=case.query, preview=True))
            elapsed = perf_counter() - start
            trace = await recall.store.get(pack.trace) if pack.trace else None
            scoring = trace.scoring if isinstance(trace, RecallTrace) else None
            candidates = [
                {**row, "key": keys.get(row.get("memory", ""))}
                for row in (scoring or {}).get("candidates", [])
            ]
            delivered = [keys[str(result.memory)] for result in pack.items()]
            gold, forbidden = set(case.include), set(case.exclude)
            rows.append(
                {
                    "id": case_id,
                    "variant": arm,
                    "tags": case.tags,
                    "passed": set(delivered) == gold,
                    "gold": sorted(gold),
                    "forbidden": sorted(forbidden),
                    "delivered": delivered,
                    "gold_hits": len(gold.intersection(delivered)),
                    "forbidden_hits": len(forbidden.intersection(delivered)),
                    "rerank_scored": sum(row.get("rerank") is not None for row in candidates),
                    "decision_scored": sum(row.get("decision") is not None for row in candidates),
                    "candidates": candidates,
                    "seconds": elapsed,
                }
            )
        checkpoint.add_case(case_id, rows)
    checkpoint.finish()
