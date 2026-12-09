"""The propose → validate → commit service against a real database (embedded and server)."""

import asyncio
from typing import Any

import pytest

from ontyra.app import Application
from ontyra.models import PolicyConfig, PolicyRule, RecordId
from ontyra.models.core import Annotation, Task
from ontyra.models.proposals import ProposalRequest
from ontyra.models.tasks import TaskResult
from ontyra.services import Caller
from ontyra.services.errors import (
    ConflictError,
    InvalidProposalError,
    NotFoundError,
    ProposalStateError,
)


def req(*ops: dict[str, Any], key: str | None = None) -> ProposalRequest:
    return ProposalRequest.model_validate({"ops": list(ops), "idempotency_key": key})


def add_directive(text: str, *, ref: str | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "op": "add",
        "ref": ref,
        "kind": "directive",
        "fields": {"text": text, "strength": "must", "rule": text, **extra},
    }


def add_fact(text: str, *, ref: str | None = None) -> dict[str, Any]:
    return {
        "op": "add",
        "ref": ref,
        "kind": "fact",
        "fields": {
            "text": text,
            "subject": "concept:project",
            "predicate": "has_port",
            "object": "8443",
        },
    }


async def commit(app: Application, caller: Caller, *ops: dict[str, Any]) -> dict[str, RecordId]:
    result = await app.memory.submit(caller, req(*ops))
    assert result.status == "committed", result.findings
    return result.created


# ---- adding ---------------------------------------------------------------------------


async def test_auto_commit_creates_a_readable_memory(app: Application, agent: Caller) -> None:
    created = await commit(app, agent, add_directive("use pytest, not unittest", ref="d"))
    view = await app.memory.get_memory(agent, created["d"])
    assert (view.kind, view.status, view.state, view.lifecycle) == (
        "directive",
        "active",
        "committed",
        "active",
    )
    assert view.text == "use pytest, not unittest" and view.seq == 1
    assert view.content["strength"] == "must" and view.content["polarity"] == "do"


async def test_every_kind_can_be_added_through_the_service(app: Application, agent: Caller) -> None:
    ops = [
        add_fact("a fact"),
        add_directive("a directive"),
        {"op": "add", "kind": "decision", "fields": {
            "text": "chose SurrealDB", "chosen": "SurrealDB", "rationale": "graph+vector",
            "decided_at": "2026-11-01T00:00:00Z"}},
        {"op": "add", "kind": "event", "fields": {
            "text": "migrated", "occurred_at": "2026-11-02T00:00:00Z"}},
        {"op": "add", "kind": "procedure", "fields": {
            "text": "release", "trigger": "release", "steps": [{"text": "tag"}, {"text": "push"}]}},
        {"op": "add", "kind": "task", "fields": {"text": "rotate keys"}},
        {"op": "add", "kind": "lesson", "fields": {
            "text": "pin versions", "situation": "build broke", "insight": "unpinned dep"}},
    ]  # fmt: skip
    created = await commit(app, agent, *ops)
    assert len(created) == 7
    kinds = sorted(v.kind for v in await app.memory.list_memories(agent, limit=50))
    assert kinds == sorted(
        ["fact", "directive", "decision", "event", "procedure", "task", "lesson"]
    )


async def test_invalid_fields_reject_the_whole_proposal_and_store_nothing(
    app: Application, agent: Caller
) -> None:
    result = await app.memory.submit(
        agent, req(add_fact("fine"), add_directive("bad", strength="always"))
    )
    assert result.status == "rejected" and result.decision == "reject"
    errors = [f for f in result.findings if f.severity == "error"]
    assert errors and errors[0].code == "invalid_field" and errors[0].op == 1
    assert await app.memory.list_memories(agent) == []  # all-or-nothing, incl. the valid op
    stored = await app.memory.get_proposal(agent, result.proposal)
    assert stored.status == "rejected"  # the attempt itself is recorded


async def test_service_owned_fields_cannot_be_set_by_the_agent(
    app: Application, agent: Caller
) -> None:
    result = await app.memory.submit(agent, req(add_directive("x", seq=99)))
    assert result.status == "rejected"
    assert any(f.code == "reserved_field" for f in result.findings)


async def test_idempotency_key_returns_the_original_result(app: Application, agent: Caller) -> None:
    first = await app.memory.submit(agent, req(add_directive("once", ref="d"), key="k1"))
    again = await app.memory.submit(agent, req(add_directive("once", ref="d"), key="k1"))
    assert again.duplicate_of_idempotency_key and again.proposal == first.proposal
    assert again.created == first.created
    assert len(await app.memory.list_memories(agent)) == 1


