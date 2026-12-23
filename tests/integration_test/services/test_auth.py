"""Accounts, credentials, and what each may see and change (multi-user mode)."""

from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from ontyra.app import Application
from ontyra.config import AuthSettings
from ontyra.models import PolicyConfig, RecordId
from ontyra.models.auth import Limits
from ontyra.models.decision import Judgement
from ontyra.models.ontology_change import ChangeRequest
from ontyra.models.proposals import ProposalRequest
from ontyra.models.recall import RecallRequest, RecallSettings, SearchRequest
from ontyra.models.search import RecallTrace, SearchDoc
from ontyra.ports.storage import Hit
from ontyra.services import Caller, Principal, errors
from ontyra.services.indexing import doc_id
from ontyra.services.memory_sharing import MemorySharing
from ontyra.services.recall_fusion import FusionRecallService

ADMIN_TOKEN = "admin-token-for-tests-0123456789"


def directive(text: str) -> dict[str, object]:
    return {
        "op": "add",
        "kind": "directive",
        "fields": {"text": text, "strength": "must", "rule": text, "scope": "universal"},
    }


async def accept(sharing: MemorySharing, caller: Caller, memory: RecordId) -> None:
    await sharing.accept(caller, memory, (await sharing.get(caller, memory)).revision)


def request(text: str, **extra: object) -> ProposalRequest:
    return ProposalRequest.model_validate({"ops": [directive(text)], **extra})


@pytest.fixture
async def multi(make_app) -> Application:
    app: Application = await make_app(
        PolicyConfig(default="auto_commit"),
        auth=AuthSettings(multi_user=True, admin_token=SecretStr(ADMIN_TOKEN)),
    )
    await app.auth.bootstrap()
    return app


async def as_user(
    app: Application,
    user: str,
    cred: str,
    kind: str = "human",
    permissions: list[str] | None = None,
) -> Caller:
    """An account (created once) with a credential, authenticated like a request would be."""
    if not any(u.name == user for u in await app.auth.list_users()):
        await app.auth.create_user(user, permissions or [])
    _, token = await app.auth.issue_credential(user, cred, kind)
    principal = await app.auth.authenticate(token)
    assert principal is not None
    return await app.auth.caller(principal, label="ignored", kind="ignored", harness=None)


async def test_the_bootstrap_admin_authenticates_and_a_wrong_token_does_not(
    multi: Application,
) -> None:
    principal = await multi.auth.authenticate(ADMIN_TOKEN)
    assert principal is not None and principal.user is not None
    assert principal.user.name == "admin"
    assert await multi.auth.authenticate("nope") is None
    assert await multi.auth.authenticate(None) is None
    admin = await multi.auth.caller(principal, label="x", kind="agent", harness=None)
    assert admin.actor.kind == "human" and admin.has("admin") and admin.has("global_write")


async def test_multi_user_mode_needs_an_admin_token() -> None:
    with pytest.raises(ValueError, match="ADMIN_TOKEN"):
        AuthSettings(multi_user=True)
    with pytest.raises(ValueError, match="32 characters"):
        AuthSettings(token=SecretStr("short"))


async def test_shared_token_actor_kind_is_server_controlled(make_app) -> None:
    app: Application = await make_app(
        auth=AuthSettings(
            token=SecretStr("shared-token-for-tests-0123456789"),
            single_user_kind="agent",
        )
    )
    principal = await app.auth.authenticate("shared-token-for-tests-0123456789")
    assert principal is not None
    caller = await app.auth.caller(
        principal,
        label="claimed-human",
        kind="human",
        harness="test",
    )
    assert caller.actor.kind == "agent"


