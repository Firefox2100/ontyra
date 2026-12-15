"""Read models over the recall ledger and traces: what was asked, delivered and judged.

Kept apart from `RecallService` so the recall pipeline does not own admin queries, and a subclass
of the pipeline (`FusionRecallService`) does not inherit a second admin surface.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from ontyra.models import RecordId
from ontyra.models.feedback import Feedback
from ontyra.models.recall import (
    ClearDeliveriesResult,
    DeliveryLedger,
    DeliveryView,
    RecallUsage,
    RecallUsageRow,
    SessionCall,
    SessionItem,
    SessionView,
)
from ontyra.models.search import Delivery, RecallTrace
from ontyra.ports import Delete, Store
from ontyra.services.context import Caller
from ontyra.services.errors import InvalidRequestError

_USAGE_FIELDS = (
    "calls",
    "silent",
    "no_match",
    "not_applicable",
    "already_delivered",
    "repeated",
    "without_session",
    "used",
)

_ABSTAIN_COLUMN = {
    "no_match": "no_match",
    "not_applicable_here": "not_applicable",
    "already_delivered": "already_delivered",
}


class RecallUsageView:
    def __init__(
        self,
        store: Store,
        now: Callable[[], datetime],
    ) -> None:
        self.store = store
        self.now = now

    async def usage(self, caller: Caller, *, days: int = 30) -> RecallUsage:
        """How this owner's recall, briefing and check calls fared over the last `days`: per
        operation and transport, how many were silent, why, and how many repeated a query the
        session had already asked. The measure of pull that was not needed."""
        since = self.now() - timedelta(days=days)
        rows = await self.store.select(
            "recall_trace",
            {"owner": caller.owner},
            limit=50000,
            order_by="created_at",
        )
        applied = {
            f.trace
            for f in await self.store.select(
                "feedback",
                {"owner": caller.owner, "state": "active"},
                where_in={"label": ["applied", "helpful"]},
                limit=50000,
            )
            if isinstance(f, Feedback) and f.trace is not None
        }
        seen: set[tuple[str, str, str]] = set()
        counts: dict[tuple[str, str], dict[str, int]] = {}
        for t in rows:
            if not isinstance(t, RecallTrace) or t.created_at < since:
                continue
            # A preview is not a call: it spends nothing and delivers nothing, so counting it
            # would make looking at the answer count as pull that was not needed.
            if t.request.get("preview"):
                continue
            key = (t.path, t.via or "unknown")
            c = counts.setdefault(key, dict.fromkeys(_USAGE_FIELDS, 0))
            c["calls"] += 1
            if t.id in applied:
                c["used"] += 1
            if not t.items:
                c["silent"] += 1
                reason = _ABSTAIN_COLUMN.get(t.abstain or "")
                if reason:
                    c[reason] += 1
            if t.session is None:
                c["without_session"] += 1
                continue
            query = " ".join(str(t.request.get("query") or "").lower().split())
            if (t.session, t.path, query) in seen:
                c["repeated"] += 1
            seen.add((t.session, t.path, query))
        return RecallUsage(
            days=days,
            since=since,
            rows=[RecallUsageRow(path=p, via=v, **c) for (p, v), c in sorted(counts.items())],
        )

    async def session_view(self, caller: Caller, session: str) -> SessionView:
        """Every recall, briefing and check this owner's session received, oldest first, with the
        text delivered and what was reported about it afterwards."""
        traces = await self.store.select(
            "recall_trace",
            {"owner": caller.owner, "session": session},
            limit=1000,
            order_by="created_at",
        )
        judged: dict[tuple[RecordId | None, str], str] = {
            (f.trace, str(f.memory)): f.label
            for f in await self.store.select(
                "feedback",
                {"owner": caller.owner, "session": session, "state": "active"},
                limit=5000,
            )
            if isinstance(f, Feedback)
        }
        calls: list[SessionCall] = []
        for t in traces:
            if not isinstance(t, RecallTrace) or t.id is None:
                continue
            # A preview was never received: the session must not look as if it had been shown
            # what someone only asked to see.
            if t.request.get("preview"):
                continue
            items: list[SessionItem] = []
            for raw in t.items:
                memory = str(raw.get("memory", ""))
                items.append(
                    SessionItem(
                        memory=RecordId.parse(memory),
                        revision=RecordId.parse(raw.get("revision")),
                        kind=str(raw.get("kind", "")),
                        text=str(raw.get("text", "")),
                        feedback=judged.get((t.id, memory)),
                    )
                )
            query = t.request.get("query")
            calls.append(
                SessionCall(
                    trace=t.id,
                    at=t.created_at,
                    path=t.path,
                    via=t.via,
                    query=str(query) if query else None,
                    abstain=t.abstain,
                    items=items,
                )
            )
        return SessionView(session=session, calls=calls)

    async def deliveries(
        self,
        caller: Caller,
        *,
        session: str | None = None,
        workspace: str | None = None,
        limit: int = 200,
    ) -> DeliveryLedger:
        """Inspect this owner's ledger, optionally narrowed to one reader or working copy."""
        where: dict[str, Any] = {"owner": caller.owner}
        if session is not None:
            where["session"] = session
        if workspace is not None:
            where["workspace"] = workspace
        rows = await self.store.select(
            "delivery", where, limit=limit, order_by="delivered_at", descending=True
        )
        deliveries: list[DeliveryView] = []
        for row in rows:
            if not isinstance(row, Delivery) or row.id is None:
                continue
            deliveries.append(
                DeliveryView(
                    id=row.id,
                    session=row.session,
                    workspace=row.workspace,
                    memory=row.memory,
                    revision=row.rev,
                    delivered_at=row.delivered_at,
                    notified=row.notified,
                )
            )
        return DeliveryLedger(deliveries=deliveries, count=len(deliveries))

    async def clear_deliveries(
        self,
        caller: Caller,
        *,
        session: str | None = None,
        workspace: str | None = None,
    ) -> ClearDeliveriesResult:
        """Reset a bounded part of this owner's ledger; an unscoped wipe is deliberately refused."""
        if session is None and workspace is None:
            raise InvalidRequestError("clearing deliveries needs a session or workspace")
        where: dict[str, Any] = {"owner": caller.owner}
        if session is not None:
            where["session"] = session
        if workspace is not None:
            where["workspace"] = workspace
        rows = await self.store.select("delivery", where, limit=100_000)
        ids = [row.id for row in rows if isinstance(row, Delivery) and row.id is not None]
        if ids:
            await self.store.apply([Delete(id) for id in ids])
        return ClearDeliveriesResult(cleared=len(ids))
