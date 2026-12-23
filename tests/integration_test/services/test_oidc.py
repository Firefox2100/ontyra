"""External identity: who an OpenID Connect provider vouches for becomes an account here, and
only what the operator admitted. Permissions are Ontyra's own, never the token's."""

import asyncio
from collections.abc import Callable
from urllib.parse import parse_qs, urlparse

import pytest
from pydantic import SecretStr

from ontyra.adapters.oidc import OidcProvider
from ontyra.app import Application
from ontyra.config import AuthSettings
from ontyra.models import PolicyConfig
from ontyra.models.auth import OidcPolicy
from ontyra.services import OidcService, errors

ADMIN_TOKEN = "admin-token-for-tests-0123456789"
CALLBACK = "https://memory.test/ui/login/oidc/callback"


@pytest.fixture
async def multi(make_app) -> Application:
    app: Application = await make_app(
        PolicyConfig(default="auto_commit"),
        auth=AuthSettings(multi_user=True, admin_token=SecretStr(ADMIN_TOKEN)),
    )
    await app.auth.bootstrap()
    return app


@pytest.fixture
def make_oidc(
    multi: Application, make_provider: Callable[..., OidcProvider], idp
) -> Callable[..., OidcService]:
    def _make(**policy: object) -> OidcService:
        values: dict[str, object] = {"issuer": idp.issuer, "allowed": ["domain:example.com"]}
        return OidcService(
            make_provider(),
            multi.auth,
            multi.auth.store,
            OidcPolicy(**{**values, **policy}),  # type: ignore[arg-type]
            multi.auth.now,
            multi.audit,
        )

    return _make


def mint(idp, **claims: object) -> str:
    base: dict[str, object] = {"email": "alice@example.com", "email_verified": True}
    return idp.mint(**{**base, **claims})  # type: ignore[arg-type]


async def users(app: Application) -> dict[str, list[str]]:
    return {u.name: list(u.permissions) for u in await app.auth.list_users()}


async def test_an_admitted_subject_gets_an_account_with_no_permissions(
    multi: Application, make_oidc, idp
) -> None:
    make_oidc()
    principal = await multi.auth.authenticate(mint(idp, preferred_username="Alice"))
    assert principal is not None and principal.user is not None
    assert principal.user.name == "alice" and principal.user.permissions == []
    again = await multi.auth.authenticate(mint(idp, preferred_username="alice-renamed"))
    assert again is not None and again.user is not None and again.user.name == "alice"  # same link
    assert sorted(await users(multi)) == ["admin", "alice"]
    identities = await multi.auth.list_identities("alice")
    assert [i.subject for i in identities] == ["alice-sub"]


async def test_someone_not_admitted_gets_nothing(multi: Application, make_oidc, idp) -> None:
    make_oidc()
    for token in (
        mint(idp, email="mallory@evil.test"),
        mint(idp, email_verified=False),  # an unverified address proves nothing
        idp.mint(sub="no-email"),
    ):
        assert await multi.auth.authenticate(token) is None
    assert list(await users(multi)) == ["admin"]


async def test_permissions_never_come_from_the_token(multi: Application, make_oidc, idp) -> None:
    make_oidc()
    principal = await multi.auth.authenticate(
        mint(idp, permissions=["admin", "global_write"], roles=["admin"], scope="admin")
    )
    assert principal is not None and principal.user is not None
    assert principal.user.permissions == []


async def test_the_operators_admins_list_grants_admin_and_nothing_else_does(
    multi: Application, make_oidc, idp
) -> None:
    make_oidc(admins=["email:boss@example.com"])
    boss = await multi.auth.authenticate(
        mint(idp, sub="boss-sub", email="boss@example.com", preferred_username="boss")
    )
    assert boss is not None and boss.user is not None
    assert boss.granted == {"admin", "global_write"}
    assert boss.user.permissions == []  # given by the configuration, never written down
    # a console session is a human one: it can administer
    console = multi.auth.external
    assert isinstance(console, OidcService)
    resolved = await console.resolve(
        {"sub": "boss-sub", "email": "boss@example.com", "email_verified": True},
        kind="human",
        client="console",
    )
    assert resolved is not None
    caller = await multi.auth.caller(resolved, label="", kind="", harness=None)
    assert caller.actor.kind == "human" and caller.has("admin")


async def test_a_token_from_an_oauth_client_is_an_agent_without_admin(
    multi: Application, make_oidc, idp
) -> None:
    make_oidc(admins=["email:boss@example.com"], human_clients=["trusted-ui"])
    token = mint(idp, sub="boss-sub", email="boss@example.com", azp="claude-code")
    principal = await multi.auth.authenticate(token)
    assert principal is not None
    caller = await multi.auth.caller(principal, label="", kind="", harness=None)
    assert caller.actor.kind == "agent" and not caller.has("admin")
    assert caller.has("global_write")  # the account's own permission still counts for writes
    assert caller.account == "boss" and caller.actor.harness == "claude-code"
    human = await multi.auth.authenticate(
        mint(idp, sub="boss-sub", email="boss@example.com", azp="trusted-ui")
    )
    assert human is not None
    human_caller = await multi.auth.caller(human, label="", kind="", harness=None)
    assert human_caller.actor.kind == "human" and human_caller.has("admin")


async def test_an_account_is_never_taken_over_by_name_or_email(
    multi: Application, make_oidc, idp
) -> None:
    await multi.auth.create_user("alice", ["global_write"])
    make_oidc()
    principal = await multi.auth.authenticate(
        mint(idp, sub="someone-else", preferred_username="alice")
    )
    assert principal is not None and principal.user is not None
    assert principal.user.name == "alice-2" and principal.user.permissions == []
    assert (await users(multi))["alice"] == ["global_write"]
    assert principal.user.owner != (await multi.auth.get_user("alice")).owner


