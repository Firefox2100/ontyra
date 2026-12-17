"""Credentials that expire and rotate, accounts that retire and export, an audit trail of it all,
and per-account limits."""

from datetime import timedelta

import pytest
from pydantic import SecretStr

from ontyra.app import Application
from ontyra.config import AuthSettings, LimitsSettings
from ontyra.models import PolicyConfig
from ontyra.models.proposals import ProposalRequest
from ontyra.services import Caller, errors

ADMIN_TOKEN = "admin-token-for-tests-0123456789"


def directive(text: str) -> ProposalRequest:
    return ProposalRequest.model_validate(
        {
            "ops": [
                {
                    "op": "add",
                    "kind": "directive",
                    "fields": {
                        "text": text,
                        "strength": "must",
                        "rule": text,
                        "scope": "universal",
                    },
                }
            ]
        }
    )


@pytest.fixture
async def multi(make_app) -> Application:
    app: Application = await make_app(
        PolicyConfig(default="auto_commit"),
        auth=AuthSettings(multi_user=True, admin_token=SecretStr(ADMIN_TOKEN)),
    )
    await app.auth.bootstrap()
    return app


async def caller_of(app: Application, token: str) -> Caller:
    principal = await app.auth.authenticate(token)
    assert principal is not None
    return await app.auth.caller(principal, label="", kind="", harness=None)


async def test_a_credential_stops_working_when_it_expires(multi: Application, clock) -> None:
    await multi.auth.create_user("alice", [])
    _, token = await multi.auth.issue_credential("alice", "laptop", "human", expires_in_days=2)
    assert await multi.auth.authenticate(token) is not None
    clock.advance(timedelta(days=1))
    assert await multi.auth.authenticate(token) is not None
    clock.advance(timedelta(days=2))
    assert await multi.auth.authenticate(token) is None  # expired
    forever, forever_token = await multi.auth.issue_credential("alice", "forever", "human")
    assert forever.expires_at is None
    clock.advance(timedelta(days=3650))
    assert await multi.auth.authenticate(forever_token) is not None


async def test_the_deployment_can_cap_how_long_a_credential_lives(make_app, clock) -> None:
    app: Application = await make_app(
        auth=AuthSettings(
            multi_user=True, admin_token=SecretStr(ADMIN_TOKEN), credential_max_days=30
        )
    )
    await app.auth.bootstrap()
    await app.auth.create_user("alice", [])
    cred, _ = await app.auth.issue_credential("alice", "laptop", "agent")  # default: the cap
    assert cred.expires_at is not None and cred.expires_at - cred.created_at == timedelta(days=30)
    with pytest.raises(errors.InvalidRequestError, match="at most 30"):
        await app.auth.issue_credential("alice", "other", "agent", expires_in_days=31)
    with pytest.raises(errors.InvalidRequestError):
        await app.auth.issue_credential("alice", "zero", "agent", expires_in_days=0)


async def test_rotation_replaces_the_token_atomically(multi: Application) -> None:
    await multi.auth.create_user("alice", [])
    old, old_token = await multi.auth.issue_credential("alice", "claude", "agent", "claude-code")
    assert old.id is not None
    new, new_token = await multi.auth.rotate_credential(old.id)
    assert new_token != old_token and new.name == "claude" and new.harness == "claude-code"
    assert await multi.auth.authenticate(old_token) is None
    assert await multi.auth.authenticate(new_token) is not None
    with pytest.raises(errors.ConflictError):  # the old one is gone, not rotatable again
        await multi.auth.rotate_credential(old.id)
    active = [c for c in await multi.auth.list_credentials("alice") if c.revoked_at is None]
    assert [c.name for c in active] == ["claude"]


