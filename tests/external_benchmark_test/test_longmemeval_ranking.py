"""Paired live ranking experiments on LongMemEval-S distractor histories."""

import hashlib
import os
from pathlib import Path
from time import perf_counter

import pytest

from benchmark_test.conftest import Clock
from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test.agent_evidence import DATED_FAMILIES, SYSTEM, survival
from external_benchmark_test.longmemeval import build, load, longmemeval_pass
from external_benchmark_test.test_longmemeval_cutoff import (
    QUOTAS,
    VALIDATION_QUOTAS,
    with_session_sources,
)
from ontyra.app import Application
from ontyra.models.recall import RecallRequest

LABEL = os.getenv("BENCH_RANKING_LABEL")
ARMS = {
    "default": {},
    "lexical": {"fusion_alpha": 0.4},
    "lighter-decision": {"decision_weight": 0.25},
    "combined": {"fusion_alpha": 0.4, "decision_weight": 0.25},
}
BUDGETS = (600, 1200)
PER_SPLIT = {
    "multi-session": 8,
    "temporal-reasoning": 8,
    "knowledge-update": 4,
    "single-session-user": 2,
    "single-session-assistant": 2,
}


@pytest.fixture
def ranking_cases():
    path = Path(os.environ["BENCH_LONGMEMEVAL_PATH"])
    items = load(path)
    selected = []
    for family, count in PER_SPLIT.items():
        group = [item for item in items if item.question_type == family]
        previous = sorted(
            group,
            key=lambda item: hashlib.sha256(
                f"cutoff-paired-screen-v1:{item.question_id}".encode()
            ).hexdigest(),
        )[: QUOTAS.get(family, 0) + VALIDATION_QUOTAS.get(family, 0)]
        excluded = {item.question_id for item in previous}
        fresh = sorted(
            (item for item in group if item.question_id not in excluded),
            key=lambda item: hashlib.sha256(
                f"ranking-factorial-v1:{item.question_id}".encode()
            ).hexdigest(),
        )
        assert len(fresh) >= 2 * count
        for idx, item in enumerate(fresh[: 2 * count]):
            assert len(item.haystack_sessions) >= 20, "use LongMemEval-S full histories"
            selected.append((item, "tune" if idx < count else "holdout"))
    limit = int(os.getenv("BENCH_RANKING_LIMIT", "0"))
    assert limit >= 0
    return selected[:limit] if limit else selected, hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.skipif(not LABEL, reason="set BENCH_RANKING_LABEL")
async def test_longmemeval_ranking(
    ranking_cases, world_app, profile, bench, external_chat, eval_settings
) -> None:
    cases, dataset_hash = ranking_cases
    assert profile.recall_settings().engine == "fusion"
    assert profile.rerank().provider == "http"
    assert profile.decision_settings().provider == "systemone"
    checkpoint = ResultCheckpoint(
        "longmemeval-ranking",
        LABEL or "",
        {
            "case_ids": [item.question_id for item, _ in cases],
            "case_arms": [f"{arm}-{budget}" for budget in BUDGETS for arm in ARMS],
            "dataset_sha256": dataset_hash,
            "profile": profile.name,
            "model": external_chat.name,
            "max_tokens": eval_settings.llm_max_tokens,
            "recall_settings": profile.recall_settings().model_dump(mode="json"),
            "knowledge_budget_tokens": 0,
            "overrides": ARMS,
            "batch_seed": bench.batch_seed,
            "embedding_policy": "utf8-mean-v1",
            "embedding_context": profile.embedding().max_context_tokens,
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    arms = list(ARMS)
    for index, (item, split) in enumerate(cases):
        if item.question_id in checkpoint.completed:
            continue
        print(f"Indexing {index + 1}/{len(cases)} {item.question_id}", flush=True)
        world, case = build(item, split=split)
        app, caller, keys = await world_app(with_session_sources(world, item.question_id))
        assert await app.indexer.store.docs(caller.visible_owners(), reference=False, limit=1)
        gold = set(case.include)
        question_date = (
            f"Question asked on {item.question_date}.\n"
            if item.question_type in DATED_FAMILIES
            else ""
        )
        rows = []
        answers = {}
        offset = index % len(arms)
        for arm in arms[offset:] + arms[:offset]:
            settings = app.settings.model_copy(
                update={
                    "recall": app.settings.recall.model_copy(
                        update={**ARMS[arm], "knowledge_budget_tokens": 0}
                    )
                }
            )
            trial = Application.from_database(app.db, settings, now=Clock())
            for budget in BUDGETS:
                started = perf_counter()
                pack = await trial.recall.recall(
                    caller,
                    RecallRequest(
                        query=item.question, budget_tokens=budget, profile="rich", preview=True
                    ),
                )
                recall_seconds = perf_counter() - started
                trace = await survival(trial, pack, keys)
                delivered = [keys[str(result.memory)] for result in pack.items()]
                prompt = (
                    f"Memory evidence:\n{pack.rendered or '(none)'}\n\n"
                    f"{question_date}Question: {item.question}"
                )
                reused = prompt in answers
                if not reused:
                    started = perf_counter()
                    reply = await external_chat.reply(
                        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
                    )
                    answers[prompt] = (reply, perf_counter() - started)
                reply, answer_seconds = answers[prompt]
                rows.append(
                    {
                        "id": item.question_id,
                        "variant": f"{arm}-{budget}",
                        "tags": [item.question_type, split],
                        "passed": longmemeval_pass(item.question_id, str(item.answer), reply.text),
                        "expected": str(item.answer),
                        "answer": reply.text,
                        "gold": sorted(gold),
                        "delivered": delivered,
                        "complete_delivery": bool(gold) and gold.issubset(delivered),
                        "candidate_trace": trace,
                        "tokens": pack.tokens,
                        "recall_seconds": recall_seconds,
                        "answer_seconds": answer_seconds,
                        "input_tokens": reply.input_tokens,
                        "output_tokens": reply.output_tokens,
                        "reused_answer": reused,
                    }
                )
        checkpoint.add_case(item.question_id, rows)
    checkpoint.finish()
