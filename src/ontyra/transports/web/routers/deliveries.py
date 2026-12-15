from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ontyra.services import errors
from ontyra.transports.rest.deps import MemoryServiceDep, RecallUsageViewDep
from ontyra.transports.web.deps import SameOriginDep, UiCallerDep, templates

router = APIRouter(prefix="/ui", tags=["ui"], include_in_schema=False)


@router.get("/deliveries", response_class=HTMLResponse)
async def deliveries(
    request: Request,
    caller: UiCallerDep,
    recall: RecallUsageViewDep,
    memory: MemoryServiceDep,
    session: Annotated[str, Query()] = "",
    workspace: Annotated[str, Query()] = "",
) -> HTMLResponse:
    """What this reader was already shown, newest first.

    An entry here is why a recall stays silent: the ledger drops what the same session (or, for a
    while, the same workspace) has seen. Clearing one is how a person asks for it again.
    """
    ledger = await recall.deliveries(
        caller,
        session=session.strip() or None,
        workspace=workspace.strip() or None,
        limit=200,
    )
    memories = await memory.get_memories(
        caller, [delivery.memory for delivery in ledger.deliveries]
    )
    memory_names = {view.memory.id: view.text for view in memories}
    usage = await recall.usage(caller, days=30)
    return templates.TemplateResponse(
        request,
        "deliveries.html",
        {
            "ledger": ledger,
            "usage": usage,
            "memory_names": memory_names,
            "session": session,
            "workspace": workspace,
            "nav": "deliveries",
            "back": str(request.url.path) + ("?" + request.url.query if request.url.query else ""),
        },
    )


@router.post("/deliveries/clear", dependencies=[SameOriginDep])
async def clear(
    caller: UiCallerDep,
    recall: RecallUsageViewDep,
    session: Annotated[str, Form()] = "",
    workspace: Annotated[str, Form()] = "",
    back: Annotated[str, Form()] = "/ui/deliveries",
) -> RedirectResponse:
    """Reset the ledger for one reader, so the next recall may show those memories again."""
    if not session.strip() and not workspace.strip():
        raise errors.InvalidRequestError("give a session or a workspace to reset")
    await recall.clear_deliveries(
        caller, session=session.strip() or None, workspace=workspace.strip() or None
    )
    target = back if back.startswith("/ui/deliveries") else "/ui/deliveries"
    return RedirectResponse(target, status_code=303)


@router.get("/sessions/{session}", response_class=HTMLResponse)
async def session_view(
    request: Request, session: str, caller: UiCallerDep, recall: RecallUsageViewDep
) -> HTMLResponse:
    """What one session was shown, call by call: the answer to "what did the agent see"."""
    return templates.TemplateResponse(
        request,
        "session.html",
        {"view": await recall.session_view(caller, session), "nav": "deliveries"},
    )
