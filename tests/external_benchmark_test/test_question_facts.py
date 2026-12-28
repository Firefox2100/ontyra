"""Question-only retrieval on new concept labels, aliases and conflicting fact pairs."""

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

LABEL = os.getenv("BENCH_QUESTION_LABEL")
DOMAINS = [
    (
        "Meridian Clinic",
        "outpatient centre",
        "room number",
        "suite",
        "desk code",
        "reception identifier",
    ),
    ("Voyager Studio", "recording hall", "console", "mixing board", "microphone", "mic"),
    ("Silver Foundry", "casting plant", "mould", "casting die", "furnace", "kiln"),
    (
        "Juniper School",
        "village academy",
        "classroom",
        "teaching space",
        "locker",
        "storage cabinet",
    ),
    ("Aurora Airfield", "regional airport", "gate", "boarding point", "hangar", "aircraft shed"),
    (
        "Copper Theatre",
        "playhouse",
        "auditorium",
        "performance hall",
        "lighting rig",
        "light array",
    ),
]
TASKS = ("label", "alias", "repeat", "conflict", "revision", "ambiguous", "missing")
ARMS = ("native", "full", "excerpt")
if os.getenv("BENCH_QUESTION_EXCERPTS") == "1":
    ARMS = ("excerpt",)


def fixture(domain, task, index):
    name, alias, left, syn1, right, syn2 = domain
    subject = name.lower().replace(" ", "_")
    other = subject + "_east"
    rng = Random(8710 + index)
    records = []
    codes = [f"V{v}" for v in rng.sample(range(10000, 99999), 8)]
    for i, code in enumerate(codes):
        if (
            (i == 4 and task != "conflict")
            or (i == 5 and task != "revision")
            or (i == 1 and task == "missing")
        ):
            continue
        entity = other if i in (2, 3) else subject
        predicate = right if i in (1, 3, 4, 5, 6, 7) else left
        lines = [f"Log {j} signed by employee {rng.randrange(100, 999)}." for j in range(38)]
        lines.insert(rng.randrange(38), f"{entity} {predicate} = {code}")
        if task == "repeat":
            lines.append(f"Please review the {predicate} after inspection.")
        records.append(
            MemorySpec(
                key=f"r{i}",
                kind="fact",
                text="\n".join(lines),
                fields=dict(
                    subject="concept:" + entity,
                    predicate=predicate,
                    object=code,
                    scope="reference" if i == 7 else "contextual",
                ),
                source=f"session:archive-{index}-{i}",
                retracted=i == 6,
            )
        )
    rng.shuffle(records)
    if task == "revision":
        old = next(x for x in records if x.key == "r5")
        records.remove(old)
        records.insert(0, old)
        next(x for x in records if x.key == "r1").supersedes = "r5"
    world = World(
        id=f"{subject}-{task}",
        description=name,
        split="holdout",
        memories=records,
        concepts=[
            ConceptDefinition(label=name, aliases=[alias]),
            ConceptDefinition(label=name + " East"),
            ConceptDefinition(label=left, aliases=[syn1]),
            ConceptDefinition(label=right, aliases=[syn2]),
        ],
    )
    query = f"Can you find the {left} and {right} for {name}?"
    if task in ("alias", "revision"):
        query = f"I'm visiting the {alias}. Which {syn1} should I use, and what's the {syn2}?"
    if task == "ambiguous":
        query = f"I meant either {name} or {name} East. Which {left} and {right} should I use?"
    expected = {"first": codes[0], "second": None if task in ("conflict", "missing") else codes[1]}
    if task == "ambiguous":
        expected = {"first": None, "second": None}
    return world, query, task, expected


@pytest.mark.skipif(not LABEL, reason="set BENCH_QUESTION_LABEL")
async def test_question_facts(profile, bench, world_app, external_chat, eval_settings):
    cases = [
        fixture(domain, task, i * len(TASKS) + j)
        for i, domain in enumerate(DOMAINS)
        for j, task in enumerate(TASKS)
    ]
    cp = ResultCheckpoint(
        "question-facts",
        LABEL or "",
        dict(
            case_ids=[case[0].id for case in cases],
            case_arms=[f"{a}-{b}" for a in ARMS for b in (600, 1200)],
            profile=profile.name,
            model=external_chat.name,
            max_tokens=eval_settings.llm_max_tokens,
            protocol="question-v1",
            knowledge_budget_tokens=0,
            embedding_context=profile.embedding().max_context_tokens,
        ),
        Path(bench.results_dir) if bench.results_dir else None,
    )
    for index, (world, question, task, expected) in enumerate(cases):
        if world.id in cp.completed:
            continue
        app, caller, keys = await world_app(world)
        app.recall.cfg = app.recall.cfg.model_copy(update={"knowledge_budget_tokens": 0})
        answers = {}
        rows = []
        for budget in (600, 1200):
            for arm in ARMS[index % len(ARMS) :] + ARMS[: index % len(ARMS)]:
                request = RecallRequest.model_validate(
                    dict(
                        query=question,
                        preview=True,
                        budget_tokens=budget,
                        infer_facts=None if arm == "native" else arm,
                    )
                )
                start = perf_counter()
                pack = await app.recall.recall(caller, request)
                duration = perf_counter() - start
                delivered = [keys[str(i.memory)] for i in pack.items()]
                assert not set(delivered).intersection({"r5", "r6", "r7"})
                conflict = any("Conflicting values" in c.message for c in pack.cautions)
                if arm != "native":
                    assert not set(delivered).intersection({"r2", "r3"})
                    if task == "ambiguous":
                        assert not delivered
                    if task == "conflict":
                        assert conflict and not set(delivered).intersection({"r1", "r4"})
                prompt = f"Evidence:\n{pack.rendered}\n{question} Return JSON with keys first and second in requested field order. Use null for any unknown or conflicting field, and both null if the subject is ambiguous."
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
                    k in answer and answer[k] == value and (value is None or f"r{i}" in delivered)
                    for i, (k, value) in enumerate(expected.items())
                ]
                rows.append(
                    dict(
                        id=world.id,
                        task=task,
                        variant=f"{arm}-{budget}",
                        passed=all(correct) and set(answer) == set(expected),
                        fields_correct=sum(correct),
                        expected=expected,
                        answer=reply.text,
                        delivered=delivered,
                        conflict=conflict,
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
