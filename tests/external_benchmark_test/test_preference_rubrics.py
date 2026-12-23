"""Pair prose overlap and attribute scoring on identical recommendation answers."""

import json
import os
from dataclasses import asdict
from pathlib import Path
from time import perf_counter

import pytest
from pydantic import ValidationError

from evaluation_test.framework.llm import Reply
from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test import longmemeval
from external_benchmark_test.agent_score import answer_match
from external_benchmark_test.diagnostic import partition
from external_benchmark_test.preference_score import (
    PROMPT_VERSION,
    RUBRIC_PATH,
    SCORER_VERSION,
    PreferenceRubrics,
    Recommendation,
    Suggestion,
    parse_recommendation,
    preference_prompt,
    score_preference,
)
from external_benchmark_test.test_external_agents import SYSTEM

LABEL = os.getenv("BENCH_PREFERENCE_RUBRIC_LABEL")
ARMS = ("none", "oracle")


@pytest.fixture
def preference_replay():
    path = os.getenv("BENCH_PREFERENCE_REPLAY_PATH")
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else None


def test_preference_rubric_scores_recommendations_and_keeps_warnings_separate() -> None:
    rubric = PreferenceRubrics.load(RUBRIC_PATH).criteria["1c0ddc50"]
    grounded = Recommendation(
        recommendations=[
            Suggestion(
                action="Try The History of Rome as a podcast on your commute.",
                reason="It gives you something different from true crime.",
            )
        ],
        notes="Don't read a book while driving.",
        abstain=False,
    )
    assert score_preference(rubric, grounded).passed
    alternative = grounded.model_copy(
        update={
            "recommendations": [
                Suggestion(
                    action="Explore history podcasts beyond true crime and self-improvement.",
                    reason="They fit your commute.",
                )
            ]
        }
    )
    assert score_preference(rubric, alternative).passed
    mixed = grounded.model_copy(
        update={
            "recommendations": [
                Suggestion(
                    action="Listen to true crime instead of self-improvement.",
                    reason="It fits your commute.",
                )
            ]
        }
    )
    assert score_preference(rubric, mixed).violations == ("revert to the usual podcast genres",)
    wrong = grounded.model_copy(
        update={
            "recommendations": [
                Suggestion(action="Read a book about true crime.", reason="It is available.")
            ]
        }
    )
    grade = score_preference(rubric, wrong)
    assert not grade.passed
    assert len(grade.missing) == len(grade.violations) == 2


def test_preference_rubric_requires_explicit_abstention_or_actions() -> None:
    rubric = PreferenceRubrics.load(RUBRIC_PATH).criteria["8a2466db"]
    paused = Recommendation(recommendations=[], notes="I need your editor name.", abstain=True)
    assert not score_preference(rubric, paused).passed
    assert parse_recommendation("Try Adobe Premiere Pro.") is None
    with pytest.raises(ValidationError):
        Recommendation(
            recommendations=[
                Suggestion(action="Try Adobe Premiere Pro.", reason="It is available.")
            ],
            notes="",
            abstain=True,
        )


@pytest.mark.skipif(not LABEL, reason="set BENCH_PREFERENCE_RUBRIC_LABEL")
async def test_preference_rubric_holdout(request, eval_settings, preference_replay) -> None:
    path = Path(os.environ["BENCH_LONGMEMEVAL_PATH"])
    _, reserved = partition(
        (
            item
            for item in longmemeval.load(path)
            if item.question_type == "single-session-preference"
        ),
        key=lambda item: item.question_id,
        stratum=lambda item: item.question_type,
    )
    rubrics = PreferenceRubrics.load(RUBRIC_PATH)
    assert {item.question_id for item in reserved} == set(rubrics.criteria)
    source = preference_replay
    external_chat = None if source else request.getfixturevalue("external_chat")
    if source:
        assert source["status"] == "complete" and source["prompt"] == PROMPT_VERSION
        recorded = {(row["id"], row["variant"]): row for row in source["rows"]}
        assert set(recorded) == {(item.question_id, arm) for item in reserved for arm in ARMS}
        model_name = source["model"]
    else:
        recorded = {}
        assert external_chat is not None
        model_name = external_chat.name
    checkpoint = ResultCheckpoint(
        "preference-rubrics",
        LABEL or "",
        {
            "case_arms": list(ARMS),
            "case_ids": [item.question_id for item in reserved],
            "model": model_name,
            "rubrics": rubrics.model_dump(mode="json"),
            "prompt": PROMPT_VERSION,
            "scorer": SCORER_VERSION,
            **({"replay_of": source["label"]} if source else {}),
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, item in enumerate(reserved):
        if item.question_id in checkpoint.completed:
            continue
        world, case = longmemeval.build(item)
        evidence = longmemeval.oracle_evidence(world, set(case.include))
        assert evidence
        rows = []
        order = ARMS if index % 2 == 0 else ARMS[::-1]
        for arm in order:
            if source:
                saved = recorded[(item.question_id, arm)]
                reply = Reply(
                    text=saved["answer"],
                    input_tokens=saved["input_tokens"],
                    output_tokens=saved["output_tokens"],
                )
                elapsed = saved["model_seconds"]
            else:
                assert external_chat is not None
                supplied = evidence if arm == "oracle" else ""
                prompt = preference_prompt(item.question, supplied)
                started = perf_counter()
                reply = await external_chat.reply(
                    [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
                )
                elapsed = perf_counter() - started
            parsed = parse_recommendation(reply.text)
            grade = score_preference(rubrics.criteria[item.question_id], parsed) if parsed else None
            rows.append(
                {
                    "variant": arm,
                    "id": item.question_id,
                    "tags": [item.question_type],
                    "passed": grade.passed if grade else False,
                    "attribute_grade": asdict(grade) if grade else None,
                    "legacy_passed": answer_match(
                        str(item.answer), parsed.readable() if parsed else reply.text
                    ),
                    "valid_structure": parsed is not None,
                    "answer": reply.text,
                    "labelled_evidence": "complete" if arm == "oracle" else "absent",
                    "model_seconds": elapsed,
                    "input_tokens": reply.input_tokens,
                    "output_tokens": reply.output_tokens,
                }
            )
        checkpoint.add_case(item.question_id, rows)
    checkpoint.finish()
