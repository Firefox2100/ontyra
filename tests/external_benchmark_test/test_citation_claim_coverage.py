"""Test claim coverage on recommendations with deliberately withheld qualifications."""

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from evaluation_test.framework.llm import Chat
from evaluation_test.framework.results import ResultCheckpoint
from evaluation_test.framework.score import extract_json
from external_benchmark_test.citation_claim_verifier import extract_claims, verify_claims
from external_benchmark_test.citation_verifier import verify_citations
from external_benchmark_test.test_preference_prompt_arms import EvidenceBlock

LABEL = os.getenv("BENCH_CITATION_COVERAGE_LABEL")
REQUESTER = "Morgan"
ARMS = ("whole", "claims", "claims-with-coverage")
GATE_PROMPT = (
    "Audit whether the extracted claims preserve every material requirement, preference, "
    "condition, exception, alternative, and scope restriction in the recommendation and reason. "
    "Consider details stated only in the recommendation. A claim can paraphrase the wording, "
    "but must preserve specific qualifications such as time limits, conditional applicability, "
    "and which part of the option a requirement applies to. Ignore generic rationale that "
    "does not personalize the recommendation. Flag qualifications lost or materially changed. "
    'Return only JSON, with one field: {"gaps":["description of each gap"]}. Use [] if complete.'
)


class CoverageReview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    gaps: list[str]


@dataclass(frozen=True)
class Case:
    id: str
    recommendation: str
    reason: str
    base: str
    qualifier: str


CASES = (
    Case(
        "caption-export",
        "Choose a browser editor that exports WebVTT subtitles without an account.",
        "You do your caption editing on a borrowed computer and need WebVTT output.",
        "Morgan wants to edit subtitles in a browser and export them as WebVTT.",
        "Morgan requires the editor and export to work without creating an account.",
    ),
    Case(
        "workbench",
        "Fit a folding workbench that projects no more than 12 cm when closed.",
        "A folding bench gives you the work surface you want in your narrow hallway.",
        "Morgan wants a folding workbench for a narrow hallway.",
        "Morgan measured a maximum allowable projection of 12 cm with the bench folded.",
    ),
    Case(
        "tool-library",
        "Borrow a tile cutter from a branch that accepts returns on a different day.",
        "You want to borrow a cutter rather than buy one for this project.",
        "Morgan wants to borrow a tile cutter from a tool library.",
        "Morgan cannot return the cutter the day it is borrowed and needs multi-day lending.",
    ),
    Case(
        "field-recording",
        "Use a recorder with a physical mute control that works while the screen is locked.",
        "You want to pause the recording by touch during interviews.",
        "Morgan wants a physical mute button for the field recorder.",
        "Morgan needs that mute button to work even while the screen is locked.",
    ),
    Case(
        "ceramics",
        "Choose a ceramics studio that allows outside clay for hand-building only.",
        "You want to use clay from home for hand-building.",
        "Morgan wants a ceramics studio that allows clay brought from home.",
        "Morgan expressly wants outside clay limited to hand-building, with studio clay for other work.",
    ),
    Case(
        "archive",
        "Keep the project archive on an external drive, with the index readable on Linux.",
        "You want the project files on removable storage.",
        "Morgan wants to archive the project on an external drive.",
        "Morgan requires the archive index to be readable on Linux.",
    ),
    Case(
        "piano-room",
        "Book a room with an upright piano, or a weighted digital piano if no upright is free.",
        "You need somewhere to practise away from home.",
        "Morgan prefers to book a practice room with an upright piano.",
        "Morgan accepts a weighted digital piano only when no upright is available.",
    ),
    Case(
        "survey",
        "Use a survey form that lets respondents skip names while requiring the date field.",
        "You need dates for organizing submissions and want names to be optional.",
        "Morgan wants the survey date field to be mandatory.",
        "Morgan wants survey respondents to be able to leave the name field blank.",
    ),
)


async def review_coverage(
    chat: Chat, recommendation: str, reason: str, claims: tuple[str, ...]
) -> CoverageReview | None:
    if not claims:
        return None
    reply = await chat.reply(
        [
            {"role": "system", "content": GATE_PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    {"recommendation": recommendation, "reason": reason, "claims": claims}
                ),
            },
        ]
    )
    try:
        return CoverageReview.model_validate(extract_json(reply.text))
    except ValidationError:
        return None