# ---- review flow ----------------------------------------------------------------------


async def test_default_policy_holds_proposals_for_review(
    review_app: Application, human: Caller
) -> None:
    agent = await review_app.actors.caller(kind="agent", name="claude")
    result = await review_app.memory.submit(agent, req(add_directive("wait for me")))
    assert (result.status, result.decision) == ("pending", "review")
    assert await review_app.memory.list_memories(agent) == []
    pending = await review_app.memory.pending(human)
    assert [p.id for p in pending] == [result.proposal]
    tasks = await review_app.memory.store.select("task", {"kind": "review_proposal"})
    assert len(tasks) == 1 and isinstance(tasks[0], Task) and tasks[0].status == "pending"


async def test_approve_commits_and_closes_the_review_task(
    review_app: Application, human: Caller
) -> None:
    agent = await review_app.actors.caller(kind="agent", name="claude")
    submitted = await review_app.memory.submit(agent, req(add_directive("approved", ref="d")))
    approved = await review_app.memory.approve(human, submitted.proposal)
    assert approved.status == "committed"
    view = await review_app.memory.get_memory(agent, approved.created["d"])
    assert view.text == "approved"
    assert await review_app.memory.pending(human) == []
    task = (await review_app.memory.store.select("task", {"kind": "review_proposal"}))[0]
    assert isinstance(task, Task) and task.status == "done"
    with pytest.raises(ProposalStateError):
        await review_app.memory.approve(human, submitted.proposal)


async def test_reject_discards_without_creating_anything(
    review_app: Application, human: Caller
) -> None:
    agent = await review_app.actors.caller(kind="agent", name="claude")
    submitted = await review_app.memory.submit(agent, req(add_directive("no")))
    rejected = await review_app.memory.reject(human, submitted.proposal, "not wanted")
    assert rejected.status == "rejected" and rejected.reason == "not wanted"
    assert await review_app.memory.list_memories(agent) == []
    assert (
        await review_app.memory.get_proposal(human, submitted.proposal)
    ).decided_by == human.actor_id


async def test_approval_revalidates_against_the_current_data(
    review_app: Application, human: Caller
) -> None:
    agent = await review_app.actors.caller(kind="agent", name="claude")
    # a memory exists; a revise proposal waits; meanwhile the memory is retracted
    first = await review_app.memory.submit(agent, req(add_directive("v1", ref="d")))
    mem = (await review_app.memory.approve(human, first.proposal)).created["d"]
    revise = await review_app.memory.submit(
        agent, req({"op": "revise", "memory": str(mem), "fields": {"text": "v2", "rule": "v2"}})
    )
    retract = await review_app.memory.submit(
        agent, req({"op": "retract", "memory": str(mem), "reason": "wrong"})
    )
    await review_app.memory.approve(human, retract.proposal)
    with pytest.raises(InvalidProposalError) as err:
        await review_app.memory.approve(human, revise.proposal)
    assert any(f.code == "not_active" for f in err.value.findings)


async def test_policy_rules_split_by_actor_kind_and_memory_kind(make_app) -> None:
    policy = PolicyConfig(
        default="review",
        rules=[
            PolicyRule(actor_kinds=["human"], decision="auto_commit"),
            PolicyRule(kinds=["fact", "event"], min_trust=0.5, decision="auto_commit"),
        ],
    )
    app = await make_app(policy)
    agent = await app.actors.caller(kind="agent", name="claude")
    human = await app.actors.caller(kind="human", name="owner")
    assert (await app.memory.submit(human, req(add_directive("by human")))).status == "committed"
    assert (await app.memory.submit(agent, req(add_fact("by agent")))).status == "committed"
    assert (await app.memory.submit(agent, req(add_directive("by agent")))).status == "pending"
    mixed = await app.memory.submit(agent, req(add_fact("f2"), add_directive("d2")))
    assert mixed.status == "pending"  # a rule matches only if *every* op fits it


# ---- revising, superseding, retracting ----------------------------------------------


