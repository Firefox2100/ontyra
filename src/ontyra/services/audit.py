"""The audit trail of accounts and access: who signed in, who issued or revoked a credential,
who changed a permission. Events never hold a token. Failed attempts are logged, not stored (an
unauthenticated caller must not be able to fill the database)."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from ontyra.models import RecordId
from ontyra.models.core import AuditEvent
from ontyra.ports import Create, Delete, Store

log = logging.getLogger("ontyra.audit")


class AuditService:
    def __init__(self, store: Store, now: Callable[[], datetime]) -> None:
        self.store = store
        self.now = now

    async def record(
        self,
        action: str,
        *,
        by_user: str | None = None,
        by_credential: RecordId | str | None = None,
        target: str | None = None,
        outcome: str = "ok",
        **detail: Any,
    ) -> None:
        """Write one event. An audit failure is logged and never fails the operation it describes
        (the operation's own result is the source of truth)."""
        event = AuditEvent(
            at=self.now(),
            action=action,
            outcome=outcome,  # type: ignore[arg-type]
            by_user=by_user,
            by_credential=str(by_credential) if by_credential is not None else None,
            target=target,
            detail={k: v for k, v in detail.items() if v is not None},
        )
        log.info("audit %s %s by=%s target=%s", action, outcome, by_user or "-", target or "-")
        try:
            await self.store.apply(
                [Create.of(RecordId("audit_event", secrets.token_hex(10)), event)]
            )
        except Exception:
            log.warning("could not store audit event %s", action, exc_info=True)

    async def events(
        self, *, action: str | None = None, user: str | None = None, limit: int = 100
    ) -> list[AuditEvent]:
        where: dict[str, Any] = {}
        if action:
            where["action"] = action
        if user:
            where["by_user"] = user
        rows = await self.store.select(
            "audit_event", where, limit=min(max(limit, 1), 1000), order_by="at", descending=True
        )
        return [r for r in rows if isinstance(r, AuditEvent)]

    async def prune(self, retention_days: int, batch: int = 500) -> int:
        """Delete events older than the retention (oldest first)."""
        cutoff = self.now() - timedelta(days=retention_days)
        removed = 0
        while True:
            old = [
                r
                for r in await self.store.select("audit_event", limit=batch, order_by="at")
                if isinstance(r, AuditEvent) and r.id is not None and r.at < cutoff
            ]
            if not old:
                return removed
            await self.store.apply([Delete(r.id) for r in old if r.id is not None])
            removed += len(old)
            if len(old) < batch:
                return removed