async def test_without_auto_provisioning_an_admin_links_the_subject(
    multi: Application, make_oidc, idp
) -> None:
    make_oidc(auto_provision=False)
    token = mint(idp, preferred_username="alice")
    assert await multi.auth.authenticate(token) is None
    denied = await multi.audit.events(action="oidc.no_account")
    assert denied and denied[0].target == "alice-sub"  # the admin learns the subject from here
    await multi.auth.create_user("alice", [])
    await multi.auth.link_identity("alice", idp.issuer, "alice-sub", None)
    principal = await multi.auth.authenticate(token)
    assert principal is not None and principal.user is not None and principal.user.name == "alice"
    with pytest.raises(errors.ConflictError):
        await multi.auth.link_identity("alice", idp.issuer, "alice-sub", None)


async def test_a_disabled_account_is_locked_out_even_with_a_valid_token(
    multi: Application, make_oidc, idp
) -> None:
    make_oidc()
    token = mint(idp, preferred_username="alice")
    first = await multi.auth.authenticate(token)
    assert first is not None
    await multi.auth.update_user("alice", disabled=True)
    assert await multi.auth.authenticate(token) is None
    assert await multi.auth.refresh(first) is None  # and a console session ends with it


async def test_two_first_requests_at_once_make_one_account(
    multi: Application, make_oidc, idp
) -> None:
    make_oidc()
    token = mint(idp, preferred_username="alice")
    results = await asyncio.gather(*(multi.auth.authenticate(token) for _ in range(4)))
    names = {p.user.name for p in results if p is not None and p.user is not None}
    assert len(names) == 1
    assert len(await multi.auth.list_identities()) == 1


async def test_an_account_from_the_provider_is_isolated_like_any_other(
    multi: Application, make_oidc, idp
) -> None:
    from ontyra.models.proposals import ProposalRequest

    make_oidc(human_clients=["ui"])
    request = ProposalRequest.model_validate(
        {
            "ops": [
                {
                    "op": "add",
                    "kind": "directive",
                    "fields": {
                        "text": "mine",
                        "strength": "must",
                        "rule": "mine",
                        "scope": "universal",
                    },
                }
            ]
        }
    )
    alice = await multi.auth.authenticate(mint(idp, preferred_username="alice", azp="ui"))
    bob = await multi.auth.authenticate(
        mint(idp, sub="bob-sub", email="bob@example.com", preferred_username="bob", azp="ui")
    )
    assert alice is not None and bob is not None
    alice_caller = await multi.auth.caller(alice, label="", kind="", harness=None)
    bob_caller = await multi.auth.caller(bob, label="", kind="", harness=None)
    result = await multi.memory.submit(alice_caller, request)
    assert result.status == "committed"
    assert alice_caller.owner != bob_caller.owner
    assert await multi.memory.list_memories(bob_caller) == []


async def start(service: OidcService) -> tuple[str, str, str]:
    url, state = await service.start(CALLBACK)
    nonce = parse_qs(urlparse(url).query)["nonce"][0]
    return url, state, nonce


async def test_a_console_sign_in_is_single_use_and_bound_to_its_state(
    multi: Application, make_oidc, idp
) -> None:
    service = make_oidc()
    url, state, nonce = await start(service)
    assert parse_qs(urlparse(url).query)["code_challenge_method"] == ["S256"]
    code = idp.code(nonce, sub="alice-sub", email="alice@example.com", email_verified=True)
    principal = await service.finish(state, code, CALLBACK)
    assert (
        principal.user is not None and principal.kind == "human" and principal.client == "console"
    )
    assert (await multi.audit.events(action="oidc.signin"))[0].by_user == principal.user.name
    with pytest.raises(errors.AuthenticationError):  # the state is spent
        await service.finish(state, idp.code(nonce, sub="alice-sub"), CALLBACK)
    with pytest.raises(errors.AuthenticationError):  # a state nobody started
        await service.finish("forged", idp.code(nonce, sub="alice-sub"), CALLBACK)


async def test_a_sign_in_with_the_wrong_nonce_or_an_unadmitted_identity_fails(
    multi: Application, make_oidc, idp
) -> None:
    service = make_oidc()
    _, state, nonce = await start(service)
    with pytest.raises(errors.AuthenticationError):
        await service.finish(state, idp.code("another-nonce", sub="alice-sub"), CALLBACK)
    _, state, nonce = await start(service)
    code = idp.code(nonce, sub="mallory", email="m@evil.test", email_verified=True)
    with pytest.raises(errors.PermissionDeniedError):
        await service.finish(state, code, CALLBACK)
    assert list(await users(multi)) == ["admin"]


async def test_the_number_of_open_sign_ins_is_bounded(multi: Application, make_oidc) -> None:
    from ontyra.services import oidc as module

    service = make_oidc()
    for n in range(module.PENDING_MAX):
        service._pending[f"s{n}"] = ("n", "v", float("inf"))
    with pytest.raises(errors.RateLimitedError):
        await service.start(CALLBACK)


async def test_leaving_the_admins_list_takes_admin_away(multi: Application, make_oidc, idp) -> None:
    claims = {"sub": "boss-sub", "email": "boss@example.com", "preferred_username": "boss"}
    make_oidc(admins=["email:boss@example.com"], allowed=["email:boss@example.com"])
    before = await multi.auth.authenticate(mint(idp, **claims))
    assert before is not None and before.granted
    make_oidc(admins=[], allowed=["email:boss@example.com"])
    after = await multi.auth.authenticate(mint(idp, **claims))
    assert after is not None and after.user is not None
    assert not after.granted and after.user.permissions == []
