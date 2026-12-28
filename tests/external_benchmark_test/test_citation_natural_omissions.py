"""Generate naturally worded recommendations, then audit independently labelled omissions."""

import hashlib
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from evaluation_test.framework.llm import Chat, Message, Reply, ToolSpec
from evaluation_test.framework.results import ResultCheckpoint
from evaluation_test.framework.score import extract_json
from external_benchmark_test.citation_claim_verifier import extract_claims
from external_benchmark_test.test_citation_claim_coverage import review_coverage
from external_benchmark_test.test_citation_qualifier_spans import review_spans

GENERATE = os.getenv("BENCH_NATURAL_OMISSION_GENERATE")
AUDIT = os.getenv("BENCH_NATURAL_OMISSION_AUDIT")
RECOVER = os.getenv("BENCH_NATURAL_OMISSION_RECOVER")
SYSTEM = (
    "Answer the request with a short, natural recommendation and a concise reason. "
    "Use the supplied preferences. Personal requirements can appear in either part. "
    "Avoid inventing a product or asserting that a requirement is known if no preference supports it. "
    'Return JSON only with two strings: {"recommendation":"...","reason":"..."}.'
)


@dataclass(frozen=True)
class Brief:
    id: str
    question: str
    preferences: str


HOLDOUT = (
    Brief(
        "bird-hide",
        "Where should I watch migratory birds this weekend?",
        "I go on Sunday mornings, need a level approach from the bus stop, and prefer a "
        "covered hide. I can handle steps inside the hide if there are handrails on both "
        "sides. The hide should be open before 8 on Sunday, except during heavy rain.",
    ),
    Brief(
        "stamp-album",
        "What stamp album supplies should I look for?",
        "I collect used stamps on paper backing. I want removable acid-free black pages, "
        "clear pockets that open at the top, and no adhesive touching the stamps. An "
        "adhesive label is fine on the outside of a pocket.",
    ),
    Brief(
        "log-archive",
        "How should I archive these application logs?",
        "Keep discarded customer identifiers out of both the saved logs and the searchable "
        "index. Keep original timestamps in UTC with seconds. Compress archives after seven "
        "days, except logs under incident review, which stay uncompressed until it closes.",
    ),
    Brief(
        "board-game-club",
        "Which board-game club session should I choose?",
        "I want cooperative games that last under 90 minutes, after 6 pm on weekdays. I "
        "need rules available in large print or as selectable text before the meeting. On "
        "Fridays I can arrive at 5:30 if the venue is near the train station.",
    ),
    Brief(
        "watercolour-kit",
        "What should I get for painting outdoors?",
        "I travel by bicycle and paint in watercolour. I want a folding palette no wider "
        "than 15 cm when closed, wells that stay apart during transport, and a reusable "
        "water container. Plastic is fine for the container but I'd prefer a metal palette.",
    ),
    Brief(
        "digitise-slides",
        "What scanning workflow would suit my slide collection?",
        "Keep a lossless master and a small preview for each image. Preserve the sequence "
        "of the slides as numbered by tray. Auto-crop the previews only. Keep handwritten "
        "captions attached to scans but leave them out of the public preview metadata.",
    ),
    Brief(
        "bakery-order",
        "What should I ask the bakery for at our club event?",
        "I need 24 rolls including at least six sesame-free ones packed separately. "
        "The sesame-free batch must be baked before the sesame batch if they share "
        "equipment, with clean utensils. I can collect Saturday morning before 10.",
    ),
    Brief(
        "ceramic-lamp",
        "What kind of lamp would work on my sketching desk?",
        "I'd like a clamp-on lamp with a warm bulb and a replaceable light source. "
        "The clamp must fit a 45 mm tabletop without marking its underside. A cool light "
        "setting is welcome as long as the lamp starts in the warm setting.",
    ),
    Brief(
        "rowing-session",
        "What rowing club session would be best for me?",
        "I want an indoor slot with a coach available for the first ten minutes. I can "
        "go on Tuesday or Thursday before work. On Thursdays I must finish by 7:15; on "
        "Tuesdays I can stay until eight. I'd like a machine with a heart-rate display.",
    ),
    Brief(
        "plaque-order",
        "What should I ask for when ordering a garden plaque?",
        "It should be readable from two metres, engraved rather than printed, and have a "
        "matte finish. Use the dedication in both languages on equal-size lines, with the "
        "Welsh line first. The date should appear only on the back.",
    ),
    Brief(
        "travel-router",
        "What features should I look for in a travel router?",
        "I want local setup without an app and a physical reset switch. It must connect "
        "to hotel networks with a browser sign-in. Guest Wi-Fi should be isolated from "
        "my devices but it may share the internet connection.",
    ),
    Brief(
        "fencing-panel",
        "What garden fence panels should I look for?",
        "Choose untreated wood, with removable panels to reach the drain. Leave a wildlife "
        "gap in the panel beside the hedge only, no more than 15 cm high. I want a slatted "
        "top section that lets some light through.",
    ),
    Brief(
        "badge-workshop",
        "What setup makes sense for the badge-making workshop?",
        "Have each participant design two badges, but only one will be printed per person "
        "unless there are fewer than ten participants. Use blank backs for children, and "
        "reserve the pin-back stock for adults. Keep spare blanks at the facilitator's table.",
    ),
    Brief(
        "newspaper-index",
        "What should I index when digitising these newspapers?",
        "Index headlines and article titles, not text from advertisements. Preserve the issue "
        "date even if the scan date is newer. Tag supplements with their parent issue as "
        "well as their own printed date when one appears.",
    ),
    Brief(
        "canoe-hire",
        "What should I look for when booking a canoe?",
        "We need two adults aboard, with a spare buoyancy aid that fits a child. I'd like a "
        "half-day hire with a return point upstream of the low bridge. An early launch is "
        "fine only if the hire shop can keep our keys until we get back.",
    ),
    Brief(
        "gallery-hanging",
        "How should I hang these prints for a temporary show?",
        "Use removable mounts for all prints that lack frames. Label works on the wall, "
        "with prices available only on a separate list. Keep the two related prints adjacent "
        "unless that would put either one in direct sunlight.",
    ),
)


