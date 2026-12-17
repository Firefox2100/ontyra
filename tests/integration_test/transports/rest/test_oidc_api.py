"""External identity over HTTP: provider access tokens for the API and MCP, the console's
single sign-on, and the OAuth metadata an MCP client needs to find the provider."""

import functools
import inspect
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from ontyra.app import create_rest_app
from ontyra.config import Settings

ADMIN = "admin-token-for-tests-0123456789abcdef"
PUBLIC = "https://memory.test"
PRM = "/.well-known/oauth-protected-resource"
PROPOSAL: dict[str, Any] = {
    "ops": [
        {
            "op": "add",
            "kind": "directive",
            "fields": {"text": "x", "strength": "must", "rule": "x", "scope": "universal"},
        }
    ]
}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def oidc(idp, **extra: Any) -> dict[str, Any]:
    return {
        "issuer": idp.issuer,
        "client_id": idp.client_id,
        "client_secret": idp.client_secret,
        "public_url": PUBLIC,
        "audience": idp.audience,
        "allowed": ["domain:example.com"],
        "admins": ["email:boss@example.com"],
        "human_clients": ["ui"],
        **extra,
    }


@asynccontextmanager
async def daemon(
    tmp_path: Path, idp, base: str = "http://test", **oidc_extra: Any
) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    auth = {"multi_user": True, "admin_token": ADMIN, "oidc": oidc(idp, **oidc_extra)}
    settings = Settings(_env_file=None, auth=auth)  # type: ignore[call-arg, arg-type]
    settings.db.url = f"surrealkv://{tmp_path}/oidc"
    settings.db.namespace = settings.db.database = "oidc"
    settings.policy.default = "auto_commit"
    settings.mcp.enabled = True
    settings.ui.enabled = True
    app = create_rest_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base) as client,
    ):
        # the daemon's own provider client talks to the in-process provider, not the network
        app.state.services.identity_provider._http = httpx.AsyncClient(transport=idp.transport)
        yield app, client


Pair = tuple[Any, httpx.AsyncClient]


def running(
    base: str = "http://test", **oidc_extra: Any
) -> Callable[[Callable[[Pair, Any], Awaitable[None]]], Callable[..., Any]]:
    def decorate(test: Callable[[Pair, Any], Awaitable[None]]) -> Callable[..., Any]:
        @functools.wraps(test)
        async def wrapper(tmp_path: Path, idp) -> None:
            async with daemon(tmp_path, idp, base, **oidc_extra) as pair:
                await test(pair, idp)

        wrapper.__signature__ = inspect.signature(lambda tmp_path, idp: None)  # type: ignore[attr-defined]
        return wrapper

    return decorate


def token(idp, **claims: Any) -> str:
    base = {"email": "alice@example.com", "email_verified": True, "preferred_username": "alice"}
    return idp.mint(**{**base, **claims})


@running()
async def test_a_provider_token_is_accepted_by_the_api(pair: Pair, idp) -> None:
    _, c = pair
    me = await c.get("/v1/account", headers=bearer(token(idp)))
    assert me.status_code == 200
    assert me.json()["name"] == "alice" and me.json()["permissions"] == []
    assert me.json()["identities"][0]["subject"] == "alice-sub"
    # a token for another audience, or from nobody, is not
    assert (
        await c.get("/v1/account", headers=bearer(token(idp, aud="https://x.test")))
    ).status_code == 401
    assert (await c.get("/v1/account", headers=bearer("a.b.c"))).status_code == 401
    # the opaque credentials keep working beside it
    assert (await c.get("/v1/account", headers=bearer(ADMIN))).status_code == 200


@running()
async def test_a_user_outside_the_allowed_rules_cannot_get_in_even_with_a_valid_token(
    pair: Pair, idp
) -> None:
    _, c = pair
    stranger = token(idp, sub="eve-sub", email="eve@evil.test", preferred_username="eve")
    assert (await c.get("/v1/memories", headers=bearer(stranger))).status_code == 401
    users = (await c.get("/v1/admin/users", headers=bearer(ADMIN))).json()
    assert [u["name"] for u in users] == ["admin"]


