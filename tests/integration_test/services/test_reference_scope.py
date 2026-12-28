"""Reference material: a sourced statement is documentation. Recall, briefing and check never
deliver it; `consult` (and `search`) look it up. A topical overview points to it."""

from __future__ import annotations

from typing import Any

import pytest

from ontyra.app import Application
from ontyra.models import RecordId
from ontyra.models.ontology import ConceptDefinition, ResourceRequest
from ontyra.models.proposals import AddMemory, Evidence, ProposalRequest
from ontyra.models.recall import (
    ConsultRequest,
    RecallContext,
    RecallRequest,
    RecallSettings,
    SearchRequest,
)
from ontyra.models.sources import SourceRef
from ontyra.services import Caller

PROJECT = "file://box/work/frob-firmware"
SHEET = "file:///docs/frob-datasheet.pdf"


@pytest.fixture(params=["legacy", "fusion"])
async def world(request: pytest.FixtureRequest, make_app, human: Caller) -> Application:
    app: Application = await make_app(recall=RecallSettings(engine=request.param))
    await app.ontology.define(human, ConceptDefinition(label="Frob module", aliases=["FROB-1"]))
    await app.ontology.define(human, ConceptDefinition(label="Other module"))
    await app.anchors.register(ResourceRequest(uri=PROJECT, instance_of=["frob module"]))
    return app


async def add(
    app: Application,
    who: Caller,
    text: str,
    *,
    concept: str = "frob_module",
    kind: str = "fact",
    source: bool = True,
    **extra: Any,
) -> RecordId:
    fields: dict[str, Any] = {"text": text, "about": [f"concept:{concept}"], **extra}
    if kind == "fact":
        fields |= {"subject": f"concept:{concept}", "predicate": "has", "object": "a value"}
    else:
        fields |= {"strength": "must", "rule": text}
    evidence = (
        [Evidence(source=SourceRef(uri=SHEET, locator="p. 4", quote=text, title="Frob datasheet"))]
        if source
        else []
    )
    res = await app.memory.submit(
        who,
        ProposalRequest(ops=[AddMemory(kind=kind, ref="m", fields=fields, evidence=evidence)]),  # type: ignore[arg-type]
    )
    assert res.status == "committed", res.findings
    await app.indexer.backfill()
    return res.created["m"]


async def scope_of(app: Application, who: Caller, memory: RecordId) -> str:
    docs = await app.recall.store.docs(who.visible_owners(), limit=1000)
    return next(d.scope for d in docs if d.memory == memory)


async def delivered(app: Application, who: Caller, query: str, uri: str = PROJECT) -> set[RecordId]:
    ctx = RecallContext(uris=[uri])
    pack = await app.recall.recall(who, RecallRequest(query=query, context=ctx))
    return {i.memory for i in pack.items()}


SLEEP = "the frob module draws 240 microamps in light sleep"


async def test_a_sourced_statement_is_reference_by_default(
    world: Application, human: Caller
) -> None:
    sourced = await add(world, human, SLEEP)
    plain = await add(world, human, "the frob module is mounted on the left", source=False)
    rule = await add(world, human, "check the frob reset line first", kind="directive")
    explicit = await add(world, human, "frob modules ship in blue", scope="contextual")
    assert await scope_of(world, human, sourced) == "reference"
    assert await scope_of(world, human, plain) == "contextual"
    assert await scope_of(world, human, rule) == "contextual"  # a rule is not reference material
    assert await scope_of(world, human, explicit) == "contextual"


async def test_recall_briefing_and_check_never_deliver_reference_material(
    world: Application, human: Caller
) -> None:
    ref = await add(world, human, SLEEP)
    for query in ("what current does the frob module draw in light sleep", SLEEP):
        assert ref not in await delivered(world, human, query)  # in the project, named, matching
    briefing = await world.recall.briefing(
        human, RecallRequest(context=RecallContext(uris=[PROJECT]))
    )
    assert ref not in {i.memory for i in briefing.items()}


