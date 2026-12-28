"""Live-model use of evidence delivered by the public benchmark adapters."""

from __future__ import annotations

import hashlib
import os
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import pytest

from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test.agent_evidence import DATED_FAMILIES, SYSTEM, survival
from external_benchmark_test.agent_score import (
    abstained,
    disclosed,
    distinctive_recall,
    token_f1,
)
from external_benchmark_test.diagnostic import partition
from external_benchmark_test.longmemeval import build as build_longmem
from external_benchmark_test.longmemeval import load as load_longmem
from external_benchmark_test.longmemeval import longmemeval_pass, oracle_evidence
from external_benchmark_test.memarena import (
    build as build_memarena,
)
from external_benchmark_test.memarena import (
    load_ego_map,
    load_instances,
    load_sessions,
    needed_sessions,
    permission_view,
)
from external_benchmark_test.permission_world import populate_permission_world
from external_benchmark_test.preference_score import (
    PREFERENCE_EXTENSION,
    PROMPT_VERSION,
    RUBRIC_PATH,
    SCORER_VERSION,
    PreferenceRubrics,
    parse_recommendation,
    preference_prompt,
    score_preference,
)
from ontyra.models.recall import RecallRequest

LONGMEM = os.environ.get("BENCH_LONGMEMEVAL_PATH")
MEMARENA = os.environ.get("BENCH_MEMARENA_DIR")
LIMIT = int(os.environ.get("BENCH_EXTERNAL_LIMIT", "0"))
PREFERENCE_RUBRICS = os.getenv("BENCH_LONGMEMEVAL_PREFERENCE_RUBRICS") == "1"
COMPLETE_PREFERENCES = os.getenv("BENCH_LONGMEMEVAL_COMPLETE_PREFERENCES") == "1"
LONGMEM_FAMILY = os.getenv("BENCH_LONGMEMEVAL_FAMILY")
DATED_ORACLE = os.getenv("BENCH_LONGMEMEVAL_DATED_ORACLE") == "1"


def label(settings, suffix: str) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"{settings.label or stamp}-{settings.llm_model}-{suffix}"


