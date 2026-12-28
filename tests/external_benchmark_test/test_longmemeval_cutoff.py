"""Replay one native ranking with bounded alternatives to the candidate cutoff."""

import hashlib
import os
from copy import deepcopy
from dataclasses import replace
from functools import partial
from pathlib import Path
from time import perf_counter

import pytest

from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test.agent_evidence import SYSTEM
from external_benchmark_test.agent_score import abstained
from external_benchmark_test.longmemeval import build, load, longmemeval_pass
from ontyra.calibration.models import MemorySpec, World
from ontyra.models.recall import RecallRequest
from ontyra.services.recall import Candidate
from ontyra.services.recall_fusion import FusionRecallService, FusionResult
from ontyra.services.session_passages import session_source

LABEL = os.getenv("BENCH_CUTOFF_LABEL")
VALIDATE = os.getenv("BENCH_CUTOFF_VALIDATE") == "1"
ARMS = ("default", "wider", "distinct-session")
BUDGETS = (600, 1200)
EXTRA_MARGIN = 0.10
EXTRA_ITEMS = 2
QUOTAS = {
    "multi-session": 16,
    "knowledge-update": 6,
    "temporal-reasoning": 6,
    "single-session-user": 4,
}


VALIDATION_QUOTAS = {
    "multi-session": 12,
    "knowledge-update": 4,
    "temporal-reasoning": 4,
    "single-session-user": 4,
}


def with_session_sources(world: World, question_id: str) -> World:
    """Cite authored events while retaining their ordinary recall scope."""
    return world.model_copy(
        update={
            "memories": [
                memory.model_copy(
                    update={
                        "source": session_source(
                            f"{question_id}:{memory.key.split('-m', 1)[0]}"
                        ).uri,
                        "fields": {**memory.fields, "scope": "contextual"},
                    }
                )
                for memory in world.memories
            ]
        }
    )


async def test_cited_validation_event_is_visible(world_app) -> None:
    world = World(
        id="cutoff-scope-check",
        description="A cited event that remains in contextual recall",
        concepts=[],
        memories=[
            MemorySpec(
                key="s000-m000",
                kind="event",
                text="The violet telescope uses a tripod.",
                fields={"occurred_at": "2026-01-01T09:00:00Z"},
            )
        ],
    )
    seeded = with_session_sources(world, world.id)
    app, caller, keys = await world_app(seeded)
    pack = await app.recall.recall(
        caller, RecallRequest(query="What tripod does the violet telescope use?", preview=True)
    )
    delivered = {keys[str(item.memory)]: item for item in pack.items()}
    assert delivered["s000-m000"].sources[0].uri == seeded.memories[0].source


def session_of(candidate: Candidate, keys: dict[str, str]) -> str | None:
    if VALIDATE:
        revision = candidate.revision
        if revision is None:
            return None
        sources = {source.uri for source in revision.sources if source.uri.startswith("session:")}
        return next(iter(sources)) if len(sources) == 1 else None
    if candidate.doc and (key := keys.get(str(candidate.doc.memory))):
        return key.split("-m", 1)[0]
    return None


def cutoff_variant(
    result: FusionResult,
    keys: dict[str, str],
    *,
    margin: float,
    distinct_session: bool,
) -> FusionResult:
    if not result.ranked or result.abstained:
        return result
    kept = {candidate.rev for candidate in result.ranked}
    sessions = {session for candidate in result.ranked if (session := session_of(candidate, keys))}
    floor = max(result.scores[candidate.rev].final for candidate in result.ranked) - margin
    extra = []
    for candidate in result.order:
        if candidate.rev in kept or not candidate.doc:
            continue
        score = result.scores[candidate.rev].final
        key = keys.get(str(candidate.doc.memory))
        if not key or score <= 0 or score < floor - EXTRA_MARGIN:
            continue
        session = session_of(candidate, keys)
        if distinct_session and (session is None or session in sessions):
            continue
        extra.append(candidate)
        if session is not None:
            sessions.add(session)
        if len(extra) == EXTRA_ITEMS:
            break
    restored = {str(candidate.rev) for candidate in extra}
    return replace(
        result,
        ranked=[*result.ranked, *extra],
        dropped=[row for row in result.dropped if row.get("rev") not in restored],
    )


@pytest.fixture
def cutoff_source():
    path = Path(os.environ["BENCH_LONGMEMEVAL_PATH"])
    return load(path), hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.skipif(not LABEL, reason="set BENCH_CUTOFF_LABEL")