@running()
async def test_a_provider_token_is_an_agent_unless_its_client_is_a_human_one(
    pair: Pair, idp
) -> None:
    _, c = pair
    boss = {"sub": "boss-sub", "email": "boss@example.com", "preferred_username": "boss"}
    agentic = bearer(token(idp, azp="claude-code", **boss))
    assert (
        await c.get("/v1/admin/users", headers=agentic)
    ).status_code == 403  # agents never administer
    assert (await c.get("/v1/account", headers=agentic)).json()["permissions"] == [
        "admin",
        "global_write",
    ]
    human = bearer(token(idp, azp="ui", **boss))
    assert (await c.get("/v1/admin/users", headers=human)).status_code == 200


@running()
async def test_the_401_points_an_mcp_client_at_the_resource_metadata(pair: Pair, idp) -> None:
    _, c = pair
    anonymous = await c.get("/v1/memories")
    challenge = anonymous.headers["www-authenticate"]
    assert anonymous.status_code == 401
    assert (
        f'resource_metadata="{PUBLIC}{PRM}/mcp"' in challenge and "invalid_token" not in challenge
    )
    bad = await c.get("/v1/memories", headers=bearer("nonsense"))
    assert 'error="invalid_token"' in bad.headers["www-authenticate"]


@running()
async def test_the_protected_resource_metadata_is_public_and_names_the_provider(
    pair: Pair, idp
) -> None:
    _, c = pair
    for path in (PRM, f"{PRM}/mcp"):
        doc = await c.get(path)  # no credentials
        assert doc.status_code == 200
        assert doc.json()["resource"] == f"{PUBLIC}/mcp"
        assert doc.json()["authorization_servers"] == [idp.issuer]
        assert doc.json()["bearer_methods_supported"] == ["header"]


@running()
async def test_mcp_accepts_a_provider_token_and_writes_as_that_account(pair: Pair, idp) -> None:
    app, c = pair

    def factory(**kwargs: object) -> httpx.AsyncClient:
        kwargs.pop("transport", None)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), **kwargs)  # type: ignore[arg-type]

    mcp = StreamableHttpTransport(
        "http://test/mcp/",
        headers={**bearer(token(idp, azp="claude-code")), "x-ontyra-actor-kind": "human"},
        httpx_client_factory=factory,  # type: ignore[arg-type]
    )
    async with Client(mcp) as client:
        written = await client.call_tool("remember", {"proposal": PROPOSAL})
        assert written.data.status == "committed"
    mine = (await c.get("/v1/memories", headers=bearer(token(idp)))).json()
    assert [m["owner"] for m in mine] == ["owner:alice"]
    with pytest.raises(Exception):  # noqa: B017 - no token, no handshake
        async with Client(
            StreamableHttpTransport("http://test/mcp/", httpx_client_factory=factory)  # type: ignore[arg-type]
        ) as anonymous:
            await anonymous.list_tools()


@running()
async def test_a_provider_that_goes_away_means_no_access_not_open_access(pair: Pair, idp) -> None:
    _, c = pair
    valid = token(idp, expires_in=100_000)
    assert (await c.get("/v1/account", headers=bearer(valid))).status_code == 200
    # a provider with no keys cached for this process would be unreachable: simulate it by
    # clearing the key cache and taking the provider down
    provider = pair[0].state.services.identity_provider
    provider._keys.clear()
    idp.up = False
    assert (await c.get("/v1/account", headers=bearer(valid))).status_code == 401
    assert (await c.get("/v1/memories")).status_code == 401


# ---- the console -----------------------------------------------------------------------------


async def sign_in(c: httpx.AsyncClient, idp, **claims: Any) -> httpx.Response:
    started = await c.get("/ui/login/oidc")
    assert started.status_code == 303
    query = {k: v[0] for k, v in parse_qs(urlparse(started.headers["location"]).query).items()}
    code = idp.code(query["nonce"], **claims)
    return await c.get("/ui/login/oidc/callback", params={"code": code, "state": query["state"]})


