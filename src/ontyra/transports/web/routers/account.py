"""The signed-in person's account page: credentials, export, and (administrators) accounts and
the audit trail. A new token is shown on the response to the request that created it, once."""

from __future__ import annotations

import json
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ontyra.models import RecordId
from ontyra.models.auth import AuditView, CredentialView, IdentityView, UserView
from ontyra.services import errors
from ontyra.transports.rest.deps import ServicesDep
from ontyra.transports.web.deps import SameOriginDep, UiCallerDep, templates
from ontyra.transports.web.i18n import _

router = APIRouter(prefix="/ui", tags=["ui"], include_in_schema=False)


def _back(message: str | None = None) -> RedirectResponse:
    return RedirectResponse(
        "/ui/account" + (f"?note={quote(message)}" if message else ""), status_code=303
    )


async def _page(
    request: Request,
    services: ServicesDep,
    caller: UiCallerDep,
    *,
    note: str | None = None,
    issued: dict[str, str] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    context: dict[str, Any] = {
        "nav": "account",
        "note": note,
        "issued": issued,
        "accounts": services.auth.multi_user and caller.account is not None,
        "admin": caller.has("admin") and caller.actor.kind == "human",
        "max_days": services.auth.credential_max_days,
    }
    if context["accounts"]:
        user = await services.auth.own_user(caller)
        context["user"] = UserView.of(user)
        context["credentials"] = [
            CredentialView.of(c) for c in await services.auth.list_credentials(user.name)
        ]
        context["identities"] = [
            IdentityView.of(i) for i in await services.auth.list_identities(user.name)
        ]
        if context["admin"]:
            context["users"] = [UserView.of(u) for u in await services.auth.list_users()]
            context["audit"] = [AuditView.of(e) for e in await services.audit.events(limit=50)]
    response = templates.TemplateResponse(request, "account.html", context, status_code=status_code)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/account", response_class=HTMLResponse)
async def account_page(
    request: Request, caller: UiCallerDep, services: ServicesDep, note: str | None = None
) -> HTMLResponse:
    return await _page(request, services, caller, note=note)


def _days(value: str) -> int | None:
    """Empty means "not asked". Anything else must be a whole number of days: reading a typo
    as "not asked" would issue a token that never expires."""
    text = value.strip()
    if not text:
        return None
    if not (text.isascii() and text.isdigit() and int(text) > 0):
        raise errors.InvalidRequestError("days must be a whole number, at least 1")
    return int(text)


@router.post("/account/credentials", dependencies=[SameOriginDep], response_model=None)
async def issue(
    request: Request,
    caller: UiCallerDep,
    services: ServicesDep,
    name: Annotated[str, Form()],
    harness: Annotated[str, Form()] = "",
    days: Annotated[str, Form()] = "",
) -> HTMLResponse:
    user = await services.auth.own_user(caller)
    try:
        cred, token = await services.auth.issue_credential(
            user.name,
            name.strip(),
            "agent",
            harness.strip() or None,
            expires_in_days=_days(days),
            by=caller,
        )
    except (errors.InvalidRequestError, errors.ConflictError, errors.QuotaExceededError) as exc:
        return await _page(request, services, caller, note=str(exc), status_code=422)
    return await _page(request, services, caller, issued={"name": cred.name, "token": token})


@router.post("/account/credentials/{credential_id}/rotate", dependencies=[SameOriginDep])
async def rotate(
    request: Request, credential_id: str, caller: UiCallerDep, services: ServicesDep
) -> HTMLResponse:
    own = await services.auth.own_credential(caller, RecordId("credential", credential_id))
    assert own.id is not None
    try:
        cred, token = await services.auth.rotate_credential(own.id, by=caller)
    except errors.ServiceError as exc:
        return await _page(request, services, caller, note=str(exc), status_code=409)
    return await _page(request, services, caller, issued={"name": cred.name, "token": token})


@router.post("/account/credentials/{credential_id}/revoke", dependencies=[SameOriginDep])
async def revoke(
    credential_id: str, caller: UiCallerDep, services: ServicesDep
) -> RedirectResponse:
    own = await services.auth.own_credential(caller, RecordId("credential", credential_id))
    assert own.id is not None
    await services.auth.revoke_credential(own.id, by=caller)
    return _back(_("Credential revoked."))


@router.get("/account/export")
async def export(caller: UiCallerDep, services: ServicesDep) -> Response:
    user = await services.auth.own_user(caller)
    await services.audit.record("account.export", by_user=caller.account, target=user.name)
    body = json.dumps(await services.account_export.export(user), indent=2, ensure_ascii=False)
    return Response(
        body,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="ontyra-{user.name}.json"',
            "Cache-Control": "no-store",
        },
    )


def _require_admin(caller: UiCallerDep) -> None:
    if not (caller.has("admin") and caller.actor.kind == "human"):
        raise errors.PermissionDeniedError("this needs an administrator")


@router.post("/account/users", dependencies=[SameOriginDep], response_model=None)
async def create_user(
    request: Request,
    caller: UiCallerDep,
    services: ServicesDep,
    name: Annotated[str, Form()],
) -> RedirectResponse | HTMLResponse:
    _require_admin(caller)
    try:
        await services.auth.create_user(name.strip(), [], by=caller)
    except (errors.InvalidRequestError, errors.ConflictError) as exc:
        return await _page(request, services, caller, note=str(exc), status_code=422)
    return _back(_("Account created."))


@router.post("/account/users/{name}/disable", dependencies=[SameOriginDep])
async def disable(name: str, caller: UiCallerDep, services: ServicesDep) -> RedirectResponse:
    _require_admin(caller)
    await services.auth.update_user(name, disabled=True, by=caller)
    return _back(_("Account disabled."))


@router.post("/account/users/{name}/enable", dependencies=[SameOriginDep])
async def enable(name: str, caller: UiCallerDep, services: ServicesDep) -> RedirectResponse:
    _require_admin(caller)
    await services.auth.update_user(name, disabled=False, by=caller)
    return _back(_("Account enabled."))


@router.post("/account/users/{name}/retire", dependencies=[SameOriginDep], response_model=None)
async def retire(
    request: Request, name: str, caller: UiCallerDep, services: ServicesDep
) -> RedirectResponse | HTMLResponse:
    _require_admin(caller)
    try:
        await services.auth.retire_user(name, by=caller)
    except errors.InvalidRequestError as exc:
        return await _page(request, services, caller, note=str(exc), status_code=422)
    return _back(_("Account retired: disabled, credentials revoked."))
