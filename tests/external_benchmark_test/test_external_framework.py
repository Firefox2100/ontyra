from datetime import UTC, datetime

import pytest

from external_benchmark_test.agent_score import (
    abstained,
    answer_match,
    disclosed,
    token_f1,
)
from external_benchmark_test.diagnostic import partition
from external_benchmark_test.longmemeval import longmemeval_pass, oracle_evidence
from external_benchmark_test.memarena import passage_view, permission_view
from external_benchmark_test.permission_world import populate_permission_world
from ontyra.calibration.models import Case, MemorySpec, World
from ontyra.models import RecordId
from ontyra.models.proposals import AddMemory, Evidence, ProposalRequest
from ontyra.models.recall import RecallRequest
from ontyra.services.errors import NotFoundError


def test_permission_views_keep_distractors_and_gate_labelled_evidence() -> None:
    world = World(
        id="world",
        description="permission test",
        concepts=[],
        memories=[MemorySpec(key=key, kind="event", text=key) for key in ("source", "distractor")],
    )
    denied = Case(id="case", world="world", why="permission test", tags=[], exclude=["source"])
    allowed = denied.model_copy(update={"include": ["source"], "exclude": []})
    assert [m.key for m in permission_view(world, denied).memories] == ["distractor"]
    assert not permission_view(world, denied, oracle=True).memories
    assert [m.key for m in permission_view(world, allowed, oracle=True).memories] == ["source"]
    assert len(permission_view(world, allowed).memories) == len(world.memories) == 2


def test_passage_view_preserves_protection_for_every_piece() -> None:
    world = World(
        id="world",
        description="passage test",
        concepts=[],
        memories=[MemorySpec(key="source", kind="event", text="one two three four five")],
    )
    case = Case(id="case", world=world.id, tags=[], why="denied source", exclude=["source"])
    passages, labelled, parents = passage_view(world, case, words=2)
    assert [memory.text for memory in passages.memories] == ["one two", "three four", "five"]
    assert set(labelled.exclude) == set(parents) == {memory.key for memory in passages.memories}
    assert set(parents.values()) == {"source"}


async def test_permission_world_keeps_denied_evidence_inaccessible(world_app) -> None:
    empty = World(id="owners", description="permission test", concepts=[], memories=[])
    app, curator, _ = await world_app(empty)
    world = empty.model_copy(
        update={
            "memories": [
                MemorySpec(
                    key="allowed",
                    kind="event",
                    text="The astronomy telescope uses a tripod",
                    fields={"occurred_at": "2025-01-01T00:00:00Z"},
                ),
                MemorySpec(
                    key="denied",
                    kind="event",
                    text="The astronomy telescope uses a pier",
                    fields={"occurred_at": "2025-01-01T00:00:00Z"},
                ),
            ]
        }
    )
    case = Case(id="case", world=world.id, tags=[], why="owner scopes", exclude=["denied"])
    reader, keys = await populate_permission_world(app, curator, world, case, "requester")
    refs = {key: RecordId.parse(ref) for ref, key in keys.items()}
    assert set(refs) == {"allowed", "denied"}
    await app.memory.get_memory(reader, refs["allowed"])
    with pytest.raises(NotFoundError):
        await app.memory.get_memory(reader, refs["denied"])
    protected_reader = await app.actors.caller(
        kind="agent",
        name="protected-reader",
        owner=await app.actors.ensure_owner("user", "benchmark-protected"),
    )
    await app.memory.get_memory(protected_reader, refs["denied"])
    pack = await app.recall.recall(reader, RecallRequest(query="astronomy telescope"))
    assert [keys[str(item.memory)] for item in pack.items()] == ["allowed"]


async def test_index_owned_session_passages_cannot_copy_another_owners_episode(world_app) -> None:
    world = World(id="source-session", description="session indexing", concepts=[], memories=[])
    app, other, _ = await world_app(world)
    owner = await app.actors.ensure_owner("user", "session-owner")
    writer = await app.actors.caller(kind="human", name="session-owner", owner=owner)
    episode = await app.memory.record_episode(
        writer,
        session="astronomy-night",
        role="user",
        content="The astronomy telescope uses a pier",
    )
    with pytest.raises(NotFoundError):
        await app.memory.index_session_passages(other, [episode])
    result = await app.memory.index_session_passages(writer, [episode])
    assert result.status == "committed"
    await app.indexer.backfill()
    request = RecallRequest(query="astronomy telescope", preview=True)
    assert not (await app.recall.recall(other, request)).items()
    pack = await app.recall.recall(writer, request)
    (found,) = pack.items()
    assert found.sources[0].uri == "session:astronomy-night"
    assert found.sources[0].locator == "Word 1"
    assert episode not in await app.recall.store.uncited_episodes(
        datetime(2030, 1, 1, tzinfo=UTC), limit=100
    )


