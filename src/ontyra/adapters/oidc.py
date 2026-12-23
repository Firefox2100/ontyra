"""An OpenID Connect provider as the daemon's identity source: discovery, JWKS, JWT checks and the
authorization code flow. The daemon is a relying party and a resource server; it never issues
tokens. Every failure surfaces as `IdentityError` (not authenticated), never as a fallback.

Egress is limited to the operator-configured issuer and the endpoints its discovery document
names (https, or http on loopback); nothing a request carries decides where this connects.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from typing import Any, cast
from urllib.parse import urlencode, urlparse

import httpx
import jwt

from ontyra.config import OidcSettings
from ontyra.ports.errors import IdentityError

log = logging.getLogger(__name__)

DISCOVERY_TTL = 3600.0
MIN_JWKS_REFRESH = 30.0  # an unknown `kid` may force a refresh, but not more often than this


def _safe_url(url: object, what: str) -> str:
    parsed = urlparse(url if isinstance(url, str) else "")
    host = parsed.hostname or ""
    loopback = host in {"localhost", "::1"} or host.startswith("127.")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
        raise IdentityError(f"the provider's {what} is not an https URL")
    return str(url)


class OidcProvider:
    def __init__(
        self,
        settings: OidcSettings,
        http: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        assert settings.issuer is not None
        self.cfg = settings
        self._issuer: str = settings.issuer
        self._http = http or httpx.AsyncClient(timeout=settings.timeout, follow_redirects=False)
        self._clock = clock
        self._lock = asyncio.Lock()
        self._discovery_doc: dict[str, Any] | None = None
        self._discovered_at = 0.0
        self._keys: dict[str, jwt.PyJWK] = {}
        self._keys_at = 0.0
        self._keys_attempt = 0.0

    @property
    def issuer(self) -> str:
        return self._issuer

    async def close(self) -> None:
        await self._http.aclose()

    # ---- provider documents -----------------------------------------------------------

    async def _get_json(self, url: str) -> dict[str, Any]:
        try:
            response = await self._http.get(url, timeout=self.cfg.timeout)
            response.raise_for_status()
            data: Any = response.json()
        except (httpx.HTTPError, json.JSONDecodeError, ValueError) as exc:
            raise IdentityError(f"the identity provider could not be reached ({url})") from exc
        if not isinstance(data, dict):
            raise IdentityError("the identity provider answered with something unexpected")
        return cast("dict[str, Any]", data)

    async def _discovery(self) -> dict[str, Any]:
        now = self._clock()
        if self._discovery_doc is not None and now - self._discovered_at < DISCOVERY_TTL:
            return self._discovery_doc
        try:
            doc = await self._get_json(f"{self._issuer}/.well-known/openid-configuration")
            if str(doc.get("issuer", "")).rstrip("/") != self._issuer:
                raise IdentityError("the provider's issuer does not match the configured one")
            for key in ("jwks_uri", "authorization_endpoint", "token_endpoint"):
                if key in doc:
                    _safe_url(doc[key], key)
            if "jwks_uri" not in doc:
                raise IdentityError("the provider publishes no jwks_uri")
        except IdentityError:
            if self._discovery_doc is not None and now - self._discovered_at < 2 * DISCOVERY_TTL:
                log.warning("OIDC discovery failed; using the cached document")
                return self._discovery_doc
            raise
        self._discovery_doc, self._discovered_at = doc, now
        return doc

    async def _signing_key(self, kid: str | None) -> jwt.PyJWK:
        async with self._lock:
            now = self._clock()
            fresh = bool(self._keys) and now - self._keys_at < self.cfg.jwks_ttl_seconds
            key = self._pick(kid) if fresh else None
            if key is not None:
                return key
            refetch_ok = now - self._keys_attempt >= MIN_JWKS_REFRESH or not self._keys
            if refetch_ok:
                self._keys_attempt = now
                try:
                    doc = await self._discovery()
                    jwks = await self._get_json(_safe_url(doc["jwks_uri"], "jwks_uri"))
                    keys: dict[str, jwt.PyJWK] = {}
                    for index, raw in enumerate(jwks.get("keys", [])):
                        if raw.get("use", "sig") != "sig":
                            continue
                        try:
                            keys[str(raw.get("kid", f"#{index}"))] = jwt.PyJWK(raw)
                        except jwt.PyJWTError:
                            continue  # a key we cannot use (unknown type) does not spoil the rest
                    if not keys:
                        raise IdentityError("the provider's key set holds no usable signing key")
                    self._keys, self._keys_at = keys, now
                except IdentityError:
                    # keys we already hold stay usable for one more TTL; then nothing is trusted
                    stale_ok = self._keys and now - self._keys_at < 2 * self.cfg.jwks_ttl_seconds
                    if not stale_ok:
                        raise
                    log.warning("JWKS refresh failed; using cached keys")
            key = self._pick(kid)
            if key is None:
                raise IdentityError("the token is signed with an unknown key")
            return key

    def _pick(self, kid: str | None) -> jwt.PyJWK | None:
        if kid is not None:
            return self._keys.get(kid)
        return next(iter(self._keys.values())) if len(self._keys) == 1 else None

    # ---- tokens -----------------------------------------------------------------------

    async def _decode(self, token: str, *, audience: str) -> dict[str, Any]:
        try:
            # Only picks the key and algorithm (checked against the allow-list below); no claim is
            # trusted until `jwt.decode` has verified the signature.
            header = jwt.get_unverified_header(token)  # NOSONAR(python:S5659)
        except jwt.PyJWTError as exc:
            raise IdentityError("not a valid JWT") from exc
        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in self.cfg.algorithms:
            raise IdentityError("the token's signing algorithm is not accepted")
        kid = header.get("kid")
        key = await self._signing_key(kid if isinstance(kid, str) else None)
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=[alg],
                audience=audience,
                issuer=self._issuer,
                leeway=self.cfg.leeway_seconds,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise IdentityError(f"the token is not valid: {type(exc).__name__}") from exc
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise IdentityError("the token has no subject")
        return claims

    async def verify_access_token(self, token: str) -> dict[str, Any]:
        if not self.cfg.audience:
            raise IdentityError("bearer tokens are not enabled")
        claims = await self._decode(token, audience=self.cfg.audience)
        if "nonce" in claims:  # an ID token is not an access token, even with a shared audience
            raise IdentityError("an ID token cannot be used as an access token")
        return claims

    # ---- authorization code flow ------------------------------------------------------------

    async def authorization_url(
        self, *, redirect_uri: str, state: str, nonce: str, challenge: str
    ) -> str:
        doc = await self._discovery()
        endpoint = _safe_url(doc.get("authorization_endpoint"), "authorization_endpoint")
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.cfg.client_id,
                "redirect_uri": redirect_uri,
                "scope": " ".join(self.cfg.scopes),
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{endpoint}{'&' if '?' in endpoint else '?'}{query}"

    async def exchange_code(
        self, *, code: str, redirect_uri: str, verifier: str, nonce: str
    ) -> dict[str, Any]:
        assert self.cfg.client_id and self.cfg.client_secret
        doc = await self._discovery()
        endpoint = _safe_url(doc.get("token_endpoint"), "token_endpoint")
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        }
        secret = self.cfg.client_secret.get_secret_value()
        methods = doc.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        auth: httpx.BasicAuth | None = None
        if "client_secret_post" in methods:
            form |= {"client_id": self.cfg.client_id, "client_secret": secret}
        else:
            auth = httpx.BasicAuth(self.cfg.client_id, secret)
        try:
            response = await self._http.post(
                endpoint, data=form, auth=auth or httpx.USE_CLIENT_DEFAULT, timeout=self.cfg.timeout
            )
            payload: Any = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise IdentityError("the identity provider could not be reached") from exc
        if response.status_code != 200 or not isinstance(payload, dict):
            raise IdentityError("the identity provider refused the sign-in")
        id_token: Any = cast("dict[str, Any]", payload).get("id_token")
        if not isinstance(id_token, str):
            raise IdentityError("the identity provider returned no ID token")
        claims = await self._decode(id_token, audience=self.cfg.client_id)
        if claims.get("nonce") != nonce:
            raise IdentityError("the ID token's nonce does not match")
        audience: Any = claims.get("aud")
        if (
            isinstance(audience, list)
            and len(cast("list[Any]", audience)) > 1
            and claims.get("azp") != self.cfg.client_id
        ):
            raise IdentityError("the ID token was issued to another client")
        return claims