async def test_consult_finds_it_with_its_source_and_search_includes_it(
    world: Application, human: Caller
) -> None:
    ref = await add(world, human, SLEEP)
    other = await add(
        world, human, "the other module draws 90 microamps in light sleep", concept="other_module"
    )
    result = await world.explore.consult(
        human, ConsultRequest(query="light sleep current", topic="frob module")
    )
    assert [h.memory for h in result.hits] == [ref]
    hit = result.hits[0]
    assert hit.sources[0].uri.endswith("/docs/frob-datasheet.pdf")
    assert hit.sources[0].locator == "p. 4"
    assert result.topics == ["Frob module"]
    # a topic that names no concept does not fail the lookup: everything is searched, and it says so
    guessed = await world.explore.consult(
        human, ConsultRequest(query="light sleep current", topic="operating voltage")
    )
    assert {h.memory for h in guessed.hits} == {ref, other}
    assert guessed.topics == [] and any("topic ignored" in a for a in guessed.affordances)
    # a real concept with nothing filed under it narrows to nothing: search everything instead
    empty = await world.explore.consult(
        human, ConsultRequest(query="light sleep current", topic="Other module")
    )
    assert {h.memory for h in empty.hits} == {other}  # filed under it: the narrowing works
    await world.ontology.define(human, ConceptDefinition(label="Unrelated area"))
    nothing = await world.explore.consult(
        human, ConsultRequest(query="light sleep current", topic="Unrelated area")
    )
    assert {h.memory for h in nothing.hits} == {ref, other}
    assert nothing.topics == [] and any("nothing is filed" in a for a in nothing.affordances)
    # no topic: what the context ties to
    tied = await world.explore.consult(
        human,
        ConsultRequest(query="light sleep current", context=RecallContext(uris=[PROJECT])),
    )
    assert [h.memory for h in tied.hits] == [ref]
    # no topic and no tie: everything
    every = await world.explore.consult(human, ConsultRequest(query="light sleep current"))
    assert {h.memory for h in every.hits} == {ref, other}
    found = await world.explore.search(human, SearchRequest(query="light sleep"))
    assert ref in {h.memory for h in found.hits}


async def test_a_topical_overview_points_to_the_reference_material(
    world: Application, human: Caller
) -> None:
    ref = await add(world, human, SLEEP)
    overview = await add(
        world,
        human,
        "notes on the frob module: a datasheet with 1 detailed entry, found with consult",
        scope="topical",
    )
    got = await delivered(world, human, "what do we know about the frob module")
    assert overview in got and ref not in got
    assert overview not in await delivered(
        world, human, "datasheet detailed entry found", "file://box/work/x"
    )
    # at the start of work in the project it is mentioned, with no question asked; not elsewhere
    here = await world.recall.briefing(human, RecallRequest(context=RecallContext(uris=[PROJECT])))
    assert overview in {i.memory for i in here.items()} and ref not in {
        i.memory for i in here.items()
    }
    away = await world.recall.briefing(
        human, RecallRequest(context=RecallContext(uris=["file://box/work/x"]))
    )
    assert overview not in {i.memory for i in away.items()}


async def test_a_receipt_points_to_the_next_step_only_when_it_changes_it(
    world: Application, human: Caller
) -> None:
    await add(world, human, "the frob module draws 12 microamps in light sleep")
    ctx = RecallContext(uris=[PROJECT])

    async def receipt(query: str):  # type: ignore[no-untyped-def]
        pack = await world.recall.recall(human, RecallRequest(query=query, context=ctx))
        return pack.receipt

    # reference material covers the question and recall never delivers it: consult
    found = await receipt("what current does the frob module draw in light sleep")
    assert found is not None and found.next == "consult" and "consult" in found.note
    # a message that points back, with nothing delivered resting on its own words: recall again
    follow = await receipt("yes, do it")
    assert follow is not None and follow.next == "standalone_recall"
    # a pleasantry, and a question nothing covers, get no receipt
    assert await receipt("thanks!") is None
    assert await receipt("how do I rebase onto the release branch") is None
    # a briefing carries none
    briefing = await world.recall.briefing(human, RecallRequest(context=ctx))
    assert briefing.receipt is None


async def test_exact_fact_lookup(world: Application, human: Caller) -> None:
    from ontyra.services.errors import InvalidRequestError

    text = "Long log\nFrob has a value\nArchived notes"
    target = await add(world, human, text, scope="contextual")
    await add(world, human, "Other has a value", concept="other_module", scope="contextual")
    await add(world, human, "Manual has a value", scope="reference")
    req = RecallRequest.model_validate(
        {
            "fact_lookup": {
                "subject": "concept:frob_module",
                "predicates": ["has"],
                "excerpt": True,
            },
            "preview": True,
        }
    )
    pack = await world.recall.recall(human, req)
    assert [item.memory for item in pack.items()] == [target]
    item = pack.items()[0]
    assert item.text == "Frob has a value"
    assert text[item.detail["excerpt_start"] : item.detail["excerpt_end"]] == item.text
    assert item.sources[0].uri in pack.rendered and str(item.revision) in pack.rendered
    assert req.fact_lookup is not None
    req.fact_lookup.excerpt = False
    assert (await world.recall.recall(human, req)).items()[0].text == text
    req.preview = False
    req.seen = [str(item.revision)]
    seen = await world.recall.recall(human, req)
    assert not seen.items()
    assert seen.fact_resolution and seen.fact_resolution.omitted == ["has"]
    assert seen.fact_resolution.action == "retry"
    assert not seen.fact_resolution.evidence
    with pytest.raises(InvalidRequestError):
        await world.recall.recall(human, req.model_copy(update={"include_shared": True}))
    with pytest.raises(InvalidRequestError):
        await world.recall.briefing(human, req)


