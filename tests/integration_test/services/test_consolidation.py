"""A scan reports duplicate clusters and updates; a decision model, when there is one, vetoes
or confirms; without one the cosine rule decides. Nothing is changed."""

from __future__ import annotations

import pytest

from ontyra.app import Application
from ontyra.models.consolidation import ConsolidationSettings, ScanRequest
from ontyra.ports.errors import DecisionError
from ontyra.services import Caller

# the built-in hash embedder is lexical: word overlap stands in for meaning
SETTINGS = ConsolidationSettings(
    candidate_cosine=0.4, duplicate_cosine=0.75, confirm=0.85, retry_wait=0.0
)
A = "Use uv for Python dependency management in tidewatch and never run pip install directly."
B = "Use uv for Python dependency management in tidewatch, never run pip install directly."
OTHER = "Water the ferns every Sunday morning before the market opens."
OLD = "Tidewatch production runs PostgreSQL 14 on the main database host."
NEW = "Tidewatch production runs PostgreSQL 16 on the main database host."


class Comparer:
    name = "fake-comparer"

    def __init__(self, score: float | Exception) -> None:
        self.score = score
        self.asked: list[tuple[str, str]] = []

    async def same(self, a: str, b: str) -> float:
        self.asked.append((a, b))
        if isinstance(self.score, Exception):
            raise self.score
        return self.score


@pytest.fixture
async def seeded(make_app, agent: Caller):
    app: Application = await make_app(consolidation=SETTINGS)

    async def add(kind: str, text: str, **fields: object):
        from ontyra.models.proposals import AddMemory, ProposalRequest

        body = {"text": text, "strength": "should", "rule": text, **fields}
        result = await app.memory.submit(
            agent,
            ProposalRequest(ops=[AddMemory(kind=kind, ref="m", fields=body)]),  # type: ignore[arg-type]
        )
        assert result.status == "committed", result.findings
        return result.created["m"]

    first = await add("directive", A)
    second = await add("directive", B)
    await add("directive", OTHER)
    await add("directive", OLD)
    await add("directive", NEW)
    await app.indexer.backfill()
    return app, first, second


async def test_without_a_model_a_close_pair_is_a_duplicate_by_cosine(seeded, agent: Caller) -> None:
    app, first, second = seeded
    report = await app.consolidation.scan(agent, ScanRequest())
    assert report.decision_model is None and report.unembedded == 0
    assert report.scanned == 5
    assert len(report.duplicates) == 1
    cluster = report.duplicates[0]
    assert {m.memory for m in cluster.members} == {first, second}
    assert cluster.keep == first  # the oldest
    assert cluster.pairs[0].judged_by == "cosine" and cluster.pairs[0].same is None


async def test_a_changed_value_is_an_update_and_not_a_duplicate(seeded, agent: Caller) -> None:
    app, *_ = seeded
    report = await app.consolidation.scan(agent, ScanRequest())
    assert len(report.updates) == 1
    update = report.updates[0]
    assert "14" in update.older.text and "16" in update.newer.text
    assert all("PostgreSQL" not in m.text for c in report.duplicates for m in c.members)
    assert (await app.consolidation.scan(agent, ScanRequest(updates=False))).updates == []


async def test_the_model_confirms_in_both_orders(seeded, agent: Caller) -> None:
    app, _first, _second = seeded
    comparer = Comparer(0.95)
    app.consolidation.comparer = comparer  # type: ignore[assignment]
    report = await app.consolidation.scan(agent, ScanRequest())
    assert report.decision_model == "fake-comparer"
    pair = report.duplicates[0].pairs[0]
    assert pair.judged_by == "model" and pair.same == 0.95
    assert len(comparer.asked) == 2
    assert comparer.asked[0] == (comparer.asked[1][1], comparer.asked[1][0])


async def test_the_model_can_veto_what_cosine_would_accept(seeded, agent: Caller) -> None:
    app, *_ = seeded
    app.consolidation.comparer = Comparer(0.2)  # type: ignore[assignment]
    report = await app.consolidation.scan(agent, ScanRequest())
    assert report.duplicates == [] and report.rejected >= 1


async def test_a_model_that_fails_falls_back_to_cosine(seeded, agent: Caller) -> None:
    app, _first, _second = seeded
    app.consolidation.comparer = Comparer(DecisionError("down"))  # type: ignore[assignment]
    report = await app.consolidation.scan(agent, ScanRequest())
    assert report.model_errors >= 1 and report.rejected == 0
    assert report.duplicates[0].pairs[0].judged_by == "cosine"


