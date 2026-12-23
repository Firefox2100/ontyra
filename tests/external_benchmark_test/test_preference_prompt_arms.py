"""Compare preference prompts over one captured recall pack per case."""

import json
import os
import re
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from time import perf_counter

import pytest

from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test.preference_score import (
    PROMPT_VERSION,
    SCORER_VERSION,
    Recommendation,
    parse_recommendation,
    preference_prompt,
    score_preference,
)
from external_benchmark_test.test_external_agents import SYSTEM
from external_benchmark_test.test_preference_validation import (
    Case,
    frozen_preference_inputs,  # noqa: F401 - fixture
    preference_validation_cases,  # noqa: F401 - fixture
)
from ontyra.calibration.models import MemorySpec, World
from ontyra.models.recall import RecallPack, RecallRequest
from ontyra.services.recall_pack import render_item

LABEL = os.getenv("BENCH_PREFERENCE_PROMPT_LABEL")
ARMS = ("current", "blocks", "citations")
ALTERNATIVE_VERSION = "preference-blocks-and-citations-v1"
BUDGET = 1200
CITATION = re.compile(r"\[(memory:[^\s\[\]]+)\]")


@dataclass(frozen=True)
class EvidenceBlock:
    id: str
    content: str


def capture(pack: RecallPack) -> tuple[EvidenceBlock, ...]:
    # This fixture contains only unsourced events in the context section.
    assert pack.items() == pack.context
    blocks = tuple(
        EvidenceBlock(str(item.memory), render_item(item, "rich")) for item in pack.context
    )
    expected = "Context:\n" + "\n".join(block.content for block in blocks) if blocks else ""
    assert pack.rendered == expected
    return blocks


def prompts(question: str, rendered: str, blocks: tuple[EvidenceBlock, ...]) -> dict[str, str]:
    structured = json.dumps([asdict(block) for block in blocks], ensure_ascii=False)
    base = preference_prompt(question, structured)
    return {
        "current": preference_prompt(question, rendered),
        "blocks": base,
        "citations": (
            base
            + '\nFor each memory-grounded recommendation, append supporting citations to "reason" '
            "as [memory:ID], copying the exact id from the evidence blocks. Use only those ids. "
            "General advice without a supporting memory may be given without a citation."
        ),
    }


def citation_report(
    answer: Recommendation, known: set[str], gold: set[str]
) -> dict[str, int | list[str]]:
    by_reason = [set(CITATION.findall(item.reason)) for item in answer.recommendations]
    cited = {citation for citations in by_reason for citation in citations}
    return {
        "recommendations": len(by_reason),
        "with_known_reference": sum(bool(citations & known) for citations in by_reason),
        "with_labelled_reference": sum(bool(citations & gold) for citations in by_reason),
        "unknown_references": sorted(cited - known),
    }


def without_citations(answer: Recommendation) -> Recommendation:
    return answer.model_copy(
        update={
            "recommendations": [
                item.model_copy(
                    update={
                        "action": CITATION.sub("", item.action).strip(),
                        "reason": CITATION.sub("", item.reason).strip(),
                    }
                )
                for item in answer.recommendations
            ],
            "notes": CITATION.sub("", answer.notes).strip(),
        }
    )


def test_preference_prompt_arms_replay_same_records_and_track_citations() -> None:
    evidence = (
        EvidenceBlock("memory:one", "- The relevant record (memory:one)"),
        EvidenceBlock("memory:two", "- Another record (memory:two)"),
    )
    variants = prompts(
        "What should I pick?", "Context:\n" + "\n".join(x.content for x in evidence), evidence
    )
    for arm in ("blocks", "citations"):
        block_text = variants[arm].split("Memory evidence:\n", 1)[1].split("\n\nQuestion:", 1)[0]
        assert json.loads(block_text) == [asdict(block) for block in evidence]
    parsed = parse_recommendation(
        '{"recommendations":[{"action":"Try it","reason":"It fits [memory:one] [memory:unknown]"}],'
        '"notes":"","abstain":false}'
    )
    assert parsed is not None
    assert citation_report(parsed, {"memory:one", "memory:two"}, {"memory:one"}) == {
        "recommendations": 1,
        "with_known_reference": 1,
        "with_labelled_reference": 1,
        "unknown_references": ["memory:unknown"],
    }
    assert without_citations(parsed).recommendations[0].reason == "It fits"