async def test_revise_appends_a_revision_and_keeps_the_old_one_intact(
    app: Application, agent: Caller
) -> None:
    mem = (await commit(app, agent, add_directive("v1", ref="d")))["d"]
    await commit(
        app,
        agent,
        {
            "op": "revise", "memory": str(mem), "fields": {"text": "v2", "rule": "v2"},
            "reason_code": "corrected", "reason": "typo",
        },
    )  # fmt: skip
    view = await app.memory.get_memory(agent, mem)
    assert (view.seq, view.text) == (2, "v2")
    history = await app.memory.history(agent, mem)
    first, second = history.revisions
    assert (first.text, first.lifecycle, first.superseded_by) == (
        "v1",
        "superseded",
        [second.revision],
    )
    assert first.valid_to is not None and second.valid_to is None and second.lifecycle == "active"
    assert first.reasons[0].reason_code == "corrected" and first.reasons[0].reason == "typo"


async def test_revise_unchanged_content_is_an_error(app: Application, agent: Caller) -> None:
    mem = (await commit(app, agent, add_directive("same", ref="d")))["d"]
    result = await app.memory.submit(
        agent, req({"op": "revise", "memory": str(mem), "fields": {"text": "same"}})
    )
    assert result.status == "rejected" and any(f.code == "no_change" for f in result.findings)


async def test_supersede_with_a_new_memory_in_the_same_proposal(
    app: Application, agent: Caller
) -> None:
    old = (await commit(app, agent, add_fact("port is 8000", ref="f")))["f"]
    created = await commit(
        app,
        agent,
        add_fact("port is 8443", ref="new"),
        {"op": "supersede", "new": "new", "target": str(old), "reason_code": "outdated",
         "reason": "moved behind TLS"},
    )  # fmt: skip
    active = await app.memory.list_memories(agent)
    assert [v.memory for v in active] == [created["new"]]  # superseded ones are not current
    gone = await app.memory.get_memory(agent, old)
    assert (gone.status, gone.lifecycle) == ("superseded", "superseded")
    edge = (await app.memory.history(agent, old)).revisions[0]
    assert edge.reasons[0].reason_code == "outdated"
    assert edge.superseded_by == [(await app.memory.get_memory(agent, created["new"])).revision]


async def test_supersede_works_across_kinds(app: Application, agent: Caller) -> None:
    old = (await commit(app, agent, add_directive("use unittest", ref="d")))["d"]
    await commit(
        app,
        agent,
        add_fact("pytest replaced unittest here", ref="f"),
        {"op": "supersede", "new": "f", "target": str(old), "reason_code": "refined"},
    )
    assert (await app.memory.get_memory(agent, old)).status == "superseded"


async def test_a_memory_cannot_be_targeted_twice_or_supersede_itself(
    app: Application, agent: Caller
) -> None:
    mem = (await commit(app, agent, add_directive("x", ref="d")))["d"]
    twice = await app.memory.submit(
        agent,
        req(
            {"op": "revise", "memory": str(mem), "fields": {"text": "y", "rule": "y"}},
            {"op": "retract", "memory": str(mem), "reason": "r"},
        ),
    )
    assert any(f.code == "duplicate_target" for f in twice.findings)
    me = await app.memory.submit(
        agent,
        req({"op": "supersede", "new": str(mem), "target": str(mem), "reason_code": "refined"}),
    )
    assert any(f.code == "self_supersede" for f in me.findings)


async def test_retract_hides_the_memory_and_flags_dependents_stale(
    app: Application, agent: Caller
) -> None:
    created = await commit(app, agent, add_fact("source fact", ref="src"))
    derived = await commit(
        app,
        agent,
        {"op": "add", "ref": "sum", "kind": "event",
         "fields": {"text": "summary built from the fact", "occurred_at": "2026-11-01T00:00:00Z"},
         "derived_from": [str(created["src"])]},
    )  # fmt: skip
    result = await app.memory.submit(
        agent, req({"op": "retract", "memory": str(created["src"]), "reason": "was a tool error"})
    )
    assert result.status == "committed"
    assert any(f.code == "has_dependents" for f in result.findings)
    assert [v.memory for v in await app.memory.list_memories(agent)] == [derived["sum"]]
    assert (await app.memory.get_memory(agent, created["src"])).status == "retracted"
    dependent = await app.memory.get_memory(agent, derived["sum"])
    assert dependent.stale is True
    tasks = await app.memory.store.select("task", {"kind": "review_stale_dependent"})
    assert (
        len(tasks) == 1
        and isinstance(tasks[0], Task)
        and tasks[0].payload["reason"] == "was a tool error"
    )


async def derive(app: Application, agent: Caller, ref: str, *sources: RecordId) -> RecordId:
    created = await commit(
        app,
        agent,
        {"op": "add", "ref": ref, "kind": "event",
         "fields": {"text": f"conclusion {ref}", "occurred_at": "2026-11-01T00:00:00Z"},
         "derived_from": [str(s) for s in sources]},
    )  # fmt: skip
    return created[ref]


