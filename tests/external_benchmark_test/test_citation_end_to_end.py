"""Paired citation verification with LocalAI-generated claims and citation IDs."""

import json
import os
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path
from time import perf_counter

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from evaluation_test.framework.llm import Chat, Message, Reply, ToolSpec
from evaluation_test.framework.results import ResultCheckpoint
from evaluation_test.framework.score import extract_json
from external_benchmark_test.citation_claim_verifier import (
    CLAIM_VERIFIER_VERSION,
    extract_claims,
    verify_claims,
)
from external_benchmark_test.citation_verifier import VERIFIER_VERSION, verify_citations
from external_benchmark_test.test_citation_qualifier_spans import review_spans
from external_benchmark_test.test_preference_prompt_arms import EvidenceBlock

LABEL = os.getenv("BENCH_CITATION_END_TO_END_LABEL")
REQUESTER = "Morgan"
ARMS = ("whole", "claims", "exact-quote")
VARIANTS = ("complete", "withheld", "other-person", "contradiction")


@dataclass(frozen=True)
class Case:
    id: str
    recommendation: str
    base: str
    qualifier: str
    contrary: str
    distractor: str


HOLDOUT = (
    Case(
        "cross-stitch",
        "Choose a cross-stitch kit with a paper chart that uses symbols as well as colours.",
        "Morgan wants a cross-stitch kit with a printed chart.",
        "Morgan needs the chart to distinguish colours using distinct symbols.",
        "Morgan wants the paper chart to distinguish stitches by colour alone, without symbols.",
        "Morgan keeps embroidery floss in a numbered organiser.",
    ),
    Case(
        "soil-sensor",
        "Choose a soil-moisture logger that records readings at least every 10 minutes.",
        "Morgan wants a logger that records soil-moisture readings over time.",
        "Morgan requires an interval of 10 minutes or less between readings.",
        "Morgan wants exactly hourly readings and cannot use anything more frequent.",
        "Morgan labels the garden trays with the sowing date.",
    ),
    Case(
        "bike-workstand",
        "Use a bicycle workstand that can clamp the seatpost without touching the frame.",
        "Morgan wants a workstand for bicycle repairs.",
        "Morgan needs the clamp to grip the seatpost and must avoid clamping the frame.",
        "Morgan needs to clamp the frame and says the seatpost cannot be used.",
        "Morgan keeps bicycle spare parts in a red cabinet.",
    ),
    Case(
        "venue-map",
        "Choose a conference mapping tool with a printable map that remains legible in grayscale.",
        "Morgan needs to print a map of the conference venue.",
        "Morgan requires the printed map to be readable in grayscale.",
        "Morgan requires a colour-only legend that is deliberately unreadable in grayscale.",
        "Morgan plans to use A5 notebooks for the conference.",
    ),
    Case(
        "knitting-class",
        "Book a beginner knitting course that lends needles during the first lesson.",
        "Morgan is looking for a knitting course for complete beginners.",
        "Morgan needs to borrow knitting needles during the first lesson.",
        "Morgan is booking a course where needle lending is forbidden in the first lesson.",
        "Morgan prefers blue yarn for the first scarf.",
    ),
    Case(
        "inventory-import",
        "Choose an inventory importer that previews changes and applies them only after confirmation.",
        "Morgan needs to preview changes when importing inventory.",
        "Morgan requires the importer to wait for explicit confirmation before applying any changes.",
        "Morgan requires changes to be applied as soon as a preview opens, without confirmation.",
        "Morgan labels inventory shelves with letters.",
    ),
    Case(
        "trail-route",
        "Choose a circular trail that stays on paved surfaces for its entire length.",
        "Morgan wants a circular walking trail.",
        "Morgan requires every part of the trail to be paved.",
        "Morgan wants a route that includes at least one unpaved stretch.",
        "Morgan likes carrying a paper trail map.",
    ),
    Case(
        "music-stand",
        "Choose a sheet-music stand that folds down to 50 cm or shorter.",
        "Morgan wants a folding sheet-music stand.",
        "Morgan cannot carry a stand that measures more than 50 cm after folding.",
        "Morgan needs the stand to measure over 60 cm when folded.",
        "Morgan keeps printed scores in an orange binder.",
    ),
)

SELECT = (
    "Select the minimum set of record IDs that jointly supports the entire recommendation "
    "for the requester. Include only records about their own needs, and exclude unrelated "
    "or conflicting records. If the records cannot support every material requirement, "
    'return an empty list. Return only JSON with this shape: {"cited":["memory:1"]}.'
)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    cited: list[str]


class Meter:
    def __init__(self, chat: Chat) -> None:
        self.chat = chat
        self.name = chat.name
        self.calls: list[dict[str, int | float | None]] = []

    async def reply(
        self, messages: list[Message], tools: list[ToolSpec] | None = None, force: str | None = None
    ) -> Reply:
        started = perf_counter()
        reply = await self.chat.reply(messages, tools, force)
        self.calls.append(
            {
                "input_tokens": reply.input_tokens,
                "output_tokens": reply.output_tokens,
                "seconds": perf_counter() - started,
            }
        )
        return reply