async def test_the_agent_token_makes_its_holder_an_agent_whatever_it_claims(make_app) -> None:
    person, agent = "person-token-for-tests-0123456789", "agent-token-for-tests-0123456789"
    app: Application = await make_app(
        auth=AuthSettings(token=SecretStr(person), agent_token=SecretStr(agent))
    )
    assert app.auth.required
    as_agent = await app.auth.authenticate(agent)
    as_person = await app.auth.authenticate(person)
    assert as_agent is not None and as_person is not None
    claimed = await app.auth.caller(as_agent, label="me", kind="human", harness="test")
    assert claimed.actor.kind == "agent"
    own = await app.auth.caller(as_person, label="me", kind="agent", harness="test")
    assert own.actor.kind == "human"
    assert await app.auth.authenticate("other-token-for-tests-0123456789") is None


async def test_the_agent_token_is_checked_at_start() -> None:
    agent = SecretStr("agent-token-for-tests-0123456789")
    with pytest.raises(ValueError, match=r"needs auth\.token"):
        AuthSettings(agent_token=agent)
    with pytest.raises(ValueError, match="must differ"):
        AuthSettings(token=agent, agent_token=agent)
    with pytest.raises(ValueError, match="single-user mode"):
        AuthSettings(
            multi_user=True,
            admin_token=SecretStr("admin-token-for-tests-0123456789"),
            agent_token=agent,
        )
    with pytest.raises(ValueError, match="32 characters"):
        AuthSettings(
            token=SecretStr("person-token-for-tests-0123456789"), agent_token=SecretStr("short")
        )
    blank = AuthSettings(token=SecretStr("person-token-for-tests-0123456789"), agent_token="")  # type: ignore[arg-type]
    assert blank.agent_token is None


async def test_one_account_has_several_credentials_with_their_own_kind(multi: Application) -> None:
    me = await as_user(multi, "alice", "me", "human")
    codex = await as_user(multi, "alice", "codex", "agent")
    assert me.owner == codex.owner != RecordId("owner", "global")
    assert (me.actor.kind, codex.actor.kind) == ("human", "agent")
    assert me.actor_id != codex.actor_id
    assert codex.actor.name == "alice.codex"


async def test_a_revoked_credential_or_disabled_account_stops_working(multi: Application) -> None:
    await multi.auth.create_user("bob", [])
    cred, token = await multi.auth.issue_credential("bob", "laptop", "human")
    assert await multi.auth.authenticate(token) is not None
    assert cred.id is not None
    await multi.auth.revoke_credential(cred.id)
    assert await multi.auth.authenticate(token) is None
    _, token2 = await multi.auth.issue_credential(
        "bob", "laptop", "human"
    )  # the name is free again
    assert await multi.auth.authenticate(token2) is not None
    await multi.auth.update_user("bob", disabled=True)
    assert await multi.auth.authenticate(token2) is None


async def test_credential_names_are_unique_per_account_and_tokens_are_not_stored(
    multi: Application,
) -> None:
    await multi.auth.create_user("carol", [])
    cred, token = await multi.auth.issue_credential("carol", "claude", "agent")
    with pytest.raises(errors.ConflictError):
        await multi.auth.issue_credential("carol", "claude", "agent")
    assert token not in cred.model_dump_json() and token.startswith("ont_")
    assert cred.token_hash != token and cred.token_hint == token[-4:]


async def test_accounts_cannot_see_each_others_memories(multi: Application) -> None:
    alice = await as_user(multi, "alice", "me")
    bob = await as_user(multi, "bob", "me")
    result = await multi.memory.submit(alice, request("alice only"))
    assert result.status == "committed"
    assert [m.text for m in await multi.memory.list_memories(alice)] == ["alice only"]
    assert await multi.memory.list_memories(bob) == []
    with pytest.raises(errors.NotFoundError):
        await multi.memory.get_memory(bob, next(iter(result.created.values())))


async def test_session_passage_grant_cannot_bypass_episode_access(multi: Application) -> None:
    alice = await as_user(multi, "alice", "me")
    bob = await as_user(multi, "bob", "me")
    episode = await multi.memory.record_episode(
        alice, session="alice-session", role="user", content="Private session evidence."
    )
    result = await multi.memory.index_session_passages(alice, [episode])
    assert result.status == "committed"
    passage = next(iter(result.created.values()))

    with pytest.raises(errors.InvalidRequestError, match="standalone revision"):
        await multi.memory.sharing.grant(alice, passage, "bob")
    with pytest.raises(errors.NotFoundError):
        await multi.memory.sharing.get(bob, passage)


