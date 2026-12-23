"""Transport-visible models for accounts and credentials (never the token hash)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from ontyra.models.base import Model, RecordId
from ontyra.models.core import AuditEvent, Credential, Identity, Permission, User


class UserCreate(Model):
    name: str
    permissions: list[Permission] = []


class UserUpdate(Model):
    permissions: list[Permission] | None = None
    disabled: bool | None = None


class UserView(Model):
    id: RecordId
    name: str
    owner: RecordId
    permissions: list[Permission]
    disabled: bool

    @classmethod
    def of(cls, user: User) -> UserView:
        assert user.id is not None
        return cls(
            id=user.id,
            name=user.name,
            owner=user.owner,
            permissions=user.permissions,
            disabled=user.disabled,
        )


class CredentialCreate(Model):
    name: str
    kind: Literal["human", "agent"] = "agent"
    harness: str | None = None
    expires_in_days: int | None = None  # None: the deployment's default (maybe no expiry)


class IdentityLink(Model):
    """Link an external identity (OIDC) to an account by hand."""

    subject: str
    issuer: str | None = None  # the configured issuer when omitted
    email: str | None = None


class IdentityView(Model):
    id: RecordId
    user: RecordId
    issuer: str
    subject: str
    email: str | None
    created_at: datetime
    last_seen_at: datetime | None

    @classmethod
    def of(cls, identity: Identity) -> IdentityView:
        assert identity.id is not None
        return cls(
            id=identity.id,
            user=identity.user,
            issuer=identity.issuer,
            subject=identity.subject,
            email=identity.email,
            created_at=identity.created_at,
            last_seen_at=identity.last_seen_at,
        )


class AuditView(Model):
    at: datetime
    action: str
    outcome: str
    by_user: str | None
    by_credential: str | None
    target: str | None
    detail: dict[str, object]

    @classmethod
    def of(cls, event: AuditEvent) -> AuditView:
        return cls(
            at=event.at,
            action=event.action,
            outcome=event.outcome,
            by_user=event.by_user,
            by_credential=event.by_credential,
            target=event.target,
            detail=event.detail,
        )


class AccountView(Model):
    """The caller's own account: who the daemon thinks they are."""

    name: str
    owner: RecordId
    permissions: list[Permission]
    credential: CredentialView | None
    identities: list[IdentityView]


class OidcPolicy(Model):
    """Who may sign in through the external provider, and how (built from the settings)."""

    issuer: str
    user_claim: Literal["sub", "email", "preferred_username"] = "preferred_username"
    groups_claim: str = "groups"
    allowed: list[str] = []
    admins: list[str] = []
    human_clients: list[str] = []
    auto_provision: bool = True


class CredentialView(Model):
    id: RecordId
    user: RecordId
    name: str
    kind: Literal["human", "agent"]
    harness: str | None
    token_hint: str  # the last characters of the token, to tell credentials apart
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None

    @classmethod
    def of(cls, cred: Credential) -> CredentialView:
        assert cred.id is not None
        return cls(
            id=cred.id,
            user=cred.user,
            name=cred.name,
            kind=cred.kind,
            harness=cred.harness,
            token_hint=cred.token_hint,
            created_at=cred.created_at,
            expires_at=cred.expires_at,
            revoked_at=cred.revoked_at,
            last_used_at=cred.last_used_at,
        )


class IssuedCredential(Model):
    """The only time the token is ever shown."""

    credential: CredentialView
    token: str


class Limits(Model):
    """Per-account resource limits (0 = none). Built from `ONTYRA_LIMITS__*`."""

    max_memories: int = 0
    max_episodes: int = 0
    max_pending_proposals: int = 0
    max_credentials: int = 0
    max_grants: int = 0
    max_document_bytes: int = 0
    scan_cooldown_seconds: float = 0.0
