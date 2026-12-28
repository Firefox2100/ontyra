"""One native ranking per question. Replay admission and packing on static owned fixtures."""

import os
import re
from copy import deepcopy
from dataclasses import replace
from functools import partial
from itertools import combinations
from pathlib import Path
from random import Random
from time import perf_counter

import pytest

from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test.agent_evidence import SYSTEM
from ontyra.calibration.models import MemorySpec, World
from ontyra.models.recall import RecallRequest
from ontyra.services.recall_pack import estimate_tokens, render_item

LABEL = os.getenv("BENCH_SETS_LABEL")
DOMAINS = [
    ("expense report", "receipt number", "approval code"),
    ("service incident", "recovery ticket", "incident commander"),
    ("pump assembly", "bearing type", "seal material"),
    ("museum loan", "crate number", "courier reference"),
    ("survey station", "receiver model", "datum code"),
    ("festival booking", "stage identifier", "sound permit"),
]
PROBE = os.getenv("BENCH_SETS_PROBE") == "1"
STRESS = PROBE or os.getenv("BENCH_SETS_STRESS") == "1"
if STRESS:
    DOMAINS = [
        ("orchard delivery", "pallet reference", "inspection ticket"),
        ("library transfer", "shelf mark", "dispatch reference"),
        ("telescope allocation", "detector number", "exposure plan"),
        ("lease renewal", "tenant reference", "deposit number"),
        ("railway overhaul", "axle serial", "safety certificate"),
        ("costume fitting", "garment number", "wardrobe tag"),
    ]
TASKS = ["pair", "direct", "revision", "missing", "pair-long", "revision-long"]
ARMS = ("native", "A", "B", "C", "D")
if STRESS:
    ARMS = (*ARMS, "E")
BUDGETS = (600, 1200)
if PROBE:
    ARMS = ("D", "E", "F", "G", "H", "I")
EXTRA = 0.10


def fixture(domain, task, index):
    if STRESS:
        index += 100
    topic, left, right = domain
    subject = f"R{127 + index * 13}"
    fields = [left] if task == "direct" else [left, right]
    query = f"For {topic} {subject}, give the current {' and '.join(fields)} in order."
    rng = Random(4512 + index)
    codes = rng.sample(range(10000, 99999), 12)
    records = []
    for i in range(12):
        field = (left, right)[i % 2]
        owner = subject if i < 6 else f"{subject}-{i}"
        status = "current" if i < 2 or i >= 6 else ("draft" if i < 4 else "expired")
        if task == "missing" and i == 1:
            continue
        text = f"{topic} {owner} | {status} | {field} = {codes[i]}."
        if task.endswith("long") or i in (2, 3, 6, 7):
            text += " Audit history. " + " ".join(
                f"Entry {j} checked by team {rng.randrange(100, 999)}."
                for j in range((42 if STRESS else 22) + i % 4)
            )
        records.append(MemorySpec(key=f"doc{i}", kind="event", text=text))
    rng.shuffle(records)
    if task.startswith("revision"):
        records.insert(
            0,
            MemorySpec(
                key="old", kind="event", text=f"{topic} {subject} | current | {right} = 7654321."
            ),
        )
        next(m for m in records if m.key == "doc1").supersedes = "old"
    records.append(
        MemorySpec(
            key="withdrawn",
            kind="event",
            text=f"{topic} {subject} | current | {left} = 9876543.",
            retracted=True,
        )
    )
    for record in records:
        record.fields = {"occurred_at": "2026-01-01T12:00:00Z", "scope": "contextual"}
        record.source = f"session:archive-{index}-{record.key}"
    world = World(
        id=f"set-{index}",
        description=topic,
        split="holdout" if index % 100 >= 6 else "tune",
        concepts=[],
        memories=records,
    )
    gold = {f"doc{i}" for i in range(len(fields)) if i == 0 or task != "missing"}
    expected = "UNKNOWN" if task == "missing" else " ".join(map(str, codes[: len(fields)]))
    return world, query, fields, subject, gold, expected


def matches(item, fields, subject):
    columns = item.text.split(" | ", 2)
    if len(columns) == 3 and columns[0].endswith(" " + subject) and columns[1] == "current":
        field = columns[2].partition(" = ")[0]
        if field in fields:
            return field
    return None


def choose(pool, fields, subject, budget, compatible):
    def render(selected):
        return "\n".join(render_item(i, "rich") for i in selected)

    def fits(selected):
        return estimate_tokens(render(selected)) <= budget

    def value(group):
        covered = {field for item in group if (field := matches(item, fields, subject))}
        return len(covered), -len(group)

    selected = []
    if compatible:
        options = (g for n in (1, 2) for g in combinations(pool, n) if fits(g))
        selected = list(max(options, key=value, default=()))
    for item in pool:
        if item not in selected and fits([*selected, item]):
            selected.append(item)
    return selected, render(selected)