@pytest.mark.parametrize("include_shared", [False, True])
async def test_shared_ranking_rechecks_revocation_before_delivery(
    multi: Application, monkeypatch: pytest.MonkeyPatch, include_shared: bool
) -> None:
    alice = await as_user(multi, "alice", "me")
    bob = await as_user(multi, "bob", "me")
    result = await multi.memory.submit(alice, request("use the quasar key"))
    memory = next(iter(result.created.values()))
    sharing = multi.recall.sharing
    await sharing.grant(alice, memory, "bob")
    await accept(sharing, bob, memory)
    read = sharing.get

    async def revoke_after_read(caller: Caller, rid: RecordId):
        item = await read(caller, rid)
        await sharing.revoke(alice, rid, "bob")
        return item

    monkeypatch.setattr(sharing, "get", revoke_after_read)
    reranker = AsyncMock()
    monkeypatch.setattr(multi.recall, "reranker", reranker)
    pack = await multi.recall.recall(
        bob,
        RecallRequest(
            query="quasar", shared_only=not include_shared, include_shared=include_shared
        ),
    )
    assert pack.silent
    if include_shared:
        assert pack.trace is not None
        trace = await multi.recall.store.get(pack.trace)
        assert isinstance(trace, RecallTrace)
        assert str(memory) not in trace.model_dump_json() and not trace.items
    else:
        assert pack.trace is None
    reranker.rerank.assert_not_awaited()


