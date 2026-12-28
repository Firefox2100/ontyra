"""Compare citation coverage reviews on faithful paraphrases and qualifier omissions."""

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
from external_benchmark_test.test_citation_claim_coverage import review_coverage

LABEL = os.getenv("BENCH_CITATION_SPAN_LABEL")
PROMPT = (
    "Compare the recommendation and reason with the extracted claims. Flag missing or weakened "
    "material requirements only. A requirement is material if losing it changes what the "
    "requester would be advised to choose or do. Accept equivalent paraphrases, expressions "
    "of the same threshold, and conditions whose meaning is preserved across claims. "
    "Ignore restated context or motivation unless it introduces a further requirement. "
    "For each actual omission or weakening, copy the shortest exact phrase from the "
    "recommendation or reason that contains the missing qualification. Briefly describe what "
    "the claims omit. Return only JSON with shape "
    '{"gaps":[{"quote":"verbatim phrase","missing":"what is omitted"}]}. '
    'Return {"gaps":[]} if all requirements are represented.'
)


@dataclass(frozen=True)
class Example:
    id: str
    recommendation: str
    reason: str
    unqualified: str
    paraphrase: str
    qualifier: str


HOLDOUT = (
    Example(
        "makerspace",
        "Reserve a laser-cutter session with an instructor present for the first 15 minutes.",
        "You need help with the initial setup.",
        "The requester wants a laser-cutter slot with an instructor present.",
        "The requester wants the instructor there for the opening quarter-hour of a laser-cutter slot.",
        "first 15 minutes",
    ),
    Example(
        "irrigation",
        "Choose a balcony watering timer that keeps its schedule after a battery change.",
        "You want to run the same watering programme after replacing the batteries.",
        "The requester wants a timer that can schedule watering for a balcony.",
        "The requester wants a balcony watering timer whose programme survives swapping the batteries.",
        "keeps its schedule after a battery change",
    ),
    Example(
        "printing",
        "Use a label printer that prints barcodes in monochrome at a minimum of 300 dpi.",
        "Your label layout uses black and white.",
        "The requester wants a printer for black-and-white barcode labels.",
        "The requester wants a black-and-white barcode label printer rated for 300 dpi or higher.",
        "a minimum of 300 dpi",
    ),
    Example(
        "studio",
        "Hire the rehearsal room if it is soundproofed, even when the recording booth is unavailable.",
        "The recording booth is optional for practice.",
        "The requester wants a soundproof rehearsal room and a recording booth.",
        "The requester wants a soundproof room for rehearsal and can book it without a recording booth.",
        "even when the recording booth is unavailable",
    ),
    Example(
        "ferry",
        "Book a ferry that accepts bicycles without a separate bike reservation.",
        "You want to bring your bicycle and book only the passenger ticket.",
        "The requester wants a ferry that transports bicycles.",
        "The requester wants to take a bike on the ferry without making a separate booking for it.",
        "without a separate bike reservation",
    ),
    Example(
        "backup-drive",
        "Select an enclosure that runs from USB power when a single drive is installed.",
        "You will use the enclosure with one drive and have no mains outlet at the desk.",
        "The requester wants a USB-powered drive enclosure.",
        "The requester needs an enclosure that can draw its power from USB with one disk fitted.",
        "when a single drive is installed",
    ),
    Example(
        "field-notes",
        "Use a notes app that indexes attachments locally but searches note text on both devices.",
        "You want attachment indexing to stay on the device while retaining text search on both.",
        "The requester wants notes and attachments to be searchable on both devices.",
        "The requester wants attachment indexing to happen on-device and note-body search on both devices.",
        "indexes attachments locally",
    ),
    Example(
        "checkout",
        "Choose a checkout form that asks for a delivery phone number only for courier orders.",
        "Collection orders do not need a phone number.",
        "The requester wants checkout to collect a delivery phone number.",
        "The requester wants the form to request a number for couriers and skip it for collection.",
        "only for courier orders",
    ),
)


class Gap(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    quote: str
    missing: str


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    gaps: list[Gap]


async def review_spans(
    chat: Chat, recommendation: str, reason: str, claims: tuple[str, ...]
) -> Review | None:
    reply = await chat.reply(
        [
            {"role": "system", "content": PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "recommendation": recommendation,
                        "reason": reason,
                        "claims": claims,
                    }
                ),
            },
        ]
    )
    try:
        return Review.model_validate(extract_json(reply.text))
    except ValidationError:
        return None


@pytest.mark.skipif(not LABEL, reason="set BENCH_CITATION_SPAN_LABEL")
async def test_paired_qualifier_span_review(external_chat, eval_settings) -> None:
    arms = ("original", "span")
    checkpoint = ResultCheckpoint(
        "citation-qualifier-spans",
        LABEL or "",
        {
            "case_ids": [example.id for example in HOLDOUT],
            "case_arms": [f"{variant}/{arm}" for variant in ("paraphrase", "loss") for arm in arms],
            "fixture": [asdict(example) for example in HOLDOUT],
            "model": external_chat.name,
            "model_max_tokens": eval_settings.llm_max_tokens,
            "coverage_version": "citation-qualifier-spans-v1",
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, example in enumerate(HOLDOUT):
        if example.id in checkpoint.completed:
            continue
        rows = []
        variants = (("paraphrase", example.paraphrase), ("loss", example.unqualified))
        for slot, (variant, claim) in enumerate(variants if index % 2 == 0 else variants[::-1]):
            expected = variant == "paraphrase"
            for arm in arms if (index + slot) % 2 == 0 else arms[::-1]:
                started = perf_counter()
                if arm == "span":
                    review = await review_spans(
                        external_chat, example.recommendation, example.reason, (claim,)
                    )
                    grounded = review is not None and all(
                        gap.quote
                        and gap.missing
                        and (gap.quote in example.recommendation or gap.quote in example.reason)
                        for gap in review.gaps
                    )
                else:
                    review = await review_coverage(
                        external_chat, example.recommendation, example.reason, (claim,)
                    )
                    grounded = None
                qualifier_quoted = (
                    any(example.qualifier in gap.quote for gap in review.gaps)
                    if isinstance(review, Review)
                    else None
                )
                accepted = review is not None and not review.gaps
                rows.append(
                    {
                        "id": example.id,
                        "variant": f"{variant}/{arm}",
                        "passed": review is not None
                        and grounded is not False
                        and accepted == expected,
                        "accepted": accepted,
                        "grounded": grounded,
                        "qualifier_quoted": qualifier_quoted,
                        "review": review.model_dump() if review else None,
                        "seconds": perf_counter() - started,
                    }
                )
        checkpoint.add_case(example.id, rows)
    checkpoint.finish()