async def stale_tasks(app: Application) -> list[Task]:
    rows = await app.memory.store.select("task", {"kind": "review_stale_dependent"})
    return [t for t in rows if isinstance(t, Task)]


async def test_revise_flags_what_was_derived_from_the_old_value(
    app: Application, agent: Caller
) -> None:
    src = (await commit(app, agent, add_fact("the api listens on 8080", ref="src")))["src"]
    child = await derive(app, agent, "child", src)
    result = await app.memory.submit(
        agent,
        req({"op": "revise", "memory": str(src), "fields": {"text": "the api listens on 9090"}}),
    )
    assert result.status == "committed"
    assert any(f.code == "has_dependents" for f in result.findings)
    assert (await app.memory.get_memory(agent, child)).stale is True
    [task] = await stale_tasks(app)
    assert task.payload["change"] == "revised" and task.payload["distance"] == 1


async def test_supersede_flags_dependents_of_the_target_only(
    app: Application, agent: Caller
) -> None:
    made = await commit(
        app, agent, add_fact("port is 8080", ref="old"), add_fact("port is 9090", ref="new")
    )
    on_old = await derive(app, agent, "on_old", made["old"])
    on_new = await derive(app, agent, "on_new", made["new"])
    await commit(
        app,
        agent,
        {"op": "supersede", "new": str(made["new"]), "target": str(made["old"]),
         "reason_code": "outdated"},
    )  # fmt: skip
    assert (await app.memory.get_memory(agent, on_old)).stale is True
    assert (await app.memory.get_memory(agent, on_new)).stale is False
    [task] = await stale_tasks(app)
    assert task.payload["change"] == "superseded"


async def test_a_change_reaches_conclusions_of_conclusions_with_their_distance(
    app: Application, agent: Caller
) -> None:
    src = (await commit(app, agent, add_fact("source", ref="src")))["src"]
    mid = await derive(app, agent, "mid", src)
    leaf = await derive(app, agent, "leaf", mid)
    await commit(app, agent, {"op": "retract", "memory": str(src), "reason": "wrong"})
    assert (await app.memory.get_memory(agent, mid)).stale is True
    assert (await app.memory.get_memory(agent, leaf)).stale is True
    assert sorted(t.payload["distance"] for t in await stale_tasks(app)) == [1, 2]


async def test_only_live_dependents_are_flagged(app: Application, agent: Caller) -> None:
    src = (await commit(app, agent, add_fact("source", ref="src")))["src"]
    gone = await derive(app, agent, "gone", src)
    await commit(app, agent, {"op": "retract", "memory": str(gone), "reason": "no"})
    await commit(
        app, agent, {"op": "revise", "memory": str(src), "fields": {"text": "source, again"}}
    )
    assert await stale_tasks(app) == []


async def test_keep_clears_the_flag_unless_another_review_is_open(
    app: Application, agent: Caller
) -> None:
    a = (await commit(app, agent, add_fact("a", ref="a")))["a"]
    b = (await commit(app, agent, add_fact("b", ref="b")))["b"]
    child = await derive(app, agent, "child", a, b)
    for memory in (a, b):
        await commit(
            app, agent, {"op": "revise", "memory": str(memory), "fields": {"text": "changed"}}
        )
    first, second = await stale_tasks(app)
    await app.tasks.complete(agent, first.id, TaskResult(decision="keep"))  # type: ignore[arg-type]
    assert (await app.memory.get_memory(agent, child)).stale is True  # the other is still open
    await app.tasks.complete(agent, second.id, TaskResult(decision="keep"))  # type: ignore[arg-type]
    assert (await app.memory.get_memory(agent, child)).stale is False


# ---- links, annotations, evidence -------------------------------------------------------


async def test_link_and_annotate(app: Application, agent: Caller) -> None:
    created = await commit(app, agent, add_directive("a", ref="a"), add_directive("b", ref="b"))
    await commit(
        app,
        agent,
        {"op": "link", "relation": "contradicts", "source": str(created["a"]), "target": str(created["b"]),
         "reason": "disagree about unittest"},
        {"op": "annotate", "target": str(created["a"]), "kind": "flag", "text": "needs review"},
    )  # fmt: skip
    edges = await app.memory.store.edges("contradicts")
    assert len(edges) == 1 and edges[0]["reason"] == "disagree about unittest"
    notes = await app.memory.store.select("annotation")
    assert len(notes) == 1 and isinstance(notes[0], Annotation) and notes[0].text == "needs review"


