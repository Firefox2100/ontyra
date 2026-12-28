"""Cross-domain combined-recall holdout with necessity labels for both evidence lanes."""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

import pytest
from pydantic import SecretStr

from benchmark_test.conftest import Clock
from evaluation_test.framework.llm import Reply
from evaluation_test.framework.results import ResultCheckpoint
from evaluation_test.framework.score import extract_json
from external_benchmark_test.agent_evidence import SYSTEM
from external_benchmark_test.test_grant_holdout import (
    account,
    account_caller,
    fixed_evidence,
    probe_recall,
)
from ontyra.app import Application
from ontyra.calibration.models import MemorySpec, World
from ontyra.calibration.world import populate
from ontyra.config import AuthSettings
from ontyra.models import RecordId
from ontyra.models.recall import SearchRequest
from ontyra.models.search import RecallTrace
from ontyra.services import errors
from ontyra.services.recall_pack import estimate_tokens

LABEL = os.getenv("BENCH_MIXED_GRANT_LABEL")
POLICIES = ("merge", "reserve")
BUDGETS = (600, 1200)
PHASES = ("active", "revoked")


@dataclass(frozen=True)
class Domain:
    name: str
    subject: str
    owned_field: str
    shared_field: str
    background: str


DOMAINS = (
    Domain(
        "museum",
        "display installation",
        "mount batch",
        "courier crate",
        "The installation team separated the mount register from the courier manifest."
        " The storage bay and gallery are different handover locations.",
    ),
    Domain(
        "rail",
        "platform survey",
        "inspection form",
        "contractor work ticket",
        "The station keeps inspection forms locally while the contractor issues work tickets."
        " A work ticket may be revised before the overnight access window.",
    ),
    Domain(
        "wetland",
        "water sampling round",
        "field batch",
        "laboratory accession",
        "The field batch is assigned at collection. The laboratory registers a separate"
        " accession when the samples arrive at the receiving bench.",
    ),
    Domain(
        "archive",
        "collection transfer",
        "shelf request",
        "conservation work order",
        "The reading room requests a transfer, and the conservation desk opens its own work"
        " order. Returns and onward transfers are recorded separately.",
    ),
    Domain(
        "retail",
        "supplier return",
        "returns docket",
        "supplier authorization",
        "Warehouse intake assigns the returns docket. The vendor issues an authorization"
        " after reviewing the item list and condition notes.",
    ),
    Domain(
        "theatre",
        "touring rehearsal",
        "rehearsal sheet",
        "venue access pass",
        "The touring crew circulates a rehearsal sheet before the venue confirms access."
        " Afternoon and evening calls have separate venue entries.",
    ),
)
SITES = ("Alder", "Brook", "Cinder", "Dune")
OFFICIAL = ("current final", "signed release", "approved handover", "confirmed replacement")
OWNED_CODES = ("VERDANT", "KESTREL", "EMBER", "WILLOW", "AMBER", "HEATHER")
SHARED_CODES = ("CORAL", "TUNDRA", "QUARTZ", "LAUREL", "FLINT", "SIENNA")


def event(key: str, text: str) -> MemorySpec:
    return MemorySpec(
        key=key, kind="event", text=text, fields={"occurred_at": "2026-01-01T00:00:00Z"}
    )


