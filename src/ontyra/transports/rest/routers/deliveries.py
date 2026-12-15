from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from ontyra.models.recall import ClearDeliveriesResult, DeliveryLedger, RecallUsage, SessionView
from ontyra.transports.rest.deps import CallerDep, RecallUsageViewDep

router = APIRouter(tags=["recall"])


@router.get(
    "/recall/usage",
    summary="How recall calls fared: silent, repeated, per transport",
    description="Counts of recall, briefing and check calls over the last `days` for this "
    "owner, by how it was called (`hook` a harness's push, `tool` the agent's own call, "
    "`mcp`, `console`, `rest` any other client): how many were "
    "silent and why, and how many repeated a query the session had already asked. Shows "
    "how much pull was not needed. Drawn from recorded traces, which are pruned.",
)
async def recall_usage(
    caller: CallerDep,
    service: RecallUsageViewDep,
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> RecallUsage:
    return await service.usage(caller, days=days)


@router.get(
    "/recall/sessions/{session}",
    summary="What one session was shown",
    description="Every recall, briefing and check this owner's session received, oldest first: "
    "what was asked, what came back (the text of each memory) or why nothing did, and what "
    "was reported about it afterwards (`applied`, `helpful`, ...). Drawn from recorded traces, "
    "which are pruned.",
)
async def recall_session(
    session: str, caller: CallerDep, service: RecallUsageViewDep
) -> SessionView:
    return await service.session_view(caller, session)


@router.get(
    "/deliveries",
    summary="Inspect the no-repeat delivery ledger",
    description="Returns only this caller owner's entries, newest first. Filter by session, "
    "workspace, or both to diagnose why recall abstained as already delivered.",
)
async def deliveries(
    caller: CallerDep,
    service: RecallUsageViewDep,
    session: Annotated[str | None, Query(min_length=1)] = None,
    workspace: Annotated[str | None, Query(min_length=1)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> DeliveryLedger:
    return await service.deliveries(caller, session=session, workspace=workspace, limit=limit)


@router.delete(
    "/deliveries",
    summary="Reset a session or workspace delivery ledger",
    description="Deletes only this caller owner's matching delivery entries. At least one of "
    "session or workspace is required; supplying both resets their intersection.",
)
async def clear_deliveries(
    caller: CallerDep,
    service: RecallUsageViewDep,
    session: Annotated[str | None, Query(min_length=1)] = None,
    workspace: Annotated[str | None, Query(min_length=1)] = None,
) -> ClearDeliveriesResult:
    return await service.clear_deliveries(caller, session=session, workspace=workspace)
