"""Authentication and accounts.

Single-user mode: one optional shared token; the caller is the global owner. A second token, the
agent token, may be set beside it: whoever presents it is an agent, whatever its headers claim, so
harnesses can be given that one while the person keeps the first. Multi-user mode:
accounts (`user`) own their memories and hold credentials (`credential`): one per thing that
acts for them (the person, their Codex, their Claude Code...), each with its own token and actor
kind. Tokens are random, shown once, and stored only as a SHA-256 hash.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from ontyra.models import RecordId
from ontyra.models.core import Credential, Identity, User
from ontyra.ports import Create, Delete, Store, Update
from ontyra.services import errors
from ontyra.services.actors import ActorService
from ontyra.services.audit import AuditService
from ontyra.services.context import Caller

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ADMIN = "admin"
BOOTSTRAP = "bootstrap"
TOKEN_PREFIX = "ont_"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class Principal:
    """Who authenticated. In single-user mode `user` and `credential` are `None` and `kind` says
    which shared token was presented (`None`: no token, open mode)."""

    user: User | None = None
    credential: Credential | None = None
    kind: str | None = None
    client: str | None = None  # an external identity's OAuth client (`azp`), or `console`
    # permissions the deployment's configuration gives this identity; never stored on the account
    granted: frozenset[str] = frozenset()


class ExternalIdentity(Protocol):
    """Turns a token that is not one of ours (a provider's JWT) into a principal, or `None`."""

    async def principal_for_token(self, token: str) -> Principal | None: ...


def looks_like_jwt(token: str) -> bool:
    return token.count(".") == 2 and not token.startswith(TOKEN_PREFIX)


class AuthService:
    def __init__(
        self,
        store: Store,
        actors: ActorService,
        now: Callable[[], datetime],
        *,
        multi_user: bool = False,
        token: str | None = None,
        admin_token: str | None = None,
        single_user_kind: str = "human",
        agent_token: str | None = None,
        audit: AuditService | None = None,
        max_credentials: int = 0,
        credential_max_days: int = 0,
    ) -> None:
        self.store = store
        self.actors = actors
        self.now = now
        self.multi_user = multi_user
        self.token = token
        self.admin_token = admin_token
        self.single_user_kind = single_user_kind
        self.agent_token = agent_token
        self.audit = audit
        self.max_credentials = max_credentials
        self.credential_max_days = credential_max_days
        self.external: ExternalIdentity | None = None

    @property
    def required(self) -> bool:
        """Must requests carry a credential?"""
        return self.multi_user or self.token is not None or self.agent_token is not None

    # ---- bootstrap ------------------------------------------------------------

    async def bootstrap(self) -> None:
        """Multi-user mode: make sure the `admin` account and its bootstrap credential exist and
        match the configured token (rotate it by changing the setting)."""
        if not self.multi_user:
            return
        if not self.admin_token:
            await self._retire_bootstrap()  # no token configured: the break-glass key is gone
            return
        user = await self._user(ADMIN)
        if user is None:
            user = await self._create_user(ADMIN, ["admin", "global_write"])
        assert user.id is not None
        wanted = set(self._permissions(["admin", "global_write"]))
        if user.disabled or not wanted <= set(user.permissions):
            # the bootstrap account is the way back in: it cannot be locked out by an edit
            await self.store.apply(
                [
                    Update(
                        user.id,
                        {"disabled": False, "permissions": sorted(wanted | set(user.permissions))},
                    )
                ]
            )
        digest = hash_token(self.admin_token)
        existing = [
            c
            for c in await self.store.select("credential", {"user": user.id}, limit=50)
            if isinstance(c, Credential) and c.name == BOOTSTRAP
        ]
        now = self.now()
        if existing and existing[0].id is not None:
            if existing[0].token_hash != digest or existing[0].revoked_at is not None:
                await self.store.apply(
                    [
                        Update(
                            existing[0].id,
                            {
                                "token_hash": digest,
                                "token_hint": self.admin_token[-4:],
                                "revoked_at": None,
                            },
                        )
                    ]
                )
            return
        await self._create_credential(user, BOOTSTRAP, "human", None, digest, self.admin_token, now)

    async def _retire_bootstrap(self) -> None:
        """Without `ONTYRA_AUTH__ADMIN_TOKEN` the bootstrap credential cannot be used: revoke it
        (removing the setting is how an operator turns the master key off)."""
        user = await self._user(ADMIN)
        if user is None or user.id is None:
            return
        for c in await self.store.select("credential", {"user": user.id}, limit=50):
            if (
                isinstance(c, Credential)
                and c.id is not None
                and c.name == BOOTSTRAP
                and c.revoked_at is None
            ):
                await self.store.apply([Update(c.id, {"revoked_at": self.now()})])
                if self.audit:
                    await self.audit.record("bootstrap.retired", target=ADMIN)

    # ---- authenticating ---------------------------------------------------------

    async def authenticate(self, token: str | None) -> Principal | None:
        """The principal for a presented token, or `None`. Never raises on a bad token."""
        if not token:
            return None
        if not self.multi_user:
            presented = token.encode()
            # both are compared, so the time taken does not say which one a guess was near
            is_main = self.token is not None and hmac.compare_digest(presented, self.token.encode())
            is_agent = self.agent_token is not None and hmac.compare_digest(
                presented, self.agent_token.encode()
            )
            if is_agent:
                return Principal(kind="agent")
            return Principal(kind=self.single_user_kind) if is_main else None
        if self.external is not None and looks_like_jwt(token):
            return await self.external.principal_for_token(token)
        found = await self.store.select("credential", {"token_hash": hash_token(token)}, limit=1)
        if not found or not isinstance(found[0], Credential) or found[0].id is None:
            return None
        cred = found[0]
        if cred.id is None:
            return None
        cred_id = cred.id
        if cred.revoked_at is not None:
            return None
        now = self.now()
        if cred.expires_at is not None and now >= cred.expires_at:
            return None
        user = await self.store.get(cred.user)
        if not isinstance(user, User) or user.disabled:
            return None
        if cred.last_used_at is None or now - cred.last_used_at > timedelta(minutes=1):
            await self.store.apply([Update(cred_id, {"last_used_at": now})])
        return Principal(user=user, credential=cred)

    async def refresh(self, principal: Principal) -> Principal | None:
        """Revalidate a UI session so revocation, disablement and permission changes are live."""
        if not self.multi_user:
            return principal
        if principal.credential is None and principal.user is not None:  # an external identity
            if principal.user.id is None:
                return None
            fresh = await self.store.get(principal.user.id)
            if not isinstance(fresh, User) or fresh.disabled:
                return None
            return Principal(
                user=fresh,
                kind=principal.kind,
                client=principal.client,
                granted=principal.granted,
            )
        if principal.credential is None or principal.credential.id is None:
            return None
        cred = await self.store.get(principal.credential.id)
        if (
            not isinstance(cred, Credential)
            or cred.revoked_at is not None
            or (cred.expires_at is not None and self.now() >= cred.expires_at)
        ):
            return None
        user = await self.store.get(cred.user)
        if not isinstance(user, User) or user.disabled:
            return None
        return Principal(user=user, credential=cred)

    async def caller(
        self, principal: Principal, *, label: str, kind: str, harness: str | None
    ) -> Caller:
        """The caller for a principal. Open mode uses self-declared labels. A configured shared
        token binds every caller to the server-configured kind, the agent token to `agent`
        (headers never choose the kind once a token is required). Multi-user identity comes from
        the stored credential; request identity headers are ignored."""
        if principal.user is not None and principal.credential is None:
            return await self._external_caller(principal, principal.user)
        if principal.user is None or principal.credential is None:
            if self.multi_user:  # an account always comes with its credential
                raise errors.PermissionDeniedError("a credential is required")
            if principal.kind is not None:
                kind = principal.kind
            elif self.required:
                kind = self.single_user_kind
            return await self.actors.caller(kind=kind, name=label, harness=harness)
        user, cred = principal.user, principal.credential
        assert cred.id is not None
        permissions = frozenset(user.permissions)
        if cred.kind != "human":
            permissions -= {"admin"}
        return await self.actors.caller(
            kind=cred.kind,
            name=f"{user.name}.{cred.name}",
            harness=cred.harness,
            owner=user.owner,
            permissions=permissions,
            actor_id=RecordId("actor", cred.id.id),
            account=user.name,
            credential=cred.id,
        )

    async def _external_caller(self, principal: Principal, user: User) -> Caller:
        """A caller authenticated by an external identity: the console session (human) or a
        provider access token (an agent unless its client is a configured human one)."""
        kind = principal.kind if principal.kind in ("human", "agent") else "agent"
        client = principal.client or "oidc"
        permissions = frozenset(user.permissions) | principal.granted
        if kind != "human":
            permissions -= {"admin"}
        digest = hashlib.sha256(f"{user.name}\0{kind}\0{client}".encode()).hexdigest()[:20]
        return await self.actors.caller(
            kind=kind,
            name=f"{user.name}.{client}"[:80],
            harness=None if client == "console" else client,
            owner=user.owner,
            permissions=permissions,
            actor_id=RecordId("actor", f"oidc-{digest}"),
            account=user.name,
        )

    # ---- accounts (admin) ---------------------------------------------------------

    def _multi(self) -> None:
        if not self.multi_user:
            raise errors.NotFoundError("accounts exist only in multi-user mode")

    async def _log(self, action: str, by: Caller | None, **fields: object) -> None:
        if self.audit is not None:
            await self.audit.record(
                action,
                by_user=by.account if by else None,
                by_credential=by.credential if by else None,
                **fields,  # type: ignore[arg-type]
            )

    async def list_users(self) -> list[User]:
        self._multi()
        return [u for u in await self.store.select("user", limit=500) if isinstance(u, User)]

    async def get_user(self, name: str) -> User:
        self._multi()
        return await self._require_user(name)

    async def list_credentials(self, user: str | None = None) -> list[Credential]:
        self._multi()
        where = {"user": (await self._require_user(user)).id} if user else None
        rows = await self.store.select("credential", where, limit=1000)
        return [c for c in rows if isinstance(c, Credential)]

    async def list_identities(self, user: str | None = None) -> list[Identity]:
        self._multi()
        where = {"user": (await self._require_user(user)).id} if user else None
        rows = await self.store.select("identity", where, limit=1000)
        return [i for i in rows if isinstance(i, Identity)]

    async def create_user(
        self, name: str, permissions: list[str], *, by: Caller | None = None
    ) -> User:
        self._multi()
        if name == ADMIN or await self._user(name) is not None:
            raise errors.ConflictError(f"user {name!r} already exists")
        user = await self._create_user(name, permissions)
        await self._log("user.create", by, target=name, permissions=sorted(user.permissions))
        return user

    async def provision_user(self, name: str, permissions: list[str]) -> User:
        """Create an account for an external identity (the caller decided it is admitted)."""
        self._multi()
        user = await self._create_user(name, permissions)
        await self._log("user.provision", None, target=name)
        return user

    async def update_user(
        self,
        name: str,
        *,
        permissions: list[str] | None = None,
        disabled: bool | None = None,
        by: Caller | None = None,
    ) -> User:
        self._multi()
        user = await self._require_user(name)
        assert user.id is not None
        patch: dict[str, object] = {}
        if permissions is not None:
            patch["permissions"] = self._permissions(permissions)
        if disabled is not None:
            patch["disabled"] = disabled
        if patch:
            await self.store.apply([Update(user.id, patch)])
            await self._log(
                "user.update",
                by,
                target=name,
                permissions=patch.get("permissions"),
                disabled=patch.get("disabled"),
            )
        return await self._require_user(name)

    async def retire_user(self, name: str, *, by: Caller | None = None) -> User:
        """Take an account out of use: disabled, every credential revoked. Its memories stay (the
        history is immutable; see plans/33); `export_account` hands them over first."""
        self._multi()
        if name == ADMIN:
            raise errors.InvalidRequestError("the bootstrap account cannot be retired")
        user = await self._require_user(name)
        assert user.id is not None
        now = self.now()
        writes: list[Update | Delete] = [Update(user.id, {"disabled": True})]
        for grant in await self.store.select(
            "memory_read_grant", {"owner": user.owner}, limit=None
        ):
            if grant.id is not None:  # what it shared is withdrawn with it
                writes.append(Delete(grant.id))
        revoked = 0
        for c in await self.store.select("credential", {"user": user.id}, limit=1000):
            if isinstance(c, Credential) and c.id is not None and c.revoked_at is None:
                writes.append(Update(c.id, {"revoked_at": now}))
                revoked += 1
        await self.store.apply(writes)
        await self._log("user.retire", by, target=name, credentials_revoked=revoked)
        return await self._require_user(name)

    async def issue_credential(
        self,
        user: str,
        name: str,
        kind: str,
        harness: str | None = None,
        *,
        expires_in_days: int | None = None,
        by: Caller | None = None,
    ) -> tuple[Credential, str]:
        """Create a credential. The token is returned here and never again."""
        self._multi()
        account = await self._require_user(user)
        self._check_name(name)
        if kind not in ("human", "agent"):
            raise errors.InvalidRequestError("kind must be 'human' or 'agent'")
        assert account.id is not None
        active = [
            c
            for c in await self.store.select("credential", {"user": account.id}, limit=1000)
            if isinstance(c, Credential) and c.revoked_at is None and not self._expired(c)
        ]
        if any(c.name == name for c in active):
            raise errors.ConflictError(f"{user} already has an active credential {name!r}")
        if self.max_credentials and len(active) >= self.max_credentials:
            raise errors.QuotaExceededError(
                f"{user} already has {len(active)} active credentials (the limit is "
                f"{self.max_credentials}); revoke one first"
            )
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        now = self.now()
        cred = await self._create_credential(
            account,
            name,
            kind,
            harness,
            hash_token(token),
            token,
            now,
            expires_at=self._expiry(expires_in_days, now),
        )
        await self._log(
            "credential.issue", by, target=f"{user}/{name}", kind=kind, credential=str(cred.id)
        )
        return cred, token

    async def rotate_credential(
        self, credential: RecordId, *, by: Caller | None = None
    ) -> tuple[Credential, str]:
        """Replace a credential by a new token with the same name, kind and lifetime, in one
        atomic write: the old token stops working the moment the new one exists."""
        self._multi()
        old = await self.store.get(credential)
        if not isinstance(old, Credential) or old.id is None:
            raise errors.NotFoundError(f"{credential} does not exist")
        if old.revoked_at is not None or self._expired(old):
            raise errors.ConflictError("that credential is no longer active")
        now = self.now()
        lifetime = (
            None
            if old.expires_at is None
            else max(1, round((old.expires_at - old.created_at).days))
        )
        if lifetime and self.credential_max_days:
            lifetime = min(lifetime, self.credential_max_days)
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        new = Credential(
            user=old.user,
            name=old.name,
            kind=old.kind,
            harness=old.harness,
            token_hash=hash_token(token),
            token_hint=token[-4:],
            created_at=now,
            expires_at=self._expiry(lifetime, now),
        )
        rid = RecordId("credential", secrets.token_hex(10))
        await self.store.apply([Update(old.id, {"revoked_at": now}), Create.of(rid, new)])
        await self._log(
            "credential.rotate", by, target=str(old.id), credential=str(rid), name=old.name
        )
        return new.model_copy(update={"id": rid}), token

    async def revoke_credential(
        self, credential: RecordId, *, by: Caller | None = None
    ) -> Credential:
        self._multi()
        cred = await self.store.get(credential)
        if not isinstance(cred, Credential) or cred.id is None:
            raise errors.NotFoundError(f"{credential} does not exist")
        if cred.revoked_at is None:
            await self.store.apply([Update(cred.id, {"revoked_at": self.now()})])
            await self._log("credential.revoke", by, target=str(cred.id), name=cred.name)
        revoked = await self.store.get(credential)
        assert isinstance(revoked, Credential)
        return revoked

    async def link_identity(
        self, user: str, issuer: str, subject: str, email: str | None, *, by: Caller | None = None
    ) -> Identity:
        """Link an external identity to an existing account (an admin's decision: identities are
        never matched to accounts by name or e-mail)."""
        self._multi()
        account = await self._require_user(user)
        assert account.id is not None
        rid = identity_id(issuer, subject)
        if await self.store.get(rid) is not None:
            raise errors.ConflictError("that identity is already linked to an account")
        identity = Identity(
            user=account.id, issuer=issuer, subject=subject, email=email, created_at=self.now()
        )
        await self.store.apply([Create.of(rid, identity)])
        await self._log("identity.link", by, target=user, issuer=issuer, subject=subject)
        return identity.model_copy(update={"id": rid})

    async def unlink_identity(self, identity: RecordId, *, by: Caller | None = None) -> None:
        self._multi()
        found = await self.store.get(identity)
        if not isinstance(found, Identity) or found.id is None:
            raise errors.NotFoundError(f"{identity} does not exist")
        await self.store.apply([Delete(found.id)])
        await self._log("identity.unlink", by, target=str(found.id), subject=found.subject)

    # ---- the caller's own account -----------------------------------------------------------

    async def own_user(self, caller: Caller) -> User:
        self._multi()
        if caller.account is None:
            raise errors.NotFoundError("this caller has no account")
        return await self._require_user(caller.account)

    async def own_credential(self, caller: Caller, credential: RecordId) -> Credential:
        """A credential of the caller's own account (others look like they do not exist)."""
        user = await self.own_user(caller)
        found = await self.store.get(credential)
        if not isinstance(found, Credential) or found.user != user.id:
            raise errors.NotFoundError(f"{credential} does not exist")
        return found

    # ---- internals ------------------------------------------------------------------

    def _expired(self, cred: Credential) -> bool:
        return cred.expires_at is not None and self.now() >= cred.expires_at

    def _expiry(self, days: int | None, now: datetime) -> datetime | None:
        """The expiry for a new credential: what was asked, capped by the deployment's maximum
        lifetime (which is also the default when nothing is asked)."""
        cap = self.credential_max_days
        if days is not None and days < 1:
            raise errors.InvalidRequestError("expires_in_days must be at least 1")
        if cap and (days is None or days > cap):
            if days is not None:
                raise errors.InvalidRequestError(
                    f"credentials may last at most {cap} days on this deployment"
                )
            days = cap
        return now + timedelta(days=days) if days else None

    def _check_name(self, name: str) -> None:
        if not NAME.match(name) or name == "global":
            raise errors.InvalidRequestError(
                "names are 1-32 characters: a-z, 0-9, '-', '_', starting with a letter or digit"
            )

    def _permissions(self, permissions: list[str]) -> list[str]:
        bad = sorted(set(permissions) - {"global_write", "admin"})
        if bad:
            raise errors.InvalidRequestError(f"unknown permission {bad}")
        return sorted(set(permissions))

    async def _user(self, name: str) -> User | None:
        found = await self.store.select("user", {"name": name}, limit=1)
        return found[0] if found and isinstance(found[0], User) else None

    async def _require_user(self, name: str | None) -> User:
        user = await self._user(name or "")
        if user is None:
            raise errors.NotFoundError(f"user {name!r} does not exist")
        return user

    async def _create_user(self, name: str, permissions: list[str]) -> User:
        if name != ADMIN:
            self._check_name(name)
        owner = await self.actors.ensure_owner("user", name)
        user = User(
            name=name,
            owner=owner,
            permissions=self._permissions(permissions),  # type: ignore[arg-type]
            created_at=self.now(),
        )
        rid = RecordId("user", name)
        await self.store.apply([Create.of(rid, user)])
        return user.model_copy(update={"id": rid})

    async def _create_credential(
        self,
        user: User,
        name: str,
        kind: str,
        harness: str | None,
        digest: str,
        token: str,
        now: datetime,
        expires_at: datetime | None = None,
    ) -> Credential:
        assert user.id is not None
        cred = Credential(
            user=user.id,
            name=name,
            kind=kind,  # type: ignore[arg-type]
            harness=harness,
            token_hash=digest,
            token_hint=token[-4:],
            created_at=now,
            expires_at=expires_at,
        )
        rid = RecordId("credential", secrets.token_hex(10))
        await self.store.apply([Create.of(rid, cred)])
        return cred.model_copy(update={"id": rid})


def identity_id(issuer: str, subject: str) -> RecordId:
    """The record id of an external identity: derived from the pair, so it is a lookup and an
    identity can link to one account only."""
    return RecordId("identity", hashlib.sha256(f"{issuer}\0{subject}".encode()).hexdigest()[:32])
