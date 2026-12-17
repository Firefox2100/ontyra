from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, status

from ontyra.models import RecordId
from ontyra.models.auth import (
    AuditView,
    CredentialCreate,
    CredentialView,
    IdentityLink,
    IdentityView,
    IssuedCredential,
    UserCreate,
    UserUpdate,
    UserView,
)
from ontyra.transports.rest.deps import AdminDep, ServicesDep

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/users", summary="List accounts (multi-user mode, administrators)")
async def list_users(_: AdminDep, services: ServicesDep) -> list[UserView]:
    return [UserView.of(u) for u in await services.auth.list_users()]


@router.post("/users", status_code=status.HTTP_201_CREATED, summary="Create an account")
async def create_user(body: UserCreate, caller: AdminDep, services: ServicesDep) -> UserView:
    user = await services.auth.create_user(body.name, list(body.permissions), by=caller)
    return UserView.of(user)


@router.patch("/users/{name}", summary="Change an account's permissions or disable it")
async def update_user(
    name: str, body: UserUpdate, caller: AdminDep, services: ServicesDep
) -> UserView:
    user = await services.auth.update_user(
        name,
        permissions=list(body.permissions) if body.permissions is not None else None,
        disabled=body.disabled,
        by=caller,
    )
    return UserView.of(user)


@router.post(
    "/users/{name}/retire",
    summary="Retire an account: disable it and revoke every credential",
    description="Memories are kept (revisions are immutable); export them first with "
    "`GET /v1/admin/users/{name}/export`.",
)
async def retire_user(name: str, caller: AdminDep, services: ServicesDep) -> UserView:
    return UserView.of(await services.auth.retire_user(name, by=caller))


@router.get(
    "/users/{name}/export",
    summary="Everything an account owns, as one document",
    description="Memories with their revisions, proposals, episodes, feedback, source checks and "
    "tasks, plus the account's credentials (without secrets) and identities.",
)
async def export_user(name: str, caller: AdminDep, services: ServicesDep) -> dict[str, Any]:
    user = await services.auth.get_user(name)
    await services.audit.record("account.export", by_user=caller.account, target=name)
    return await services.account_export.export(user)


@router.get("/credentials", summary="List credentials (never the tokens)")
async def list_credentials(
    _: AdminDep,
    services: ServicesDep,
    user: Annotated[str | None, Query()] = None,
) -> list[CredentialView]:
    return [CredentialView.of(c) for c in await services.auth.list_credentials(user)]


@router.post(
    "/users/{name}/credentials",
    status_code=status.HTTP_201_CREATED,
    summary="Issue a credential to an account",
    description="One account can hold several: one for the person, one per agent harness. "
    "The token is in this response only; it is stored as a hash and cannot be shown again.",
)
async def issue_credential(
    name: str, body: CredentialCreate, caller: AdminDep, services: ServicesDep
) -> IssuedCredential:
    cred, token = await services.auth.issue_credential(
        name,
        body.name,
        body.kind,
        body.harness,
        expires_in_days=body.expires_in_days,
        by=caller,
    )
    return IssuedCredential(credential=CredentialView.of(cred), token=token)


@router.post("/credentials/{credential_id}/revoke", summary="Revoke a credential")
async def revoke_credential(
    credential_id: str, caller: AdminDep, services: ServicesDep
) -> CredentialView:
    cred = await services.auth.revoke_credential(RecordId("credential", credential_id), by=caller)
    return CredentialView.of(cred)


@router.post(
    "/credentials/{credential_id}/rotate",
    summary="Replace a credential's token (the old one stops working at once)",
)
async def rotate_credential(
    credential_id: str, caller: AdminDep, services: ServicesDep
) -> IssuedCredential:
    cred, token = await services.auth.rotate_credential(
        RecordId("credential", credential_id), by=caller
    )
    return IssuedCredential(credential=CredentialView.of(cred), token=token)


@router.get("/identities", summary="List linked external identities (OIDC)")
async def list_identities(
    _: AdminDep, services: ServicesDep, user: Annotated[str | None, Query()] = None
) -> list[IdentityView]:
    return [IdentityView.of(i) for i in await services.auth.list_identities(user)]


@router.post(
    "/users/{name}/identities",
    status_code=status.HTTP_201_CREATED,
    summary="Link an external identity to an existing account",
    description="Identities are never matched to accounts by name or e-mail. Link by the "
    "provider's `sub` (shown in the audit log when a sign-in finds no account).",
)
async def link_identity(
    name: str, body: IdentityLink, caller: AdminDep, services: ServicesDep
) -> IdentityView:
    issuer = body.issuer or (services.oidc.policy.issuer if services.oidc else None)
    if not issuer:
        from ontyra.services import errors

        raise errors.InvalidRequestError("no issuer: OIDC is not configured, give `issuer`")
    identity = await services.auth.link_identity(name, issuer, body.subject, body.email, by=caller)
    return IdentityView.of(identity)


@router.delete("/identities/{identity_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unlink_identity(identity_id: str, caller: AdminDep, services: ServicesDep) -> None:
    await services.auth.unlink_identity(RecordId("identity", identity_id), by=caller)


@router.get("/audit", summary="The audit trail of accounts and access, newest first")
async def audit(
    _: AdminDep,
    services: ServicesDep,
    action: Annotated[str | None, Query()] = None,
    user: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[AuditView]:
    return [
        AuditView.of(e) for e in await services.audit.events(action=action, user=user, limit=limit)
    ]
