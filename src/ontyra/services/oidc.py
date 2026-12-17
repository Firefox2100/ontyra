"""External identity (plans/37): who an OpenID Connect provider's token or sign-in is, as an
account here.

The provider decides who someone is; this service decides whether they are admitted (`allowed`
rules), which account they are (a stored link, or a new account for an admitted subject) and what
they may do (always Ontyra's own permissions, never the token's claims; `admins` is the
operator's own list, not the provider's). Identities are never matched to existing accounts by
name or e-mail: linking an existing account is an admin's explicit act.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from ontyra.models import RecordId
from ontyra.models.auth import OidcPolicy
from ontyra.models.core import Identity, User
from ontyra.ports import Create, IdentityError, IdentityProvider, Store, StoreConflictError, Update
from ontyra.services import errors
from ontyra.services.audit import AuditService
from ontyra.services.auth import ADMIN, NAME, AuthService, Principal, identity_id

log = logging.getLogger(__name__)

PENDING_TTL = 600.0  # seconds a started sign-in stays open
PENDING_MAX = 2000  # open sign-ins at once (unauthenticated callers can start them)
CONSOLE = "console"
RESERVED = {ADMIN, "global"}


def matches(rules: list[str], claims: Mapping[str, Any], groups_claim: str) -> bool:
    """Does any rule admit these claims? E-mail rules need `email_verified: true`."""
    email = claims.get("email")
    verified = isinstance(email, str) and claims.get("email_verified") is True
    raw_groups = claims.get(groups_claim)
    groups = [raw_groups] if isinstance(raw_groups, str) else list(raw_groups or [])
    for rule in rules:
        kind, _, value = rule.partition(":")
        if kind == "sub" and claims.get("sub") == value:
            return True
        if kind == "email" and verified and email.casefold() == value.casefold():  # type: ignore[union-attr]
            return True
        if (
            kind == "domain" and verified and email.casefold().endswith("@" + value.casefold())  # type: ignore[union-attr]
        ):
            return True
        if kind == "group" and value in groups:
            return True
    return False


def account_name(claims: Mapping[str, Any], claim: str) -> str:
    """A valid account name from the configured claim (falling back through e-mail and `sub`)."""
    email = claims.get("email")
    candidates = [
        claims.get(claim),
        email.split("@")[0] if isinstance(email, str) else None,
        claims.get("sub"),
    ]
    for value in candidates:
        if isinstance(value, str) and value.strip():
            name = re.sub(r"[^a-z0-9_-]+", "-", value.casefold()).strip("-_")[:32].strip("-_")
            if name and NAME.match(name) and name not in RESERVED:
                return name
    return "u-" + hashlib.sha256(str(claims.get("sub")).encode()).hexdigest()[:10]


class OidcService:
    def __init__(
        self,
        provider: IdentityProvider,
        auth: AuthService,
        store: Store,
        policy: OidcPolicy,
        now: Callable[[], datetime],
        audit: AuditService | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.provider = provider
        self.auth = auth
        self.store = store
        self.policy = policy
        self.now = now
        self.audit = audit
        self._clock = clock
        self._pending: dict[str, tuple[str, str, float]] = {}  # state -> nonce, verifier, expiry
        auth.external = self

    # ---- bearer tokens (API and MCP) ---------------------------------------------------

    async def principal_for_token(self, token: str) -> Principal | None:
        try:
            claims = await self.provider.verify_access_token(token)
        except IdentityError as exc:
            log.info("OIDC bearer refused: %s", exc)
            return None
        client = claims.get("azp") or claims.get("client_id")
        client = client if isinstance(client, str) and client else "oauth"
        kind = "human" if client in self.policy.human_clients else "agent"
        return await self.resolve(claims, kind=kind, client=client)

    # ---- console sign-in (authorization code + PKCE) -------------------------------------

    async def start(self, redirect_uri: str) -> tuple[str, str]:
        """Begin a sign-in: the provider URL to send the browser to, and the `state` (also kept in
        a cookie by the transport, binding the callback to this browser)."""
        self._expire()
        if len(self._pending) >= PENDING_MAX:
            raise errors.RateLimitedError("too many sign-ins are in progress", retry_after=60)
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        url = await self._authorization_url(
            redirect_uri, state, nonce, challenge.rstrip(b"=").decode()
        )
        self._pending[state] = (nonce, verifier, self._clock() + PENDING_TTL)
        return url, state

    async def _authorization_url(
        self, redirect_uri: str, state: str, nonce: str, challenge: str
    ) -> str:
        try:
            return await self.provider.authorization_url(
                redirect_uri=redirect_uri, state=state, nonce=nonce, challenge=challenge
            )
        except IdentityError as exc:
            raise errors.AuthenticationError(str(exc)) from exc

    async def finish(self, state: str, code: str, redirect_uri: str) -> Principal:
        """Complete the sign-in. Single use: a `state` is spent whatever the outcome."""
        self._expire()
        pending = self._pending.pop(state, None)
        if pending is None:
            raise errors.AuthenticationError("this sign-in has expired or was never started")
        nonce, verifier, _ = pending
        try:
            claims = await self.provider.exchange_code(
                code=code, redirect_uri=redirect_uri, verifier=verifier, nonce=nonce
            )
        except IdentityError as exc:
            log.info("OIDC sign-in refused: %s", exc)
            raise errors.AuthenticationError(
                "the identity provider did not accept the sign-in"
            ) from exc
        principal = await self.resolve(claims, kind="human", client=CONSOLE)
        if principal is None:
            raise errors.PermissionDeniedError("this identity may not use this daemon")
        if self.audit:
            await self.audit.record(
                "oidc.signin",
                by_user=principal.user.name if principal.user else None,
                target=str(claims.get("sub")),
            )
        return principal

    def _expire(self) -> None:
        now = self._clock()
        for state, (_, _, expires) in list(self._pending.items()):
            if expires < now:
                self._pending.pop(state, None)

    # ---- who it is ----------------------------------------------------------------------

    async def resolve(
        self, claims: Mapping[str, Any], *, kind: str, client: str
    ) -> Principal | None:
        """The principal for verified claims, or `None` (not admitted, no account, disabled)."""
        sub = claims["sub"]
        policy = self.policy
        is_admin = matches(policy.admins, claims, policy.groups_claim)
        if not (is_admin or matches(policy.allowed, claims, policy.groups_claim)):
            log.info("OIDC identity %s is not admitted", sub)
            return None
        rid = identity_id(policy.issuer, sub)
        found = await self.store.get(rid)
        user: User | None = None
        if isinstance(found, Identity):
            candidate = await self.store.get(found.user)
            user = candidate if isinstance(candidate, User) else None
            await self._seen(found, claims)
        elif policy.auto_provision:
            user = await self._provision(claims, rid)
        else:
            log.info("OIDC identity %s has no account and auto-provisioning is off", sub)
            if self.audit:
                await self.audit.record(
                    "oidc.no_account", outcome="denied", target=str(sub), issuer=policy.issuer
                )
        if user is None or user.disabled or user.id is None:
            return None
        if is_admin and not {"admin", "global_write"} <= set(user.permissions):
            wanted = sorted({"admin", "global_write"} | set(user.permissions))
            await self.store.apply([Update(user.id, {"permissions": wanted})])
            user = user.model_copy(update={"permissions": wanted})
            if self.audit:
                await self.audit.record("user.update", target=user.name, source="oidc.admins")
        return Principal(user=user, kind=kind, client=client)

    async def _provision(self, claims: Mapping[str, Any], rid: RecordId) -> User | None:
        base = account_name(claims, self.policy.user_claim)
        for attempt in range(1, 21):
            name = base if attempt == 1 else f"{base[: 32 - len(str(attempt)) - 1]}-{attempt}"
            if await self.store.select("user", {"name": name}, limit=1):
                continue
            try:
                user = await self.auth.provision_user(name, [])
            except StoreConflictError:
                continue  # another request took the name between the check and the create
            assert user.id is not None
            email = claims.get("email")
            identity = Identity(
                user=user.id,
                issuer=self.policy.issuer,
                subject=str(claims["sub"]),
                email=email if isinstance(email, str) else None,
                created_at=self.now(),
            )
            try:
                await self.store.apply([Create.of(rid, identity)])
            except StoreConflictError:  # the same person arrived twice at once: first one wins
                existing = await self.store.get(rid)
                owner = (
                    await self.store.get(existing.user) if isinstance(existing, Identity) else None
                )
                return owner if isinstance(owner, User) else None
            return user
        return None

    async def _seen(self, identity: Identity, claims: Mapping[str, Any]) -> None:
        """Record that the identity was seen (at most once a minute, whatever the traffic)."""
        now = self.now()
        if identity.id is None or (
            identity.last_seen_at is not None and now - identity.last_seen_at < timedelta(minutes=1)
        ):
            return
        email = claims.get("email")
        patch = {"last_seen_at": now, "email": email if isinstance(email, str) else identity.email}
        await self.store.apply([Update(identity.id, patch)])