async def test_combined_retrieval_keeps_grants_out_of_models_and_traces(
    make_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    app: Application = await make_app(
        auth=AuthSettings(multi_user=True, admin_token=SecretStr(ADMIN_TOKEN)),
        recall=RecallSettings(engine="fusion"),
    )
    await app.auth.bootstrap()
    alice = await as_user(app, "alice", "me")
    bob = await as_user(app, "bob", "me")
    recall = app.recall
    assert isinstance(recall, FusionRecallService)
    owned_text = "rotate quasar using the owned register"
    shared_text = "rotate quasar using the approved handover"
    revoked_text = "rotate quasar using the withdrawn register"
    owned = next(iter((await app.memory.submit(bob, request(owned_text))).created.values()))
    shared = next(iter((await app.memory.submit(alice, request(shared_text))).created.values()))
    revoked = next(iter((await app.memory.submit(alice, request(revoked_text))).created.values()))
    revoked_view = await app.memory.get_memory(alice, revoked)
    owned_view = await app.memory.get_memory(bob, owned)
    owned_doc = await recall.store.get(doc_id(owned_view.revision))
    assert isinstance(owned_doc, SearchDoc)
    await recall.sharing.grant(alice, shared, "bob")
    await recall.sharing.grant(alice, revoked, "bob")
    await accept(recall.sharing, bob, shared)
    await accept(recall.sharing, bob, revoked)

    async def revoke_during_rerank(query: str, texts: list[str]) -> list[float]:
        assert texts == [owned_doc.text]
        await recall.sharing.revoke(alice, revoked, "bob")
        return [1.0]

    reranker = AsyncMock()
    reranker.rerank.side_effect = revoke_during_rerank
    judge = AsyncMock()
    judge.judge.return_value = Judgement(scores=[1.0], none=0.0, model="test")
    monkeypatch.setattr(recall, "reranker", reranker)
    monkeypatch.setattr(recall, "decider", judge)
    query = "rotate quasar"
    pack = await recall.recall(bob, RecallRequest(query=query, include_shared=True, gate=False))
    assert [item.memory for item in pack.items()] == [owned, shared]
    assert [item.memory for item in pack.context] == [shared]
    reranker.rerank.assert_awaited_once_with(query, [owned_doc.text])
    judge.judge.assert_awaited_once()
    assert judge.judge.await_args.args[1] == [owned_doc.text]
    assert pack.trace is not None
    trace = await recall.store.get(pack.trace)
    assert isinstance(trace, RecallTrace)
    assert [item["memory"] for item in trace.items] == [str(owned)]
    assert trace.request == {"include_shared": True}
    for canary in (
        str(shared),
        str(revoked),
        str(revoked_view.revision),
        shared_text,
        revoked_text,
    ):
        assert canary not in trace.model_dump_json()
    for canary in (str(revoked), str(revoked_view.revision), revoked_text):
        assert canary not in pack.model_dump_json()

    found = await app.explore.search(bob, SearchRequest(query=query, include_shared=True))
    assert [hit.memory for hit in found.hits] == [owned, shared]
    assert revoked_text not in found.model_dump_json()
    assert reranker.rerank.await_count == 2
    assert reranker.rerank.await_args.args[1] == [owned_doc.text]

    await recall.sharing.revoke(alice, shared, "bob")
    after = await recall.recall(bob, RecallRequest(query=query, include_shared=True, gate=False))
    assert [item.memory for item in after.items()] == [owned]
    assert reranker.rerank.await_args.args[1] == [owned_doc.text]
    assert judge.judge.await_args.args[1] == [owned_doc.text]


async def test_a_search_hit_does_not_authorize_a_private_revision(
    multi: Application, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = await as_user(multi, "alice", "me")
    bob = await as_user(multi, "bob", "me")
    result = await multi.memory.submit(alice, request("rotate the private quasar key"))
    private = await multi.memory.get_memory(alice, next(iter(result.created.values())))
    monkeypatch.setattr(
        multi.recall.store,
        "search_text",
        AsyncMock(
            side_effect=lambda *args, **kwargs: (
                [] if kwargs["reference"] else [Hit(private.revision, 1.0)]
            )
        ),
    )
    ranker = AsyncMock()
    ranker.rerank.return_value = [1.0]
    monkeypatch.setattr(multi.recall, "reranker", ranker)
    query = RecallRequest(query="rotate quasar key", gate=False, preview=True)

    denied = await multi.recall.recall(bob, query)
    assert denied.silent and not denied.items()
    ranker.rerank.assert_not_awaited()
    allowed = await multi.recall.recall(alice, query)
    assert [item.memory for item in allowed.items()] == [private.memory]
    ranker.rerank.assert_awaited_once()


async def test_the_global_memory_is_readable_by_all_and_writable_only_with_permission(
    multi: Application,
) -> None:
    writer = await as_user(multi, "writer", "me", permissions=["global_write"])
    reader = await as_user(multi, "reader", "me")
    shared = await multi.memory.submit(writer, request("team rule", space="global"))
    assert shared.status == "committed"
    assert [m.text for m in await multi.memory.list_memories(reader)] == ["team rule"]
    denied = await multi.memory.submit(reader, request("sneaky", space="global"))
    assert denied.status == "rejected"
    assert any(f.code == "permission_denied" for f in denied.findings)
    # and the reader cannot change what the writer put there
    rid = next(iter(shared.created.values()))
    attempt = ProposalRequest.model_validate(
        {"ops": [{"op": "retract", "memory": str(rid), "reason": "no"}]}
    )
    assert (await multi.memory.submit(reader, attempt)).status == "rejected"


async def test_an_agent_credential_is_held_and_only_a_human_of_the_owner_approves(
    make_app,
) -> None:
    app: Application = await make_app(
        PolicyConfig(default="review"),
        auth=AuthSettings(multi_user=True, admin_token=SecretStr(ADMIN_TOKEN)),
    )
    await app.auth.bootstrap()
    me = await as_user(app, "alice", "me", "human")
    codex = await as_user(app, "alice", "codex", "agent")
    other = await as_user(app, "bob", "me", "human")
    held = await app.memory.submit(codex, request("pending thing"))
    assert held.status == "pending"
    assert [p.id for p in await app.memory.pending(me)] == [held.proposal]
    assert await app.memory.pending(other) == []
    with pytest.raises(errors.NotFoundError):
        await app.memory.get_proposal(other, held.proposal)
    with pytest.raises(errors.PermissionDeniedError):
        await app.memory.approve(codex, held.proposal)  # an agent never reviews
    with pytest.raises(errors.PermissionDeniedError):
        await app.memory.approve(other, held.proposal)  # nor someone else's human
    assert (await app.memory.approve(me, held.proposal)).status == "committed"
    assert [m.text for m in await app.memory.list_memories(me)] == ["pending thing"]


async def test_global_proposals_are_reviewed_by_global_writers_only(make_app) -> None:
    app: Application = await make_app(
        PolicyConfig(default="review"),
        auth=AuthSettings(multi_user=True, admin_token=SecretStr(ADMIN_TOKEN)),
    )
    await app.auth.bootstrap()
    writer = await as_user(app, "writer", "me", "human", ["global_write"])
    writer_agent = await as_user(app, "writer", "codex", "agent")
    plain = await as_user(app, "plain", "me", "human")
    held = await app.memory.submit(writer_agent, request("shared advice", space="global"))
    assert held.status == "pending"
    assert [p.id for p in await app.memory.pending(writer)] == [held.proposal]
    assert await app.memory.pending(plain) == []
    with pytest.raises(errors.PermissionDeniedError):
        await app.memory.approve(plain, held.proposal)
    assert (await app.memory.approve(writer, held.proposal)).status == "committed"
    assert [m.text for m in await app.memory.list_memories(plain)] == ["shared advice"]


async def test_the_ontology_is_shared_so_changing_it_needs_global_write(multi: Application) -> None:
    plain = await as_user(multi, "plain", "me", "human")
    writer = await as_user(multi, "writer", "me", "human", ["global_write"])
    define = ChangeRequest.model_validate(
        {"change": {"op": "define", "concept": {"label": "thing"}}, "rationale": "needed"}
    )
    held = await multi.ontology_changes.propose(plain, define)
    assert held.status == "pending"  # even a human without permission only proposes
    with pytest.raises(errors.PermissionDeniedError):
        await multi.ontology_changes.approve(plain, held.id)
    assert (await multi.ontology_changes.approve(writer, held.id)).status == "applied"


async def test_ontology_auto_apply_and_queues_remain_tenant_scoped(multi: Application) -> None:
    alice = await as_user(multi, "alice-onto", "me", "human")
    bob = await as_user(multi, "bob-onto", "me", "human")
    writer = await as_user(multi, "ontology-writer", "me", "human", ["global_write"])
    multi.ontology_changes.auto_apply = {"define"}
    alice_change = await multi.ontology_changes.propose(
        alice,
        ChangeRequest.model_validate(
            {
                "change": {"op": "define", "concept": {"label": "Alice private proposal"}},
                "rationale": "alice rationale",
            }
        ),
    )
    bob_change = await multi.ontology_changes.propose(
        bob,
        ChangeRequest.model_validate(
            {
                "change": {"op": "define", "concept": {"label": "Bob private proposal"}},
                "rationale": "bob rationale",
            }
        ),
    )
    assert alice_change.status == bob_change.status == "pending"
    assert [c.id for c in await multi.ontology_changes.pending(alice)] == [alice_change.id]
    assert [c.id for c in await multi.ontology_changes.pending(bob)] == [bob_change.id]
    assert {c.id for c in await multi.ontology_changes.pending(writer)} == {
        alice_change.id,
        bob_change.id,
    }


async def test_single_user_mode_has_no_accounts() -> None:
    from ontyra.services import AuthService

    auth = AuthService(None, None, None, token="x" * 20)  # type: ignore[arg-type]
    assert auth.required and not auth.multi_user
    assert await auth.authenticate("x" * 20) == Principal(kind="human")
    assert await auth.authenticate("y" * 20) is None
    with pytest.raises(errors.NotFoundError):
        await auth.list_users()


async def test_bootstrap_repairs_a_locked_out_admin(multi: Application) -> None:
    await multi.auth.update_user("admin", permissions=[], disabled=True)
    assert await multi.auth.authenticate(ADMIN_TOKEN) is None  # locked out
    await multi.auth.bootstrap()  # what a daemon start does
    principal = await multi.auth.authenticate(ADMIN_TOKEN)
    assert principal is not None and principal.user is not None
    caller = await multi.auth.caller(principal, label="x", kind="human", harness=None)
    assert caller.has("admin") and caller.has("global_write")


@pytest.mark.parametrize("how", ["retire", "disable"])
async def test_an_account_taken_out_of_use_shares_nothing(multi: Application, how: str) -> None:
    alice = await as_user(multi, "alice", "me")
    bob = await as_user(multi, "bob", "me")
    result = await multi.memory.submit(alice, request("alice keeps her notes private"))
    memory = next(iter(result.created.values()))
    await multi.memory.sharing.grant(alice, memory, "bob")
    await accept(multi.memory.sharing, bob, memory)

    if how == "retire":
        await multi.auth.retire_user("alice")
    else:
        await multi.auth.update_user("alice", disabled=True)

    with pytest.raises(errors.NotFoundError):
        await multi.memory.sharing.get(bob, memory)
    assert await multi.memory.sharing.rank(bob, "alice notes private") == []
    # retiring withdraws the grant for good; disabling only hides it while it lasts
    await multi.auth.update_user("alice", disabled=False)
    if how == "retire":
        with pytest.raises(errors.NotFoundError):
            await multi.memory.sharing.get(bob, memory)
    else:
        assert await multi.memory.sharing.get(bob, memory)


async def test_a_share_is_recalled_only_once_the_recipient_accepts_it(multi: Application) -> None:
    alice = await as_user(multi, "alice", "me")
    bob = await as_user(multi, "bob", "me")
    bob_agent = await as_user(multi, "bob", "codex", kind="agent")
    result = await multi.memory.submit(alice, request("rotate the quasar key"))
    memory = next(iter(result.created.values()))
    sharing = multi.memory.sharing
    await sharing.grant(alice, memory, "bob")

    offered = await sharing.incoming(bob)
    assert [(s.memory, s.sender, s.accepted) for s in offered] == [(memory, "alice", False)]
    assert await sharing.rank(bob, "quasar") == []
    assert await sharing.get(bob, memory)  # reading it on purpose needs no consent
    for call in (sharing.incoming(bob_agent), sharing.decline(bob_agent, memory)):
        with pytest.raises(errors.PermissionDeniedError):
            await call
    with pytest.raises(errors.PermissionDeniedError):
        await sharing.accept(bob_agent, memory, offered[0].revision)

    await sharing.accept(bob, memory, offered[0].revision)
    assert [item.memory for item, _ in await sharing.rank(bob, "quasar")] == [memory]
    await sharing.grant(alice, memory, "bob")  # sharing the same revision again keeps consent
    assert [s.accepted for s in await sharing.outgoing(alice)] == [True]

    for user, side in (("alice", "shares_issued"), ("bob", "shares_received")):
        document = await multi.account_export.export(await multi.auth.get_user(user))
        assert [row["memory"] for row in document[side]] == [str(memory)]

    await sharing.decline(bob, memory)
    assert await sharing.outgoing(alice) == [] and await sharing.rank(bob, "quasar") == []
    with pytest.raises(errors.NotFoundError):
        await sharing.get(bob, memory)


async def test_an_account_can_only_share_so_many_memories(multi: Application) -> None:
    alice = await as_user(multi, "alice", "me")
    await as_user(multi, "bob", "me")
    assert multi.memory.sharing.quotas is not None
    multi.memory.sharing.quotas.limits = Limits(max_grants=1)
    memories = []
    for text in ("first note to share", "second unrelated reminder"):
        result = await multi.memory.submit(alice, request(text))
        memories.append(next(iter(result.created.values())))
    await multi.memory.sharing.grant(alice, memories[0], "bob")
    await multi.memory.sharing.grant(alice, memories[0], "bob")  # not a new one
    with pytest.raises(errors.QuotaExceededError):
        await multi.memory.sharing.grant(alice, memories[1], "bob")
