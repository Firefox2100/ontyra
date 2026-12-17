"""Episodes: the lossless interaction log, written directly rather than as proposals."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from ontyra.models import RecordId, new_id
from ontyra.models.core import Episode
from ontyra.models.episodes import EpisodeSettings
from ontyra.ports import Create, Delete, Store
from ontyra.services.context import Caller
from ontyra.services.quotas import Quotas

log = logging.getLogger(__name__)


class MemoryEpisodes:
    def __init__(
        self,
        store: Store,
        now: Callable[[], datetime],
        settings: EpisodeSettings,
        quotas: Quotas | None = None,
    ) -> None:
        self.quotas = quotas
        self.store = store
        self.now = now
        self.cfg = settings
        self.last_prune: datetime | None = None

    async def record_episode(
        self,
        caller: Caller,
        *,
        session: str,
        role: str,
        content: str,
        meta: dict[str, Any] | None = None,
    ) -> RecordId:
        """Log an interaction event (lossless, immutable, no model involved)."""
        if self.quotas is not None:
            await self.quotas.episodes(caller.owner)
        rid = RecordId("episode", new_id())
        await self.store.apply(
            [
                Create.of(
                    rid,
                    Episode(
                        occurred_at=self.now(),
                        actor=caller.actor_id,
                        owner=caller.owner,
                        session=session,
                        role=role,
                        content=content,
                        meta=meta or {},
                    ),
                )
            ]
        )
        await self.prune()
        return rid

    async def prune(self) -> int:
        """Delete episodes older than the retention that no memory cites. Runs at most once per
        `prune_interval_minutes`, after an episode is written; a failure costs nothing."""
        cfg = self.cfg
        now = self.now()
        if cfg.retention_days <= 0:
            return 0
        if self.last_prune and now - self.last_prune < timedelta(
            minutes=cfg.prune_interval_minutes
        ):
            return 0
        self.last_prune = now
        try:
            stale = await self.store.uncited_episodes(
                now - timedelta(days=cfg.retention_days), limit=1000
            )
            if stale:
                keep = await self.store.episodes_in_waiting_proposals(stale)
                stale = [rid for rid in stale if rid not in keep]
            if stale:
                await self.store.apply([Delete(rid) for rid in stale])
        except Exception:
            log.warning("episode retention sweep failed", exc_info=True)
            return 0
        return len(stale)
