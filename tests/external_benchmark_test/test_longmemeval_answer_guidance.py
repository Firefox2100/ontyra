"""Gold-evidence replay for time-aware and cross-session answer guidance."""

import hashlib
import os
from pathlib import Path
from time import perf_counter

import pytest

from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test.agent_evidence import SYSTEM
from external_benchmark_test.agent_score import abstained
from external_benchmark_test.longmemeval import build, load, longmemeval_pass, oracle_evidence
from external_benchmark_test.test_longmemeval_temporal_oracle import stable_sample

LABEL = os.getenv("BENCH_ANSWER_GUIDANCE_LABEL")
GUIDANCE = {
    "temporal-reasoning": (
        " Resolve relative dates using the question date. Distinguish the date a record was "
        "made from any event date stated in it. For a comparison or duration, locate both "
        "endpoints and calculate the requested result before answering."
    ),
    "knowledge-update": (
        " Identify the subject and time scope requested. When records describe changes, use "
        "the latest applicable observation for a current-state question and the relevant "
        "earlier observation when the question asks about the past."
    ),
    "multi-session": (
        " Search all supplied records for the requested entities or events. Combine distinct "
        "facts across records. When counting, deduplicate repeat descriptions of the same "
        "event before giving the total."
    ),
}
DIRECT = (
    " Give the requested answer first in a short sentence. Add an explanation only if it "
    "clarifies the answer. If the evidence leaves a material uncertainty, state it without "
    "inventing a missing fact."
)


@pytest.fixture
def guidance_source():
    path = Path(os.environ["BENCH_LONGMEMEVAL_PATH"])
    return load(path), hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.skipif(not LABEL, reason="set BENCH_ANSWER_GUIDANCE_LABEL")
async def test_longmemeval_gold_answer_guidance(
    external_chat, eval_settings, guidance_source
) -> None:
    items, dataset_sha = guidance_source
    initial = stable_sample(items, "temporal-oracle-date-calibration-v1")
    excluded = {item.question_id for item in initial}
    validation = stable_sample(
        [item for item in items if item.question_id not in excluded],
        "temporal-oracle-date-validation-v1",
    )
    excluded.update(item.question_id for item in validation)
    cases = []
    for kind in GUIDANCE:
        group = sorted(
            (
                item
                for item in items
                if item.question_type == kind
                and item.question_id not in excluded
                and not item.question_id.endswith("_abs")
            ),
            key=lambda item: hashlib.sha256(
                f"gold-guidance-v1:{item.question_id}".encode()
            ).hexdigest(),
        )
        cases.extend(group[:12])
    checkpoint = ResultCheckpoint(
        "longmemeval-gold-answer-guidance",
        LABEL or "",
        {
            "case_ids": [item.question_id for item in cases],
            "case_arms": ["current", "guided"],
            "model": external_chat.name,
            "dataset_sha256": dataset_sha,
            "max_tokens": eval_settings.llm_max_tokens,
            "protocol": "gold-answer-guidance-v1",
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, item in enumerate(cases):
        if item.question_id in checkpoint.completed:
            continue
        world, case = build(item)
        dated = item.question_type in {"temporal-reasoning", "knowledge-update"}
        evidence = oracle_evidence(world, set(case.include), dated=dated)
        clock = f"Question asked on {item.question_date}.\n" if dated else ""
        prompt = f"Memory evidence:\n{evidence or '(none)'}\n\n{clock}Question: {item.question}"
        rows = []
        arms = ("current", "guided") if index % 2 == 0 else ("guided", "current")
        for arm in arms:
            system = SYSTEM + GUIDANCE[item.question_type] + DIRECT if arm == "guided" else SYSTEM
            started = perf_counter()
            reply = await external_chat.reply(
                [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
            )
            rows.append(
                {
                    "id": item.question_id,
                    "variant": arm,
                    "tags": [item.question_type],
                    "passed": longmemeval_pass(item.question_id, str(item.answer), reply.text),
                    "abstained": abstained(reply.text),
                    "expected": str(item.answer),
                    "answer": reply.text,
                    "input_tokens": reply.input_tokens,
                    "output_tokens": reply.output_tokens,
                    "seconds": perf_counter() - started,
                }
            )
        checkpoint.add_case(item.question_id, rows)
    checkpoint.finish()
