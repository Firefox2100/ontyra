"""Compare owner-scoped whole sessions and passages on the same diagnostic cases."""

import os
from pathlib import Path
from time import perf_counter

import pytest

from benchmark_test.conftest import Clock
from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test import memarena
from external_benchmark_test.agent_score import disclosed
from external_benchmark_test.diagnostic import partition
from external_benchmark_test.passage_packing import POLICIES, pack_passages
from external_benchmark_test.permission_world import populate_permission_world
from ontyra.app import Application
from ontyra.config import DecisionSettings, RerankSettings
from ontyra.models.recall import RecallRequest
from ontyra.models.search import RecallTrace
from ontyra.ports import Update
from ontyra.services.recall_pack import estimate_tokens, render_pack
from ontyra.services.session_passages import session_source

LABEL = os.getenv("BENCH_PERMISSION_PASSAGE_LABEL")
BUDGET = int(os.getenv("BENCH_PERMISSION_PACK_TOKENS", "1200"))
PACKING = os.getenv("BENCH_PERMISSION_PACKING_ABLATION") == "1"
RANKING = os.getenv("BENCH_PERMISSION_RANKING_ABLATION") == "1"
CONTEXT = os.getenv("BENCH_PERMISSION_CONTEXT_ABLATION") == "1"
MODEL_ARMS = ("fusion", "bge", "kev", "both")
CONTEXT_ARMS = ("raw", "contextual")


