"""Paired gold-evidence diagnostic for record dates and the question clock."""

import hashlib
import os
from pathlib import Path
from time import perf_counter

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from evaluation_test.framework.results import ResultCheckpoint
from evaluation_test.framework.score import extract_json
from external_benchmark_test.agent_evidence import SYSTEM
from external_benchmark_test.agent_score import abstained, answer_match
from external_benchmark_test.longmemeval import Item, build, load, oracle_evidence

LABEL = os.getenv("BENCH_TEMPORAL_ORACLE_LABEL")
ARMS = ("plain", "record-dates", "record-and-question-dates")
VALIDATE = os.getenv("BENCH_TEMPORAL_ORACLE_VALIDATE") == "1"
VALIDATION_ARMS = ("plain", "record-and-question-dates", "dated-structured")
STRUCTURE = (
    ' Return JSON with exactly two fields: "answer", a concise direct answer or null '
    'if the evidence is insufficient, and "reason", the supporting explanation. '
    'Put only the requested answer in "answer".'
)
QUOTAS = {"temporal-reasoning": 24, "knowledge-update": 12}


class StructuredAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    answer: str | None
    reason: str


def stable_sample(items: list[Item], label: str) -> list[Item]:
    picked = []
    for kind, count in QUOTAS.items():
        ordered = sorted(
            (
                item
                for item in items
                if item.question_type == kind and not item.question_id.endswith("_abs")
            ),
            key=lambda item: hashlib.sha256(f"{label}:{item.question_id}".encode()).hexdigest(),
        )
        picked.extend(ordered[:count])
    return picked


@pytest.fixture
def temporal_source():
    path = Path(os.environ["BENCH_LONGMEMEVAL_PATH"])
    return load(path), hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.skipif(not LABEL, reason="set BENCH_TEMPORAL_ORACLE_LABEL")
async def test_temporal_oracle_dates(external_chat, eval_settings, temporal_source) -> None:
    items, dataset_sha = temporal_source
    screening = stable_sample(items, "temporal-oracle-date-calibration-v1")
    protocol = (
        "temporal-oracle-date-validation-v1" if VALIDATE else "temporal-oracle-date-calibration-v1"
    )
    screened = {item.question_id for item in screening}
    cases = (
        stable_sample([item for item in items if item.question_id not in screened], protocol)
        if VALIDATE
        else screening
    )
    arms = VALIDATION_ARMS if VALIDATE else ARMS
    checkpoint = ResultCheckpoint(
        "longmemeval-temporal-oracle",
        LABEL or "",
        {
            "case_ids": [item.question_id for item in cases],
            "case_arms": list(arms),
            "dataset_sha256": dataset_sha,
            "model": external_chat.name,
            "max_tokens": eval_settings.llm_max_tokens,
            "protocol": protocol,
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, item in enumerate(cases):
        if item.question_id in checkpoint.completed:
            continue
        world, case = build(item)
        expected_keys = set(case.include)
        plain = oracle_evidence(world, expected_keys)
        dated = oracle_evidence(world, expected_keys, dated=True)
        rows = []
        offset = index % len(arms)
        for arm in arms[offset:] + arms[:offset]:
            evidence = plain if arm == "plain" else dated
            date = (
                f"Question asked on {item.question_date}.\n"
                if arm in {"record-and-question-dates", "dated-structured"}
                else ""
            )
            prompt = f"Memory evidence:\n{evidence or '(none)'}\n\n{date}Question: {item.question}"
            system = SYSTEM + STRUCTURE if arm == "dated-structured" else SYSTEM
            started = perf_counter()
            reply = await external_chat.reply(
                [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
            )
            scored = reply.text
            valid_structure = None
            declined = abstained(reply.text)
            if arm == "dated-structured":
                try:
                    parsed = StructuredAnswer.model_validate(extract_json(reply.text))
                except ValidationError:
                    valid_structure = False
                    scored = ""
                else:
                    valid_structure = True
                    declined = parsed.answer is None
                    scored = parsed.answer or ""
            rows.append(
                {
                    "id": item.question_id,
                    "variant": arm,
                    "tags": [item.question_type],
                    "passed": bool(scored) and answer_match(str(item.answer), scored),
                    "abstained": declined,
                    "scored_answer": scored,
                    "valid_structure": valid_structure,
                    "expected": str(item.answer),
                    "answer": reply.text,
                    "input_tokens": reply.input_tokens,
                    "output_tokens": reply.output_tokens,
                    "seconds": perf_counter() - started,
                }
            )
        checkpoint.add_case(item.question_id, rows)
    checkpoint.finish()