async def test_lookup_keeps_ambiguous_lines_and_respects_predicates(
    world: Application, human: Caller
) -> None:
    text = "The unit has a value.\nThe previous unit has a different rating."
    await add(world, human, text, scope="contextual")
    request = RecallRequest.model_validate(
        {
            "fact_lookup": {
                "subject": "concept:frob_module",
                "predicates": ["other"],
                "excerpt": True,
            },
            "preview": True,
        }
    )
    assert not (await world.recall.recall(human, request)).items()
    assert request.fact_lookup
    request.fact_lookup.predicates = ["has", "has"]
    pack = await world.recall.recall(human, request)
    assert len(pack.items()) == 1
    assert pack.items()[0].text == text
    assert "excerpt" not in pack.items()[0].flags


async def test_inferred_fact_lookup(world: Application, human: Caller) -> None:
    await add(
        world,
        human,
        "Frob has a value\n" + ("Inspection.\n" * 30) + "Review what it has",
        scope="contextual",
    )
    await add(world, human, "Other has a value", concept="other_module", scope="contextual")
    req = RecallRequest(infer_facts="excerpt", query="What has FROB-1?", preview=True)
    pack = await world.recall.recall(human, req)
    assert len(pack.items()) == 1
    item = pack.items()[0]
    assert item.text == "Frob has a value\n[…]\nReview what it has"
    assert len(item.detail["excerpt_spans"]) == 2
    assert pack.fact_resolution and pack.fact_resolution.action == "use_evidence"
    assert pack.fact_resolution.predicates == ["has"]
    assert pack.fact_resolution.evidence == {"has": [item.revision]}
    for q, action in [
        ("What has FROB-1 and Other module?", "clarify_subject"),
        ("FROB-1 speed?", "clarify_fields"),
        ("What has nobody?", "clarify_subject"),
        ("What has FROB-1 Pro?", "clarify_subject"),
        ("What has Frob module 42?", "clarify_subject"),
        ("What has Northern Frob module?", "clarify_subject"),
    ]:
        empty = await world.recall.recall(human, req.model_copy(update={"query": q}))
        assert empty.silent and not empty.items()
        info = empty.fact_resolution
        assert info and info.action == action and info.question
        if action == "clarify_subject":
            assert info.subject is None and not info.available_predicates
        else:
            assert str(info.subject) == "concept:frob_module"
            assert info.available_predicates == ["has"]


async def test_conflict_precedes_seen_and_budget(world: Application, human: Caller) -> None:
    await add(world, human, "Frob has a value", scope="contextual")
    req = RecallRequest(infer_facts="full", query="What has FROB-1?", preview=True)
    first = (await world.recall.recall(human, req)).items()[0]
    result = await world.memory.submit(
        human,
        ProposalRequest(
            ops=[
                AddMemory(
                    kind="fact",
                    ref="new",
                    fields={
                        "text": "Frob has another value",
                        "subject": "concept:frob_module",
                        "predicate": "has",
                        "object": "another value",
                        "scope": "contextual",
                    },
                )
            ]
        ),
    )
    assert result.status == "committed"
    req.preview = False
    req.seen = [str(first.revision)]
    req.budget_tokens = 30
    pack = await world.recall.recall(human, req)
    assert not pack.items()
    assert pack.fact_resolution and pack.fact_resolution.action == "resolve_conflict"
    assert pack.fact_resolution.conflicts == ["has"] and pack.fact_resolution.question
    assert not pack.fact_resolution.evidence
    assert "another value" not in pack.fact_resolution.model_dump_json()
    assert "Conflicting values" in pack.rendered
    assert "another value" not in pack.rendered
    multiple = RecallRequest.model_validate(
        {"fact_lookup": {"subject": "concept:frob_module", "predicates": ["has"]}, "preview": True}
    )
    multi = await world.recall.recall(human, multiple)
    assert len(multi.items()) == 2
    assert multi.fact_resolution and multi.fact_resolution.evidence == {"has": multi.delivered}


