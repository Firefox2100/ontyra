from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ontyra.services import errors
from ontyra.transports.rest.deps import ServicesDep
from ontyra.transports.web import i18n
from ontyra.transports.web.deps import (
    SESSION_COOKIE,
    SameOriginDep,
    open_session,
    sessions,
    templates,
)
from ontyra.transports.web.i18n import _

router = APIRouter(prefix="/ui", include_in_schema=False)

OIDC_COOKIE = "ontyra_oidc"
OIDC_PATH = "/ui/login/oidc"


def _sso(request: Request, services: ServicesDep) -> bool:
    return services.oidc is not None and bool(getattr(request.app.state, "ui_oidc_url", None))


def _secure(request: Request) -> bool:
    return bool(getattr(request.app.state, "ui_cookie_secure", False))


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, services: ServicesDep) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "nav": "",
            "needed": services.auth.required,
            "error": None,
            "sso": _sso(request, services),
        },
    )


@router.post("/login", dependencies=[SameOriginDep], response_model=None)
async def login(
    request: Request, services: ServicesDep, token: Annotated[str, Form()]
) -> RedirectResponse | HTMLResponse:
    principal = await services.auth.authenticate(token.strip())
    error = None
    if principal is None:
        error = _("That token is not valid.")
    elif principal.user is not None and principal.credential is None:
        # a provider's access token: the console signs in through the provider, never by paste
        error = _("That is not a credential token. Use single sign-on.")
    elif (principal.credential is not None and principal.credential.kind != "human") or (
        principal.kind == "agent" and services.auth.agent_token is not None
    ):
        error = _("That is an agent credential. Sign in with a human credential.")
    if error is not None:
        return templates.TemplateResponse(
            request,
            "login.html",
            {"nav": "", "needed": True, "error": error, "sso": _sso(request, services)},
            status_code=401,
        )
    assert principal is not None
    sid, max_age = open_session(request, principal)
    response = RedirectResponse("/ui/", status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        sid,
        max_age=max_age,
        httponly=True,
        secure=getattr(request.app.state, "ui_cookie_secure", False),
        samesite="strict",
        path="/ui",
    )
    return response


def _denied(
    request: Request, services: ServicesDep, error: str, status_code: int = 401
) -> HTMLResponse:
    response = templates.TemplateResponse(
        request,
        "login.html",
        {"nav": "", "needed": True, "error": error, "sso": _sso(request, services)},
        status_code=status_code,
    )
    response.delete_cookie(OIDC_COOKIE, path=OIDC_PATH)
    return response


@router.get("/login/oidc", response_model=None)
async def oidc_start(request: Request, services: ServicesDep) -> RedirectResponse | HTMLResponse:
    """Send the browser to the identity provider (authorization code flow with PKCE)."""
    base = getattr(request.app.state, "ui_oidc_url", None)
    if services.oidc is None or not base:
        return _denied(request, services, _("Single sign-on is not configured."), 404)
    try:
        url, state = await services.oidc.start(f"{base}/ui/login/oidc/callback")
    except (errors.AuthenticationError, errors.RateLimitedError):
        return _denied(request, services, _("The identity provider is not reachable."), 503)
    response = RedirectResponse(url, status_code=303)
    # Lax, not Strict: the provider sends the browser back here from another site
    response.set_cookie(
        OIDC_COOKIE,
        state,
        max_age=600,
        httponly=True,
        secure=_secure(request),
        samesite="lax",
        path=OIDC_PATH,
    )
    return response


@router.get("/login/oidc/callback", response_model=None)
async def oidc_callback(
    request: Request,
    services: ServicesDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    base = getattr(request.app.state, "ui_oidc_url", None)
    bound = request.cookies.get(OIDC_COOKIE, "")
    if services.oidc is None or not base:
        return _denied(request, services, _("Single sign-on is not configured."), 404)
    if error or not code or not state or not bound or not hmac.compare_digest(bound, state):
        return _denied(request, services, _("The sign-in could not be completed. Try again."))
    try:
        principal = await services.oidc.finish(state, code, f"{base}/ui/login/oidc/callback")
    except errors.PermissionDeniedError:
        return _denied(request, services, _("This identity may not use this daemon."), 403)
    except errors.ServiceError:
        return _denied(request, services, _("The sign-in could not be completed. Try again."))
    sid, max_age = open_session(request, principal)
    # a page, not a redirect: after a redirect chain that began on the provider's site, the
    # browser would still treat the next request as cross-site and withhold the Strict cookie
    response = HTMLResponse(
        '<!doctype html><meta charset="utf-8">'
        '<meta http-equiv="refresh" content="0; url=/ui/">'
        '<title>Ontyra</title><p><a href="/ui/">Continue</a></p>'
    )
    response.set_cookie(
        SESSION_COOKIE,
        sid,
        max_age=max_age,
        httponly=True,
        secure=_secure(request),
        samesite="strict",
        path="/ui",
    )
    response.delete_cookie(OIDC_COOKIE, path=OIDC_PATH)
    return response


@router.post("/logout", dependencies=[SameOriginDep])
async def logout(request: Request) -> RedirectResponse:
    sessions(request).pop(request.cookies.get(SESSION_COOKIE, ""), None)
    response = RedirectResponse("/ui/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/ui")
    return response


@router.post("/language", dependencies=[SameOriginDep])
async def set_language(
    request: Request, language: Annotated[str, Form()], next: Annotated[str, Form()] = "/ui/"
) -> RedirectResponse:
    """Remember the console's language in a cookie. It holds no secret, so it needs no sign-in;
    only a page of this console may go back to (`next` outside `/ui` goes home)."""
    target = next if next.startswith("/ui") and not next.startswith("//") else "/ui/"
    response = RedirectResponse(target, status_code=303)
    if language in i18n.LANGUAGES:
        response.set_cookie(
            i18n.COOKIE,
            language,
            max_age=365 * 24 * 3600,
            httponly=True,
            secure=getattr(request.app.state, "ui_cookie_secure", False),
            samesite="strict",
            path="/ui",
        )
    return response
