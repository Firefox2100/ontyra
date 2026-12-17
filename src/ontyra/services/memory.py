"""The memory service: propose → validate → commit, review, and reading memories.

A facade over three collaborators: `MemoryProposals` (write lifecycle and the named intents),
`MemoryReads` (visibility-aware reads) and `MemoryEpisodes` (the lossless interaction log).
The public surface and the attributes callers already use (`store`, `validator`, `episodes`,
`_last_prune`) stay here so transports and tests keep one entry point.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any

from ontyra.models import RecordId
from ontyra.models.core import Proposal
from ontyra.models.episodes import EpisodeSettings
from ontyra.models.proposals import (
    AmendRequest,
    ApproveRequest,
    CorrectionRequest,
    ForgetRequest,
    ForgetResult,
    OverlayRequest,
    ProposalRequest,
    ProposalResult,
    RequestChanges,
    WithdrawRequest,
)
from ontyra.ports import Store
from ontyra.services.anchors import AnchorService
from ontyra.services.context import Caller
from ontyra.services.memory_episodes import MemoryEpisodes
from ontyra.services.memory_proposals import MemoryProposals
from ontyra.services.memory_reads import MemoryReads
from ontyra.services.ontology import OntologyService
from ontyra.services.policy import PolicyEngine
from ontyra.services.quotas import Quotas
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