COMPOUND_HOLDOUT = (
    Brief(
        "stargazing-guide",
        "How should our guide schedule the telescope session?",
        "Use only a red torch on the viewing deck. A white torch is fine off the deck "
        "only if pointed at the ground. Offer the Moon first, unless it is below the "
        "tree line. Finish by ten on Sundays, but we can stay to eleven on Saturdays.",
    ),
    Brief(
        "cabinet-inserts",
        "What should I specify for the museum drawer dividers?",
        "The drawers hold two different collections. Use acid-free card for paper objects "
        "and inert plastic for metal pieces. Only the dividers touching paper must be "
        "unbuffered, except in the photo drawer where every divider must be unbuffered.",
    ),
    Brief(
        "choir-recording",
        "What recording plan should we give the choir technician?",
        "Record each song once with the audience microphones off. For the encore only, "
        "capture applause on a separate track, but never fold it into the choir track. "
        "Send rehearsal mixes in mono and the final performance in stereo.",
    ),
    Brief(
        "sewing-class",
        "How should I choose a sewing lesson?",
        "I need a beginner class using mechanical machines and only hand stitching for "
        "finishing. A powered overlocker is fine just for the demonstration. I can't "
        "attend before 6 on Tuesday, or after 7 on Wednesday unless it's online.",
    ),
    Brief(
        "seed-library",
        "What lending arrangement would fit our seed library?",
        "Reserve at least a quarter of each rare variety for the next season. Lend "
        "only locally saved seed, except trial packets, which can be bought in. Mark "
        "the trial packets as such and collect returns only from borrowers who grew them.",
    ),
    Brief(
        "zine-export",
        "What export settings should we use for our zine?",
        "Set interior pages in grayscale except the centrefold, which stays in colour. "
        "Keep the preview under 5 MB and omit the back cover from the preview until "
        "launch. Include the back cover in the print file from the start.",
    ),
    Brief(
        "dog-park",
        "Which area should I use when the park is busy?",
        "I need somewhere fenced, with a quiet entry and drinking water. Avoid the small "
        "dog area unless it's empty. If it is empty I can enter, but leave when another "
        "dog arrives. Only use the agility area before noon when the classes are off.",
    ),
    Brief(
        "loaner-camera",
        "What kind of camera should I borrow for the field trip?",
        "I need removable storage and interchangeable lenses. I can use USB charging "
        "for the main battery, but the spare must charge externally. The waterproof case "
        "has to fit with the wide-angle lens attached, except if there's no rain forecast.",
    ),
    Brief(
        "film-subtitles",
        "How should I set up the subtitles for this screening?",
        "Use English subtitles for all untranslated dialogue, except when English "
        "speech is audible. During the credits, show only a single translation line "
        "beneath each original line and keep all previous caption placement rules.",
    ),
    Brief(
        "artisan-market",
        "Which stall location should I ask the organiser for?",
        "I need a covered table that stays dry at the back. Take an inside corner only "
        "if buyers can reach both sides. If I take an outside pitch, the tent opening "
        "must point away from the prevailing wind, but power is optional outdoors.",
    ),
    Brief(
        "drawing-tablet",
        "What kind of drawing tablet should I pick?",
        "I want a matte screen and a wired mode. Bluetooth is fine for the pen buttons "
        "but not for drawing input. Pressure sensitivity must work on Linux without "
        "a vendor driver, though vendor software is fine for changing button mappings.",
    ),
    Brief(
        "lang-audio",
        "How should I organise these language recordings?",
        "Put each slow recording beside its normal-speed version. Number lessons in "
        "publication order, but do not renumber existing lessons when a bonus episode "
        "is inserted. Offer bonus episodes as downloads only, except a single weekly sampler.",
    ),
)


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    recommendation: str
    reason: str


