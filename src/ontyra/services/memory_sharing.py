"""Owner-issued access to an explicitly selected revision."""

from collections.abc import Callable, Sequence
from datetime import datetime
from hashlib import sha256
from itertools import zip_longest

from ontyra.models import Model, Record, RecordId, new_id
from ontyra.models.core import AuditEvent, Memory, MemoryReadGrant, RevState, User
from ontyra.models.kinds import KindName, RevisionBase
from ontyra.ports import Create, Delete, ExpectCurrent, Store, Update, Upsert
from ontyra.services.context import GLOBAL_OWNER, Caller
from ontyra.services.errors import InvalidRequestError, NotFoundError, PermissionDeniedError
from ontyra.services.quotas import Quotas
from ontyra.services.text import content_tokens
from ontyra.services.validation import rev_state_id


class SharedMemory(Model):
    memory: RecordId
    revision: RecordId
    kind: KindName
    text: str


class IncomingShare(Model):
    """A share offered to the caller. No text: reading it is `get`, recalling it is `accept`."""

    memory: RecordId
    revision: RecordId
    sender: str
    issued_at: datetime
    accepted: bool


class OutgoingShare(Model):
    memory: RecordId
    revision: RecordId
    recipient: str
    issued_at: datetime
    accepted: bool


RANK_LIMIT = 50  # most shared matches one retrieval verifies and returns


def grant_id(memory: RecordId, grantee: RecordId) -> RecordId:
    digest = sha256(repr((str(memory), str(grantee))).encode()).hexdigest()
    return RecordId("memory_read_grant", digest)


def merge_ranked[T](owned: Sequence[T], shared: Sequence[T]) -> list[T]:
    """Alternate equal-weight ranks, with the own/global lane winning each tie."""
    return [item for pair in zip_longest(owned, shared) for item in pair if item is not None]


