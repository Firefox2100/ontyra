"""Parsing jobs, as the ingestion worker sees them.

The worker serves every account, so it is given nothing but jobs: claiming one opens that one
version to it until the lease ends, and every call carries the lease token. What it sends back
goes to the document's owner. Claims are serialised here (one daemon writes to a database).
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from ontyra.models import RecordId
from ontyra.models.core import User
from ontyra.models.documents import (
    Document,
    DocumentVersion,
    IngestJob,
    JobClaim,
    ParsedBy,
    Passage,
    PassageIn,
    blob_space,
    document_version_id,
    ingest_job_id,
    passage_id,
)
from ontyra.ports import Create, ErasePassages, PublishPassages, Store, Upsert, Write
from ontyra.ports.errors import BlobMissingError
from ontyra.services import errors
from ontyra.services.context import GLOBAL_OWNER, Caller
from ontyra.services.documents import DocumentService

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=1)  # times the attempts made
_BATCH = 500
EXTRACTOR_SEEN = timedelta(minutes=5)  # how long a worker with a model counts as present


class IngestJobService:
    def __init__(
        self,
        store: Store,
        now: Callable[[], datetime],
        documents: DocumentService,
        *,
        lease_seconds: int = 900,
        on_published: Callable[[], Awaitable[object]] | None = None,
    ) -> None:
        self.store = store
        self.now = now
        self.documents = documents
        self.lease_seconds = lease_seconds
        self.on_published = on_published  # embeds the new passages
        self._claiming = asyncio.Lock()
        self._extractor_seen: datetime | None = None
        self._background: set[asyncio.Task[object]] = set()

    async def _put(self, job: IngestJob, *also: Write, **changes: object) -> IngestJob:
        updated = job.model_copy(update={**changes, "updated_at": self.now()})
        assert updated.id is not None
        await self.store.apply([*also, Upsert.of(updated.id, updated)])
        return updated

    def server_extraction(self) -> bool:
        seen = self._extractor_seen
        return seen is not None and self.now() - seen < EXTRACTOR_SEEN

    async def claim(self, worker: str, *, extract: bool = False) -> JobClaim | None:
        """The oldest job that is waiting, or whose worker let its lease run out. Extraction
        goes only to a worker that says it has a model."""
        if extract:
            self._extractor_seen = self.now()
        async with self._claiming:
            rows = await self.store.select(
                "ingest_job",
                where_in={"state": ["queued", "running"]},
                limit=None,
                order_by="created_at",
            )
            now = self.now()
            for job in rows:
                if not isinstance(job, IngestJob) or job.available_at > now:
                    continue
                if job.stage == "extract" and not extract:
                    continue
                async with self.documents.lock(job.owner):
                    claim = await self._lease(job.id, worker)
                if claim is not None:
                    return claim
        return None

    async def _lease(self, ident: RecordId | None, worker: str) -> JobClaim | None:
        assert ident is not None
        job = await self.store.get(ident)  # again, under the lock: it may have been erased
        if not isinstance(job, IngestJob) or job.state in ("done", "failed"):
            return None
        if await self._retired(job.owner):
            return None  # it waits: a disabled account's documents go to no worker or model
        if job.attempts >= MAX_ATTEMPTS:
            await self._put(
                job, state="failed", lease=None, error=job.error or "gave up: no worker finished"
            )
            return None
        version = await self.store.get(document_version_id(job.document, job.version))
        document = await self.store.get(job.document)
        if not isinstance(version, DocumentVersion) or not isinstance(document, Document):
            return None
        if job.stage == "extract" and document.latest > job.version:
            # reading an old version now would report the newer one's statements as gone
            await self._put(job, state="done", result="skipped: a newer version exists")
            return None
        lease = secrets.token_urlsafe(24)
        await self._put(
            job,
            state="running",
            lease=lease,
            worker=worker,
            attempts=job.attempts + 1,
            available_at=self.now() + timedelta(seconds=self.lease_seconds),
        )
        assert job.id is not None
        return JobClaim(
            job=str(job.id.id),
            lease=lease,
            lease_seconds=self.lease_seconds,
            filename=version.filename,
            media_type=version.media_type,
            size=version.size,
            digest=version.digest,
            stage=job.stage,
            document=str(job.document.id),
            version=job.version,
            title=document.title,
            may_define=job.owner == GLOBAL_OWNER,
        )

    async def _retired(self, owner: RecordId) -> bool:
        users = await self.store.select("user", {"owner": owner}, limit=1)
        return any(isinstance(u, User) and u.disabled for u in users)

    async def leased(self, job: str, lease: str, *, stage: str | None = None) -> IngestJob:
        """The job this lease holds; refused when the lease is not (or no longer) valid."""
        row = await self.store.get(RecordId("ingest_job", job))
        if (
            not isinstance(row, IngestJob)
            or row.state != "running"
            or row.lease is None
            or not hmac.compare_digest(row.lease.encode(), lease.encode())
            or row.available_at <= self.now()
            or (stage is not None and row.stage != stage)
        ):
            raise errors.PermissionDeniedError("this lease is not (or no longer) valid")
        if await self._retired(row.owner):
            raise errors.PermissionDeniedError("this account is disabled")
        if row.stage == "extract":
            self._extractor_seen = self.now()
        return row

    async def content(self, job: str, lease: str) -> bytes:
        row = await self.leased(job, lease)
        version = await self.store.get(document_version_id(row.document, row.version))
        if not isinstance(version, DocumentVersion) or self.documents.blobs is None:
            raise errors.NotFoundError("the file of this job is gone")
        try:
            return await self.documents.blobs.get(blob_space(version.owner), version.digest)
        except BlobMissingError:
            raise errors.NotFoundError("the file of this job is gone") from None

    async def renew(self, job: str, lease: str) -> None:
        owner = (await self.leased(job, lease)).owner
        async with self.documents.lock(owner):
            row = await self.leased(job, lease)
            await self._put(row, available_at=self.now() + timedelta(seconds=self.lease_seconds))

    async def publish(self, job: str, lease: str, config: str, passages: list[PassageIn]) -> None:
        """Replace the version's passages. Repeating it (after a crash or a lost answer)
        leaves the same passages; they are searched only once all of them are written."""
        owner = (await self.leased(job, lease, stage="parse")).owner
        async with self.documents.lock(owner):
            row = await self.leased(job, lease, stage="parse")
            if not passages:
                await self._finish(row, state="failed", error="no text could be read from it")
                return
            await self._write(row, config, passages, "server")
        self._published()

    async def submit_client_passages(
        self,
        caller: Caller,
        document: RecordId,
        version: int,
        config: str,
        passages: list[PassageIn],
    ) -> None:
        """Passages the owner's client read with its own parser. They cannot be checked against
        the file, so they are marked, and every citation of them says so."""
        async with self.documents.lock(caller.owner):
            owned = await self.store.get(document)
            if not isinstance(owned, Document) or owned.owner != caller.owner:
                raise errors.NotFoundError("no such document")
            row = await self.store.get(ingest_job_id(document, version))
            if not isinstance(row, IngestJob):
                raise errors.NotFoundError("no such version")
            if row.state == "running":
                raise errors.ConflictError("a worker is reading this version: try again later")
            await self._write(row, config, passages, "client")
        self._published()

    async def _write(
        self, row: IngestJob, config: str, passages: list[PassageIn], parsed_by: ParsedBy
    ) -> None:
        """Store a version's passages and move its job on; the caller holds the owner's lock."""
        document = await self.store.get(row.document)
        if not isinstance(document, Document):
            raise errors.NotFoundError("the document is gone")
        now = self.now()
        creates: list[Write] = []
        for n, passage in enumerate(passages):
            heading = " > ".join(passage.section)
            ident = passage_id(row.document, row.version, n)
            creates.append(
                Create.of(
                    ident,
                    Passage(
                        id=ident,
                        owner=row.owner,
                        document=row.document,
                        version=row.version,
                        ordinal=n,
                        page=passage.page,
                        section=passage.section,
                        table=passage.table,
                        parsed_by=parsed_by,
                        text=passage.text,
                        search_text="\n".join(
                            p for p in (document.title, heading, passage.text) if p
                        ),
                        created_at=now,
                    ),
                )
            )
        await self.store.apply([ErasePassages(row.document, row.version)])
        for start in range(0, len(creates), _BATCH):
            await self.store.apply(creates[start : start + _BATCH])
        newer = await self._newer_is_searched(row.document, row.version)
        also = [] if newer else [PublishPassages(row.document, row.version)]
        changes: dict[str, object] = {"config": config, "passages": len(passages)}
        if row.extract == "server":
            changes |= {"state": "queued", "stage": "extract", "attempts": 0, "available_at": now}
        else:
            changes |= {"state": "done"}
        await self._finish(row, *also, **changes)

    def _published(self) -> None:
        if self.on_published is not None:
            task = asyncio.ensure_future(self.on_published())
            self._background.add(task)
            task.add_done_callback(self._background.discard)

    async def done(self, job: str, lease: str, result: str) -> None:
        """Extraction finished."""
        owner = (await self.leased(job, lease, stage="extract")).owner
        async with self.documents.lock(owner):
            row = await self.leased(job, lease, stage="extract")
            await self._finish(row, state="done", result=result)

    async def _newer_is_searched(self, document: RecordId, version: int) -> bool:
        rows = await self.store.select("passage", {"document": document, "current": True}, limit=1)
        return any(isinstance(r, Passage) and r.version > version for r in rows)

    async def _finish(self, job: IngestJob, *also: Write, **changes: object) -> None:
        await self._put(job, *also, lease=None, **({"error": None} | changes))

    async def fail(self, job: str, lease: str, error: str, *, retry: bool) -> None:
        owner = (await self.leased(job, lease)).owner
        async with self.documents.lock(owner):
            row = await self.leased(job, lease)
            # the worker wrote the message: one line, so it cannot pass for further entries
            reason = error.replace("\r", " ").replace("\n", " ")
            log.warning("ingestion job %s failed: %s", row.id, reason)
            if retry and row.attempts < MAX_ATTEMPTS:
                await self._finish(
                    row,
                    state="queued",
                    error=error,
                    available_at=self.now() + RETRY_AFTER * row.attempts,
                )
            else:
                await self._finish(row, state="failed", error=error)

    async def close(self) -> None:
        for task in self._background:
            task.cancel()
        await asyncio.gather(*self._background, return_exceptions=True)
