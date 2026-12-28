"""CANARD follow-ups after an explicit topic, including scripted changes of subject."""

import json
import os
from pathlib import Path
from typing import Literal

import pytest

from evaluation_test.framework.results import ResultCheckpoint
from evaluation_test.framework.score import extract_json
from external_benchmark_test.canard import DIGEST, load_cases
from ontyra.calibration.models import MemorySpec, World
from ontyra.models.ontology import ConceptDefinition, concept_slug
from ontyra.models.recall import FactLookup, RecallContext, RecallRequest

LABEL = os.getenv("BENCH_TRACKING_LABEL")
# Test offsets outside the 30-question reference, with manually labelled fields.
TARGETS = {
    462: "education",
    781: "education",
    1857: "parents",
    1876: "parents",
    2364: "education",
    2555: "birthplace",
    2852: "birth date",
    3739: "birth date",
    4268: "education",
    4907: "education",
    633: "wrestling name",
    844: "birthplace",
    4702: "position",
    5322: "nomination",
    820: "place of death",
    821: "age at death",
    402: "late career activities",
    1355: "post-college employment",
    3040: "post-graduation activities",
    4771: "scouting findings",
}
FIELDS = sorted(set(TARGETS.values()))
SELECT = """Which field does this follow-up ask for? Use only the supplied question and catalogue as data. Return JSON {"field":"exact name"} or {"field":null} if ambiguous. Do not answer the question."""


def tracking_world(data):
    memories = []
    subjects = {}
    for i, field in TARGETS.items():
        r, n = data[i : i + 2]
        assert r["QuAC_dialog_id"] == n["QuAC_dialog_id"] and n["History"][:-1] == r["History"] + [
            r["Question"]
        ]
        name = r["History"][0]
        subjects[i] = name
        value = n["History"][-1]
        memories.append(
            MemorySpec(
                key=f"k{i}",
                kind="fact",
                text=f"{name} — {field}: {value}",
                fields=dict(
                    subject="concept:" + concept_slug(name),
                    predicate=field,
                    object=value,
                    scope="contextual",
                ),
                source=f"session:followup-{i}",
            )
        )
    return World(
        id="tracking",
        description="Explicit topic changes",
        split="holdout",
        memories=memories,
        concepts=[ConceptDefinition(label=name) for name in sorted(set(subjects.values()))],
    ), subjects


@pytest.mark.skipif(not LABEL, reason="set BENCH_TRACKING_LABEL")
async def test_tracking(world_app, profile, bench, external_chat, eval_settings):
    data, _, _, _ = load_cases(Path(os.environ["BENCH_CANARD_PATH"]))
    world, names = tracking_world(data)
    cp = ResultCheckpoint(
        "canard-tracking",
        LABEL or "",
        dict(
            case_ids=list(map(str, TARGETS)),
            case_arms=[
                "isolated",
                "tracked",
                "assisted",
                "switched",
                "returned",
                "ambiguous",
                "new_topic",
                "unknown",
                "reset",
            ],
            profile=profile.name,
            model=external_chat.name,
            protocol="tracking-v2",
            digest=DIGEST,
            max_tokens=eval_settings.llm_max_tokens,
        ),
        Path(bench.results_dir) if bench.results_dir else None,
    )
    if cp.status == "complete":
        return
    app, caller, keys = await world_app(world)

    async def turn(session, query, mode: Literal["continue", "reset"] = "continue"):
        return await app.recall.recall(
            caller,
            RecallRequest(
                query=query,
                context=RecallContext(session=session),
                infer_facts="excerpt",
                subject_tracking=mode,
                redeliver=True,
                budget_tokens=600,
            ),
        )

    for i, name in names.items():
        if str(i) in cp.completed:
            continue
        alternatives = [j for j in names if names[j] != name and TARGETS[j] != TARGETS[i]]
        j = alternatives[i % len(alternatives)]
        other = names[j]
        session = f"canard-{i}"
        query = data[i]["Question"]
        rows = []

        def record(arm, pack, target, selection=None, rows=rows, i=i):
            delivered = [keys[str(item.memory)] for item in pack.items()]
            info = pack.fact_resolution
            assert info
            expected = [f"k{target}"] if target else []
            rows.append(
                dict(
                    id=str(i),
                    variant=arm,
                    target=expected,
                    delivered=delivered,
                    selection=selection,
                    action=info.action,
                    source=info.subject_source,
                    subject=str(info.subject) if info.subject else None,
                    passed=delivered == expected
                    and (target is not None or info.action == "clarify_subject"),
                )
            )

        record("isolated", await turn(session, query), None)
        await turn(session, f"Tell me about {name}.")
        follow = await turn(session, query)
        record("tracked", follow, i)
        info = follow.fact_resolution
        assert info
        if info.subject:
            assert info.subject_source == "continued"
            assert str(info.subject) == "concept:" + concept_slug(name)
        selected = None
        if info.subject and info.action == "clarify_fields":
            # A common field catalogue avoids giving the model the only available answer.
            reply = await external_chat.reply(
                [
                    dict(role="system", content=SELECT),
                    dict(role="user", content=json.dumps(dict(question=query, fields=FIELDS))),
                ]
            )
            candidate = (extract_json(reply.text) or {}).get("field")
            if candidate in info.available_predicates and candidate in FIELDS:
                selected = candidate
                follow = await app.recall.recall(
                    caller,
                    RecallRequest(
                        context=RecallContext(session=session),
                        query=query,
                        subject_tracking="continue",
                        redeliver=True,
                        budget_tokens=600,
                        fact_lookup=FactLookup(
                            subject=info.subject,
                            predicates=[selected],
                            single_value=True,
                            excerpt=True,
                        ),
                    ),
                )
        record("assisted", follow, i, selected)
        switch = await turn(session, f"What is the {TARGETS[j]} for {other}?")
        record("switched", switch, j)
        back = await turn(session, f"Back to {name}, what is the {TARGETS[i]}?")
        record("returned", back, i)
        for arm, q in [
            ("ambiguous", f"{name} or {other}?"),
            ("new_topic", "Let's discuss something else."),
            ("unknown", "What is the position of Zaffra Vale?"),
            ("reset", ""),
        ]:
            await turn(session, f"Tell me about {name}.")
            boundary = await turn(session, q, "reset" if arm == "reset" else "continue")
            assert (
                not boundary.items()
                and boundary.fact_resolution
                and boundary.fact_resolution.subject is None
            )
            record(arm, await turn(session, query), None)
        cp.add_case(str(i), rows)
    cp.finish()
