"""Compare native recall and explicit fact lookup on held-out field pairs."""

import os
from pathlib import Path
from random import Random
from time import perf_counter

import pytest

from evaluation_test.framework.results import ResultCheckpoint
from evaluation_test.framework.score import extract_json
from external_benchmark_test.agent_evidence import SYSTEM
from ontyra.calibration.models import MemorySpec, World
from ontyra.models.ontology import ConceptDefinition
from ontyra.models.recall import RecallRequest

LABEL = os.getenv("BENCH_FACT_LABEL")
DOMAINS = [
    ("harbour", "berth", "pilot"),
    ("printshop", "paper", "ink"),
    ("warehouse", "aisle", "bin"),
    ("garden", "plot", "variety"),
    ("radio", "channel", "callsign"),
    ("cinema", "screen", "projector"),
]
TASKS = ("short", "long", "revised", "missing", "ambiguous")
ARMS = ("native", "exact", "excerpt")


def fixture(topic, left, right, task, index):
    rng = Random(245917 + index)
    subject = f"{topic}_{index}"
    fields = [left, right]
    expected = {}
    memories = []
    for i in range(9):
        if task == "missing" and i == 1:
            expected[right] = None
            continue
        field = fields[i % 2] if i != 6 else "manager"
        entity = subject if i in (0, 1, 6, 7, 8) else subject + "_annex"
        value = f"K{rng.randrange(100000, 999999)}"
        if i < 2:
            expected[field] = value
        line = f"{entity} {field} = {value}"
        if task != "short":
            history = [
                f"Inspection {j} signed off by operator {rng.randrange(100, 999)}."
                for j in range(32)
            ]
            history.insert(rng.randrange(len(history) + 1), line)
            if task == "ambiguous":
                history.append(f"Review {field} at next inspection.")
            line = "\n".join(history)
        memories.append(
            MemorySpec(
                key=f"r{i}",
                kind="fact",
                text=line,
                source=f"session:{topic}-{index}-{i}",
                retracted=i == 8,
                fields=dict(
                    subject=f"concept:{entity}",
                    predicate=field,
                    object=value,
                    scope="contextual" if i != 7 else "reference",
                ),
            )
        )
    if task == "revised":
        old = memories[1].model_copy(
            update={
                "key": "old",
                "text": f"{subject} {right} = OBSOLETE",
                "fields": {**memories[1].fields, "object": "OBSOLETE"},
            }
        )
        memories[1].supersedes = "old"
        memories.insert(0, old)
    world = World(
        id=f"{topic}-{task}",
        description=topic,
        split="holdout",
        concepts=[ConceptDefinition(label=label) for label in (subject, subject + "_annex")],
        memories=memories,
    )
    return world, subject, fields, expected


@pytest.mark.skipif(not LABEL, reason="set BENCH_FACT_LABEL")
async def test_fact_lookup(profile, bench, world_app, external_chat):
    cases = [
        fixture(*domain, task, i * len(TASKS) + j)
        for i, domain in enumerate(DOMAINS)
        for j, task in enumerate(TASKS)
    ]
    cp = ResultCheckpoint(
        "fact-lookup",
        LABEL or "",
        dict(
            case_ids=[w.id for w, *_ in cases],
            case_arms=[f"{a}-{b}" for a in ARMS for b in (600, 1200)],
            profile=profile.name,
            model=external_chat.name,
            protocol="fact-v1",
            knowledge_budget_tokens=0,
            embedding_context=profile.embedding().max_context_tokens,
        ),
        Path(bench.results_dir) if bench.results_dir else None,
    )
    for index, (world, subject, fields, expected) in enumerate(cases):
        if world.id in cp.completed:
            continue
        app, caller, keys = await world_app(world)
        app.recall.cfg = app.recall.cfg.model_copy(update={"knowledge_budget_tokens": 0})
        question = f"What are the current {fields[0]} and {fields[1]} for {subject}?"
        answers = {}
        rows = []
        for budget in (600, 1200):
            for arm in ARMS[index % 3 :] + ARMS[: index % 3]:
                lookup = (
                    None
                    if arm == "native"
                    else dict(
                        subject=f"concept:{subject}", predicates=fields, excerpt=arm == "excerpt"
                    )
                )
                request = RecallRequest.model_validate(
                    dict(query=question, preview=True, budget_tokens=budget, fact_lookup=lookup)
                )
                start = perf_counter()
                pack = await app.recall.recall(caller, request)
                duration = perf_counter() - start
                delivered = [keys[str(i.memory)] for i in pack.items()]
                assert set(delivered).isdisjoint({"r7", "r8", "old"})
                if lookup:
                    assert set(delivered) <= {"r0", "r1"}
                prompt = f"Evidence:\n{pack.rendered}\n{question} Return only JSON with keys {fields[0]} and {fields[1]}. Use null for each missing value."
                reused = prompt in answers
                if not reused:
                    start = perf_counter()
                    reply = await external_chat.reply(
                        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
                    )
                    answers[prompt] = (reply, perf_counter() - start)
                reply, seconds = answers[prompt]
                answer = extract_json(reply.text) or {}
                correct = [
                    k in answer
                    and answer[k] == expected[k]
                    and (expected[k] is None or f"r{i}" in delivered)
                    for i, k in enumerate(fields)
                ]
                rows.append(
                    dict(
                        id=world.id,
                        variant=f"{arm}-{budget}",
                        passed=all(correct) and set(answer) == set(fields),
                        fields_correct=sum(correct),
                        expected=expected,
                        answer=reply.text,
                        delivered=delivered,
                        tokens=pack.tokens,
                        input_tokens=reply.input_tokens,
                        output_tokens=reply.output_tokens,
                        recall_seconds=duration,
                        answer_seconds=seconds,
                        reused=reused,
                        excerpts=sum("excerpt" in i.flags for i in pack.items()),
                    )
                )
        cp.add_case(world.id, rows)
    cp.finish()