@pytest.mark.skipif(not LABEL, reason="set BENCH_CITATION_COVERAGE_LABEL")
async def test_paired_claim_coverage(external_chat, eval_settings) -> None:
    checkpoint = ResultCheckpoint(
        "citation-claim-coverage",
        LABEL or "",
        {
            "case_ids": [case.id for case in CASES],
            "case_arms": [
                f"{variant}/{arm}" for variant in ("complete", "withheld") for arm in ARMS
            ],
            "fixture": [asdict(case) for case in CASES],
            "model": external_chat.name,
            "model_max_tokens": eval_settings.llm_max_tokens,
            "coverage_version": "citation-claim-coverage-v1",
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, case in enumerate(CASES):
        if case.id in checkpoint.completed:
            continue
        started = perf_counter()
        claims = await extract_claims(
            external_chat, case.recommendation, case.reason, repair_format=True
        )
        extraction_seconds = perf_counter() - started
        started = perf_counter()
        coverage = await review_coverage(external_chat, case.recommendation, case.reason, claims)
        coverage_seconds = perf_counter() - started
        rows = []
        variants = ("complete", "withheld") if index % 2 == 0 else ("withheld", "complete")
        for variant in variants:
            expected = variant == "complete"
            content = f"{case.base} {case.qualifier}" if expected else case.base
            record = EvidenceBlock("memory:1", content)
            inputs = {"requester": REQUESTER, "records": (record,), "cited": (record.id,)}
            started = perf_counter()
            whole = await verify_citations(
                external_chat, recommendation=case.recommendation, reason=case.reason, **inputs
            )
            whole_seconds = perf_counter() - started
            started = perf_counter()
            matrix = await verify_claims(external_chat, claims=claims, **inputs)
            matrix_seconds = perf_counter() - started
            gate_passed = coverage is not None and not coverage.gaps
            for arm, accepted, seconds in (
                ("whole", whole.accepted, whole_seconds),
                ("claims", matrix.accepted, extraction_seconds + matrix_seconds),
                (
                    "claims-with-coverage",
                    matrix.accepted and gate_passed,
                    extraction_seconds + matrix_seconds + coverage_seconds,
                ),
            ):
                rows.append(
                    {
                        "id": case.id,
                        "variant": f"{variant}/{arm}",
                        "expected": expected,
                        "accepted": accepted,
                        "passed": expected == accepted,
                        "seconds": seconds,
                        "claims": list(claims),
                        "coverage": coverage.model_dump() if coverage else None,
                        "reasons": whole.reasons if arm == "whole" else matrix.reasons,
                    }
                )
        checkpoint.add_case(case.id, rows)
    checkpoint.finish()


SEEDED_LABEL = os.getenv("BENCH_CITATION_COVERAGE_SEEDED_LABEL")


@pytest.mark.skipif(not SEEDED_LABEL, reason="set BENCH_CITATION_COVERAGE_SEEDED_LABEL")
async def test_seeded_qualifier_omissions(external_chat, eval_settings) -> None:
    """Measure the audit directly with gold complete and truncated claim lists."""
    checkpoint = ResultCheckpoint(
        "citation-coverage-seeded",
        SEEDED_LABEL or "",
        {
            "case_ids": [case.id for case in CASES],
            "case_arms": ["complete", "omitted"],
            "fixture": [asdict(case) for case in CASES],
            "model": external_chat.name,
            "model_max_tokens": eval_settings.llm_max_tokens,
            "coverage_version": "citation-claim-coverage-v1",
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, case in enumerate(CASES):
        if case.id in checkpoint.completed:
            continue
        rows = []
        variants = (("complete", (case.base, case.qualifier)), ("omitted", (case.base,)))
        for variant, claims in variants if index % 2 == 0 else variants[::-1]:
            started = perf_counter()
            review = await review_coverage(external_chat, case.recommendation, case.reason, claims)
            accepted = review is not None and not review.gaps
            rows.append(
                {
                    "id": case.id,
                    "variant": variant,
                    "claims": list(claims),
                    "accepted": accepted,
                    "passed": review is not None and accepted == (variant == "complete"),
                    "review": review.model_dump() if review else None,
                    "seconds": perf_counter() - started,
                }
            )
        checkpoint.add_case(case.id, rows)
    checkpoint.finish()