class MemorySharing:
    def __init__(self, store: Store, now: Callable[[], datetime]) -> None:
        self.store = store
        self.now = now
        self.quotas: Quotas | None = None

    async def _owner_and_recipient(
        self, caller: Caller, memory: RecordId, recipient: str
    ) -> tuple[Memory, User]:
        if caller.account is None or caller.actor.kind != "human":
            raise PermissionDeniedError("a human account must manage memory sharing")
        row = await self.store.get(memory)
        if not isinstance(row, Memory) or row.owner != caller.owner or row.owner == GLOBAL_OWNER:
            raise NotFoundError("private memory does not exist")
        users = await self.store.select("user", {"name": recipient}, limit=1)
        user = next((user for user in users if isinstance(user, User)), None)
        if user is None or user.owner == row.owner:
            raise InvalidRequestError("choose another account as recipient")
        return row, user

    def _audit(self, caller: Caller, action: str, memory: RecordId, grantee: RecordId) -> Create:
        return Create.of(
            RecordId("audit_event", new_id()),
            AuditEvent(
                at=self.now(),
                action=action,
                by_user=caller.account,
                by_credential=str(caller.credential) if caller.credential else None,
                target=str(memory),
                detail={"grantee": str(grantee)},
            ),
        )

    def _live(
        self, memory: Memory, revision: RecordId, records: dict[RecordId, Record]
    ) -> RevisionBase | None:
        rev, state = records.get(revision), records.get(rev_state_id(revision))
        now = self.now()
        if (
            memory.current != revision
            or memory.status != "active"
            or not isinstance(rev, RevisionBase)
            or rev.memory != memory.id
            or not isinstance(state, RevState)
            or state.state != "committed"
            or state.lifecycle != "active"
            or state.stale
            or state.valid_from > now
            or (state.valid_to is not None and state.valid_to <= now)
            or (rev.expires_at is not None and rev.expires_at <= now)
        ):
            return None
        return rev

    async def _shareable(self, memory: Memory, revision: RecordId) -> RevisionBase | None:
        records = await self.store.get_many([revision, rev_state_id(revision)])
        rev = self._live(memory, revision, records)
        if rev is None:
            return None
        assert memory.id is not None
        history = [
            version
            for version in await self.store.revisions(memory.id)
            if isinstance(version, RevisionBase) and version.id is not None
        ]
        if not any(version.id == revision for version in history):
            return None
        if any(
            source.uri.startswith("session:") for version in history for source in version.sources
        ):
            return None
        ids = [version.id for version in history if version.id is not None]
        if await self.store.edges("derived_from", sources=ids, limit=1):
            return None
        if await self.store.edges("promoted_to", targets=ids, limit=1):
            return None
        return rev

    async def grant(self, caller: Caller, memory: RecordId, recipient: str) -> None:
        row, user = await self._owner_and_recipient(caller, memory, recipient)
        current = row.current
        if user.disabled or current is None or await self._shareable(row, current) is None:
            raise InvalidRequestError(
                "sharing requires an active recipient and a live standalone revision"
            )
        key = grant_id(memory, user.owner)
        existing = await self.store.get(key)
        if existing is None and self.quotas is not None:
            await self.quotas.grants(row.owner)
        grant = MemoryReadGrant(
            accepted_revision=existing.accepted_revision
            if isinstance(existing, MemoryReadGrant)
            else None,
            memory=memory,
            revision=current,
            owner=row.owner,
            grantee=user.owner,
            issued_at=self.now(),
        )
        await self.store.apply(
            [
                ExpectCurrent(memory, current),
                Upsert.of(key, grant),
                self._audit(caller, "memory.grant", memory, user.owner),
            ]
        )

    async def revoke(self, caller: Caller, memory: RecordId, recipient: str) -> None:
        _, user = await self._owner_and_recipient(caller, memory, recipient)
        await self.store.apply(
            [
                Delete(grant_id(memory, user.owner)),
                self._audit(caller, "memory.revoke", memory, user.owner),
            ]
        )

    def _person(self, caller: Caller) -> None:
        if caller.account is None or caller.actor.kind != "human":
            raise PermissionDeniedError("a human account must manage memory sharing")

    async def _names(self, owners: set[RecordId]) -> dict[RecordId, str]:
        """The account name of each owner that is still in use."""
        names: dict[RecordId, str] = {}
        for owner in owners:
            users = await self.store.select("user", {"owner": owner}, limit=1)
            if users and isinstance(users[0], User) and not users[0].disabled:
                names[owner] = users[0].name
        return names

    async def _grants(self, where: dict[str, RecordId]) -> list[MemoryReadGrant]:
        rows = await self.store.select("memory_read_grant", where, limit=None)
        return [g for g in rows if isinstance(g, MemoryReadGrant)]

    async def incoming(self, caller: Caller) -> list[IncomingShare]:
        self._person(caller)
        grants = await self._grants({"grantee": caller.owner})
        names = await self._names({g.owner for g in grants})
        return [
            IncomingShare(
                memory=g.memory,
                revision=g.revision,
                sender=names[g.owner],
                issued_at=g.issued_at,
                accepted=g.accepted_revision == g.revision,
            )
            for g in sorted(grants, key=lambda g: g.issued_at, reverse=True)
            if g.owner in names
        ]

    async def outgoing(self, caller: Caller) -> list[OutgoingShare]:
        self._person(caller)
        grants = await self._grants({"owner": caller.owner})
        names: dict[RecordId, str] = {}
        for owner in {g.grantee for g in grants}:  # disabled recipients are listed too
            users = await self.store.select("user", {"owner": owner}, limit=1)
            if users and isinstance(users[0], User):
                names[owner] = users[0].name
        return [
            OutgoingShare(
                memory=g.memory,
                revision=g.revision,
                recipient=names[g.grantee],
                issued_at=g.issued_at,
                accepted=g.accepted_revision == g.revision,
            )
            for g in sorted(grants, key=lambda g: g.issued_at, reverse=True)
            if g.grantee in names
        ]

    async def accept(self, caller: Caller, memory: RecordId, revision: RecordId) -> None:
        """Let a share take part in this account's recall and search. The caller names the
        revision it saw, so a newer one is never accepted unseen."""
        self._person(caller)
        item = await self.get(caller, memory)
        if item.revision != revision:
            raise InvalidRequestError("the shared revision has changed; read it again")
        key = grant_id(memory, caller.owner)
        await self.store.apply(
            [
                Update(key, {"accepted_revision": revision}),
                self._audit(caller, "memory.accept", memory, caller.owner),
            ]
        )

    async def decline(self, caller: Caller, memory: RecordId) -> None:
        """Remove a share offered to the caller, accepted or not."""
        self._person(caller)
        key = grant_id(memory, caller.owner)
        if not isinstance(await self.store.get(key), MemoryReadGrant):
            raise NotFoundError("shared memory does not exist")
        await self.store.apply(
            [Delete(key), self._audit(caller, "memory.decline", memory, caller.owner)]
        )

    async def get(self, caller: Caller, memory: RecordId) -> SharedMemory:
        missing = NotFoundError("shared memory does not exist")
        if caller.account is None:
            raise missing
        key = grant_id(memory, caller.owner)
        records = await self.store.get_many([key, memory])
        grant, row = records.get(key), records.get(memory)
        if (
            not isinstance(grant, MemoryReadGrant)
            or not isinstance(row, Memory)
            or grant.memory != memory
            or grant.grantee != caller.owner
            or grant.owner != row.owner
        ):
            raise missing
        sharers = await self.store.select("user", {"owner": grant.owner}, limit=1)
        if not sharers or not isinstance(sharers[0], User) or sharers[0].disabled:
            raise missing  # a disabled account shares nothing, and cannot revoke for itself
        revision = await self._shareable(row, grant.revision)
        current = await self.store.get_many(
            [key, memory, grant.revision, rev_state_id(grant.revision)]
        )
        if (
            revision is None
            or current.get(key) != grant
            or current.get(memory) != row
            or self._live(row, grant.revision, current) is None
        ):
            raise missing
        return SharedMemory(
            memory=memory, revision=grant.revision, kind=row.kind, text=revision.text
        )

    async def rank(
        self, caller: Caller, query: str, kinds: Sequence[KindName] = ()
    ) -> list[tuple[SharedMemory, float]]:
        terms = content_tokens(query)
        if caller.account is None or not terms:
            return []
        grants = [
            g
            for g in await self._grants({"grantee": caller.owner})
            if g.accepted_revision == g.revision
        ]
        # score from one batch read first: the full access check costs several queries a grant
        texts = await self.store.get_many([g.revision for g in grants])
        scored: list[tuple[float, MemoryReadGrant]] = []
        for grant in grants:
            rev = texts.get(grant.revision)
            if isinstance(rev, RevisionBase):
                score = len(terms & content_tokens(rev.text)) / len(terms)
                if score:
                    scored.append((score, grant))
        scored.sort(key=lambda entry: (-entry[0], str(entry[1].memory)))
        matches: list[tuple[MemoryReadGrant, SharedMemory, float]] = []
        for score, grant in scored:
            if len(matches) >= RANK_LIMIT:
                break
            try:
                item = await self.get(caller, grant.memory)
            except NotFoundError:
                continue
            if item.revision != grant.revision or (kinds and item.kind not in kinds):
                continue
            matches.append((grant, item, score))
        current = await self.store.get_many(
            [
                rid
                for _, item, _ in matches
                for rid in (
                    grant_id(item.memory, caller.owner),
                    item.memory,
                    item.revision,
                    rev_state_id(item.revision),
                )
            ]
        )
        visible = [
            (item, score)
            for grant, item, score in matches
            if current.get(grant_id(item.memory, caller.owner)) == grant
            and isinstance(row := current.get(item.memory), Memory)
            and row.owner == grant.owner
            and self._live(row, item.revision, current) is not None
        ]
        return sorted(visible, key=lambda entry: (-entry[1], str(entry[0].memory)))