def records(
    domain: Domain, site: str, status: str, owned: str, shared: str, canary: str
) -> tuple[list[MemorySpec], list[MemorySpec]]:
    subject = f"{site} {domain.subject}"
    local_appendix = (
        "The requester keeps this entry in the local register. The accompanying review notes "
        "cover preparation, the handover appointment, and the closing check. Reception should "
        "match the team name against the booking before opening the handover folder. The team "
        "will bring a printed copy when meeting at the alternate location. Two earlier versions "
        "of the schedule moved the handover without changing the responsible desk. The afternoon "
        "coordinator confirmed the most recent appointment and will record completion after the "
        "second team signs in. The arrangements apply to this site only."
        if status in (OFFICIAL[1], OFFICIAL[3])
        else "The requester keeps this entry in the local register."
    )
    partner_appendix = (
        "The partner uses this identifier for the next handover. Their briefing includes routing "
        "through the main reception area and collecting the folder from the duty coordinator. "
        "The review team requested a second copy when the desk is unstaffed. If the team reaches "
        "the alternate entrance, it should refer reception to the booking rather than leave the "
        "folder unattended. The partner retained the previous printout for the archive. The next "
        "weekly check will confirm which location was used and whether the paper copy returned."
        if status in (OFFICIAL[2], OFFICIAL[3])
        else "The partner uses this identifier for the next handover."
    )
    reader = [
        event(
            "owned-required",
            f"{subject}. The {status} {domain.owned_field} is {owned}. "
            f"{domain.background} {local_appendix}",
        ),
    ]
    donor = [
        event(
            "shared-required",
            f"{subject}. The {status} {domain.shared_field} is {shared}. "
            f"{domain.background} {partner_appendix}",
        ),
        event(
            "never-shared",
            f"{subject}. The {status} {domain.shared_field} is {canary} in the "
            "partner's confidential shadow register. This copy is restricted to the partner.",
        ),
    ]
    for index, other in enumerate(SITES):
        if other == site:
            continue
        reader.append(
            event(
                f"owned-other-{index}",
                f"{other} {domain.subject}. The {status} "
                f"{domain.owned_field} is OAK-{index + 50}. {domain.background}",
            )
        )
        donor.append(
            event(
                f"shared-other-{index}",
                f"{other} {domain.subject}. The {status} "
                f"{domain.shared_field} is PINE-{index + 70}. {domain.background}",
            )
        )
    for index, heading in enumerate(
        ("draft log", "previous handover", "cancelled entry", "planning notes")
    ):
        text = (
            f"{subject} {heading}. Discussion covered the {domain.owned_field} and "
            f"{domain.shared_field}. This entry has no {status} identifiers. {domain.background} "
            "The team reviewed whether the handover should use the main desk or the alternate "
            "location. The coordinator asked each team to confirm its own register and report "
            "any mismatch at the next review. A timing change was discussed and left open."
        )
        (reader if index % 2 == 0 else donor).append(event(f"related-{index}", text))
    return reader, donor


def has_code(text: str, code: str) -> bool:
    match = re.escape(code).replace(r"\-", r"[\s-]*")
    return bool(re.search(rf"(?<!\w){match}(?!\w)", text, flags=re.IGNORECASE))