async def test_a_scan_changes_nothing(seeded, agent: Caller) -> None:
    app, *_ = seeded
    store = app.memory.store  # type: ignore[attr-defined]

    async def state() -> list[tuple[str, str]]:
        rows = await store.select("memory", limit=100)
        return sorted((str(m.id), str(m.status)) for m in rows)  # type: ignore[attr-defined]

    before = await state()
    await app.consolidation.scan(agent, ScanRequest())
    assert await state() == before
    assert all(status == "active" for _, status in before) and len(before) == 5


async def test_kinds_never_mix_and_a_kind_filter_narrows_the_scan(make_app, agent: Caller) -> None:
    from ontyra.models.proposals import AddMemory, ProposalRequest

    app = await make_app(consolidation=SETTINGS)
    for ref, kind, fields in (
        ("d", "directive", {"strength": "should", "rule": A}),
        ("l", "lesson", {"situation": A, "insight": A}),
    ):
        result = await app.memory.submit(
            agent,
            ProposalRequest(ops=[AddMemory(kind=kind, ref=ref, fields={"text": A, **fields})]),  # type: ignore[arg-type]
        )
        assert result.status == "committed", result.findings
    await app.indexer.backfill()
    assert (await app.consolidation.scan(agent, ScanRequest())).duplicates == []
    assert (await app.consolidation.scan(agent, ScanRequest(kinds=["lesson"]))).scanned == 1


async def test_a_scan_reads_every_memory_in_batches(make_app, agent: Caller) -> None:
    app, *_ = await _seed_pair(
        make_app, agent, ConsolidationSettings(**{**SETTINGS.model_dump(), "batch": 2})
    )
    report = await app.consolidation.scan(agent, ScanRequest())
    assert report.scanned == 5  # more than one batch, none lost
    assert len(report.duplicates) == 1


async def test_the_model_is_asked_about_the_closest_pairs_first_and_the_rest_are_counted(
    make_app, agent: Caller
) -> None:
    app, *_ = await _seed_pair(
        make_app, agent, ConsolidationSettings(**{**SETTINGS.model_dump(), "max_judged": 0})
    )
    comparer = Comparer(0.95)
    app.consolidation.comparer = comparer  # type: ignore[assignment]
    report = await app.consolidation.scan(agent, ScanRequest())
    assert comparer.asked == [] and report.unjudged >= 1 and report.duplicates == []


async def test_a_repeat_scan_does_not_ask_the_model_again(seeded, agent: Caller) -> None:
    app, *_ = seeded
    comparer = Comparer(0.95)
    app.consolidation.comparer = comparer  # type: ignore[assignment]
    first = await app.consolidation.scan(agent, ScanRequest())
    asked = len(comparer.asked)
    assert asked >= 2 and first.cached == 0
    second = await app.consolidation.scan(agent, ScanRequest())
    assert len(comparer.asked) == asked  # nothing new to ask
    assert second.cached >= 1
    assert (
        second.duplicates[0].pairs[0].same == 0.95
        and second.duplicates[0].pairs[0].judged_by == "model"
    )


async def test_a_stored_rejection_is_kept_and_a_new_confirm_threshold_applies(
    seeded, agent: Caller
) -> None:
    app, *_ = seeded
    app.consolidation.comparer = Comparer(0.8)  # type: ignore[assignment]
    first = await app.consolidation.scan(agent, ScanRequest())
    assert first.duplicates == [] and first.rejected >= 1
    # the same answer, judged against a lower threshold, without asking again
    app.consolidation.settings = ConsolidationSettings(**{**SETTINGS.model_dump(), "confirm": 0.75})
    again = Comparer(0.1)
    app.consolidation.comparer = again  # type: ignore[assignment]
    second = await app.consolidation.scan(agent, ScanRequest())
    assert again.asked == [] and second.duplicates and second.duplicates[0].pairs[0].same == 0.8


async def test_cached_answers_do_not_use_the_budget_and_another_model_starts_over(
    make_app, agent: Caller
) -> None:
    app, *_ = await _seed_pair(
        make_app, agent, ConsolidationSettings(**{**SETTINGS.model_dump(), "max_judged": 1})
    )
    comparer = Comparer(0.95)
    app.consolidation.comparer = comparer  # type: ignore[assignment]
    first = await app.consolidation.scan(agent, ScanRequest())
    second = await app.consolidation.scan(agent, ScanRequest())
    # each scan answers one new pair; what the first answered is read back, not asked again
    assert second.cached >= first.cached + 1 or second.unjudged < first.unjudged
    other = Comparer(0.95)
    other.name = "another-model"
    app.consolidation.comparer = other  # type: ignore[assignment]
    third = await app.consolidation.scan(agent, ScanRequest())
    assert third.cached == 0 and other.asked
    rows = await app.consolidation.store.select("pair_verdict", limit=1000)
    assert rows and {getattr(r, "model", None) for r in rows} == {
        "another-model"
    }  # the old model's rows are gone