async def test_a_user_manages_only_their_own_credentials(multi: Application) -> None:
    await multi.auth.create_user("alice", [])
    await multi.auth.create_user("bob", [])
    _, alice_token = await multi.auth.issue_credential("alice", "me", "human")
    bob_cred, _ = await multi.auth.issue_credential("bob", "me", "human")
    alice = await caller_of(multi, alice_token)
    assert alice.account == "alice" and alice.credential is not None
    assert bob_cred.id is not None
    with pytest.raises(errors.NotFoundError):  # someone else's looks like it does not exist
        await multi.auth.own_credential(alice, bob_cred.id)
    mine = await multi.auth.own_credential(alice, alice.credential)
    assert mine.user == (await multi.auth.get_user("alice")).id


async def test_the_number_of_active_credentials_is_limited(make_app) -> None:
    app: Application = await make_app(
        auth=AuthSettings(multi_user=True, admin_token=SecretStr(ADMIN_TOKEN)),
        limits=LimitsSettings(max_credentials=2),
    )
    await app.auth.bootstrap()
    await app.auth.create_user("alice", [])
    await app.auth.issue_credential("alice", "a", "agent")
    first, _ = await app.auth.issue_credential("alice", "b", "agent")
    with pytest.raises(errors.QuotaExceededError):
        await app.auth.issue_credential("alice", "c", "agent")
    assert first.id is not None
    await app.auth.revoke_credential(first.id)  # revoking frees a place
    await app.auth.issue_credential("alice", "c", "agent")


async def test_retiring_an_account_disables_it_and_keeps_its_memories(multi: Application) -> None:
    await multi.auth.create_user("alice", [])
    _, token = await multi.auth.issue_credential("alice", "me", "human")
    alice = await caller_of(multi, token)
    assert (await multi.memory.submit(alice, directive("alice rule"))).status == "committed"
    retired = await multi.auth.retire_user("alice")
    assert retired.disabled
    assert await multi.auth.authenticate(token) is None
    assert all(c.revoked_at is not None for c in await multi.auth.list_credentials("alice"))
    document = await multi.account_export.export(retired)
    assert len(document["memories"]) == 1 and document["memories"][0]["revisions"]
    with pytest.raises(errors.InvalidRequestError):
        await multi.auth.retire_user("admin")


async def test_the_export_holds_the_accounts_data_and_no_secrets(multi: Application) -> None:
    await multi.auth.create_user("alice", [])
    await multi.auth.create_user("bob", [])
    _, alice_token = await multi.auth.issue_credential("alice", "me", "human")
    _, bob_token = await multi.auth.issue_credential("bob", "me", "human")
    await multi.memory.submit(await caller_of(multi, alice_token), directive("alice only"))
    await multi.memory.submit(await caller_of(multi, bob_token), directive("bob only"))
    document = await multi.account_export.export(await multi.auth.get_user("alice"))
    text = str(document)
    assert "alice only" in text and "bob only" not in text
    assert "token_hash" not in text and alice_token not in text
    assert document["account"]["name"] == "alice" and document["truncated"] == []


async def test_the_audit_trail_records_who_did_what_and_never_a_token(multi: Application) -> None:
    admin = await caller_of(multi, ADMIN_TOKEN)
    await multi.auth.create_user("alice", [], by=admin)
    cred, token = await multi.auth.issue_credential("alice", "laptop", "agent", by=admin)
    assert cred.id is not None
    await multi.auth.update_user("alice", permissions=["global_write"], by=admin)
    await multi.auth.revoke_credential(cred.id, by=admin)
    events = await multi.audit.events(limit=50)
    actions = [e.action for e in events]
    for expected in ("user.create", "credential.issue", "user.update", "credential.revoke"):
        assert expected in actions
    assert all(
        e.by_user == "admin" for e in events if e.action.startswith(("user.", "credential."))
    )
    assert token not in str(events) and ADMIN_TOKEN not in str(events)
    only = await multi.audit.events(action="user.update")
    assert only[0].detail["permissions"] == ["global_write"]


async def test_old_audit_events_are_pruned_and_new_ones_kept(multi: Application, clock) -> None:
    await multi.audit.record("old.event")
    clock.advance(timedelta(days=400))
    await multi.audit.record("new.event")
    assert await multi.audit.prune(retention_days=365) == 1
    assert [e.action for e in await multi.audit.events()] == ["new.event"]