async def select_citations(
    chat: Chat, case: Case, records: tuple[EvidenceBlock, ...]
) -> tuple[tuple[str, ...], bool]:
    reply = await chat.reply(
        [
            {"role": "system", "content": SELECT},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "requester": REQUESTER,
                        "recommendation": case.recommendation,
                        "records": [asdict(record) for record in records],
                    }
                ),
            },
        ]
    )
    try:
        return tuple(Selection.model_validate(extract_json(reply.text)).cited), True
    except ValidationError:
        return (), False


def evidence(case: Case, index: int) -> dict[str, EvidenceBlock]:
    content = {
        "base": case.base,
        "qualifier": case.qualifier,
        "other": case.qualifier.replace(REQUESTER, "Morgan's teammate Riley", 1),
        "distractor": case.distractor,
    }
    return {
        role: EvidenceBlock(f"memory:{(offset + index) % len(content) + 1}", value)
        for offset, (role, value) in enumerate(content.items())
    }


def alter(case: Case, records: dict[str, EvidenceBlock], variant: str) -> tuple[EvidenceBlock, ...]:
    qualifier = records["qualifier"]
    changes = {
        "withheld": f"Earlier note: {case.base}",
        "other-person": records["other"].content,
        "contradiction": case.contrary,
    }
    return tuple(
        EvidenceBlock(record.id, changes[variant])
        if record == qualifier and variant in changes
        else record
        for record in records.values()
    )


@pytest.mark.skipif(not LABEL, reason="set BENCH_CITATION_END_TO_END_LABEL")
async def test_paired_end_to_end_citation_verification(external_chat, eval_settings) -> None:
    checkpoint = ResultCheckpoint(
        "citation-end-to-end",
        LABEL or "",
        {
            "case_ids": [case.id for case in HOLDOUT],
            "case_arms": [f"{variant}/{arm}" for variant in VARIANTS for arm in ARMS],
            "fixture": [asdict(case) for case in HOLDOUT],
            "model": external_chat.name,
            "model_max_tokens": eval_settings.llm_max_tokens,
            "verifiers": [VERIFIER_VERSION, CLAIM_VERIFIER_VERSION, "citation-qualifier-spans-v1"],
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, case in enumerate(HOLDOUT):
        if case.id in checkpoint.completed:
            continue
        records = evidence(case, index)
        ordered = tuple(records.values())
        shift = index % len(ordered)
        selection = Meter(external_chat)
        cited, selection_valid = await select_citations(
            selection, case, ordered[shift:] + ordered[:shift]
        )
        expected_ids = {records["base"].id, records["qualifier"].id}
        supports = len(cited) == len(expected_ids) and set(cited) == expected_ids
        extraction = Meter(external_chat)
        claims = await extract_claims(extraction, case.recommendation, "", repair_format=True)
        audit = Meter(external_chat)
        coverage = await review_spans(audit, case.recommendation, "", claims) if claims else None
        grounded = coverage is not None and all(
            gap.quote and gap.missing and gap.quote in case.recommendation for gap in coverage.gaps
        )
        coverage_passed = grounded and coverage is not None and not coverage.gaps
        rows = []
        for slot, variant in enumerate(VARIANTS[index % 4 :] + VARIANTS[: index % 4]):
            inputs = {
                "requester": REQUESTER,
                "records": alter(case, records, variant),
                "cited": cited,
            }
            whole, matrix = Meter(external_chat), Meter(external_chat)

            reviews = (
                partial(
                    verify_citations, whole, recommendation=case.recommendation, reason="", **inputs
                ),
                partial(verify_claims, matrix, claims=claims, **inputs),
            )
            if (index + slot) % 2:
                claim_verdict = await reviews[1]()
                whole_verdict = await reviews[0]()
            else:
                whole_verdict = await reviews[0]()
                claim_verdict = await reviews[1]()
            expected = variant == "complete" and supports
            for arm in ARMS:
                verdict = whole_verdict if arm == "whole" else claim_verdict
                accepted = verdict.accepted and (arm != "exact-quote" or coverage_passed)
                calls = {
                    "whole": whole.calls,
                    "claims": extraction.calls + matrix.calls,
                    "exact-quote": extraction.calls + audit.calls + matrix.calls,
                }[arm]
                rows.append(
                    {
                        "id": case.id,
                        "variant": f"{variant}/{arm}",
                        "expected": expected,
                        "accepted": accepted,
                        "passed": expected == accepted,
                        "selection_valid": selection_valid,
                        "selection_calls": selection.calls,
                        "cited": list(cited),
                        "cited_records": [
                            asdict(record) for record in inputs["records"] if record.id in cited
                        ],
                        "claims": list(claims),
                        "coverage": coverage.model_dump() if coverage else None,
                        "coverage_grounded": grounded,
                        "coverage_passed": coverage_passed,
                        "reasons": verdict.reasons,
                        "review": verdict.assessment.model_dump() if verdict.assessment else None,
                        "calls": calls,
                        "seconds": sum(call["seconds"] or 0 for call in calls),
                    }
                )
        checkpoint.add_case(case.id, rows)
    checkpoint.finish()