async def test_promoted_to_must_go_from_a_lesson_to_a_directive_or_procedure(
    app: Application, agent: Caller
) -> None:
    created = await commit(
        app,
        agent,
        {"op": "add", "ref": "l", "kind": "lesson",
         "fields": {"text": "pin deps", "situation": "s", "insight": "i"}},
        add_directive("pin deps", ref="d"),
        add_fact("a fact", ref="f"),
    )  # fmt: skip
    bad = await app.memory.submit(
        agent,
        req(
            {
                "op": "link",
                "relation": "promoted_to",
                "source": str(created["f"]),
                "target": str(created["d"]),
            }
        ),
    )
    assert any(f.code == "bad_link" for f in bad.findings)
    await commit(
        app, agent,
        {"op": "link", "relation": "promoted_to", "source": str(created["l"]), "target": str(created["d"])},
    )  # fmt: skip
    assert len(await app.memory.store.edges("promoted_to")) == 1


async def test_quoted_evidence_must_occur_in_the_episode(app: Application, agent: Caller) -> None:
    ep = await app.memory.record_episode(
        agent, session="s1", role="user", content="Please always use  pytest\nfor tests."
    )
    ok = await app.memory.submit(
        agent,
        req(
            {**add_directive("use pytest", ref="d"),
             "evidence": [{"episode": str(ep), "quote": "ALWAYS use pytest for tests"}]}
        ),  # whitespace/case-insensitive
    )  # fmt: skip
    assert ok.status == "committed"
    rev = (await app.memory.get_memory(agent, ok.created["d"])).revision
    edges = await app.memory.store.edges("derived_from", source=rev)
    assert [e["out"] for e in edges] == [ep]
    bad = await app.memory.submit(
        agent,
        req(
            {
                **add_directive("never use unittest"),
                "evidence": [{"episode": str(ep), "quote": "never"}],
            }
        ),
    )
    assert bad.status == "rejected" and any(f.code == "grounding_failed" for f in bad.findings)
    missing = await app.memory.submit(
        agent, req({**add_directive("z"), "evidence": [{"episode": "episode:nope"}]})
    )
    assert any(f.code == "unknown_episode" for f in missing.findings)


async def test_a_quote_alone_is_resolved_against_recent_episodes(
    app: Application, agent: Caller
) -> None:
    said = await app.memory.record_episode(
        agent, session="s1", role="user", content="From now on always use pytest for tests."
    )
    await app.memory.record_episode(
        agent, session="s1", role="assistant", content="Understood: always use pytest for tests."
    )
    ok = await app.memory.submit(
        agent,
        req({**add_directive("use pytest", ref="d"), "evidence": [{"quote": "always use pytest"}]}),
    )
    assert ok.status == "committed"
    rev = (await app.memory.get_memory(agent, ok.created["d"])).revision
    edges = await app.memory.store.edges("derived_from", source=rev)
    assert [e["out"] for e in edges] == [said]  # what the person said, not the reply
    bad = await app.memory.submit(
        agent, req({**add_directive("z"), "evidence": [{"quote": "never said this"}]})
    )
    assert bad.status == "rejected" and any(f.code == "grounding_failed" for f in bad.findings)


async def test_a_quote_outside_the_match_window_is_not_found(
    app: Application, agent: Caller
) -> None:
    await app.memory.record_episode(agent, session="s1", role="user", content="use ruff please")
    app.memory.validator.episodes.match_window_hours = 0
    result = await app.memory.submit(
        agent, req({**add_directive("use ruff"), "evidence": [{"quote": "use ruff"}]})
    )
    assert any(f.code == "grounding_failed" for f in result.findings)


async def test_a_held_proposal_keeps_the_episode_it_resolved(
    app: Application, agent: Caller
) -> None:
    ep = await app.memory.record_episode(
        agent, session="s1", role="user", content="deploys happen on thursdays"
    )
    app.memory.policy.config.default = "review"  # type: ignore[attr-defined]
    held = await app.memory.submit(
        agent,
        req({**add_fact("deploys happen on thursdays"), "evidence": [{"quote": "on thursdays"}]}),
    )
    assert held.status == "pending"
    stored = await app.memory.store.get(held.proposal)  # type: ignore[arg-type]
    assert str(ep) in str(stored.model_dump())  # type: ignore[union-attr]


