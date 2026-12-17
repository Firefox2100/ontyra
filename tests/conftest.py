"""Fixtures shared by every suite: an in-process OpenID Connect provider (no network)."""

import json
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from ontyra.adapters.oidc import OidcProvider
from ontyra.config import OidcSettings

ISSUER = "https://id.test"
CLIENT = "ontyra-console"
AUDIENCE = "https://memory.test/mcp"


def _new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def _keys() -> dict[str, rsa.RSAPrivateKey]:
    return {"k1": _new_key(), "k2": _new_key(), "stranger": _new_key()}


class FakeIdp:
    """Discovery, JWKS and token endpoints behind `httpx.MockTransport`, plus a token mint."""

    issuer = ISSUER
    audience = AUDIENCE
    client_id = CLIENT

    def __init__(self, keys: dict[str, rsa.RSAPrivateKey]) -> None:
        self.keys = keys
        self.published = ["k1"]  # the key ids the JWKS lists
        self.up = True  # False: every request fails like an unreachable provider
        self.requests: list[str] = []
        self.codes: dict[str, dict[str, Any]] = {}
        self.client_secret = "console-secret"

    # ---- minting ----------------------------------------------------------------------

    def mint(
        self,
        *,
        aud: str = AUDIENCE,
        sub: str = "alice-sub",
        kid: str = "k1",
        alg: str = "RS256",
        iss: str | None = None,
        expires_in: float = 300,
        key_id: str | None = None,
        **claims: Any,
    ) -> str:
        now = int(time.time())
        payload = {
            "iss": iss or ISSUER,
            "aud": aud,
            "sub": sub,
            "iat": now,
            "exp": now + expires_in,
            **claims,
        }
        key = self.keys[key_id or kid]
        return jwt.encode(payload, key, algorithm=alg, headers={"kid": kid})

    def code(self, nonce: str, **claims: Any) -> str:
        """An authorization code the token endpoint will redeem for an ID token."""
        code = f"code-{len(self.codes)}"
        self.codes[code] = {"nonce": nonce, **claims}
        return code

    # ---- the provider's HTTP side ------------------------------------------------------

    def jwks(self) -> dict[str, Any]:
        keys = []
        for kid in self.published:
            jwk = json.loads(RSAAlgorithm.to_jwk(self.keys[kid].public_key()))
            keys.append({**jwk, "kid": kid, "use": "sig", "alg": "RS256"})
        return {"keys": keys}

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request.url.path)
        if not self.up:
            raise httpx.ConnectError("provider down", request=request)
        path = request.url.path
        if path == "/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/authorize",
                    "token_endpoint": f"{ISSUER}/token",
                    "jwks_uri": f"{ISSUER}/jwks",
                    "token_endpoint_auth_methods_supported": ["client_secret_post"],
                },
            )
        if path == "/jwks":
            return httpx.Response(200, json=self.jwks())
        if path == "/token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            known = self.codes.pop(form.get("code", ""), None)
            if (
                known is None
                or form.get("client_secret") != self.client_secret
                or not form.get("code_verifier")
            ):
                return httpx.Response(400, json={"error": "invalid_grant"})
            claims = dict(known)
            token = self.mint(aud=form["client_id"], **claims)
            return httpx.Response(200, json={"id_token": token, "access_token": "opaque"})
        return httpx.Response(404)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)


@pytest.fixture
def idp(_keys: dict[str, rsa.RSAPrivateKey]) -> FakeIdp:
    return FakeIdp(_keys)


@pytest.fixture
def make_provider(idp: FakeIdp) -> Callable[..., OidcProvider]:
    def _make(clock: Callable[[], float] = time.monotonic, **overrides: Any) -> OidcProvider:
        values: dict[str, Any] = {
            "issuer": ISSUER,
            "client_id": CLIENT,
            "client_secret": idp.client_secret,
            "public_url": "https://memory.test",
            "audience": AUDIENCE,
            "allowed": ["domain:example.com"],
            **overrides,
        }
        return OidcProvider(
            OidcSettings(**values),
            http=httpx.AsyncClient(transport=idp.transport),
            clock=clock,
        )

    return _make