async def test_longmemeval_cutoff_replay(
    world_app, profile, bench, external_chat, eval_settings, monkeypatch, cutoff_source
) -> None:
    items, dataset_sha = cutoff_source
    protocol = "cutoff-native-contextual-validation-v2" if VALIDATE else "cutoff-paired-screen-v1"
    arms = ("default", "distinct-session") if VALIDATE else ARMS
    selected = []
    for kind, count in (VALIDATION_QUOTAS if VALIDATE else QUOTAS).items():
        group = sorted(
            (item for item in items if item.question_type == kind),
            key=lambda item: hashlib.sha256(
                f"cutoff-paired-screen-v1:{item.question_id}".encode()
            ).hexdigest(),
        )
        start = QUOTAS[kind] if VALIDATE else 0
        selected.extend(group[start : start + count])

    checkpoint = ResultCheckpoint(
        "longmemeval-cutoff-replay",
        LABEL or "",
        {
            "case_ids": [item.question_id for item in selected],
            "case_arms": [f"{arm}-{budget}" for budget in BUDGETS for arm in arms],
            "dataset_sha256": dataset_sha,
            "model": external_chat.name,
            "profile": profile.name,
            "max_tokens": eval_settings.llm_max_tokens,
            "extra_margin": EXTRA_MARGIN,
            "extra_items": EXTRA_ITEMS,
            "protocol": protocol,
            **({"batch_seed": True} if bench.batch_seed else {}),
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, item in enumerate(selected):
        if item.question_id in checkpoint.completed:
            continue
        world, case = build(item)
        if VALIDATE:
            assert len(item.haystack_sessions) >= 20
            world = with_session_sources(world, item.question_id)
        app, caller, keys = await world_app(world)
        if VALIDATE:
            visible_docs = await app.indexer.store.docs(
                caller.visible_owners(), reference=False, limit=1
            )
            assert visible_docs, "full-history fixture must seed recall-eligible cited events"
        recall = app.recall
        assert isinstance(recall, FusionRecallService)
        original_fuse = recall.fuse
        ranking: list[FusionResult] = []

        async def replay(
            *args, arm, fuse=original_fuse, cfg=recall.cfg, mapped=keys, saved=ranking, **kwargs
        ):
            if not saved:
                saved.append(await fuse(*args, **kwargs))
            result = deepcopy(saved[0])
            if arm == "default":
                return result
            margin = cfg.decision_margin if result.decided else cfg.fusion_margin
            return cutoff_variant(
                result, mapped, margin=margin, distinct_session=arm == "distinct-session"
            )

        answers = {}
        gold = set(case.include)
        rows = []
        for budget in BUDGETS:
            offset = index % len(arms)
            for arm in arms[offset:] + arms[:offset]:
                with monkeypatch.context() as patch:
                    patch.setattr(recall, "fuse", partial(replay, arm=arm))
                    pack = await recall.recall(
                        caller,
                        RecallRequest(query=item.question, budget_tokens=budget, preview=True),
                    )
                baseline = ranking[0]
                selected_keys = {keys[str(entry.memory)] for entry in pack.items()}
                retained = {keys[str(c.doc.memory)] for c in baseline.ranked if c.doc}
                replayed = (
                    baseline
                    if arm == "default"
                    else cutoff_variant(
                        baseline,
                        keys,
                        margin=recall.cfg.decision_margin
                        if baseline.decided
                        else recall.cfg.fusion_margin,
                        distinct_session=arm == "distinct-session",
                    )
                )
                admitted = {keys[str(c.doc.memory)] for c in replayed.ranked if c.doc}
                prompt = (
                    f"Memory evidence:\n{pack.rendered or '(none)'}\n\nQuestion: {item.question}"
                )
                reused = prompt in answers
                if not reused:
                    started = perf_counter()
                    reply = await external_chat.reply(
                        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
                    )
                    answers[prompt] = (reply, perf_counter() - started)
                reply, seconds = answers[prompt]
                rows.append(
                    {
                        "id": item.question_id,
                        "variant": f"{arm}-{budget}",
                        "tags": [item.question_type],
                        "passed": longmemeval_pass(item.question_id, str(item.answer), reply.text),
                        "abstained": abstained(reply.text),
                        "expected": str(item.answer),
                        "answer": reply.text,
                        "gold": sorted(gold),
                        "retained": sorted(admitted),
                        "added": sorted(admitted - retained),
                        "delivered": sorted(selected_keys),
                        "complete_delivery": bool(gold) and gold <= selected_keys,
                        "tokens": pack.tokens,
                        "input_tokens": reply.input_tokens,
                        "output_tokens": reply.output_tokens,
                        "answer_seconds": seconds,
                        "reused_answer": reused,
                    }
                )
        checkpoint.add_case(item.question_id, rows)
        await app.close()
    checkpoint.finish()
