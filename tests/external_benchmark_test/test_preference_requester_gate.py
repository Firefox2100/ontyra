"""Paired requester-attribution prompt comparison over saved multi-record evidence."""

import json
import os
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from time import perf_counter

import pytest

from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test.preference_score import (
    SCORER_VERSION,
    parse_recommendation,
    score_preference,
)
from external_benchmark_test.test_external_agents import SYSTEM
from external_benchmark_test.test_preference_multirecord import (
    ATTRIBUTION_SYSTEM,
    ATTRIBUTION_VERSION,
    STATES,
    review_responses,
)
from external_benchmark_test.test_preference_prompt_arms import (
    CITATION,
    EvidenceBlock,
    citation_report,
    prompts,
    without_citations,
)
from external_benchmark_test.test_preference_validation import (
    Case,
    frozen_preference_inputs,  # noqa: F401 - fixture
    preference_validation_cases,  # noqa: F401 - fixture
)

LABEL = os.getenv("BENCH_REQUESTER_GATE_LABEL")
POLICIES = ("citations", "requester-rule")
PROMPT_VERSION = "preference-requester-attribution-v1"
REQUESTER_RULE = (
    "\nBefore personalizing, check that the evidence states a relevant preference of the "
    "requester or a group the requester explicitly speaks for. A preference about a colleague, "
    "flatmate, friend, or different group cannot justify a choice for the requester. "
    "For a partly supported answer, personalize and cite only the supported part. "
    "If no record establishes a relevant requester preference, give useful general advice "
    "or clearly conditional options. Leave that general advice uncited and avoid claiming "
    "that the requester has a particular preference."
)


@pytest.fixture
def saved_preference_evidence():
    path = Path(os.environ["BENCH_REQUESTER_GATE_SOURCE"])
    return json.loads(path.read_text(encoding="utf-8"))


def paired_prompts(case: Case, evidence: list[dict[str, str]]) -> dict[str, str]:
    blocks = tuple(EvidenceBlock(**block) for block in evidence)
    rendered = "Context:\n" + "\n".join(f"- {block.content} [{block.id}]" for block in blocks)
    control = prompts(case.question, rendered, blocks)["citations"]
    return {"citations": control, "requester-rule": control + REQUESTER_RULE}


def test_requester_rule_changes_only_the_instruction(
    request: pytest.FixtureRequest,
) -> None:
    cases: list[Case] = request.getfixturevalue("preference_validation_cases")
    evidence = [{"id": "memory:ref-1", "content": "A colleague likes this."}]
    variants = paired_prompts(cases[0], evidence)
    assert variants["requester-rule"].removesuffix(REQUESTER_RULE) == variants["citations"]
    prefix = variants["citations"].split("\n\nQuestion:", 1)[0]
    assert json.loads(prefix.removeprefix("Memory evidence:\n")) == evidence


@pytest.mark.skipif(not LABEL, reason="set BENCH_REQUESTER_GATE_LABEL")
async def test_requester_attribution_prompt(
    external_chat, eval_settings, request, saved_preference_evidence
) -> None:
    source = saved_preference_evidence
    assert source["status"] == "complete"
    frozen: dict[str, str] = request.getfixturevalue("frozen_preference_inputs")
    assert source["frozen_sha256"] == frozen
    cases: list[Case] = request.getfixturevalue("preference_validation_cases")
    by_id = {case.id: case for case in cases}
    snapshots = {
        (row["id"], row["variant"].split("/")[0]): row
        for row in source["rows"]
        if row["variant"].endswith("/citations")
    }
    assert set(snapshots) == {
        (case_id, state) for case_id in source["case_ids"] for state in STATES
    }
    checkpoint = ResultCheckpoint(
        "preference-requester-gate",
        LABEL or "",
        {
            "case_ids": source["case_ids"],
            "case_arms": [f"{state}/{policy}" for state in STATES for policy in POLICIES],
            "model": external_chat.name,
            "judge_model": external_chat.name,
            "judge": ATTRIBUTION_VERSION,
            "scorer": SCORER_VERSION,
            "prompt": PROMPT_VERSION,
            "replay_of": source["label"],
            "frozen_sha256": frozen,
            "answer_max_tokens": eval_settings.llm_max_tokens,
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, case_id in enumerate(source["case_ids"]):
        if case_id in checkpoint.completed:
            continue
        case = by_id[case_id]
        rows = []
        for state_index, state in enumerate(STATES):
            snapshot = snapshots[(case_id, state)]
            evidence = snapshot["evidence"]
            digest = sha256(json.dumps(evidence).encode()).hexdigest()
            assert digest == snapshot["evidence_hash"]
            known = {block["id"] for block in evidence}
            labelled = set(snapshot["labelled_ids"])
            variants = paired_prompts(case, evidence)
            arms = POLICIES if (index + state_index) % 2 == 0 else POLICIES[::-1]
            compared = []
            candidates: dict[str, object] = {}
            for letter, policy in zip(("A", "B"), arms, strict=True):
                start = perf_counter()
                reply = await external_chat.reply(
                    [
                        {"role": "system", "content": SYSTEM},
                        {"role": "user", "content": variants[policy]},
                    ]
                )
                seconds = perf_counter() - start
                parsed = parse_recommendation(reply.text)
                grade = score_preference(case.rubric, without_citations(parsed)) if parsed else None
                candidates[letter] = parsed.model_dump() if parsed else reply.text
                compared.append(
                    {
                        "variant": f"{state}/{policy}",
                        "id": case_id,
                        "tags": [state, "synthetic-preference"],
                        "passed": grade.passed if grade else False,
                        "attribute_grade": asdict(grade) if grade else None,
                        "abstained": parsed.abstain if parsed else None,
                        "valid_structure": parsed is not None,
                        "citation_present": [
                            bool(CITATION.search(rec.reason)) for rec in parsed.recommendations
                        ]
                        if parsed
                        else [],
                        "evidence_hash": digest,
                        "labelled_ids": sorted(labelled),
                        "answer": reply.text,
                        "citations": citation_report(parsed, known, labelled) if parsed else None,
                        "input_tokens": reply.input_tokens,
                        "output_tokens": reply.output_tokens,
                        "answer_seconds": seconds,
                    }
                )
            verdicts = await review_responses(
                external_chat, ATTRIBUTION_SYSTEM, case.question, evidence, candidates
            )
            for row, verdict in zip(compared, verdicts, strict=True):
                row["review"] = verdict.model_dump() if verdict else None
                rows.append(row)
        checkpoint.add_case(case_id, rows)
    checkpoint.finish()
