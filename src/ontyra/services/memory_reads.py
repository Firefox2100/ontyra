"""Reading memories and proposals, and the access checks every read shares."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

from ontyra.models import RecordId
from ontyra.models.core import Memory, Proposal, RevState
from ontyra.models.kinds import RevisionBase
from ontyra.ports import Store
from ontyra.services import errors
from ontyra.services.anchors import AnchorService
from ontyra.services.context import GLOBAL_OWNER, Caller
from ontyra.services.validation import rev_state_id
from ontyra.services.views import History, MemoryView, RevisionView, SupersessionReason


def anchored_under(view: MemoryView, prefix: str) -> bool:
    """Whether any of the view's anchors names `prefix` or a path below it. Segment-aware: a
    directory's name is a prefix of many others, and `D:/ledger-old` is not inside `D:/ledger`."""
    anchors = view.content.get("anchors", [])
    if not isinstance(anchors, list):
        return False
    for raw in cast("list[Any]", anchors):
        if not isinstance(raw, dict):
            continue
        uri = str(cast("dict[str, Any]", raw).get("uri", "")).rstrip("/")
        if uri == prefix or uri.startswith(f"{prefix}/"):
            return True
    return False


def target_of(p: Proposal) -> RecordId:
    return GLOBAL_OWNER if p.space == "global" else p.owner


def can_review(who: Caller, p: Proposal) -> bool:
    return who.actor.kind == "human" and who.can_write(target_of(p))


def may_review(reviewer: Caller, p: Proposal) -> None:
    if reviewer.actor.kind != "human":
        raise errors.PermissionDeniedError("only a human credential can review proposals")
    if not reviewer.can_write(target_of(p)):
        raise errors.PermissionDeniedError("this proposal is not yours to review")


def sees(caller: Caller, p: Proposal) -> bool:
    return p.owner == caller.owner or caller.can_write(target_of(p))