async def test_unused_episodes_expire_but_cited_ones_stay(app: Application, agent: Caller) -> None:
    from datetime import timedelta

    cited = await app.memory.record_episode(
        agent, session="s1", role="user", content="remember: backups run nightly"
    )
    unused = await app.memory.record_episode(
        agent, session="s1", role="user", content="small talk about the weather"
    )
    await commit(
        app, agent, {**add_fact("backups run nightly"), "evidence": [{"quote": "backups run"}]}
    )
    real_now = app.memory.now
    app.memory.now = lambda: real_now() + timedelta(days=30)  # type: ignore[method-assign]
    app.memory._last_prune = None  # type: ignore[attr-defined]
    await app.memory.record_episode(agent, session="s2", role="user", content="a new message")
    assert await app.memory.store.get(unused) is None
    assert await app.memory.store.get(cited) is not None


async def test_rejections_tell_the_agent_how_to_retry(app: Application, agent: Caller) -> None:
    bad = await app.memory.submit(
        agent,
        req({"op": "add", "kind": "procedure", "fields": {"text": "release", "steps": ["tag it"]}}),
    )
    hint = next(f for f in bad.findings if f.code == "fields_hint")
    assert "trigger" in hint.message and "steps" in hint.message  # the kind's own fields
    ghost = await app.memory.submit(
        agent, req({"op": "annotate", "target": "memory:made_up", "text": "x"})
    )
    assert any("op `add`" in f.message for f in ghost.findings)  # annotate is not how you store
    unscoped = await app.memory.submit(agent, req(add_directive("be brief", ref="d")))
    warning = next(f for f in unscoped.findings if f.code == "unscoped_directive")
    assert str(unscoped.created["d"]) in warning.message and "revise" in warning.message


async def test_similar_and_duplicate_memories_are_reported_as_advice(
    app: Application, agent: Caller
) -> None:
    first = await commit(app, agent, add_directive("Use pytest instead of unittest", ref="d"))
    dup = await app.memory.submit(agent, req(add_directive("use pytest instead of unittest")))
    assert dup.status == "committed"  # advice, not an error
    flagged = [f for f in dup.findings if f.code == "possible_duplicate"]
    assert flagged and flagged[0].data["memory"] == str(first["d"])
    related = await app.memory.submit(
        agent, req(add_directive("use pytest instead of unittest for tests"))
    )
    assert any(f.code == "similar_memory" for f in related.findings)
    unrelated = await app.memory.submit(agent, req(add_directive("serial ports live in /dev")))
    assert not [f for f in unrelated.findings if f.code in ("similar_memory", "possible_duplicate")]


# ---- visibility and ownership ----------------------------------------------------------


async def test_other_owners_memories_are_invisible_and_untouchable(
    app: Application, agent: Caller
) -> None:
    other_owner = await app.actors.ensure_owner("user", "alice")
    alice = await app.actors.caller(kind="human", name="alice", owner=other_owner)
    mem = (await commit(app, alice, add_directive("alice only", ref="d")))["d"]
    with pytest.raises(NotFoundError):
        await app.memory.get_memory(agent, mem)
    assert await app.memory.list_memories(agent) == []
    result = await app.memory.submit(
        agent, req({"op": "retract", "memory": str(mem), "reason": "not yours"})
    )
    assert result.status == "rejected" and any(f.code == "unknown_memory" for f in result.findings)


async def test_global_memories_are_visible_to_everyone_but_only_the_owner_may_change_them(
    app: Application, agent: Caller
) -> None:
    mem = (await commit(app, agent, add_directive("global rule", ref="d")))["d"]
    other_owner = await app.actors.ensure_owner("user", "alice")
    alice = await app.actors.caller(kind="human", name="alice", owner=other_owner)
    assert (await app.memory.get_memory(alice, mem)).text == "global rule"
    result = await app.memory.submit(
        alice, req({"op": "retract", "memory": str(mem), "reason": "mine now"})
    )
    assert result.status == "rejected" and any(
        f.code == "permission_denied" for f in result.findings
    )


# ---- concurrency ---------------------------------------------------------------------


