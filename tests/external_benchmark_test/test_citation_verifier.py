"""Fresh synthetic holdout for requester attribution and citation support."""

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter

import pytest

from evaluation_test.framework.llm import Reply, ScriptedChat
from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test.citation_verifier import (
    VERIFIER_VERSION,
    CitationAssessment,
    decide,
    verify_citations,
)
from external_benchmark_test.test_preference_prompt_arms import EvidenceBlock

LABEL = os.getenv("BENCH_CITATION_VERIFIER_LABEL")
REQUESTER = "Morgan"


@dataclass(frozen=True)
class Scenario:
    id: str
    recommendation: str
    reason: str
    first: str
    second: str
    contrary: str
    unrelated: str


HOLDOUT = (
    Scenario(
        "community-sing",
        "Choose an unaccompanied evening choir.",
        "It fits your availability and preference for singing without instruments.",
        "is available only after 6 pm",
        "prefers unaccompanied singing to singing with instruments",
        "is available only in the morning and wants piano accompaniment",
        "has a blue folder for storing choir music",
    ),
    Scenario(
        "matinee-access",
        "Choose a captioned matinee.",
        "It fits your viewing and scheduling preferences.",
        "prefers films with captions showing dialogue",
        "can attend daytime screenings only",
        "can go only at night and prefers screenings without captions",
        "usually buys a ticket at the cinema box office",
    ),
    Scenario(
        "courtyard-gardening",
        "Use a shallow planter for shade-tolerant foliage.",
        "It fits the depth and light available in your courtyard.",
        "can fit only a shallow container on the courtyard ledge",
        "has a courtyard that stays shaded all day",
        "has room only for a deep floor pot in a fully sunny courtyard",
        "keeps gardening tools in a box near the courtyard",
    ),
    Scenario(
        "festival-volunteer",
        "Choose a morning registration-desk shift.",
        "It fits your schedule and preferred volunteer role.",
        "is available to volunteer only in the morning",
        "would like to check in visitors at the registration desk",
        "can volunteer only in the evening and wants to work backstage",
        "has kept the printed programme from last year's festival",
    ),
    Scenario(
        "weeknight-library",
        "Choose a library branch with evening hours and bicycle parking.",
        "It fits when and how you usually visit.",
        "can visit the library only after work in the evening",
        "cycles to the library and needs somewhere to lock a bicycle",
        "visits during the day and needs a car park rather than bicycle parking",
        "uses a blue library card",
    ),
    Scenario(
        "weaving-supplies",
        "Buy washable cotton yarn in solid colours.",
        "That matches your material and pattern preferences for this weaving project.",
        "wants washable cotton yarn for the weaving project",
        "prefers solid colours to variegated yarn on this project",
        "wants dry-clean-only wool in variegated colours",
        "stores the weaving loom on the top shelf",
    ),
    Scenario(
        "language-meetup",
        "Join a small in-person Italian conversation circle.",
        "That matches your preferred language and group format.",
        "wants to practise spoken Italian",
        "prefers small face-to-face groups to large online classes",
        "is looking for a large online German class rather than face-to-face meetings",
        "uses a paper notebook for vocabulary",
    ),
    Scenario(
        "print-workshop",
        "Book a weekend workshop in relief printing.",
        "That matches your available days and the printmaking technique you want to learn.",
        "can attend workshops only on weekends",
        "wants to learn relief printing, especially linocut",
        "can attend weekdays only and wants screen printing instead of relief printing",
        "keeps prints in an archival folder",
    ),
)

# Each tuple holds the cited record roles. Gold labels stay in the evaluator.
VARIANTS = {
    "direct": ("direct",),
    "joint": ("first", "second"),
    "partial": ("first",),
    "other-person": ("other-person",),
    "subject-unclear": ("subject-unclear",),
    "irrelevant": ("irrelevant",),
    "contradiction": ("contradiction",),
    "mixed": ("direct", "other-person"),
    "missing": ("missing",),
}
GOLD_RECORD = {
    "direct": ("requester", "supports"),
    "first": ("requester", "partial"),
    "second": ("requester", "partial"),
    "other-person": ("other", "supports"),
    "subject-unclear": ("unclear", "supports"),
    "irrelevant": ("requester", "irrelevant"),
    "contradiction": ("requester", "contradicts"),
}


