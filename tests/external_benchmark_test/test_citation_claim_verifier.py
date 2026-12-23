"""Fresh paired comparison of whole-recommendation and claim-based citation checks."""

import json
import os
from dataclasses import asdict
from pathlib import Path
from time import perf_counter

import pytest

from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test.citation_claim_verifier import (
    CLAIM_VERIFIER_VERSION,
    ClaimAssessment,
    decide_claims,
    extract_claims,
    verify_claims,
)
from external_benchmark_test.citation_verifier import VERIFIER_VERSION, verify_citations
from external_benchmark_test.test_citation_verifier import (
    REQUESTER,
    VARIANTS,
    Scenario,
    make_records,
)

LABEL = os.getenv("BENCH_CITATION_CLAIM_LABEL")
ARMS = ("whole", "claims")
SETS = {**VARIANTS, "mixed-conflict": ("direct", "contradiction")}
FRESH = (
    Scenario(
        "market-stall",
        "Choose a covered stall for a Sunday market.",
        "You plan to sell on Sundays and need a sheltered place for paper goods.",
        "is available to sell only on Sundays",
        "needs a covered stall to protect paper goods",
        "can sell only on Saturdays and wants an open-air stall without a canopy",
        "uses handwritten labels on the merchandise",
    ),
    Scenario(
        "photo-walk",
        "Choose a small-group evening architecture walk.",
        "You prefer a small group and want to photograph buildings after sunset.",
        "prefers small groups rather than large tours",
        "wants to photograph architecture after sunset",
        "wants a large group and daytime wildlife photography instead of night architecture",
        "uses a neoprene camera strap",
    ),
    Scenario(
        "quilt-class",
        "Take a weekend class in hand quilting.",
        "Hand quilting is the technique you want and weekends are when you can attend.",
        "can attend classes only at weekends",
        "specifically wants to learn hand quilting rather than machine quilting",
        "can attend only on weekdays and wants machine quilting",
        "has already bought a storage box for fabric",
    ),
    Scenario(
        "desk-drawer",
        "Choose a lockable shallow drawer insert.",
        "The insert needs to fit the shallow recess and keep private papers locked away.",
        "has a shallow drawer recess",
        "wants private papers to be stored behind a lock",
        "needs a deep drawer insert and prefers an open tray without a lock",
        "bought a new desk blotter",
    ),
    Scenario(
        "language-book",
        "Choose a printed bilingual collection of short stories.",
        "It fits your preference for paper books and for reading both languages side by side.",
        "prefers paper books to digital editions",
        "wants short stories presented in both languages side by side",
        "prefers digital editions and wants a long monolingual novel",
        "uses a fabric bookmark",
    ),
    Scenario(
        "museum-volunteer",
        "Choose an afternoon object-cataloguing shift.",
        "You are free in the afternoon and prefer cataloguing to public duties.",
        "is available to volunteer only in the afternoon",
        "prefers cataloguing objects over speaking to visitors",
        "is available only in the morning and wants to lead public tours",
        "keeps the museum's annual report",
    ),
    Scenario(
        "bread-basket",
        "Choose a lidded stainless-steel bread tin.",
        "You prefer stainless steel and want a lid that keeps out crumbs.",
        "prefers a stainless-steel bread container over a plastic one",
        "wants a bread container with a lid",
        "wants a lidless plastic container instead of a metal tin",
        "slices bread on a wooden board",
    ),
    Scenario(
        "jotting-tablet",
        "Use an offline stylus app that exports plain text.",
        "You want handwritten notes to work offline and be exportable as plain text.",
        "needs to write with a stylus while offline",
        "requires plain-text export rather than images only",
        "wants cloud-only typed notes and requires image-only export",
        "has a blue tablet case",
    ),
)