async def test_concurrent_revisions_never_corrupt_the_history(
    app: Application, agent: Caller
) -> None:
    mem = (await commit(app, agent, add_directive("v0", ref="d")))["d"]

    async def revise(n: int) -> str:
        try:
            r = await app.memory.submit(
                agent,
                req(
                    {
                        "op": "revise",
                        "memory": str(mem),
                        "fields": {"text": f"v{n}", "rule": f"v{n}"},
                    }
                ),
            )
            return r.status
        except ConflictError:
            return "conflict"

    outcomes = await asyncio.gather(*(revise(n) for n in range(1, 6)))
    committed = outcomes.count("committed")
    assert committed >= 1 and set(outcomes) <= {"committed", "conflict", "rejected"}
    history = await app.memory.history(agent, mem)
    revs = history.revisions
    assert len(revs) == 1 + committed  # one revision per success, none lost or duplicated
    assert [r.seq for r in revs] == list(range(1, len(revs) + 1))
    assert [r.lifecycle for r in revs[:-1]] == ["superseded"] * (len(revs) - 1)
    assert revs[-1].lifecycle == "active"
    assert (await app.memory.get_memory(agent, mem)).revision == revs[-1].revision


async def test_a_memory_can_be_linked_in_the_proposal_that_adds_it(
    app: Application, agent: Caller, remember
) -> None:
    from ontyra.models.proposals import AddMemory, LinkMemories, ProposalRequest

    old = await remember("directive", "pay suppliers within 30 days", strength="must")
    result = await app.memory.submit(
        agent,
        ProposalRequest(
            ops=[
                AddMemory(
                    kind="directive",
                    ref="new",
                    fields={"text": "pay suppliers on day 45", "strength": "must", "rule": "x"},
                ),
                LinkMemories(relation="contradicts", source="new", target=old),
            ]
        ),
    )
    assert result.status == "committed", result.findings


# ---- credentials on the way in ---------------------------------------------------------


KEY = "sk-live-0123456789abcdefghijklmnop"


def lesson(text: str) -> dict[str, Any]:
    return {
        "op": "add",
        "kind": "lesson",
        "fields": {"text": text, "situation": "deploying", "insight": "keep keys out of repos"},
    }


async def test_a_credential_in_a_memory_is_masked_before_storing(
    app: Application, agent: Caller
) -> None:
    result = await app.memory.submit(agent, req(lesson(f"the deploy key is {KEY}")))
    assert result.status == "committed", result.findings
    notes = [f for f in result.findings if f.code == "secret_redacted"]
    assert notes and notes[0].data["rule"] == "openai-key"
    assert "redaction" in notes[0].message  # the caller learns how to override
    stored = [m for m in await app.memory.list_memories(agent) if m.text.startswith("the deploy")]
    assert stored and KEY not in stored[0].text and "sk-l…[redacted]" in stored[0].text


async def test_redaction_can_be_turned_off_for_a_false_positive(
    app: Application, agent: Caller
) -> None:
    request = ProposalRequest.model_validate(
        {"ops": [lesson(f"the fixture key is {KEY}")], "redaction": "off"}
    )
    result = await app.memory.submit(agent, request)
    assert result.status == "committed", result.findings
    assert not [f for f in result.findings if f.code == "secret_redacted"]
    stored = [m for m in await app.memory.list_memories(agent) if m.text.startswith("the fixture")]
    assert stored and KEY in stored[0].text


# ---- the two intents: correct and forget -----------------------------------------------


async def test_correct_only_needs_the_fields_that_change(app: Application, agent: Caller) -> None:
    from ontyra.models.proposals import CorrectionRequest

    created = await app.memory.submit(agent, req(add_directive("run the tests with pytest")))
    memory = created.created["op0"]
    fixed = await app.memory.correct(
        agent, memory, CorrectionRequest(fields={"text": "run the tests with pytest -q"})
    )
    assert fixed.status == "committed", fixed.findings
    view = await app.memory.get_memory(agent, memory)
    assert view.text == "run the tests with pytest -q"
    assert view.content["rule"] == "run the tests with pytest"  # what was not sent survives


async def test_forget_retracts_what_is_anchored_under_a_path(
    app: Application, agent: Caller
) -> None:
    from ontyra.models.proposals import ForgetRequest

    await app.memory.submit(
        agent,
        req(
            add_directive(
                "pin the toolchain in CI",
                anchors=[{"uri": "file://m/proj/tools", "match": "subtree"}],
            )
        ),
    )
    result = await app.memory.forget(
        agent, ForgetRequest(uri="file://m/proj/tools", reason="the toolchain moved")
    )
    assert result.status == "committed" and len(result.forgotten) == 1
    active = [
        m for m in await app.memory.list_memories(agent) if m.text == "pin the toolchain in CI"
    ]
    assert active == []


