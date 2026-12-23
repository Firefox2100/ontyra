"""Per-account limits: how much one account may store and how often it may run the heavy scans.
The edge limits request rates; these limit what an authenticated account can pile up or cost."""

from __future__ import annotations

import time
from collections.abc import Callable

from ontyra.models import RecordId
from ontyra.models.auth import Limits
from ontyra.ports import Store
from ontyra.services import errors
from ontyra.services.context import Caller


class Quotas:
    def __init__(
        self, store: Store, limits: Limits, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.store = store
        self.limits = limits
        self._clock = clock
        self._last: dict[tuple[str, str], float] = {}

    async def memories(self, owner: RecordId, adding: int) -> None:
        cap = self.limits.max_memories
        if cap and adding and await self.store.count("memory", {"owner": owner}) + adding > cap:
            raise errors.QuotaExceededError(
                f"this account is at its limit of {cap} memories; retire or forget some first"
            )

    async def episodes(self, owner: RecordId) -> None:
        cap = self.limits.max_episodes
        if cap and await self.store.count("episode", {"owner": owner}) >= cap:
            raise errors.QuotaExceededError(
                f"this account is at its limit of {cap} stored episodes"
            )

    async def pending(self, owner: RecordId) -> None:
        cap = self.limits.max_pending_proposals
        if cap and await self.store.count("proposal", {"owner": owner, "status": "pending"}) >= cap:
            raise errors.QuotaExceededError(
                f"{cap} proposals are already waiting for review; review or withdraw some first"
            )

    async def document_bytes(self, owner: RecordId, adding: int) -> None:
        cap = self.limits.max_document_bytes
        if not cap:
            return
        versions = await self.store.select("document_version", {"owner": owner}, limit=None)
        if sum(getattr(v, "size", 0) for v in versions) + adding > cap:
            raise errors.QuotaExceededError(
                f"this account is at its limit of {cap} bytes of documents; delete some first"
            )

    async def grants(self, owner: RecordId) -> None:
        cap = self.limits.max_grants
        if cap and await self.store.count("memory_read_grant", {"owner": owner}) >= cap:
            raise errors.QuotaExceededError(
                f"this account already shares {cap} memories; revoke some first"
            )

    def cooldown(self, caller: Caller, action: str) -> None:
        """Refuse a heavy scan that the same owner ran moments ago. The scheduler (a service
        actor) is not an account asking, so it is never held back."""
        wait = self.limits.scan_cooldown_seconds
        if not wait or caller.actor.kind == "service":
            return
        key = (str(caller.owner), action)
        now = self._clock()
        last = self._last.get(key)
        if last is not None and now - last < wait:
            raise errors.RateLimitedError(
                f"{action} ran moments ago; try again in {wait - (now - last):.0f} s",
                retry_after=wait - (now - last),
            )
        if len(self._last) > 10_000:
            self._last = {k: t for k, t in self._last.items() if now - t < wait}
        self._last[key] = now