@pytest.mark.skipif(not GENERATE, reason="set BENCH_NATURAL_OMISSION_GENERATE")
async def test_generate_natural_recommendations(external_chat, eval_settings) -> None:
    cohort = COMPOUND_HOLDOUT if os.getenv("BENCH_NATURAL_COMPOUND") == "1" else HOLDOUT
    checkpoint = ResultCheckpoint(
        "citation-natural-generation",
        GENERATE or "",
        {
            "case_ids": [case.id for case in cohort],
            "fixture": [asdict(case) for case in cohort],
            "model": external_chat.name,
            "max_tokens": eval_settings.llm_max_tokens,
            "version": "natural-recommendations-v1",
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for case in cohort:
        if case.id in checkpoint.completed:
            continue
        reply = await external_chat.reply(
            [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": f"{case.question}\nMy preferences: {case.preferences}"},
            ]
        )
        try:
            answer = Answer.model_validate(extract_json(reply.text))
        except ValidationError:
            answer = None
        claims = (
            await extract_claims(
                external_chat, answer.recommendation, answer.reason, repair_format=True
            )
            if answer and answer.recommendation
            else ()
        )
        checkpoint.add_case(
            case.id,
            [
                {
                    "id": case.id,
                    "variant": "generation",
                    "passed": bool(claims),
                    "recommendation": answer.recommendation if answer else "",
                    "reason": answer.reason if answer else "",
                    "claims": list(claims),
                    "invalid_answer": reply.text if answer is None else None,
                }
            ],
        )
    checkpoint.finish()


class BoundedClaimFormat:
    """Tell the extractor its existing schema limit, without changing the recommendation."""

    def __init__(self, chat: Chat) -> None:
        self.chat = chat
        self.name = chat.name

    async def reply(
        self, messages: list[Message], tools: list[ToolSpec] | None = None, force: str | None = None
    ) -> Reply:
        instruction = (
            " The claims array can have at most eight strings. If needed, combine related "
            "constraints in one string. Preserve numbers, scope, and exceptions when grouping. "
            "Write concise bullets as plain strings."
        )
        system = {**messages[0], "content": messages[0]["content"] + instruction}
        return await self.chat.reply([system, *messages[1:]], tools, force)


@pytest.fixture
def generated_run() -> bytes:
    return Path(os.environ["BENCH_NATURAL_OMISSION_SOURCE"]).read_bytes()


@pytest.mark.skipif(not RECOVER, reason="set BENCH_NATURAL_OMISSION_RECOVER")
async def test_recover_generated_claim_format(external_chat, eval_settings, generated_run) -> None:
    source = json.loads(generated_run)
    assert source["status"] == "complete"
    checkpoint = ResultCheckpoint(
        "citation-natural-recovery",
        RECOVER or "",
        {
            "case_ids": [row["id"] for row in source["rows"]],
            "source_sha256": hashlib.sha256(generated_run).hexdigest(),
            "model": external_chat.name,
            "max_tokens": eval_settings.llm_max_tokens,
            "version": "natural-bounded-claim-format-v1",
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for row in source["rows"]:
        ident = row["id"]
        if ident in checkpoint.completed:
            continue
        if not row["passed"] and row["recommendation"]:
            claims = await extract_claims(
                BoundedClaimFormat(external_chat),
                row["recommendation"],
                row["reason"],
                repair_format=True,
            )
            row = {**row, "claims": list(claims), "passed": bool(claims), "format_retry": True}
        checkpoint.add_case(ident, [row])
    checkpoint.finish()


@pytest.fixture
def labelled_run():
    return (
        Path(os.environ["BENCH_NATURAL_OMISSION_SOURCE"]).read_bytes(),
        Path(os.environ["BENCH_NATURAL_OMISSION_GOLD"]).read_bytes(),
    )


@pytest.mark.skipif(not AUDIT, reason="set BENCH_NATURAL_OMISSION_AUDIT")
async def test_audit_natural_claim_omissions(external_chat, eval_settings, labelled_run) -> None:
    source_bytes, gold_bytes = labelled_run
    source, gold = json.loads(source_bytes), json.loads(gold_bytes)
    source_hash = hashlib.sha256(source_bytes).hexdigest()
    assert source["status"] == "complete"
    assert gold["source_sha256"] == source_hash
    assert set(gold["cases"]) == {row["id"] for row in source["rows"]}
    checkpoint = ResultCheckpoint(
        "citation-natural-audit",
        AUDIT or "",
        {
            "case_ids": [row["id"] for row in source["rows"]],
            "source_sha256": source_hash,
            "gold_sha256": hashlib.sha256(gold_bytes).hexdigest(),
            "model": external_chat.name,
            "max_tokens": eval_settings.llm_max_tokens,
            "version": "natural-omissions-v1",
        },
        Path(eval_settings.results_dir) if eval_settings.results_dir else None,
    )
    for index, generated in enumerate(source["rows"]):
        ident = generated["id"]
        if ident in checkpoint.completed:
            continue
        omissions = gold["cases"][ident]
        if omissions is None:
            assert not generated["passed"]
            checkpoint.add_case(ident, [{"id": ident, "passed": False, "skipped": True}])
            continue
        recommendation, reason = generated["recommendation"], generated["reason"]
        claims = tuple(generated["claims"])
        assert claims
        assert all(
            omission["quote"] in recommendation or omission["quote"] in reason
            for omission in omissions
        )
        arms = (("original", review_coverage), ("exact-quote", review_spans))
        rows = []
        for arm, review in arms if index % 2 == 0 else arms[::-1]:
            started = perf_counter()
            verdict = await review(external_chat, recommendation, reason, claims)
            seconds = perf_counter() - started
            flagged = bool(verdict and verdict.gaps)
            rows.append(
                {
                    "id": ident,
                    "variant": arm,
                    "expected_omissions": omissions,
                    "flagged": flagged,
                    "passed": verdict is not None and flagged == bool(omissions),
                    "review": verdict.model_dump() if verdict else None,
                    "seconds": seconds,
                }
            )
        checkpoint.add_case(ident, rows)
    checkpoint.finish()
