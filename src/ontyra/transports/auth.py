"""Authentication at the edge: one ASGI middleware for every route (REST, MCP, console), and
the translation from the authenticated principal to a service `Caller`.

A request is authenticated with `Authorization: Bearer <token>`. `/health`, the API docs and the
console's own sign-in (cookie sessions, see `transports/web`) are open. Without a required
credential (single-user mode, no token) everything is open, as before.
"""

from __future__ import annotations

import hmac
import json
from collections.abc import MutableMapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from ontyra.models.hosts import is_loopback_host
from ontyra.services import AuthService, Caller, Principal, errors

SCOPE_KEY = "ontyra.principal"
OPEN_PATHS = {"/health", "/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}
CONSOLE_PREFIX = "/ui"
PRM_PREFIX = "/.well-known/oauth-protected-resource"  # RFC 9728: public by design
JOBS_PREFIX = "/v1/jobs/"  # the ingestion worker's routes, with a credential of their own


@dataclass(frozen=True)
class OAuthResource:
    """What this daemon publishes about itself as an OAuth protected resource (RFC 9728), so an
    MCP client can find the authorization server and sign the person in by itself."""

    resource: str  # the URL clients connect to (the MCP endpoint)
    authorization_servers: tuple[str, ...]
    scopes: tuple[str, ...] = ()

    @property
    def metadata_url(self) -> str:
        parsed = urlparse(self.resource)
        return f"{parsed.scheme}://{parsed.netloc}{PRM_PREFIX}{parsed.path.rstrip('/')}"

    def document(self) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "resource": self.resource,
            "authorization_servers": list(self.authorization_servers),
            "bearer_methods_supported": ["header"],
        }
        if self.scopes:
            doc["scopes_supported"] = list(self.scopes)
        return doc


Scope = MutableMapping[str, Any]


def _host(scope: Scope) -> str:
    for key, value in scope.get("headers", []):
        if key == b"host":
            return value.decode("latin-1")
    return ""


def bearer_token(scope: Scope) -> str | None:
    for key, value in scope.get("headers", []):
        if key == b"authorization":
            scheme, _, token = value.decode("latin-1").partition(" ")
            return token.strip() if scheme.lower() == "bearer" and token.strip() else None
    return None


class AuthMiddleware:
    """Pure ASGI (no response buffering, safe for streaming MCP)."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path: str = scope["path"]
        services = getattr(scope["app"].state, "services", None)
        auth: AuthService | None = getattr(services, "auth", None)
        console = path == CONSOLE_PREFIX or path.startswith(CONSOLE_PREFIX + "/")
        well_known = path == PRM_PREFIX or path.startswith(PRM_PREFIX + "/")
        allowed: frozenset[str] | None = getattr(scope["app"].state, "allowed_hosts", None)
        is_open = auth is None or not auth.required
        # with no credential to ask for, the Host header is what keeps a web page out
        if allowed is not None and is_open and not is_loopback_host(_host(scope), allowed):
            await self._refuse_host(scope, send)
            return
        if path.startswith(JOBS_PREFIX):
            # The worker credential opens these routes and nothing else; no account's does.
            # An open daemon with no worker token is open here too.
            expected: str | None = getattr(scope["app"].state, "worker_token", None)
            given = bearer_token(scope) or ""
            if (expected is None and is_open) or (
                expected is not None and hmac.compare_digest(given.encode(), expected.encode())
            ):
                await self.app(scope, receive, send)
            else:
                await self._deny(scope, send)
            return
        if auth is None or not auth.required or path in OPEN_PATHS or console or well_known:
            await self.app(scope, receive, send)
            return
        token = bearer_token(scope)
        principal = await auth.authenticate(token)
        if principal is None:
            oauth: OAuthResource | None = getattr(scope["app"].state, "oauth", None)
            await self._deny(scope, send, oauth, presented=token is not None)
            return
        scope[SCOPE_KEY] = principal
        await self.app(scope, receive, send)

    @staticmethod
    async def _refuse_host(scope: Scope, send: Any) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = json.dumps(
            {
                "detail": "unknown Host header: without authentication only loopback names are "
                "served (add others to ONTYRA_SERVER__ALLOWED_HOSTS)"
            }
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    async def _deny(
        scope: Scope, send: Any, oauth: OAuthResource | None = None, *, presented: bool = False
    ) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = json.dumps({"detail": "authentication required"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"www-authenticate", _challenge(oauth, presented)),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def _challenge(oauth: OAuthResource | None, presented: bool) -> bytes:
    """`WWW-Authenticate`: with OAuth on, point the client at the resource metadata (RFC 9728)."""
    if oauth is None:
        return b"Bearer"
    parts = [f'resource_metadata="{oauth.metadata_url}"']
    if presented:
        parts.insert(0, 'error="invalid_token"')
    return ("Bearer " + ", ".join(parts)).encode()


async def resolve_caller(
    auth: AuthService, scope: Scope, *, label: str, kind: str, harness: str | None
) -> Caller:
    """The service caller for this request. Fails closed: if a credential is required and the
    middleware did not attach one, nobody is let in as the global owner."""
    principal = scope.get(SCOPE_KEY)
    if principal is None:
        if auth.required:
            raise errors.AuthenticationError("authentication required")
        principal = Principal()
    return await auth.caller(principal, label=label, kind=kind, harness=harness)