@pytest.mark.skipif(not LABEL, reason="set BENCH_PREFERENCE_PROMPT_LABEL")
async def test_preference_fixed_recall_prompt_arms(
    external_chat,
    eval_settings,
    world_app,
    profile,
    request: pytest.FixtureRequest,
) -> None:
    cases: list[Case] = request.getfixturevalue("preference_validation_cases")
    frozen: dict[str, str] = request.getfixturevalue("frozen_preference_inputs")
    checkpoint = ResultCheckpoint(
        "preference-prompt-compare",
        f"{LABEL}-{profile.name}",
        {
            "case_ids": [case.id for case in cases],
            "case_arms": list(ARMS),
            "model": external_chat.name,
            "prompt": PROMPT_VERSION,
            "alternatives": ALTERNATIVE_VERSION,
            "scorer": SCORER_VERSION,
            "frozen_sha256": frozen,
            "recall_budget_tokens": BUDGET,
            "answer_max_tokens": eval_settings.llm_max_tokens,
            "answer_temperature": eval_settings.llm_temperature,
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, case in enumerate(cases):
        if case.id in checkpoint.completed:
            continue
        witnesses = [
            ("preference", case.evidence),
            *[(f"other-{n}", cases[(index + n) % len(cases)].evidence) for n in (1, 3, 7)],
        ]
        world = World(
            id=case.id,
            description="Synthetic preference history and unrelated preference distractors",
            concepts=[],
            split="holdout",
            memories=[
                MemorySpec(
                    key=key, kind="event", text=text, fields={"occurred_at": "2026-01-01T00:00:00Z"}
                )
                for key, text in witnesses
            ],
        )
        app, caller, keys = await world_app(world)
        started = perf_counter()
        pack = await app.recall.recall(
            caller,
            RecallRequest(query=case.question, preview=True, profile="rich", budget_tokens=BUDGET),
        )
        recall_seconds = perf_counter() - started
        blocks = capture(pack)
        known = {block.id for block in blocks}
        gold = {block.id for block in blocks if keys[block.id] == "preference"}
        evidence_hash = sha256(
            json.dumps([asdict(block) for block in blocks], ensure_ascii=False).encode()
        ).hexdigest()
        variants = prompts(case.question, pack.rendered, blocks)
        rows = []
        offset = index % len(ARMS)
        for arm in ARMS[offset:] + ARMS[:offset]:
            started = perf_counter()
            reply = await external_chat.reply(
                [{"role": "system", "content": SYSTEM}, {"role": "user", "content": variants[arm]}]
            )
            seconds = perf_counter() - started
            parsed = parse_recommendation(reply.text)
            grade = score_preference(case.rubric, without_citations(parsed)) if parsed else None
            rows.append(
                {
                    "variant": arm,
                    "id": case.id,
                    "tags": ["synthetic-preference-holdout"],
                    "passed": grade.passed if grade else False,
                    "attribute_grade": asdict(grade) if grade else None,
                    "valid_structure": parsed is not None,
                    "answer": reply.text,
                    "evidence_hash": evidence_hash,
                    "retrieved": [keys[block.id] for block in blocks],
                    "gold_retrieved": bool(gold),
                    "citations": citation_report(parsed, known, gold) if parsed else None,
                    "recall_seconds": recall_seconds,
                    "answer_seconds": seconds,
                    "input_tokens": reply.input_tokens,
                    "output_tokens": reply.output_tokens,
                }
            )
        checkpoint.add_case(case.id, rows)
        await app.db.close()
    checkpoint.finish()