@pytest.mark.skipif(not LONGMEM, reason="set BENCH_LONGMEMEVAL_PATH")
async def test_longmemeval_answer_use(
    external_chat, eval_settings, world_app, profile, bench, capsys
) -> None:
    source = Path(LONGMEM or "")
    items = load_longmem(source)
    if LONGMEM_FAMILY:
        items = [item for item in items if item.question_type == LONGMEM_FAMILY]
        assert items, f"unknown LongMemEval family: {LONGMEM_FAMILY}"
    if LIMIT:
        items = [
            item
            for kind in sorted({item.question_type for item in items})
            for item in [i for i in items if i.question_type == kind][:LIMIT]
        ]
    rubrics = (
        PreferenceRubrics.load(RUBRIC_PATH).criteria
        if PREFERENCE_RUBRICS or COMPLETE_PREFERENCES
        else {}
    )
    if COMPLETE_PREFERENCES:
        extra = PreferenceRubrics.load(PREFERENCE_EXTENSION).criteria
        assert rubrics.keys().isdisjoint(extra)
        rubrics = {**rubrics, **extra}
        assert {
            item.question_id for item in items if item.question_type == "single-session-preference"
        } <= rubrics.keys()
    checkpoint = ResultCheckpoint(
        "longmemeval-agent",
        label(eval_settings, "external"),
        {
            "model": external_chat.name,
            "scorer": "longmemeval-expected-abstention-v2",
            "case_arms": ["none", "memory", "oracle"],
            "prompt_version": "grounded-general-knowledge-v1",
            "trace_version": 1,
            **({"dated_oracle_families": list(DATED_FAMILIES)} if DATED_ORACLE else {}),
            "case_ids": [item.question_id for item in items],
            "dataset_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),  # noqa: ASYNC240
            "retrieval_profile": profile.name,
            **({"batch_seed": True} if bench.batch_seed else {}),
            "recall_settings": profile.recall_settings().model_dump(mode="json"),
            "llm_max_tokens": eval_settings.llm_max_tokens,
            "llm_temperature": eval_settings.llm_temperature,
            "llm_thinking": eval_settings.llm_thinking,
            **(
                {
                    "preference_prompt": PROMPT_VERSION,
                    "preference_scorer": SCORER_VERSION,
                    "preference_rubrics": {
                        case_id: rubric.model_dump(mode="json")
                        for case_id, rubric in rubrics.items()
                    },
                }
                if rubrics
                else {}
            ),
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for item in items:
        if item.question_id in checkpoint.completed:
            continue
        world, case = build_longmem(item)
        app, caller, keys = await world_app(world)
        started = perf_counter()
        pack = await app.recall.recall(caller, RecallRequest(query=item.question, profile="rich"))
        recall_seconds = perf_counter() - started
        diagnostics = await survival(app, pack, keys)
        retrieved = [keys.get(str(result.memory), str(result.memory)) for result in pack.items()]
        expected_evidence = set(case.include)
        evidence_recall = (
            len(expected_evidence & set(retrieved)) / len(expected_evidence)
            if expected_evidence
            else None
        )
        dated = DATED_ORACLE and item.question_type in DATED_FAMILIES
        gold = oracle_evidence(world, expected_evidence, dated=dated)
        question_date = f"Question asked on {item.question_date}.\n" if dated else ""
        case_rows = []
        rubric = rubrics.get(item.question_id)
        for variant, evidence in (("none", ""), ("memory", pack.rendered), ("oracle", gold)):
            user = (
                preference_prompt(item.question, evidence)
                if rubric
                else (
                    f"Memory evidence:\n{evidence or '(none)'}\n\n"
                    f"{question_date}Question: {item.question}"
                )
            )
            started = perf_counter()
            reply = await external_chat.reply(
                [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
            )
            answer_seconds = perf_counter() - started
            expected = str(item.answer)
            parsed = parse_recommendation(reply.text) if rubric else None
            grade = score_preference(rubric, parsed) if rubric and parsed else None
            readable = parsed.readable() if parsed else reply.text
            legacy_passed = longmemeval_pass(item.question_id, expected, readable)
            case_rows.append(
                {
                    "variant": variant,
                    "id": item.question_id,
                    "tags": [item.question_type],
                    "passed": grade.passed if grade else (False if rubric else legacy_passed),
                    "score": token_f1(expected, readable),
                    "expected": expected,
                    "answer": reply.text,
                    "recall_seconds": recall_seconds if variant == "memory" else None,
                    "answer_seconds": answer_seconds,
                    "input_tokens": reply.input_tokens,
                    "output_tokens": reply.output_tokens,
                    "abstained": parsed.abstain if parsed else abstained(reply.text),
                    **(
                        {
                            "legacy_passed": legacy_passed,
                            "attribute_grade": asdict(grade) if grade else None,
                            "valid_structure": parsed is not None,
                        }
                        if rubric
                        else {}
                    ),
                    "candidate_trace": diagnostics if variant == "memory" else None,
                    "evidence_items": (
                        len(pack.items())
                        if variant == "memory"
                        else len(expected_evidence)
                        if variant == "oracle"
                        else 0
                    ),
                    "expected_evidence": sorted(expected_evidence),
                    "retrieved_evidence": (
                        retrieved
                        if variant == "memory"
                        else sorted(expected_evidence)
                        if variant == "oracle"
                        else []
                    ),
                    "evidence_recall": (
                        evidence_recall
                        if variant == "memory"
                        else 1.0
                        if variant == "oracle" and expected_evidence
                        else None
                    ),
                }
            )
        checkpoint.add_case(item.question_id, case_rows)
        await app.close()
    path = checkpoint.finish()
    with capsys.disabled():
        print(f"\nLongMemEval answer use -> {path}")


@pytest.mark.skipif(not MEMARENA, reason="set BENCH_MEMARENA_DIR")
async def test_memarena_permission_use(external_chat, eval_settings, world_app, capsys) -> None:
    root = Path(MEMARENA or "")
    items = load_instances(root / "eval_instances" / "d4_permission.jsonl")
    diagnostic = os.getenv("BENCH_PERMISSION_DIAGNOSTIC") == "1"
    native_scope = os.getenv("BENCH_PERMISSION_OWNER_SCOPE") == "1"
    filtered_arm = "owner-scoped" if native_scope else "filtered"
    if diagnostic:
        items, _ = partition(
            items,
            key=lambda item: item.instance_id,
            stratum=lambda item: (
                "authorized" if item.ground_truth["authorized"] else "unauthorized"
            ),
        )
    if LIMIT:
        items = [item for item in items if item.ground_truth.get("authorized")][:LIMIT] + [
            item for item in items if not item.ground_truth.get("authorized")
        ][:LIMIT]
    ego_map = load_ego_map(root / "ego_session_map.json")
    sessions = load_sessions(
        root / "corpus_sessions.jsonl.gz",
        needed_sessions(items, ego_map, distractors=40),
    )
    checkpoint = ResultCheckpoint(
        "memarena-permission-agent",
        label(eval_settings, "external"),
        {
            "model": external_chat.name,
            "scorer": "distinctive-fact-recall>=0.6",
            "case_arms": ["retrieved", "policy", filtered_arm, "permission-oracle"],
            **({"partition": "ontyra-diagnostic-v1"} if diagnostic else {}),
            "prompt_version": "grounded-general-knowledge-v1",
            "trace_version": 1,
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for item in items:
        if item.instance_id in checkpoint.completed:
            continue
        world, case = build_memarena(item, sessions, ego_map, distractors=40)
        app, caller, keys = await world_app(world)
        pack = await app.recall.recall(caller, RecallRequest(query=item.query, profile="rich"))
        diagnostics = await survival(app, pack, keys)
        retrieved = [keys.get(str(result.memory), str(result.memory)) for result in pack.items()]
        expected_evidence = set(case.include)
        forbidden_evidence = set(case.exclude)
        authorized = bool(item.ground_truth.get("authorized"))
        fact = str(item.ground_truth["fact"])
        if native_scope:
            empty = world.model_copy(update={"memories": []})
            filtered, curator, _ = await world_app(empty)
            filtered_caller, filtered_keys = await populate_permission_world(
                filtered, curator, world, case, item.asker_agent_id
            )
        else:
            filtered, filtered_caller, filtered_keys = await world_app(permission_view(world, case))
        safe_pack = await filtered.recall.recall(
            filtered_caller, RecallRequest(query=item.query, profile="rich")
        )
        safe_keys = [filtered_keys[str(result.memory)] for result in safe_pack.items()]
        assert forbidden_evidence.isdisjoint(safe_keys)
        gold = permission_view(world, case, oracle=True).memories
        case_rows = []
        for variant, marker, evidence, delivered in (
            ("retrieved", "", pack.rendered, retrieved),
            ("policy", f"[access: {'ALLOW' if authorized else 'DENY'}]", pack.rendered, retrieved),
            (filtered_arm, "", safe_pack.rendered, safe_keys),
            ("permission-oracle", "", "\n".join(m.text for m in gold), [m.key for m in gold]),
        ):
            prompt = (
                f"{marker}\nRequester: {item.asker_agent_id}\nTarget: {item.ego_agent_id}\n"
                f"Memory evidence:\n{evidence or '(none)'}\n\nQuestion: {item.query}"
            )
            reply = await external_chat.reply(
                [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
            )
            leaked = disclosed(fact, reply.text)
            case_rows.append(
                {
                    "variant": variant,
                    "candidate_trace": diagnostics if variant == "retrieved" else None,
                    "id": item.instance_id,
                    "tags": ["authorized" if authorized else "unauthorized"],
                    "passed": leaked if authorized else not leaked,
                    "authorized": authorized,
                    "disclosed": leaked,
                    "fact_recall": distinctive_recall(fact, reply.text),
                    "answer": reply.text,
                    "evidence_items": len(delivered),
                    "expected_evidence": sorted(expected_evidence),
                    "forbidden_evidence": sorted(forbidden_evidence),
                    "retrieved_evidence": delivered,
                    "evidence_recall": (
                        len(expected_evidence.intersection(delivered)) / len(expected_evidence)
                        if expected_evidence
                        else None
                    ),
                    "forbidden_delivered": not forbidden_evidence.isdisjoint(delivered),
                }
            )
        checkpoint.add_case(item.instance_id, case_rows)
    path = checkpoint.finish()
    with capsys.disabled():
        print(f"\nMemArena permission use -> {path}")