async def test_a_verdict_row_whose_id_does_not_match_its_fields_is_forgotten(
    seeded, agent: Caller
) -> None:
    from ontyra.models.base import RecordId
    from ontyra.models.consolidation import PairVerdict
    from ontyra.ports.writes import Upsert

    app, *_ = seeded
    app.consolidation.comparer = Comparer(0.95)  # type: ignore[assignment]
    await app.consolidation.scan(agent, ScanRequest())
    live = next(
        r
        for r in await app.consolidation.store.select("pair_verdict", limit=1000)
        if isinstance(r, PairVerdict)
    )
    # a row written under the derivation an older release used: same fields, other id
    stale_id = RecordId("pair_verdict", "stale-by-an-older-derivation")
    await app.consolidation.store.apply([Upsert.of(stale_id, live)])
    before = {r.id for r in await app.consolidation.store.select("pair_verdict", limit=1000)}
    assert stale_id in before
    await app.consolidation.scan(agent, ScanRequest())
    after = {r.id for r in await app.consolidation.store.select("pair_verdict", limit=1000)}
    assert stale_id not in after
    assert live.id in after  # the row the current derivation names is kept


async def _seed_pair(make_app, agent: Caller, settings: ConsolidationSettings):
    from ontyra.models.proposals import AddMemory, ProposalRequest

    app: Application = await make_app(consolidation=settings)
    for text in (A, B, OTHER, OLD, NEW):
        result = await app.memory.submit(
            agent,
            ProposalRequest(
                ops=[
                    AddMemory(
                        kind="directive",
                        ref="m",
                        fields={"text": text, "strength": "should", "rule": text},  # type: ignore[arg-type]
                    )
                ]
            ),
        )
        assert result.status == "committed", result.findings
    await app.indexer.backfill()
    return (app,)


async def test_agreeing_claims_about_different_things_are_linked_not_merged(
    make_app, agent: Caller, human: Caller
) -> None:
    from ontyra.models.ontology import ConceptDefinition
    from ontyra.models.proposals import AddMemory, ProposalRequest

    app: Application = await make_app(consolidation=SETTINGS)
    for label in ("Orchid chip", "Orchid module"):
        await app.ontology.define(human, ConceptDefinition(label=label))  # type: ignore[arg-type]
    texts = (
        ("orchid_chip", "The Orchid runs its sensor bus at 400 kHz with 2 retries by default."),
        ("orchid_module", "The Orchid runs its sensor bus at 400 kHz with 2 retries by default."),
        ("orchid_module", "The Orchid runs its sensor bus at 100 kHz with 3 retries by default."),
    )
    for about, text in texts:
        result = await app.memory.submit(
            agent,
            ProposalRequest(
                ops=[
                    AddMemory(
                        kind="fact",
                        ref="m",
                        fields={
                            "text": text,
                            "subject": f"concept:{about}",
                            "predicate": "default setting",
                            "object": "sensor bus",
                            "about": [f"concept:{about}"],
                        },  # type: ignore[arg-type]
                    )
                ]
            ),
        )
        assert result.status == "committed", result.findings
    await app.indexer.backfill()

    report = await app.consolidation.scan(agent, ScanRequest())
    assert report.duplicates == []
    # the module's own changed value is an update; across subjects there is none
    assert len(report.updates) == 1 and "100 kHz" in report.updates[0].newer.text
    assert len(report.corroborations) == 1  # the pair with equal values; the third differs
    first = await app.tasks.detect(agent)
    assert first.corroborated == 1
    assert (await app.tasks.detect(agent)).corroborated == 0  # recorded once
    pair = report.corroborations[0]
    edges = await app.memory.store.edges(  # type: ignore[attr-defined]
        "corroborates", sources=[pair.a.revision], targets=[pair.b.revision]
    )
    assert len(edges) == 1


async def test_a_refused_request_is_tried_again_before_the_pair_falls_back_to_cosine(
    seeded, agent: Caller
) -> None:
    app, *_ = seeded

    class Flaky(Comparer):
        async def same(self, a: str, b: str) -> float:
            self.asked.append((a, b))
            if len(self.asked) % 2 == 1:  # every first try is refused (a busy model server)
                raise DecisionError("503: decision admission capacity reached")
            return 0.95

    comparer = Flaky(0.95)
    app.consolidation.comparer = comparer  # type: ignore[assignment]
    report = await app.consolidation.scan(agent, ScanRequest())
    assert report.model_errors == 0
    assert report.duplicates and report.duplicates[0].pairs[0].judged_by == "model"
