"""Token checking against a provider: every way a token can be wrong is refused, and a provider
that cannot be reached never lets anyone in."""

from collections.abc import Callable
from urllib.parse import parse_qs, urlparse

import jwt
import pytest

from ontyra.adapters.oidc import MIN_JWKS_REFRESH, OidcProvider
from ontyra.ports import IdentityError

Make = Callable[..., OidcProvider]


async def test_a_good_access_token_gives_its_claims(make_provider: Make, idp) -> None:
    claims = await make_provider().verify_access_token(idp.mint(email="a@example.com"))
    assert claims["sub"] == "alice-sub" and claims["email"] == "a@example.com"


@pytest.mark.parametrize(
    "bad",
    [
        {"aud": "https://elsewhere.test"},
        {"iss": "https://evil.test"},
        {"expires_in": -3600},
        {"key_id": "stranger"},  # signed by a key the provider does not publish, under its kid
        {"nonce": "n"},  # an ID token is not an access token
    ],
    ids=["wrong-aud", "wrong-iss", "expired", "bad-signature", "id-token"],
)
async def test_a_wrong_token_is_refused(make_provider: Make, idp, bad: dict) -> None:
    with pytest.raises(IdentityError):
        await make_provider().verify_access_token(idp.mint(**bad))


async def test_alg_none_and_hmac_with_the_public_key_are_refused(make_provider: Make, idp) -> None:
    provider = make_provider()
    unsigned = jwt.encode(
        {"iss": idp.issuer, "aud": idp.audience, "sub": "x", "exp": 4_000_000_000},
        None,  # pyright: ignore[reportArgumentType]
        algorithm="none",
        headers={"kid": "k1"},
    )
    with pytest.raises(IdentityError, match="algorithm"):
        await provider.verify_access_token(unsigned)
    # HS256 keyed with the public key's own bytes (the classic downgrade) never validates
    public = idp.jwks()["keys"][0]["n"]
    forged = jwt.encode(
        {"iss": idp.issuer, "aud": idp.audience, "sub": "x", "exp": 4_000_000_000},
        public,
        algorithm="HS256",
        headers={"kid": "k1"},
    )
    with pytest.raises(IdentityError, match="algorithm"):
        await provider.verify_access_token(forged)


async def test_garbage_is_refused(make_provider: Make) -> None:
    for junk in ("", "a.b.c", "not-a-jwt"):
        with pytest.raises(IdentityError):
            await make_provider().verify_access_token(junk)


async def test_a_token_without_a_subject_or_expiry_is_refused(make_provider: Make, idp) -> None:
    import time

    import jwt as pyjwt

    now = int(time.time())
    for claims in (
        {"iss": idp.issuer, "aud": idp.audience, "exp": now + 60},  # no sub
        {"iss": idp.issuer, "aud": idp.audience, "sub": "x"},  # no exp: valid forever
    ):
        token = pyjwt.encode(claims, idp.keys["k1"], algorithm="RS256", headers={"kid": "k1"})
        with pytest.raises(IdentityError):
            await make_provider().verify_access_token(token)


async def test_an_unknown_kid_refreshes_the_key_set_once_then_works(
    make_provider: Make, idp
) -> None:
    now = [1000.0]
    provider = make_provider(clock=lambda: now[0])
    await provider.verify_access_token(idp.mint())  # loads {k1}
    idp.published = ["k1", "k2"]  # the provider rotated its keys
    now[0] += MIN_JWKS_REFRESH + 1
    claims = await provider.verify_access_token(idp.mint(kid="k2"))
    assert claims["sub"] == "alice-sub"


async def test_unknown_kids_cannot_make_the_daemon_hammer_the_provider(
    make_provider: Make, idp
) -> None:
    now = [1000.0]
    provider = make_provider(clock=lambda: now[0])
    await provider.verify_access_token(idp.mint())
    fetched = idp.requests.count("/jwks")
    for _ in range(20):
        with pytest.raises(IdentityError):
            await provider.verify_access_token(idp.mint(kid="k2"))  # not published
    assert idp.requests.count("/jwks") - fetched <= 1


async def test_cached_keys_work_through_a_short_outage_but_not_forever(
    make_provider: Make, idp
) -> None:
    now = [1000.0]
    provider = make_provider(clock=lambda: now[0], jwks_ttl_seconds=3600)
    token = idp.mint(expires_in=100_000)
    await provider.verify_access_token(token)
    idp.up = False
    now[0] += 3600 + 100  # past the TTL: a refresh is due, and fails
    assert (await provider.verify_access_token(token))["sub"] == "alice-sub"
    now[0] += 3600 * 2  # past the grace period too
    with pytest.raises(IdentityError):
        await provider.verify_access_token(token)


async def test_an_unreachable_provider_never_authenticates(make_provider: Make, idp) -> None:
    idp.up = False
    with pytest.raises(IdentityError):
        await make_provider().verify_access_token(idp.mint())


async def test_bearer_tokens_are_off_without_an_audience(make_provider: Make, idp) -> None:
    with pytest.raises(IdentityError, match="not enabled"):
        await make_provider(audience=None).verify_access_token(idp.mint())


async def test_the_authorization_url_carries_pkce_state_and_nonce(make_provider: Make, idp) -> None:
    url = await make_provider().authorization_url(
        redirect_uri="https://memory.test/ui/login/oidc/callback",
        state="st",
        nonce="no",
        challenge="ch",
    )
    parsed = urlparse(url)
    query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    assert parsed.path == "/authorize"
    assert query["response_type"] == "code" and query["client_id"] == idp.client_id
    assert query["code_challenge"] == "ch" and query["code_challenge_method"] == "S256"
    assert query["state"] == "st" and query["nonce"] == "no"


async def test_the_code_flow_returns_the_id_tokens_claims_and_checks_the_nonce(
    make_provider: Make, idp
) -> None:
    provider = make_provider()
    code = idp.code("the-nonce", sub="bob", email="bob@example.com")
    claims = await provider.exchange_code(
        code=code, redirect_uri="https://memory.test/cb", verifier="v" * 43, nonce="the-nonce"
    )
    assert claims["sub"] == "bob"
    replay = idp.code("other-nonce", sub="bob")
    with pytest.raises(IdentityError, match="nonce"):
        await provider.exchange_code(
            code=replay, redirect_uri="https://memory.test/cb", verifier="v" * 43, nonce="the-nonce"
        )


async def test_a_refused_or_unknown_code_is_an_identity_error(make_provider: Make, idp) -> None:
    with pytest.raises(IdentityError, match="refused"):
        await make_provider().exchange_code(
            code="nope", redirect_uri="https://memory.test/cb", verifier="v" * 43, nonce="n"
        )


async def test_a_discovery_document_for_another_issuer_is_refused(make_provider: Make, idp) -> None:
    provider = make_provider(issuer="https://other.test")
    with pytest.raises(IdentityError):
        await provider.verify_access_token(idp.mint(iss="https://other.test"))