class MemoryReads:
    def __init__(self, store: Store, anchors: AnchorService) -> None:
        self.store = store
        self._anchors = anchors

    async def pending(self, caller: Caller, limit: int = 50) -> list[Proposal]:
        """Pending proposals the caller may see: its own owner's, plus the global ones when it
        may write the global memory."""
        if caller.can_write(GLOBAL_OWNER):
            rows = await self.store.select(
                "proposal",
                where_in={"status": ["pending", "changes_requested"]},
                where_any={"owner": caller.owner, "space": "global"},
                limit=limit,
                order_by="submitted_at",
            )
        else:
            rows = await self.store.select(
                "proposal",
                {"owner": caller.owner},
                where_in={"status": ["pending", "changes_requested"]},
                limit=limit,
                order_by="submitted_at",
            )
        return [r for r in rows if isinstance(r, Proposal)]

    async def get_proposal(self, caller: Caller, proposal: RecordId) -> Proposal:
        p = await self.fetch_proposal(proposal)
        if not sees(caller, p):
            raise errors.NotFoundError(f"{proposal} does not exist")
        return p

    async def fetch_proposal(self, proposal: RecordId) -> Proposal:
        p = await self.store.get(proposal)
        if not isinstance(p, Proposal):
            raise errors.NotFoundError(f"{proposal} does not exist")
        return p

    async def get_memory(self, caller: Caller, memory: RecordId) -> MemoryView:
        mem = await self.store.get(memory)
        if not isinstance(mem, Memory) or mem.owner not in caller.visible_owners():
            raise errors.NotFoundError(f"{memory} does not exist")
        return await self._view(mem)

    async def get_memories(self, caller: Caller, memories: Sequence[RecordId]) -> list[MemoryView]:
        """Visible memories by id, in the caller's order.

        Operator surfaces use this to attach human-readable text to references without issuing
        one query per row. Missing and invisible records are omitted.
        """
        wanted = list(dict.fromkeys(memories))
        records = await self.store.get_many(wanted)
        visible = caller.visible_owners()
        found = {
            memory_id: record
            for memory_id, record in records.items()
            if isinstance(record, Memory) and record.owner in visible and record.current is not None
        }
        currents = [memory.current for memory in found.values() if memory.current is not None]
        related = await self.store.get_many(
            [reference for rev in currents for reference in (rev, rev_state_id(rev))]
        )
        views: dict[RecordId, MemoryView] = {}
        for memory_id, memory in found.items():
            assert memory.current is not None
            revision = related.get(memory.current)
            state = related.get(rev_state_id(memory.current))
            if isinstance(revision, RevisionBase) and isinstance(state, RevState):
                views[memory_id] = self._make_view(memory, revision, state)
        return [views[memory_id] for memory_id in wanted if memory_id in views]

    async def list_memories(
        self,
        caller: Caller,
        *,
        kind: str | None = None,
        status: str = "active",
        limit: int = 50,
        uri: str | None = None,
    ) -> list[MemoryView]:
        """Memories the caller can see, newest last. `uri` keeps only those anchored at that path
        or under it, so a workspace view asks one question instead of filtering every memory."""
        where: dict[str, Any] = {"status": status}
        if kind:
            where["kind"] = kind
        owners = caller.visible_owners()
        # A path filter runs after the read, so scan wider than the page it will answer with.
        scan = max(limit, 500) if uri is not None else limit
        rows = await self.store.select(
            "memory", where, where_in={"owner": owners}, limit=scan, order_by="created_at"
        )
        views = [await self._view(m) for m in rows if isinstance(m, Memory)]
        if uri is not None:
            prefix = self.anchor_prefix(uri)
            views = [v for v in views if anchored_under(v, prefix)]
        return views[:limit]

    def anchor_prefix(self, uri: str) -> str:
        """The canonical form of a path typed bare, with its host left out, or in another case:
        all three name the same place only once they are canonical."""
        typed = f"file://{uri}" if uri.startswith("/") else uri
        return self._anchors.canonical(typed).rstrip("/")

    async def history(self, caller: Caller, memory: RecordId) -> History:
        mem = await self.store.get(memory)
        if not isinstance(mem, Memory) or mem.owner not in caller.visible_owners():
            raise errors.NotFoundError(f"{memory} does not exist")
        views: list[RevisionView] = []
        for rev in await self.store.revisions(memory):
            if not isinstance(rev, RevisionBase) or rev.id is None:
                continue
            state = await self.store.get(rev_state_id(rev.id))
            edges = await self.store.edges("supersedes", target=rev.id)
            views.append(
                RevisionView(
                    revision=rev.id,
                    seq=rev.seq,
                    text=rev.text,
                    state=state.state if isinstance(state, RevState) else "unknown",
                    lifecycle=state.lifecycle if isinstance(state, RevState) else "unknown",
                    recorded_at=rev.recorded_at,
                    valid_from=state.valid_from if isinstance(state, RevState) else None,
                    valid_to=state.valid_to if isinstance(state, RevState) else None,
                    superseded_by=[e["in"] for e in edges],
                    reasons=[
                        SupersessionReason(
                            reason_code=e["reason_code"],
                            reason=e.get("reason"),
                            by=e.get("by"),
                            at=e.get("at"),
                        )
                        for e in edges
                    ],
                )
            )
        return History(memory=memory, kind=mem.kind, status=mem.status, revisions=views)

    async def _view(self, mem: Memory) -> MemoryView:
        assert mem.id is not None and mem.current is not None
        rev = await self.store.get(mem.current)
        state = await self.store.get(rev_state_id(mem.current))
        if not isinstance(rev, RevisionBase) or not isinstance(state, RevState):
            raise errors.NotFoundError(f"{mem.id} is missing its revision or state")
        return self._make_view(mem, rev, state)

    @staticmethod
    def _make_view(mem: Memory, rev: RevisionBase, state: RevState) -> MemoryView:
        assert mem.id is not None and mem.current is not None
        bookkeeping = {"id", "memory", "seq", "text", "recorded_at", "proposed_by", "confidence"}
        return MemoryView(
            memory=mem.id,
            kind=mem.kind,
            owner=mem.owner,
            status=mem.status,
            revision=mem.current,
            seq=rev.seq,
            text=rev.text,
            content=rev.model_dump(mode="json", exclude=bookkeeping),
            state=state.state,
            lifecycle=state.lifecycle,
            valid_from=state.valid_from,
            valid_to=state.valid_to,
            stale=state.stale,
            confidence=rev.confidence,
        )
