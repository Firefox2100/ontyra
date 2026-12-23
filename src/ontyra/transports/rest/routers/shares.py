"""Sharing as each side sees it: what was offered to the caller, and what they shared out."""

from __future__ import annotations

from fastapi import APIRouter, Response

from ontyra.models import Model, RecordId
from ontyra.services.memory_sharing import IncomingShare, OutgoingShare
from ontyra.transports.rest.deps import CallerDep, MemoryServiceDep

router = APIRouter(prefix="/shares", tags=["sharing"])


class AcceptRequest(Model):
    revision: str


def _record(value: str, table: str) -> RecordId:
    """An id with or without its table prefix."""
    head, sep, ident = value.partition(":")
    return RecordId(table, ident) if sep and head == table else RecordId(table, value)


@router.get("/incoming", summary="Memories offered to your account")
async def incoming(
    caller: CallerDep, memory: MemoryServiceDep, response: Response
) -> list[IncomingShare]:
    response.headers["Cache-Control"] = "no-store"
    return await memory.sharing.incoming(caller)


@router.get("/outgoing", summary="Who can read which of your memories")
async def outgoing(
    caller: CallerDep, memory: MemoryServiceDep, response: Response
) -> list[OutgoingShare]:
    response.headers["Cache-Control"] = "no-store"
    return await memory.sharing.outgoing(caller)


@router.post("/{memory_id}/accept", status_code=204, summary="Let a share take part in your recall")
async def accept(
    memory_id: str, body: AcceptRequest, caller: CallerDep, memory: MemoryServiceDep
) -> None:
    table, _, ident = body.revision.partition(":")
    await memory.sharing.accept(caller, _record(memory_id, "memory"), RecordId(table, ident))


@router.delete("/{memory_id}", status_code=204, summary="Decline or drop a share offered to you")
async def decline(memory_id: str, caller: CallerDep, memory: MemoryServiceDep) -> None:
    await memory.sharing.decline(caller, _record(memory_id, "memory"))
