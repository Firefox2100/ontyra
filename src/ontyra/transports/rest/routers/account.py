"""The signed-in account's own view and credentials (multi-user mode)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, status

from ontyra.models import RecordId
from ontyra.models.auth import (
    AccountView,
    CredentialCreate,
    CredentialView,
    IdentityView,
    IssuedCredential,
)
from ontyra.services import errors
from ontyra.transports.rest.deps import CallerDep, HumanDep, ServicesDep

router = APIRouter(prefix="/account", tags=["account"])


@router.get("", summary="Who am I: the account, its permissions and the credential in use")
async def me(caller: CallerDep, services: ServicesDep) -> AccountView:
    user = await services.auth.own_user(caller)
    assert user.id is not None
    creds = await services.auth.list_credentials(user.name)
    identities = await services.auth.list_identities(user.name)
    current = next((c for c in creds if c.id == caller.credential), None)
    return AccountView(
        name=user.name,
        owner=user.owner,
        permissions=sorted(set(user.permissions) | caller.permissions),  # type: ignore[arg-type]
        credential=CredentialView.of(current) if current else None,
        identities=[IdentityView.of(i) for i in identities],
    )


@router.get("/credentials", summary="Your credentials (never the tokens)")
async def credentials(caller: CallerDep, services: ServicesDep) -> list[CredentialView]:
    user = await services.auth.own_user(caller)
    return [CredentialView.of(c) for c in await services.auth.list_credentials(user.name)]


@router.post(
    "/credentials",
    status_code=status.HTTP_201_CREATED,
    summary="Issue yourself an agent credential",
    description="For a harness you run (Claude Code, Codex...). The token is in this response "
    "only. Human credentials are issued by an administrator.",
)
async def issue(
    body: CredentialCreate, caller: HumanDep, services: ServicesDep
) -> IssuedCredential:
    if body.kind != "agent":
        raise errors.PermissionDeniedError("only an administrator issues human credentials")
    user = await services.auth.own_user(caller)
    cred, token = await services.auth.issue_credential(
        user.name,
        body.name,
        "agent",
        body.harness,
        expires_in_days=body.expires_in_days,
        by=caller,
    )
    return IssuedCredential(credential=CredentialView.of(cred), token=token)


@router.post("/credentials/{credential_id}/revoke", summary="Revoke one of your credentials")
async def revoke(credential_id: str, caller: HumanDep, services: ServicesDep) -> CredentialView:
    own = await services.auth.own_credential(caller, RecordId("credential", credential_id))
    assert own.id is not None
    return CredentialView.of(await services.auth.revoke_credential(own.id, by=caller))


@router.post(
    "/credentials/{credential_id}/rotate",
    summary="Replace one of your credentials' token (the old one stops working at once)",
)
async def rotate(credential_id: str, caller: HumanDep, services: ServicesDep) -> IssuedCredential:
    own = await services.auth.own_credential(caller, RecordId("credential", credential_id))
    assert own.id is not None
    cred, token = await services.auth.rotate_credential(own.id, by=caller)
    return IssuedCredential(credential=CredentialView.of(cred), token=token)


@router.get("/export", summary="Everything your account owns, as one document")
async def export(caller: HumanDep, services: ServicesDep) -> dict[str, Any]:
    user = await services.auth.own_user(caller)
    await services.audit.record("account.export", by_user=caller.account, target=user.name)
    return await services.account_export.export(user)