async def test_forget_needs_exactly_one_target() -> None:
    from pydantic import ValidationError

    from ontyra.models.proposals import ForgetRequest

    with pytest.raises(ValidationError):
        ForgetRequest(reason="because")
    with pytest.raises(ValidationError):
        ForgetRequest(memory=RecordId("memory", "abc"), uri="file://m/proj", reason="both")


async def test_forget_finds_what_is_anchored_whichever_way_the_path_is_written(
    app: Application, agent: Caller
) -> None:
    from ontyra.models.proposals import ForgetRequest

    for n, target in enumerate(
        ("/proj/tools", "file:///proj/tools", "FILE://LOCALHOST/proj/tools/")
    ):
        await app.memory.submit(
            agent,
            req(
                add_directive(
                    f"pin the toolchain in CI {n}",
                    anchors=[{"uri": "file:///proj/tools", "match": "subtree"}],
                )
            ),
        )
        result = await app.memory.forget(agent, ForgetRequest(uri=target, reason="moved"))
        assert result.status == "committed" and len(result.forgotten) == 1, target


def test_a_forget_path_is_recorded_against_the_declared_machine() -> None:
    from ontyra.models.proposals import ForgetRequest
    from ontyra.services.anchors import forgotten_under

    bare = forgotten_under(ForgetRequest(uri="/home/me/proj", reason="x"), "Box-1")
    assert bare.uri == "file://box-1/home/me/proj"
    by_id = ForgetRequest(memory=RecordId("memory", "a"), reason="x")
    assert forgotten_under(by_id, "box-1") is by_id


# ---- listing by path: what applies to one workspace ------------------------------------


async def test_listing_by_path_keeps_the_subtree_and_not_a_lookalike(
    app: Application, agent: Caller
) -> None:
    for text, uri in (
        ("the api keys live in the vault", "file:///proj/ledger"),
        ("the ledger backup runs nightly", "file:///proj/ledger/sub"),
        ("the old ledger is read-only", "file:///proj/ledger-old"),
        ("the wiki is elsewhere", "file:///other/wiki"),
        ("this rule holds everywhere", None),
    ):
        ops = add_directive(text, anchors=[{"uri": uri, "match": "subtree"}] if uri else [])
        await app.memory.submit(agent, req(ops))

    under = await app.memory.list_memories(agent, uri="file:///proj/ledger")
    assert sorted(v.text for v in under) == [
        "the api keys live in the vault",
        "the ledger backup runs nightly",
    ]
    # A bare path and the anchor as stored name the same place.
    bare = await app.memory.list_memories(agent, uri="/proj/ledger")
    assert sorted(v.text for v in bare) == sorted(v.text for v in under)
    # Unanchored memories ("everywhere") are not part of any path.
    assert all(v.text != "this rule holds everywhere" for v in under)


async def test_an_agents_claim_of_success_backed_only_by_its_own_reply_is_flagged(
    app: Application, agent: Caller, human: Caller
) -> None:
    said = await app.memory.record_episode(
        agent, session="w1", role="user", content="please run the migration on staging"
    )
    replied = await app.memory.record_episode(
        agent, session="w1", role="assistant", content="The migration passed on staging."
    )

    def event(text: str, **extra: object) -> dict[str, object]:
        return {
            "op": "add",
            "kind": "event",
            "ref": "e",
            "fields": {"text": text, "occurred_at": "2026-12-01T00:00:00Z"},
            **extra,
        }

    claim = "The migration passed on staging"
    own = await app.memory.submit(
        agent, req(event(claim, evidence=[{"episode": str(replied), "quote": claim}]))
    )
    assert "work_claim_unverified" in [f.code for f in own.findings]
    assert own.status == "committed"  # advice only
    bare = await app.memory.submit(agent, req(event(claim)))
    assert "work_claim_unverified" in [f.code for f in bare.findings]
    # what a person said, a cited source, a person writing it, or no claim of success: no warning
    person = await app.memory.submit(
        agent,
        req(
            event(
                "Staging migration was completed",
                evidence=[{"episode": str(said), "quote": "run the migration on staging"}],
            )
        ),
    )
    sourced = await app.memory.submit(
        agent,
        req(event(claim, evidence=[{"source": {"uri": "file:///logs/ci.txt", "quote": "ok"}}])),
    )
    by_human = await app.memory.submit(human, req(event(claim)))
    plain = await app.memory.submit(agent, req(event("Ran the migration on staging")))
    for result in (person, sourced, by_human, plain):
        assert "work_claim_unverified" not in [f.code for f in result.findings], result.findings
