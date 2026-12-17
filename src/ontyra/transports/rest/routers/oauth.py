"""OAuth protected resource metadata (RFC 9728), served only when external identity is on."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

router = APIRouter(include_in_schema=False)


@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/{path:path}")
async def protected_resource(request: Request, path: str = "") -> dict[str, Any]:
    oauth = getattr(request.app.state, "oauth", None)
    if oauth is None:
        raise HTTPException(404, "OAuth is not configured")
    return oauth.document()