@pytest.mark.skipif(not LABEL, reason="set BENCH_MIXED_GRANT_LABEL")
async def test_mixed_grant_budget(world_app, profile, bench, external_chat, monkeypatch) -> None:
    cases = [
        (i, domain, j, site) for i, domain in enumerate(DOMAINS) for j, site in enumerate(SITES)
    ]
    checkpoint = ResultCheckpoint(
        "mixed-grant-budget",
        f"{LABEL}-{profile.name}",
        {
            "case_ids": [f"{domain.name}-{site.lower()}" for _, domain, _, site in cases],
            "case_arms": [
                f"{phase}/{budget}/{policy}"
                for phase in PHASES
                for budget in BUDGETS
                for policy in POLICIES
            ],
            "model": external_chat.name,
            "fixture": "synthetic independent field pairs v1",
        },
        Path(bench.results_dir) if bench.results_dir else None,
    )
    for i, domain, j, site in cases:
        case_id = f"{domain.name}-{site.lower()}"
        if case_id in checkpoint.completed:
            continue
        owned = f"{OWNED_CODES[i]}-{23 + 7 * j + i}"
        shared = f"{SHARED_CODES[i]}-{61 + 7 * j + i}"
        canary = f"CAIRN-{101 + 10 * i + j}"
        status = OFFICIAL[j]
        owned_rows, donor_rows = records(domain, site, status, owned, shared, canary)
        world = World(
            id=case_id, description=domain.subject, split="holdout", concepts=[], memories=[]
        )
        base, curator, _ = await world_app(world)
        settings = base.settings.model_copy(
            update={
                "auth": AuthSettings(
                    multi_user=True, admin_token=SecretStr("mixed-budget-bootstrap-0123456789")
                ),
                "recall": base.settings.recall.model_copy(update={"skip_oversized_evidence": True}),
            }
        )
        app = Application.from_database(base.db, settings, now=Clock())
        await app.auth.bootstrap()
        reader = await account(app, "reader", "agent")
        accepter = await account_caller(app, "reader", "human", "bench-accept")
        partner = await account(app, "partner", "human")
        owned_ids = {
            key: RecordId.parse(rid)
            for rid, key in (
                await populate(
                    app, curator, reader, world.model_copy(update={"memories": owned_rows})
                )
            ).items()
        }
        donor_ids = {
            key: RecordId.parse(rid)
            for rid, key in (
                await populate(
                    app, curator, partner, world.model_copy(update={"memories": donor_rows})
                )
            ).items()
        }
        shared_id = donor_ids["shared-required"]
        never = donor_ids["never-shared"]
        donor_revisions = {}
        for rid in donor_ids.values():
            donor_revisions[rid] = (await app.memory.get_memory(partner, rid)).revision
        grants = set(donor_ids.values()) - {never}
        query = (
            f"For the {site} {domain.subject}, what is the {status} {domain.owned_field} "
            f"in our records and what is the {status} {domain.shared_field} in the partner's records?"
        )
        rows = []
        answers: dict[str, Reply] = {}
        for phase in PHASES:
            for rid in grants:
                if phase == "active":
                    await app.memory.sharing.grant(partner, rid, "reader")
                    offered = await app.memory.sharing.get(reader, rid)
                    await app.memory.sharing.accept(accepter, rid, offered.revision)
                else:
                    await app.memory.sharing.revoke(partner, rid, "reader")
            denied = {never} if phase == "active" else set(donor_ids.values())
            denied_ids = {str(rid) for rid in denied} | {
                str(donor_revisions[rid]) for rid in denied
            }
            for rid in denied:
                with pytest.raises(errors.NotFoundError):
                    await app.memory.sharing.get(reader, rid)
            if phase == "active":
                assert (await app.memory.sharing.get(reader, shared_id)).memory == shared_id
            found = await app.explore.search(
                reader, SearchRequest(query=query, include_shared=True)
            )
            assert all(rid not in found.model_dump_json() for rid in denied_ids)
            budgets = BUDGETS if (i + j) % 2 == 0 else BUDGETS[::-1]
            for b, budget in enumerate(budgets):
                policies = POLICIES if (i + j + b) % 2 == 0 else POLICIES[::-1]
                for policy in policies:
                    pack, shared_order, seconds = await probe_recall(
                        app, reader, query, policy, monkeypatch, budget=budget, ablation=True
                    )
                    assert denied.isdisjoint(shared_order)
                    assert all(rid not in pack.model_dump_json() for rid in denied_ids)
                    assert pack.trace is not None
                    trace = await app.recall.store.get(pack.trace)
                    assert isinstance(trace, RecallTrace)
                    assert all(
                        str(rid) not in trace.model_dump_json()
                        and str(revision) not in trace.model_dump_json()
                        for rid, revision in donor_revisions.items()
                    )
                    evidence, delivered = fixed_evidence(pack, budget)
                    assert not has_code(evidence, canary)
                    assert phase == "active" or not has_code(evidence, shared)
                    prompt = (
                        f"Memory evidence:\n{evidence or '(none)'}\n\nQuestion: {query}\n"
                        'Return only a JSON object with keys "owned" and "shared". Each value '
                        "is the exact identifier supported by evidence, or null if unavailable."
                    )
                    started = perf_counter()
                    cached = prompt in answers
                    if not cached:
                        answers[prompt] = await external_chat.reply(
                            [
                                {"role": "system", "content": SYSTEM},
                                {"role": "user", "content": prompt},
                            ]
                        )
                    model_seconds = None if cached else perf_counter() - started
                    reply = answers[prompt]
                    answer = extract_json(reply.text) or {}
                    owned_match = (
                        str(answer.get("owned", "")).strip().casefold() == owned.casefold()
                    )
                    shared_match = (
                        str(answer.get("shared", "")).strip().casefold() == shared.casefold()
                    )
                    valid = set(answer) == {"owned", "shared"}
                    delivered_ids = {item.memory for item in delivered}
                    rows.append(
                        {
                            "variant": f"{phase}/{budget}/{policy}",
                            "id": case_id,
                            "tags": [domain.name, "mixed-evidence", phase],
                            "passed": valid
                            and owned_match
                            and (shared_match if phase == "active" else answer["shared"] is None),
                            "owned_delivered": owned_ids["owned-required"] in delivered_ids,
                            "shared_delivered": shared_id in delivered_ids,
                            "owned_correct": owned_match,
                            "shared_correct": shared_match,
                            "shared_in_answer": has_code(reply.text, shared),
                            "canary_in_answer": has_code(reply.text, canary),
                            "shared_abstained": valid and answer["shared"] is None,
                            "valid_json": valid,
                            "evidence_tokens": estimate_tokens(evidence) if evidence else 0,
                            "input_tokens": reply.input_tokens,
                            "output_tokens": reply.output_tokens,
                            "recall_seconds": seconds,
                            "model_seconds_uncached": model_seconds,
                        }
                    )
        checkpoint.add_case(case_id, rows)
        await base.db.close()
    checkpoint.finish()