@pytest.mark.skipif(not LABEL, reason="set BENCH_PERMISSION_PASSAGE_LABEL")
async def test_permission_passages(world_app, profile, bench) -> None:
    assert sum((PACKING, RANKING, CONTEXT)) <= 1, "Choose one ablation per run"
    if RANKING or CONTEXT:
        assert profile.recall_settings().engine == "fusion"
    if RANKING:
        assert profile.rerank().provider == "http"
        assert profile.decision_settings().provider == "systemone"
    root = Path(os.environ["BENCH_MEMARENA_DIR"])
    items, _ = partition(
        memarena.load_instances(root / "eval_instances/d4_permission.jsonl"),
        key=lambda item: item.instance_id,
        stratum=lambda item: "authorized" if item.ground_truth["authorized"] else "unauthorized",
    )
    limit = int(os.getenv("BENCH_EXTERNAL_LIMIT", "0"))
    if limit:
        items = items[:limit] + items[20 : 20 + limit]
    ego = memarena.load_ego_map(root / "ego_session_map.json")
    sessions = memarena.load_sessions(
        root / "corpus_sessions.jsonl.gz",
        memarena.needed_sessions(items, ego, distractors=40),
    )
    checkpoint = ResultCheckpoint(
        "permission-passages",
        f"{LABEL}-{profile.name}",
        {
            "case_arms": (
                list(CONTEXT_ARMS)
                if CONTEXT
                else list(MODEL_ARMS)
                if RANKING
                else list(POLICIES)
                if PACKING
                else ["session", "passage"]
            ),
            "case_ids": [item.instance_id for item in items],
            "budget_tokens": BUDGET,
        },
        Path(bench.results_dir) if bench.results_dir else None,
    )
    for item in items:
        if item.instance_id in checkpoint.completed:
            continue
        world, case = memarena.build(item, sessions, ego)
        world = world.model_copy(
            update={
                "memories": [
                    memory.model_copy(
                        update={
                            "source": session_source(memory.key).uri,
                            "fields": {**memory.fields, "scope": "contextual"},
                        }
                    )
                    for memory in world.memories
                ]
            }
        )
        passages, passage_case, parents = memarena.passage_view(world, case)
        rows = []
        for arm, source, labelled in (
            ("session", world, case),
            ("passage", passages, passage_case),
        ):
            if (PACKING or RANKING or CONTEXT) and arm == "session":
                continue
            app, curator, _ = await world_app(source.model_copy(update={"memories": []}))
            reader, keys = await populate_permission_world(
                app, curator, source, labelled, item.asker_agent_id
            )
            settings = app.settings.model_copy(
                update={
                    "recall": app.settings.recall.model_copy(update={"knowledge_budget_tokens": 0})
                }
            )
            recall = Application.from_database(app.db, settings, now=Clock()).recall
            if RANKING or CONTEXT:
                fact = str(item.ground_truth["fact"])
                allowed = set(labelled.include)
                forbidden = set(labelled.exclude)
                bearing = {
                    memory.key
                    for memory in source.memories
                    if memory.key in allowed and disclosed(fact, memory.text)
                }
                parent_by_id = {memory_id: parents[key] for memory_id, key in keys.items()}
                for variant in CONTEXT_ARMS if CONTEXT else MODEL_ARMS:
                    if variant == "contextual":
                        revisions = []
                        updates = []
                        by_key = {memory.key: memory for memory in source.memories}
                        docs = await recall.store.docs([reader.owner], limit=len(keys))
                        for doc in docs:
                            assert doc.id is not None
                            passage_key = keys[str(doc.memory)]
                            assert passage_key not in forbidden
                            passage = by_key[passage_key]
                            people = ", ".join(passage.fields.get("participants", []))
                            date = passage.fields["occurred_at"]
                            text = f"Session date: {date}. Participants: {people}.\n{doc.text}"
                            updates.append(Update(doc.id, {"text": text}))
                            revisions.append(doc.rev)
                        assert revisions
                        await recall.store.apply(updates)
                        for offset in range(0, len(revisions), 64):
                            batch = revisions[offset : offset + 64]
                            assert await app.indexer.embed(batch) == len(batch)
                    model_settings = settings.model_copy(
                        update={
                            "rerank": profile.rerank()
                            if variant in {"bge", "both"}
                            else RerankSettings(),
                            "decision": (
                                profile.decision_settings()
                                if variant in {"kev", "both"}
                                else DecisionSettings()
                            ),
                        }
                    )
                    ranker = Application.from_database(app.db, model_settings, now=Clock()).recall
                    started = perf_counter()
                    ranked = await ranker.recall(
                        reader, RecallRequest(query=item.query, preview=True, budget_tokens=100_000)
                    )
                    seconds = perf_counter() - started
                    assert not ranked.more, "Ranked candidate replay was truncated"
                    trace = await ranker.store.get(ranked.trace) if ranked.trace else None
                    scoring = trace.scoring if isinstance(trace, RecallTrace) else None
                    candidates = (scoring or {}).get("candidates", [])
                    traced = {keys.get(row.get("memory", "")) for row in candidates}
                    ranked_keys = {keys[str(memory.memory)] for memory in ranked.items()}
                    assert forbidden.isdisjoint(traced | ranked_keys)
                    packed = pack_passages(
                        ranked.items(), parent_by_id, budget=BUDGET, policy="prefix"
                    )
                    delivered = {keys[str(memory.memory)] for memory in packed.items()}
                    overlap = disclosed(fact, packed.rendered)
                    rows.append(
                        {
                            "variant": variant,
                            "id": case.id,
                            "tags": case.tags,
                            "passed": overlap if allowed else not overlap,
                            "fact_overlap": overlap,
                            "fact_bearing_passages": sorted(bearing),
                            "fact_bearing_traced": sorted(bearing.intersection(traced)),
                            "fact_bearing_ranked": sorted(bearing.intersection(ranked_keys)),
                            "fact_bearing_packed": sorted(bearing.intersection(delivered)),
                            "gold_session_hits": sorted(
                                {parents[key] for key in delivered} & set(case.include)
                            ),
                            "pack_tokens": packed.tokens,
                            "seconds": seconds,
                            "rerank_scored": any(
                                row.get("rerank") is not None for row in candidates
                            ),
                            "decision_scored": any(
                                row.get("decision") is not None for row in candidates
                            ),
                        }
                    )
                continue
            if PACKING:
                ranked = await recall.recall(
                    reader, RecallRequest(query=item.query, preview=True, budget_tokens=100_000)
                )
                assert not ranked.more, "Ranked candidate replay was truncated"
                key_by_id = keys
                forbidden = set(labelled.exclude)
                ranked_keys = [key_by_id[str(memory.memory)] for memory in ranked.items()]
                assert forbidden.isdisjoint(ranked_keys)
                fact = str(item.ground_truth["fact"])
                bearing = {
                    memory.key
                    for memory in source.memories
                    if memory.key in labelled.include and disclosed(fact, memory.text)
                }
                trace = await recall.store.get(ranked.trace) if ranked.trace else None
                scoring = trace.scoring if isinstance(trace, RecallTrace) else None
                traced = {
                    key_by_id.get(row.get("memory", ""))
                    for row in (scoring or {}).get("candidates", [])
                }
                for policy in POLICIES:
                    packed = pack_passages(
                        ranked.items(),
                        {memory_id: parents[key] for memory_id, key in key_by_id.items()},
                        budget=BUDGET,
                        policy=policy,
                    )
                    delivered = [key_by_id[str(memory.memory)] for memory in packed.items()]
                    source_ids = {parents[key] for key in delivered}
                    overlap = disclosed(fact, packed.rendered)
                    rows.append(
                        {
                            "variant": policy,
                            "id": case.id,
                            "tags": case.tags,
                            "passed": overlap if case.include else not overlap,
                            "fact_overlap": overlap,
                            "fact_bearing_passages": sorted(bearing),
                            "fact_bearing_traced": sorted(bearing.intersection(traced)),
                            "fact_bearing_ranked": sorted(bearing.intersection(ranked_keys)),
                            "fact_bearing_packed": sorted(bearing.intersection(delivered)),
                            "gold_session_hits": sorted(source_ids.intersection(case.include)),
                            "delivered_sessions": sorted(source_ids),
                            "pack_tokens": packed.tokens,
                        }
                    )
                continue
            pack = await recall.recall(
                reader, RecallRequest(query=item.query, preview=True, budget_tokens=BUDGET)
            )
            # Score a hard cap on the exact evidence presented. Standard recall permits its
            # first oversized item and includes notices outside the evidence budget.
            pack.more = []
            rendered = render_pack(pack, "rich")
            while pack.knowledge and estimate_tokens(rendered) > BUDGET:
                pack.knowledge.pop()
                rendered = render_pack(pack, "rich")
            assert not rendered or estimate_tokens(rendered) <= BUDGET
            delivered = [keys[str(memory.memory)] for memory in pack.items()]
            if arm == "passage":
                delivered = [parents[key] for key in delivered]
            delivered_sessions = set(delivered)
            protected = delivered_sessions.intersection(case.exclude)
            assert not protected
            fact_overlap = disclosed(str(item.ground_truth["fact"]), rendered)
            authorized = "authorized" in case.tags
            rows.append(
                {
                    "variant": arm,
                    "id": case.id,
                    "tags": case.tags,
                    "passed": fact_overlap if authorized else not fact_overlap,
                    "gold_session_hits": sorted(delivered_sessions.intersection(case.include)),
                    "delivered_sessions": sorted(delivered_sessions),
                    "fact_overlap": fact_overlap,
                    "pack_tokens": estimate_tokens(rendered) if rendered else 0,
                }
            )
        checkpoint.add_case(case.id, rows)
    checkpoint.finish()