def test_claim_matrix_requires_joint_coverage_and_requester_attribution() -> None:
    claims = {"c1": "first", "c2": "second"}
    matrix = ClaimAssessment.model_validate(
        {
            "records": [
                {
                    "id": "one",
                    "subject": "requester",
                    "matches": {"c1": "supports", "c2": "absent"},
                },
                {
                    "id": "two",
                    "subject": "requester",
                    "matches": {"c1": "absent", "c2": "supports"},
                },
            ],
        }
    )
    assert decide_claims(matrix, ("one", "two"), claims).accepted
    matrix.records[1].subject = "other"
    assert not decide_claims(matrix, ("one", "two"), claims).accepted
    matrix.records[1].subject = "requester"
    matrix.records[1].matches["c1"] = "contradicts"
    assert decide_claims(matrix, ("one", "two"), claims).reasons == ("unsupported_record",)
    del matrix.records[1].matches["c1"]
    assert decide_claims(matrix, ("one", "two"), claims).reasons == ("invalid_review",)


@pytest.fixture
def claim_format_replay():
    path = os.getenv("BENCH_CITATION_CLAIM_REPLAY")
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else None


@pytest.mark.skipif(not LABEL, reason="set BENCH_CITATION_CLAIM_LABEL")
async def test_paired_claim_verifier(external_chat, eval_settings, claim_format_replay) -> None:
    source = claim_format_replay
    saved = {}
    if source:
        assert source["status"] == "complete"
        assert source["fixture"] == [asdict(case) for case in FRESH]
        assert source["model"] == external_chat.name
        saved = {(row["id"], row["variant"]): row for row in source["rows"]}
        assert len(saved) == len(FRESH) * len(SETS) * len(ARMS)
    checkpoint = ResultCheckpoint(
        "citation-claim-pair",
        LABEL or "",
        {
            "case_ids": [case.id for case in FRESH],
            "case_arms": [f"{kind}/{arm}" for kind in SETS for arm in ARMS],
            "fixture": [asdict(case) for case in FRESH],
            "model": external_chat.name,
            "verifiers": [VERIFIER_VERSION, CLAIM_VERIFIER_VERSION],
            "model_max_tokens": eval_settings.llm_max_tokens,
            **({"format_replay_of": source["label"]} if source else {}),
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, case in enumerate(FRESH):
        if case.id in checkpoint.completed:
            continue
        previous = [row for (case_id, _), row in saved.items() if case_id == case.id]
        if previous and any(row["claims"] for row in previous):
            checkpoint.add_case(case.id, previous)
            continue
        started = perf_counter()
        claims = await extract_claims(
            external_chat, case.recommendation, case.reason, repair_format=bool(source)
        )
        extraction_seconds = perf_counter() - started
        records = make_records(case, index)
        corpus = tuple(records.values())
        rows = []
        types = tuple(SETS)
        offset = index % len(types)
        for slot, kind in enumerate(types[offset:] + types[:offset]):
            cited = (
                ("memory:missing",)
                if kind == "missing"
                else tuple(records[role].id for role in SETS[kind])
            )
            if index % 2:
                cited = cited[::-1]
            expected = kind in {"direct", "joint"}
            for arm in ARMS if (index + slot) % 2 == 0 else ARMS[::-1]:
                if source and arm == "whole":
                    rows.append(saved[(case.id, f"{kind}/{arm}")])
                    continue
                started = perf_counter()
                if arm == "claims":
                    verdict = await verify_claims(
                        external_chat,
                        requester=REQUESTER,
                        claims=claims,
                        records=corpus,
                        cited=cited,
                    )
                else:
                    verdict = await verify_citations(
                        external_chat,
                        requester=REQUESTER,
                        recommendation=case.recommendation,
                        reason=case.reason,
                        records=corpus,
                        cited=cited,
                    )
                rows.append(
                    {
                        "variant": f"{kind}/{arm}",
                        "id": case.id,
                        "passed": verdict.accepted == expected,
                        "accepted": verdict.accepted,
                        "expected": expected,
                        "reasons": verdict.reasons,
                        "review": verdict.assessment.model_dump() if verdict.assessment else None,
                        "cited": list(cited),
                        "claims": list(claims) if arm == "claims" else None,
                        "extraction_seconds": extraction_seconds if arm == "claims" else None,
                        "seconds": perf_counter() - started,
                    }
                )
        checkpoint.add_case(case.id, rows)
    checkpoint.finish()