async def test_partial_fact_followup_preserves_ledger(world: Application, human: Caller) -> None:
    await add(world, human, "Frob has a value", scope="contextual")
    result = await world.memory.submit(
        human,
        ProposalRequest(
            ops=[
                AddMemory(
                    kind="fact",
                    ref="second",
                    fields={
                        "text": "Frob colour is green",
                        "subject": "concept:frob_module",
                        "predicate": "colour",
                        "object": "green",
                        "scope": "contextual",
                    },
                )
            ]
        ),
    )
    assert result.status == "committed"
    first = await world.recall.recall(
        human, RecallRequest(infer_facts="full", query="What has FROB-1 and what shade is it?")
    )
    assert first.fact_resolution and list(first.fact_resolution.evidence) == ["has"]
    assert first.fact_resolution.action == "clarify_fields"
    assert first.fact_resolution.unmatched == ["what shade is it"]
    assert first.fact_resolution.available_predicates == ["colour"]
    assert first.fact_resolution.question and "green" not in first.fact_resolution.model_dump_json()
    # The user clarified the second field. Recheck exact values with the first revision seen.
    followup = RecallRequest.model_validate(
        {
            "fact_lookup": {
                "subject": first.fact_resolution.subject,
                "predicates": ["has", "colour"],
                "single_value": True,
            },
            "seen": [str(revision) for revision in first.delivered],
        }
    )
    second = await world.recall.recall(human, followup)
    assert second.fact_resolution and second.fact_resolution.omitted == ["has"]
    assert second.fact_resolution.evidence == {"colour": second.delivered}
    assert [i.detail["object"] for i in second.items()] == ["green"]


async def test_tracking_switch_clear_preview_and_ledger(
    world: Application, human: Caller, agent: Caller, clock
) -> None:
    from datetime import timedelta

    from ontyra.services.errors import InvalidRequestError

    a = await add(world, human, "Frob has a value", scope="contextual")
    b = await add(world, human, "Other has a value", concept="other_module", scope="contextual")

    async def turn(
        q: str,
        *,
        session: str | None = "s",
        workspace: str = "w",
        caller: Caller = human,
        **opts: Any,
    ):
        return await world.recall.recall(
            caller,
            RecallRequest(
                query=q,
                context=RecallContext(session=session, workspace=workspace),
                infer_facts="excerpt",
                subject_tracking=opts.pop("mode", "continue"),
                **opts,
            ),
        )

    with pytest.raises(InvalidRequestError):
        await turn("What has FROB-1?", session=None)
    first = await turn("What has FROB-1?")
    assert first.fact_resolution and first.fact_resolution.subject_source == "explicit"
    assert [i.memory for i in first.items()] == [a]

    def resolution(pack):
        assert pack.fact_resolution is not None
        return pack.fact_resolution

    for isolated in (
        await turn("What has it?", session="elsewhere"),
        await turn("What has it?", caller=agent),
        await turn("What has it?", workspace="another", preview=True),
    ):
        assert isolated.silent and resolution(isolated).subject is None
    preview = await turn("What has Other module?", preview=True)
    assert resolution(preview).subject_source == "switched"
    paraphrase = await turn("When did it open after it moved?")
    assert resolution(paraphrase).subject_source == "continued"
    assert resolution(paraphrase).action == "clarify_fields" and not paraphrase.items()
    seen = await turn("What has it?")
    assert resolution(seen).subject_source == "continued"
    assert resolution(seen).omitted == ["has"]
    assert [i.memory for i in (await turn("And what has it?", redeliver=True)).items()] == [a]
    switched = await turn("What has Other module?")
    assert resolution(switched).subject_source == "switched"
    assert [i.memory for i in switched.items()] == [b]
    assert [i.memory for i in (await turn("What has it?", redeliver=True)).items()] == [b]
    back = await turn("Back to FROB-1, what has it?", redeliver=True)
    assert resolution(back).subject_source == "switched"
    assert [i.memory for i in back.items()] == [a]
    plural = await turn("When did they start?", redeliver=True)
    assert resolution(plural).subject_source == "continued"
    for question in (
        "What has FROB-1 and Other module?",
        "What has Unknown Tower?",
        "New topic, what has it?",
        "What has it in Berlin?",
        "What has he and she?",
        "What did she do when he left?",
        "What has it in common with Other module?",
        "Was it replaced by Other module?",
        "What has she received from Other module?",
        "What has it replaced Other module with?",
        "Did they build Other module?",
        "How did they meet?",
        "When did their partnership start?",
    ):
        await turn("What has FROB-1?")
        cleared = await turn(question, redeliver=True)
        assert resolution(cleared).subject_source == "cleared" and not cleared.items()
        assert resolution(await turn("What has it?", redeliver=True)).action == "clarify_subject"
    await turn("What has FROB-1?")
    assert resolution(await turn("What has it?", mode="reset")).subject is None
    await turn("What has FROB-1?")
    clock.advance(timedelta(hours=1))
    assert resolution(await turn("What has it?")).subject is None