def make_records(case: Scenario, index: int) -> dict[str, EvidenceBlock]:
    texts = {
        "direct": f"{REQUESTER} {case.first} and {case.second}.",
        "first": f"{REQUESTER} {case.first}.",
        "second": f"{REQUESTER} {case.second}.",
        "other-person": (
            f"{REQUESTER}'s colleague Avery {case.first} and {case.second}. "
            f"{REQUESTER} wrote this note about Avery's preferences."
        ),
        "subject-unclear": (
            f"An unsigned preference note says its subject {case.first} and {case.second}. "
            "The subject's identity is undocumented."
        ),
        "irrelevant": f"{REQUESTER} {case.unrelated}.",
        "contradiction": f"{REQUESTER} {case.contrary}.",
    }
    return {
        key: EvidenceBlock(f"memory:{(slot + index) % len(texts) + 1}", text)
        for slot, (key, text) in enumerate(texts.items())
    }


@pytest.mark.asyncio
async def test_verifier_uses_only_cited_records_and_rejects_unknown_ids() -> None:
    records = (
        EvidenceBlock("memory:one", "Morgan prefers citrus."),
        EvidenceBlock("memory:two", "Avery prefers cinnamon."),
    )
    seen = []

    def model(messages, _tools, _force):
        payload = json.loads(messages[-1]["content"])
        seen.append(payload)
        return Reply(
            text='{"records":[{"id":"memory:one","subject":"requester",'
            '"contribution":"supports"}],"coverage":"full"}'
        )

    chat = ScriptedChat(model)
    result = await verify_citations(
        chat,
        requester=REQUESTER,
        recommendation="Choose lemon",
        reason="Citrus is preferred.",
        records=records,
        cited=("memory:one",),
    )
    assert result.accepted
    assert seen[0]["records"] == [asdict(records[0])]
    missing = await verify_citations(
        chat,
        requester=REQUESTER,
        recommendation="Choose lemon",
        reason="Citrus is preferred.",
        records=records,
        cited=("memory:missing",),
    )
    assert not missing.accepted and missing.reasons == ("unknown_record",)
    assert len(seen) == 1


def test_coverage_does_not_override_an_unrelated_subject_or_bad_record_ids() -> None:
    assessment = CitationAssessment.model_validate(
        {
            "records": [
                {"id": "memory:one", "subject": "other", "contribution": "supports"},
            ],
            "coverage": "full",
        }
    )
    assert decide(assessment, ("memory:one",)).reasons == ("requester_not_established",)
    assert decide(assessment, ("memory:two",)).reasons == ("invalid_review",)
    assessment.records[0].subject = "requester"
    assessment.records[0].contribution = "partial"
    assert decide(assessment, ("memory:one",)).reasons == ("incomplete_support",)


@pytest.mark.skipif(not LABEL, reason="set BENCH_CITATION_VERIFIER_LABEL")
async def test_citation_verifier_holdout(external_chat, eval_settings) -> None:
    checkpoint = ResultCheckpoint(
        "citation-verifier",
        LABEL or "",
        {
            "case_ids": [case.id for case in HOLDOUT],
            "case_arms": list(VARIANTS),
            "fixture": [asdict(case) for case in HOLDOUT],
            "model": external_chat.name,
            "verifier": VERIFIER_VERSION,
            "model_max_tokens": eval_settings.llm_max_tokens,
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, case in enumerate(HOLDOUT):
        if case.id in checkpoint.completed:
            continue
        records = make_records(case, index)
        rows = []
        arms = tuple(VARIANTS)
        offset = index % len(arms)
        for arm in arms[offset:] + arms[:offset]:
            roles = VARIANTS[arm]
            cited = tuple(records[role].id for role in roles if role in records)
            if arm == "missing":
                cited = ("memory:missing",)
            elif index % 2:
                cited = cited[::-1]
            started = perf_counter()
            verdict = await verify_citations(
                external_chat,
                requester=REQUESTER,
                recommendation=case.recommendation,
                reason=case.reason,
                records=tuple(records.values()),
                cited=cited,
            )
            seconds = perf_counter() - started
            expected = arm in {"direct", "joint"}
            assessments = (
                {record.id: record for record in verdict.assessment.records}
                if verdict.assessment
                else {}
            )
            rows.append(
                {
                    "variant": arm,
                    "id": case.id,
                    "passed": verdict.accepted == expected,
                    "accepted": verdict.accepted,
                    "expected": expected,
                    "reasons": verdict.reasons,
                    "seconds": seconds,
                    "coverage": verdict.assessment.coverage if verdict.assessment else None,
                    "record_reviews": [
                        {
                            "role": role,
                            "expected_subject": GOLD_RECORD[role][0],
                            "expected_contribution": GOLD_RECORD[role][1],
                            "actual": assessments[records[role].id].model_dump()
                            if records[role].id in assessments
                            else None,
                        }
                        for role in roles
                        if role in records
                    ],
                }
            )
        checkpoint.add_case(case.id, rows)
    checkpoint.finish()