async def test_without_an_admin_token_the_bootstrap_key_is_switched_off(make_app) -> None:
    app: Application = await make_app(
        auth=AuthSettings(multi_user=True, admin_token=SecretStr(ADMIN_TOKEN))
    )
    await app.auth.bootstrap()
    assert await app.auth.authenticate(ADMIN_TOKEN) is not None
    app.auth.admin_token = None  # the operator removed ONTYRA_AUTH__ADMIN_TOKEN and restarted
    await app.auth.bootstrap()
    assert await app.auth.authenticate(ADMIN_TOKEN) is None
    assert any(e.action == "bootstrap.retired" for e in await app.audit.events())
    app.auth.admin_token = ADMIN_TOKEN  # and putting it back is the way to get it again
    await app.auth.bootstrap()
    assert await app.auth.authenticate(ADMIN_TOKEN) is not None


# ---- limits ------------------------------------------------------------------------------


@pytest.fixture
async def limited(make_app) -> Application:
    app: Application = await make_app(
        PolicyConfig(default="auto_commit"),
        auth=AuthSettings(multi_user=True, admin_token=SecretStr(ADMIN_TOKEN)),
        limits=LimitsSettings(
            max_memories=2, max_episodes=2, max_pending_proposals=1, scan_cooldown_seconds=60
        ),
    )
    await app.auth.bootstrap()
    return app


async def alice(app: Application, name: str = "alice", kind: str = "human") -> Caller:
    if not any(u.name == name for u in await app.auth.list_users()):
        await app.auth.create_user(name, [])
    _, token = await app.auth.issue_credential(name, f"{kind}-cred", kind)
    return await caller_of(app, token)


async def test_an_account_cannot_store_more_memories_than_its_limit(limited: Application) -> None:
    a, b = await alice(limited), await alice(limited, "bob")
    for n in range(2):
        assert (
            await limited.memory.submit(a, directive(f"rule number {n} here"))
        ).status == "committed"
    with pytest.raises(errors.QuotaExceededError, match="2 memories"):
        await limited.memory.submit(a, directive("one rule too many"))
    assert (await limited.memory.submit(b, directive("bob is unaffected"))).status == "committed"


async def test_episodes_are_limited(limited: Application) -> None:
    a = await alice(limited)
    for n in range(2):
        await limited.memory.record_episode(a, session="s", role="user", content=f"hello {n}")
    with pytest.raises(errors.QuotaExceededError, match="episodes"):
        await limited.memory.record_episode(a, session="s", role="user", content="three")


async def test_waiting_proposals_are_limited(make_app) -> None:
    app: Application = await make_app(
        PolicyConfig(),  # the safe default: everything waits for review
        auth=AuthSettings(multi_user=True, admin_token=SecretStr(ADMIN_TOKEN)),
        limits=LimitsSettings(max_pending_proposals=1),
    )
    await app.auth.bootstrap()
    agent = await alice(app, "carol", "agent")
    assert (await app.memory.submit(agent, directive("first waits for review"))).status == "pending"
    with pytest.raises(errors.QuotaExceededError, match="waiting"):
        await app.memory.submit(agent, directive("second waits too"))
    other = await alice(app, "dave", "agent")
    assert (await app.memory.submit(other, directive("dave is unaffected"))).status == "pending"


async def test_heavy_scans_have_a_cooldown_per_account(limited: Application) -> None:
    from ontyra.models.consolidation import ScanRequest

    a, b = await alice(limited), await alice(limited, "bob")
    await limited.consolidation.scan(a, ScanRequest())
    with pytest.raises(errors.RateLimitedError) as hit:
        await limited.consolidation.scan(a, ScanRequest())
    assert hit.value.retry_after and hit.value.retry_after <= 60
    await limited.consolidation.scan(b, ScanRequest())  # another account has its own
    scheduler = await limited.actors.caller(kind="service", name="scheduler", owner=a.owner)
    await limited.consolidation.scan(scheduler, ScanRequest())  # the scheduler is not held back
    await limited.tasks.detect(a)  # detect scans internally without tripping the scan cooldown