@pytest.mark.skipif(not LABEL, reason="set BENCH_SETS_LABEL")
async def test_sets(world_app, profile, bench, external_chat, monkeypatch):
    cases = [
        fixture(domain, task, i * len(TASKS) + j)
        for i, domain in enumerate(DOMAINS)
        for j, task in enumerate(TASKS)
    ]
    cp = ResultCheckpoint(
        "evidence-sets",
        LABEL or "",
        {
            "case_ids": [c[0].id for c in cases],
            "case_arms": [f"{a}-{b}" for a in ARMS for b in BUDGETS],
            "profile": profile.name,
            "model": external_chat.name,
            "extra_margin": EXTRA,
            "knowledge_budget_tokens": 0,
            "embedding_context": profile.embedding().max_context_tokens,
            "recall": profile.recall_settings().model_dump(mode="json"),
            "protocol": "structured-probe-v2"
            if PROBE
            else ("structured-stress-v1" if STRESS else "structured-v1"),
        },
        Path(bench.results_dir) if bench.results_dir else None,
    )
    for index, (world, query, fields, subject, gold, expected) in enumerate(cases):
        if world.id in cp.completed:
            continue
        app, caller, keys = await world_app(world)
        recall = app.recall
        recall.cfg = recall.cfg.model_copy(update={"knowledge_budget_tokens": 0})
        assert not recall.cfg.source_tiers  # one independent source per record
        original = recall.fuse
        saved = []

        async def replay(*args, mode, cache=saved, fuse=original, cfg=recall.cfg, **kwargs):
            if not cache:
                cache.append(await fuse(*args, **kwargs))
            r = deepcopy(cache[0])
            if mode == "native" or r.abstained or not r.ranked:
                return r
            floor = (
                max(r.scores[c.rev].final for c in r.order)
                - (cfg.decision_margin if r.decided else cfg.fusion_margin)
                - EXTRA
            )
            survivors = {c.rev for c in r.ranked}
            eligible = [
                c
                for c in (r.order if mode == "all" else r.order[:8])
                if c.rev in survivors
                or (mode in {"positive", "all"} and r.scores[c.rev].final > 0)
                or (mode == "wide" and r.scores[c.rev].final > 0 and r.scores[c.rev].final >= floor)
            ]
            return replace(r, ranked=eligible)

        packs = {}
        retrieval = 0.0
        requests = [("native", 600), ("native", 1200), ("cut", 100000), ("wide", 100000)]
        if PROBE:
            requests.extend(
                [
                    ("positive", 100000),
                    ("all", 100000),
                    ("all-exact", 100000),
                    ("wide-exact", 100000),
                ]
            )
        for mode, budget in requests:
            with monkeypatch.context() as patch:
                if mode.endswith("-exact"):
                    patch.setattr("ontyra.services.recall.similarity", lambda a, b: float(a == b))
                patch.setattr(recall, "fuse", partial(replay, mode=mode.removesuffix("-exact")))
                start = perf_counter()
                pack = await recall.recall(
                    caller,
                    RecallRequest(query=query, budget_tokens=budget, profile="rich", preview=True),
                )
                if len(packs) == 0:
                    retrieval = perf_counter() - start
                assert "9876543" not in pack.rendered and "7654321" not in pack.rendered
                if mode != "native":
                    assert not pack.more, "candidate pool was truncated before selection"
                packs[mode, budget] = pack
        assert all(
            keys[str(c.doc.memory)] not in {"withdrawn", "old"} for c in saved[0].order if c.doc
        )
        answers = {}
        rows = []
        for budget in BUDGETS:
            for arm in ARMS[index % len(ARMS) :] + ARMS[: index % len(ARMS)]:
                start = perf_counter()
                pool = []
                if arm == "native":
                    native = packs["native", budget]
                    selected, evidence = list(native.items()), native.rendered
                else:
                    mode = {"F": "positive", "G": "all", "H": "all-exact", "I": "wide-exact"}.get(
                        arm, "wide" if arm in "CDE" else "cut"
                    )
                    pool = list(packs[mode, 100000].items())
                    if arm in "EFGHI":
                        pool = [item for item in pool if matches(item, fields, subject)]
                    selected, evidence = choose(pool, fields, subject, budget, arm in "BDEFGHI")
                    assert estimate_tokens(evidence) <= budget
                selection = perf_counter() - start
                delivered = [keys[str(i.memory)] for i in selected]
                prompt = f"Evidence:\n{evidence}\n{query} Return only the requested values separated by spaces. Return UNKNOWN if any current value is missing."
                reused = prompt in answers
                if not reused:
                    start = perf_counter()
                    reply = await external_chat.reply(
                        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
                    )
                    answers[prompt] = (reply, perf_counter() - start)
                reply, seconds = answers[prompt]
                correct = " ".join(re.findall(r"\w+", reply.text.upper())) == expected
                complete = gold.issubset(delivered)
                rows.append(
                    dict(
                        id=world.id,
                        variant=f"{arm}-{budget}",
                        domain=world.description,
                        task=TASKS[index % len(TASKS)],
                        split=world.split,
                        expected=expected,
                        answer=reply.text,
                        passed=correct,
                        supported=correct and (expected == "UNKNOWN" or complete),
                        complete=complete,
                        irrelevant=len(set(delivered) - gold),
                        delivered=delivered,
                        **(
                            {
                                "pool": [keys[str(i.memory)] for i in pool],
                                "pool_tokens": estimate_tokens(
                                    "\n".join(render_item(i, "rich") for i in pool)
                                )
                                if pool
                                else 0,
                            }
                            if PROBE
                            else {}
                        ),
                        tokens=estimate_tokens(evidence) if evidence else 0,
                        input_tokens=reply.input_tokens,
                        output_tokens=reply.output_tokens,
                        retrieval_seconds=retrieval,
                        selection_seconds=selection,
                        answer_seconds=seconds,
                        reused=reused,
                    )
                )
        cp.add_case(world.id, rows)
    cp.finish()