@running(base="http://127.0.0.1:8787")
async def test_the_console_signs_in_through_the_provider(pair: Pair, idp) -> None:
    app, c = pair
    login = await c.get("/ui/login")
    assert "/ui/login/oidc" in login.text  # the single sign-on button
    started = await c.get("/ui/login/oidc")
    target = urlparse(started.headers["location"])
    query = parse_qs(target.query)
    assert f"{target.scheme}://{target.netloc}{target.path}" == f"{idp.issuer}/authorize"
    assert query["redirect_uri"] == [f"{PUBLIC}/ui/login/oidc/callback"]
    assert query["code_challenge_method"] == ["S256"] and query["client_id"] == [idp.client_id]
    cookie = started.headers["set-cookie"].lower()
    assert "ontyra_oidc=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    code = idp.code(
        query["nonce"][0],
        sub="alice-sub",
        email="alice@example.com",
        email_verified=True,
        preferred_username="alice",
    )
    done = await c.get("/ui/login/oidc/callback", params={"code": code, "state": query["state"][0]})
    assert done.status_code == 200 and 'http-equiv="refresh"' in done.text
    session = done.headers["set-cookie"].lower()
    assert "ontyra_session=" in session and "samesite=strict" in session
    page = await c.get("/ui/account")
    assert page.status_code == 200 and "alice" in page.text
    assert "Audit trail" not in page.text  # an ordinary account sees no administration
    me = [e for e in await app.state.services.audit.events(action="oidc.signin")]
    assert me and me[0].by_user == "alice"


@running(base="http://127.0.0.1:8787")
async def test_a_callback_that_is_not_ours_is_refused(pair: Pair, idp) -> None:
    _, c = pair
    # no sign-in was started in this browser
    forged = await c.get("/ui/login/oidc/callback", params={"code": "x", "state": "y"})
    assert forged.status_code == 401 and "ontyra_session" not in forged.headers.get(
        "set-cookie", ""
    )
    # a state from another browser (the cookie does not match)
    started = await c.get("/ui/login/oidc")
    state = parse_qs(urlparse(started.headers["location"]).query)["state"][0]
    c.cookies.set("ontyra_oidc", "someone-elses-state", path="/ui/login/oidc")
    swapped = await c.get("/ui/login/oidc/callback", params={"code": "x", "state": state})
    assert swapped.status_code == 401
    # the provider reports an error
    failed = await c.get("/ui/login/oidc/callback", params={"error": "access_denied"})
    assert failed.status_code == 401
    assert (await c.get("/ui/account")).status_code == 303  # still signed out


@running(base="http://127.0.0.1:8787")
async def test_someone_not_admitted_gets_no_console_session(pair: Pair, idp) -> None:
    _, c = pair
    refused = await sign_in(c, idp, sub="eve", email="eve@evil.test", email_verified=True)
    assert refused.status_code == 403
    assert (await c.get("/ui/account")).status_code == 303


@running(base="http://127.0.0.1:8787")
async def test_an_operator_listed_admin_administers_from_the_console(pair: Pair, idp) -> None:
    _, c = pair
    done = await sign_in(
        c,
        idp,
        sub="boss-sub",
        email="boss@example.com",
        email_verified=True,
        preferred_username="boss",
    )
    assert done.status_code == 200
    page = await c.get("/ui/account")
    assert "Audit trail" in page.text and "boss" in page.text


@running(base="http://127.0.0.1:8787")
async def test_a_console_session_ends_when_the_account_is_disabled(pair: Pair, idp) -> None:
    _, c = pair
    await sign_in(
        c,
        idp,
        sub="alice-sub",
        email="alice@example.com",
        email_verified=True,
        preferred_username="alice",
    )
    assert (await c.get("/ui/account")).status_code == 200
    await c.patch("/v1/admin/users/alice", json={"disabled": True}, headers=bearer(ADMIN))
    assert (await c.get("/ui/account")).status_code == 303


@running(base="http://127.0.0.1:8787")
async def test_a_provider_access_token_cannot_be_pasted_into_the_console(pair: Pair, idp) -> None:
    _, c = pair
    origin = {"Origin": "http://127.0.0.1:8787"}
    human_client = token(idp, azp="ui")  # even from a client the operator trusts as human
    refused = await c.post("/ui/login", data={"token": human_client}, headers=origin)
    assert refused.status_code == 401 and "ontyra_session" not in refused.headers.get(
        "set-cookie", ""
    )
    assert (await c.get("/ui/account")).status_code == 303
