"""The memory service: propose → validate → commit, review, and reading memories.

A facade over three collaborators: `MemoryProposals` (write lifecycle and the named intents),
`MemoryReads` (visibility-aware reads) and `MemoryEpisodes` (the lossless interaction log).
The public surface and the attributes callers already use (`store`, `validator`, `episodes`,
`_last_prune`) stay here so transports and tests keep one entry point.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any

from ontyra.models import RecordId
from ontyra.models.core import Episode, Proposal
from ontyra.models.episodes import EpisodeSettings
from ontyra.models.proposals import (
    AddMemory,
    AmendRequest,
    ApproveRequest,
    CorrectionRequest,
    Evidence,
    ForgetRequest,
    ForgetResult,
    Op,
    OverlayRequest,
    ProposalRequest,
    ProposalResult,
    RequestChanges,
    WithdrawRequest,
)
from ontyra.ports import Store
from ontyra.services.anchors import AnchorService
from ontyra.services.context import Caller
from ontyra.services.errors import NotFoundError
from ontyra.services.memory_episodes import MemoryEpisodes
from ontyra.services.memory_proposals import MemoryProposals
from ontyra.services.memory_reads import MemoryReads
from ontyra.services.memory_sharing import MemorySharing
from ontyra.services.ontology import OntologyService
from ontyra.services.policy import PolicyEngine
from ontyra.services.quotas import Quotas
from ontyra.services.session_passages import passages, session_source
from ontyra.services.validation import ProposalValidator
from ontyra.services.views import History, MemoryView


class MemoryService:
    def __init__(
        self,
        store: Store,
        policy: PolicyEngine,
        now: Callable[[], datetime],
        ontology: OntologyService,
        anchors: AnchorService,
        *,
        on_commit: Callable[[list[RecordId]], Awaitable[object]] | None = None,
        max_attempts: int = 5,
        episodes: EpisodeSettings | None = None,
        quotas: Quotas | None = None,
    ) -> None:
        self.store = store
        self.policy = policy
        self.now = now
        self.max_attempts = max_attempts
        self.on_commit = on_commit  # e.g. embed the new revisions (best effort)
        self.episodes = episodes or EpisodeSettings()
        self.ontology = ontology
        self._anchors = anchors
        self.validator = ProposalValidator(store, now, ontology, anchors, self.episodes)
        # The collaborators read the clock through the facade so a caller that swaps
        # `memory.now` (tests advance it) moves theirs too.
        self._episode_log = MemoryEpisodes(store, lambda: self.now(), self.episodes, quotas=quotas)
        self._reads = MemoryReads(store, anchors)
        self.sharing = MemorySharing(store, lambda: self.now())
        self._proposals = MemoryProposals(
            store,
            policy,
            lambda: self.now(),
            ontology,
            self.validator,
            self._reads,
            on_commit=on_commit,
            max_attempts=max_attempts,
            quotas=quotas,
        )

    @property
    def _last_prune(self) -> datetime | None:
        return self._episode_log.last_prune

    @_last_prune.setter
    def _last_prune(self, value: datetime | None) -> None:
        self._episode_log.last_prune = value

    # ---- episodes -----------------------------------------------------------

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
        return await self._episode_log.record_episode(
            caller, session=session, role=role, content=content, meta=meta
        )

    # ---- proposals ----------------------------------------------------------

    async def index_session_passages(
        self, caller: Caller, episode_ids: Sequence[RecordId], *, words: int = 180
    ) -> ProposalResult:
        """Propose passages from one session in the authenticated caller's own space."""
        records = await self.store.get_many(list(dict.fromkeys(episode_ids)))
        episodes: list[Episode] = []
        for rid in dict.fromkeys(episode_ids):
            record = records.get(rid)
            if not isinstance(record, Episode) or record.owner != caller.owner:
                raise NotFoundError(f"{rid} does not exist")
            episodes.append(record)
        if not episodes or len({episode.session for episode in episodes}) != 1:
            raise ValueError("Select episodes from one owned session")
        episodes.sort(key=lambda episode: (episode.occurred_at, str(episode.id)))
        session = episodes[0].session
        turns = [f"{episode.role}: {episode.content}" for episode in episodes]
        transcript = "\n".join(turns)
        ranges: list[tuple[int, int, RecordId]] = []
        start = 1
        for episode, turn in zip(episodes, turns, strict=True):
            assert episode.id is not None
            end = start + len(turn.split())
            ranges.append((start, end, episode.id))
            start = end
        ops: list[Op] = [
            AddMemory(
                kind="event",
                ref=f"passage-{offset}",
                fields={
                    "text": text,
                    "occurred_at": episodes[0].occurred_at.isoformat(),
                    "scope": "contextual",
                },
                evidence=[
                    Evidence(source=session_source(session, offset)),
                    *[
                        Evidence(episode=rid)
                        for start, end, rid in ranges
                        if start < offset + words and end > offset
                    ],
                ],
            )
            for offset, text in passages(transcript, words)
        ]
        return await self.submit(caller, ProposalRequest(ops=ops, space="own"))

    @property
    def citing(self) -> asyncio.Lock:
        """Held while a memory citing a library document commits."""
        return self._proposals.citing

    async def submit(self, caller: Caller, request: ProposalRequest) -> ProposalResult:
        return await self._proposals.submit(caller, request)

    async def approve(
        self, reviewer: Caller, proposal: RecordId, request: ApproveRequest | None = None
    ) -> ProposalResult:
        return await self._proposals.approve(reviewer, proposal, request)

    async def reject(
        self,
        reviewer: Caller,
        proposal: RecordId,
        reason: str,
        ops: list[int] | None = None,
        expect_version: int | None = None,
    ) -> ProposalResult:
        return await self._proposals.reject(reviewer, proposal, reason, ops, expect_version)

    async def overlay(self, caller: Caller, request: OverlayRequest) -> list[ProposalResult]:
        return await self._proposals.overlay(caller, request)

    async def amend(
        self, caller: Caller, proposal: RecordId, request: AmendRequest
    ) -> ProposalResult:
        return await self._proposals.amend(caller, proposal, request)

    async def withdraw(
        self, caller: Caller, proposal: RecordId, request: WithdrawRequest
    ) -> ProposalResult:
        return await self._proposals.withdraw(caller, proposal, request)

    async def request_changes(
        self, reviewer: Caller, proposal: RecordId, request: RequestChanges
    ) -> ProposalResult:
        return await self._proposals.request_changes(reviewer, proposal, request)

    # ---- reading ------------------------------------------------------------

    async def pending(self, caller: Caller, limit: int = 50) -> list[Proposal]:
        return await self._reads.pending(caller, limit)

    async def get_proposal(self, caller: Caller, proposal: RecordId) -> Proposal:
        return await self._reads.get_proposal(caller, proposal)

    async def get_memory(self, caller: Caller, memory: RecordId) -> MemoryView:
        return await self._reads.get_memory(caller, memory)

    async def get_memories(self, caller: Caller, memories: Sequence[RecordId]) -> list[MemoryView]:
        return await self._reads.get_memories(caller, memories)

    async def list_memories(
        self,
        caller: Caller,
        *,
        kind: str | None = None,
        status: str = "active",
        limit: int = 50,
        uri: str | None = None,
    ) -> list[MemoryView]:
        return await self._reads.list_memories(
            caller, kind=kind, status=status, limit=limit, uri=uri
        )

    async def history(self, caller: Caller, memory: RecordId) -> History:
        return await self._reads.history(caller, memory)

    # ---- the two intents every harness needs by name -------------------------------------

    async def correct(
        self, caller: Caller, memory: RecordId, request: CorrectionRequest
    ) -> ProposalResult:
        return await self._proposals.correct(caller, memory, request)

    async def forget(self, caller: Caller, request: ForgetRequest) -> ForgetResult:
        return await self._proposals.forget(caller, request)
