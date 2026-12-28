"""Score-blind semantic review of all answers under the extended preference rubric."""

import hashlib
import json
import os
from collections import defaultdict
from pathlib import Path

import pytest
from pydantic import ValidationError

from evaluation_test.framework.results import ResultCheckpoint
from evaluation_test.framework.score import extract_json
from external_benchmark_test.longmemeval import load
from external_benchmark_test.preference_score import (
    PREFERENCE_EXTENSION,
    PreferenceRubrics,
    parse_recommendation,
)
from external_benchmark_test.test_preference_validation import JUDGE_SYSTEM, Vote

LABEL = os.getenv("BENCH_PREFERENCE_EXTENSION_REVIEW_LABEL")


@pytest.fixture
def preference_replay():
    dataset = Path(os.environ["BENCH_LONGMEMEVAL_PATH"])
    result = Path(os.environ["BENCH_PREFERENCE_EXTENSION_SOURCE"])
    source = result.read_bytes()
    return load(dataset), json.loads(source), hashlib.sha256(source).hexdigest()


@pytest.mark.skipif(not LABEL, reason="set BENCH_PREFERENCE_EXTENSION_REVIEW_LABEL")
async def test_review_extended_preferences(external_chat, eval_settings, preference_replay) -> None:
    items, source, source_sha = preference_replay
    assert source["status"] == "complete"
    extension = PreferenceRubrics.load(PREFERENCE_EXTENSION).criteria
    cases = {item.question_id: item for item in items if item.question_id in extension}
    assert cases.keys() == extension.keys()
    grouped = defaultdict(list)
    for row in source["rows"]:
        if row["id"] in cases:
            grouped[row["id"]].append(row)
    assert grouped.keys() == cases.keys()
    checkpoint = ResultCheckpoint(
        "longmemeval-preference-extension-review",
        LABEL or "",
        {
            "case_ids": list(cases),
            "case_arms": source["case_arms"],
            "source_sha256": source_sha,
            "judge_model": external_chat.name,
            "max_tokens": eval_settings.llm_max_tokens,
            "protocol": "extended-preference-score-blind-v1",
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, (ident, item) in enumerate(cases.items()):
        if ident in checkpoint.completed:
            continue
        rows = []
        answers = grouped[ident]
        assert {row["variant"] for row in answers} == set(source["case_arms"])
        offset = index % len(answers)
        for position, row in enumerate(answers[offset:] + answers[:offset]):
            parsed = parse_recommendation(row["answer"])
            response = parsed.readable() if parsed else row["answer"]
            fields = [
                ("question", item.question),
                ("reference", item.answer),
                ("response", response),
            ]
            if (index + position) % 2:
                fields.reverse()
            reply = await external_chat.reply(
                [
                    {"role": "system", "content": JUDGE_SYSTEM},
                    {"role": "user", "content": json.dumps(dict(fields))},
                ]
            )
            try:
                vote = Vote.model_validate(extract_json(reply.text))
            except ValidationError:
                vote = None
            rows.append(
                {
                    "id": ident,
                    "variant": row["variant"],
                    "passed": vote is not None and vote.verdict == "pass",
                    "judgment": vote.model_dump() if vote else None,
                    "rubric_passed": row["passed"],
                    "legacy_passed": row["legacy_passed"],
                    "input_tokens": reply.input_tokens,
                    "output_tokens": reply.output_tokens,
                }
            )
        checkpoint.add_case(ident, rows)
    checkpoint.finish()