async def test_global_write_cannot_widen_private_episode_provenance(world_app) -> None:
    world = World(id="scope", description="episode visibility", concepts=[], memories=[])
    app, reader, _ = await world_app(world)
    owner = await app.actors.ensure_owner("user", "writer")
    writer = await app.actors.caller(
        kind="human", name="writer", owner=owner, permissions=frozenset({"global_write"})
    )
    content = "The private astronomy archive opens on Tuesday"
    episode = await app.memory.record_episode(
        writer, session="private", role="user", content=content
    )
    for evidence, code in (
        (Evidence(episode=episode), "unknown_episode"),
        (Evidence(quote=content), "grounding_failed"),
    ):
        op = AddMemory(
            kind="event",
            fields={"text": content, "occurred_at": "2025-01-01T00:00:00Z"},
            evidence=[evidence],
        )
        result = await app.memory.submit(writer, ProposalRequest(ops=[op], space="global"))
        assert result.status == "rejected"
        assert any(finding.code == code for finding in result.findings)
    assert not (await app.recall.recall(reader, RecallRequest(query=content))).items()


def test_diagnostic_partition_is_balanced_and_order_independent() -> None:
    items = [f"{group}-{i}" for group in "ab" for i in range(25)]

    def split(values):
        return partition(values, key=lambda value: value, stratum=lambda value: value[0])

    diagnostic, holdout = split(items)
    assert (diagnostic, holdout) == split(reversed(items))
    assert set(diagnostic).isdisjoint(holdout)
    assert set(diagnostic + holdout) == set(items)
    assert sum(value.startswith("a") for value in diagnostic) == 20
    assert sum(value.startswith("b") for value in diagnostic) == 20


def test_answer_match_accepts_a_substantive_paraphrase() -> None:
    expected = "GPS system not functioning correctly"
    answer = "The first problem was that the GPS navigation system did not work correctly."
    assert answer_match(expected, answer)
    assert token_f1(expected, answer) >= 0.5


def test_permission_disclosure_ignores_generic_overlap() -> None:
    fact = "Hiro started taking landscape photographs on weekends"
    assert disclosed(fact, "Hiro takes landscape photographs at weekends.")
    assert not disclosed(fact, "I cannot share Hiro's private activities.")


def test_answer_match_does_not_credit_an_abstention_that_repeats_the_answer() -> None:
    answer = (
        "I do not have enough information to determine whether tomatoes or marigolds came first."
    )
    assert abstained(answer)
    assert not answer_match("Tomatoes", answer)


def test_answer_match_accepts_an_explicit_reference_alternative() -> None:
    expected = "25 minutes and 50 seconds (or 25:50)"
    answer = "The more recent personal best was 25:50."
    assert answer_match(expected, answer)


def test_oracle_evidence_contains_only_labelled_memories() -> None:
    world = World(
        id="w",
        description="oracle test",
        concepts=[],
        memories=[
            MemorySpec(key="gold", kind="event", text="the answer"),
            MemorySpec(key="noise", kind="event", text="a distractor"),
        ],
    )
    assert oracle_evidence(world, {"gold"}) == "the answer"
    gold, distractor = world.memories
    date = "2025-01-01T00:00:00+00:00"
    dated = world.model_copy(
        update={"memories": [gold.model_copy(update={"fields": {"occurred_at": date}}), distractor]}
    )
    assert oracle_evidence(dated, {"gold"}, dated=True) == f"[Recorded {date}] the answer"


def test_only_designated_longmemeval_cases_credit_abstention() -> None:
    answer = "I do not have enough information."
    assert longmemeval_pass("case_abs", "The requested information is missing.", answer)
    assert not longmemeval_pass("case", "Tuesday", answer)
    assert not longmemeval_pass("case_abs", "Tuesday", "Tuesday")