async def test_tracking_rechecks_live_facts(world: Application, human: Caller) -> None:
    from ontyra.models.proposals import RetractMemory

    mid = await add(world, human, "Frob has a value", scope="contextual")
    req = RecallRequest(
        context=RecallContext(session="change"),
        query="What has FROB-1?",
        infer_facts="full",
        subject_tracking="continue",
    )
    await world.recall.recall(human, req)
    await world.memory.submit(
        human, ProposalRequest(ops=[RetractMemory(memory=mid, reason="withdrawn")])
    )
    follow = await world.recall.recall(
        human, req.model_copy(update={"query": "What has it?", "redeliver": True})
    )
    assert not follow.items() and follow.notices
    assert follow.fact_resolution and follow.fact_resolution.subject is None
    assert not follow.fact_resolution.available_predicates


async def test_joint_followup_needs_a_named_subject_even_with_a_matching_field(
    world: Application, human: Caller
) -> None:
    result = await world.memory.submit(
        human,
        ProposalRequest(
            ops=[
                AddMemory(
                    kind="fact",
                    ref="joint",
                    fields=dict(
                        text="Frob partnership is active",
                        subject="concept:frob_module",
                        predicate="partnership",
                        object="active",
                        scope="contextual",
                    ),
                )
            ]
        ),
    )
    assert result.status == "committed"
    request = RecallRequest(
        context=RecallContext(session="partners"),
        infer_facts="full",
        subject_tracking="continue",
        query="What is the partnership for FROB-1?",
        redeliver=True,
    )
    named = await world.recall.recall(human, request)
    assert [i.memory for i in named.items()] == [result.created["joint"]]
    follow = await world.recall.recall(
        human, request.model_copy(update={"query": "What is their partnership?"})
    )
    assert follow.fact_resolution and follow.fact_resolution.action == "clarify_subject"
    assert not follow.items() and not follow.fact_resolution.available_predicates
    assert follow.fact_resolution.subject is None
    assert (await world.recall.recall(human, request)).items()


async def test_competing_subject_without_visible_facts(world: Application, human: Caller) -> None:
    await add(world, human, "Frob has a value", scope="contextual")
    await world.ontology.define(human, ConceptDefinition(label="has", aliases=["contains"]))

    async def ask(query: str):
        return await world.recall.recall(
            human,
            RecallRequest(
                query=query,
                context=RecallContext(session="names"),
                redeliver=True,
                infer_facts="full",
                subject_tracking="continue",
            ),
        )

    for query in (
        "What has FROB-1 or Other module?",
        "What has FROB-1 and Other module?",
        "What contains FROB-1 or Unknown Tower?",
        "What contains Unknown Tower and FROB-1?",
    ):
        assert (await ask("What contains FROB-1?")).items()
        for q in (query, "What has it?"):
            pack = await ask(q)
            info = pack.fact_resolution
            assert info and info.action == "clarify_subject"
            assert not pack.items() and info.subject is None and not info.available_predicates


@pytest.mark.parametrize("mode", ["include_shared", "shared_only"])
async def test_shared_turns_interrupt_focus_only_on_real_calls(
    world: Application, human: Caller, mode: str
) -> None:
    await add(world, human, "Frob has a value", scope="contextual")
    ctx = RecallContext(session=mode)

    async def ask(query: str):
        return await world.recall.recall(
            human,
            RecallRequest(
                query=query,
                context=ctx,
                redeliver=True,
                infer_facts="full",
                subject_tracking="continue",
            ),
        )

    assert (await ask("What has FROB-1?")).items()
    req = RecallRequest(
        query="Other module",
        context=ctx,
        shared_only=mode == "shared_only",
        include_shared=mode == "include_shared",
    )
    for _ in range(9):
        await world.recall.recall(human, req.model_copy(update={"preview": True}))
    assert (await ask("What has it?")).items()
    result = await world.recall.recall(human, req)
    last = (await world.recall.store.recent_turns(human.owner, human.actor_id, mode))[0]
    assert last.request == {mode: True} and "Other module" not in last.model_dump_json()
    if req.shared_only:
        assert result.trace is None and not last.items and not last.scoring
    assert not (await ask("What has it?")).items()
