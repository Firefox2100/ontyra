from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from ontyra.models.recall import ClearDeliveriesResult, DeliveryLedger
from ontyra.transports.rest.deps import CallerDep, RecallServiceDep

router = APIRouter(tags=["recall"])


@router.get(
    "/deliveries",
    summary="Inspect the no-repeat delivery ledger",
    description="Returns only this caller owner's entries, newest first. Filter by session, "
    "workspace, or both to diagnose why recall abstained as already delivered.",
)
async def deliveries(
    caller: CallerDep,
    service: RecallServiceDep,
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
    service: RecallServiceDep,
    session: Annotated[str | None, Query(min_length=1)] = None,
    workspace: Annotated[str | None, Query(min_length=1)] = None,
) -> ClearDeliveriesResult:
    return await service.clear_deliveries(caller, session=session, workspace=workspace)
