"""Uploading, versioning, reading and deleting documents. An account sees only its own.

Blob mutations are journaled so interrupted uploads and deletions can be cleaned up.
A per-owner lock serializes uploads, deletions and cleanup within the writing daemon.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import datetime

from pydantic import Field

from ontyra.models import Model, RecordId, new_id
from ontyra.models.core import AuditEvent
from ontyra.models.documents import (
    BlobCleanup,
    Document,
    DocumentVersion,
    Extract,
    IngestJob,
    IngestStatus,
    Passage,
    PassageView,
    blob_space,
    digest_of,
    document_uri,
    document_version_id,
    ingest_job_id,
    passage_locator,
)
from ontyra.ports import Create, Delete, ErasePassages, Store, Update, Upsert, Write
from ontyra.ports.blobs import BlobStore
from ontyra.ports.errors import BlobMissingError, BlobTooLargeError
from ontyra.services import errors
from ontyra.services.context import Caller
from ontyra.services.quotas import Quotas

log = logging.getLogger(__name__)
DEFAULT_MAX_UPLOAD = 50 * 1024 * 1024
_MEDIA_TYPE = re.compile(r"[\w.+-]{1,60}/[\w.+-]{1,60}", re.ASCII)


class DocumentDetail(Model):
    document: Document
    versions: list[DocumentVersion]
    # how far each version's parsing has come
    ingest: list[IngestStatus] = Field(default_factory=list[IngestStatus])


def new_job(
    version: DocumentVersion,
    now: datetime,
    *,
    extract: Extract = "none",
    client_parsed: bool = False,
) -> IngestJob:
    return IngestJob(
        state="waiting" if client_parsed else "queued",
        extract=extract,
        id=ingest_job_id(version.document, version.seq),
        owner=version.owner,
        document=version.document,
        version=version.seq,
        available_at=now,
        created_at=now,
        updated_at=now,
    )


def _status(job: IngestJob) -> IngestStatus:
    return IngestStatus(
        version=job.version,
        state=job.state,
        stage=job.stage,
        extract=job.extract,
        result=job.result,
        attempts=job.attempts,
        passages=job.passages,
        config=job.config,
        error=job.error,
        updated_at=job.updated_at,
    )


def _filename(name: str) -> str:
    """The last path segment, without control characters: it is shown and sent back."""
    base = re.split(r"[\\/]", name)[-1]
    clean = "".join(c for c in base if c.isprintable()).strip()
    if clean in ("", ".", ".."):
        raise errors.InvalidRequestError("give the file's name")
    return clean[:255]


class DocumentService:
    def __init__(
        self,
        store: Store,
        now: Callable[[], datetime],
        *,
        quotas: Quotas | None = None,
        blobs: BlobStore | None = None,
        max_upload_bytes: int = DEFAULT_MAX_UPLOAD,
        prepare_extraction: Callable[[Caller], Awaitable[None]] | None = None,
        flag_citations: Callable[[Caller, list[str], str], Awaitable[list[Write]]] | None = None,
        citing: asyncio.Lock | None = None,
    ) -> None:
        self.store = store
        self.now = now
        self.quotas = quotas
        self.blobs = blobs
        self.max_upload_bytes = max_upload_bytes
        self.prepare_extraction = prepare_extraction  # makes what extraction relies on
        self.flag_citations = flag_citations  # memories that cite what is being erased
        self.citing = citing or asyncio.Lock()  # held while a memory citing a document commits
        self._locks: defaultdict[RecordId, asyncio.Lock] = defaultdict(asyncio.Lock)

    def lock(self, owner: RecordId) -> asyncio.Lock:
        """Held by whatever writes or erases this owner's documents."""
        return self._locks[owner]

    def _storage(self) -> BlobStore:
        if self.blobs is None:
            raise errors.InvalidRequestError(
                "this daemon keeps no files: set ONTYRA_BLOBS__BACKEND"
            )
        return self.blobs

    async def _owned(self, caller: Caller, document: RecordId) -> Document:
        row = await self.store.get(document) if document.table == "document" else None
        if not isinstance(row, Document) or row.owner != caller.owner:
            raise errors.NotFoundError("no such document")
        return row

    async def _versions(self, document: RecordId) -> list[DocumentVersion]:
        rows = await self.store.select("document_version", {"document": document}, limit=None)
        return sorted((r for r in rows if isinstance(r, DocumentVersion)), key=lambda v: v.seq)

    async def _jobs(self, document: RecordId) -> list[IngestJob]:
        rows = await self.store.select("ingest_job", {"document": document}, limit=None)
        return sorted((r for r in rows if isinstance(r, IngestJob)), key=lambda j: j.version)

    async def _detail(self, row: Document, versions: list[DocumentVersion]) -> DocumentDetail:
        assert row.id is not None
        jobs = await self._jobs(row.id)
        return DocumentDetail(document=row, versions=versions, ingest=[_status(j) for j in jobs])

    def _audit(self, caller: Caller, action: str, document: RecordId) -> Create:
        return Create.of(
            RecordId("audit_event", new_id()),
            AuditEvent(
                at=self.now(),
                action=action,
                by_user=caller.account,
                by_credential=str(caller.credential) if caller.credential else None,
                target=str(document),
            ),
        )

    async def upload(
        self,
        caller: Caller,
        data: bytes,
        filename: str,
        *,
        title: str | None = None,
        media_type: str | None = None,
        document: RecordId | None = None,
        extract: Extract = "none",
        client_parsed: bool = False,
    ) -> DocumentDetail:
        """A new document, or with `document` its next version. Uploading the newest version's
        bytes again changes nothing."""
        blobs = self._storage()
        name = _filename(filename)
        media_type = media_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        if not _MEDIA_TYPE.fullmatch(media_type):
            raise errors.InvalidRequestError(f"not a media type: {media_type!r}")
        if not data:
            raise errors.InvalidRequestError("the file is empty")
        if len(data) > self.max_upload_bytes:
            raise errors.InvalidRequestError(f"the file is over {self.max_upload_bytes} bytes")
        async with self._locks[caller.owner]:
            now = self.now()
            existing: Document | None = None
            versions: list[DocumentVersion] = []
            if document is not None:
                existing = await self._owned(caller, document)
                versions = await self._versions(document)
            if self.quotas is not None:
                await self.quotas.document_bytes(caller.owner, len(data))
            digest = digest_of(data)
            if existing is not None and versions and versions[-1].digest == digest:
                try:
                    await blobs.put(blob_space(caller.owner), data)
                except BlobTooLargeError as exc:
                    raise errors.InvalidRequestError(str(exc)) from exc
                return await self._detail(existing, versions)
            ident = document or RecordId("document", new_id())
            seq = existing.latest + 1 if existing else 1
            version = DocumentVersion(
                id=document_version_id(ident, seq),
                document=ident,
                owner=caller.owner,
                seq=seq,
                digest=digest,
                size=len(data),
                media_type=media_type,
                filename=name,
                created_at=now,
                created_by=caller.actor_id,
            )
            assert version.id is not None
            if existing is None:
                record = Document(
                    id=ident,
                    owner=caller.owner,
                    title=(title or name).strip()[:300] or name,
                    latest=seq,
                    created_at=now,
                    created_by=caller.actor_id,
                )
                change = Create.of(ident, record)
            else:
                fields: dict[str, object] = {"latest": seq}
                if title and title.strip():
                    fields["title"] = title.strip()[:300]
                record = existing.model_copy(update=fields)
                change = Update(ident, fields)
            await self._prepare(caller, extract)
            job = new_job(version, now, extract=extract, client_parsed=client_parsed)
            assert job.id is not None
            cleanup = self._cleanup_marker(caller.owner, digest)
            await self.store.apply([cleanup])
            try:
                await blobs.put(blob_space(caller.owner), data)
                await self.store.apply(
                    [
                        change,
                        Create.of(version.id, version),
                        Create.of(job.id, job),
                        self._audit(caller, "document.upload", ident),
                        Delete(cleanup.id),
                    ]
                )
            except BlobTooLargeError as exc:
                await self._clean_blob(caller.owner, digest, cleanup.id)
                raise errors.InvalidRequestError(str(exc)) from exc
            except Exception:
                await self._clean_blob(caller.owner, digest, cleanup.id)
                raise
            return await self._detail(record, [*versions, version])

    async def _prepare(self, caller: Caller, extract: Extract) -> None:
        if extract != "none" and self.prepare_extraction is not None:
            await self.prepare_extraction(caller)

    @staticmethod
    def _cleanup_marker(owner: RecordId, digest: str) -> Upsert:
        ident = RecordId("blob_cleanup", f"{blob_space(owner)}_{digest.removeprefix('sha256:')}")
        return Upsert.of(ident, BlobCleanup(owner=owner, digest=digest))

    async def _clean_blob(self, owner: RecordId, digest: str, marker: RecordId) -> None:
        try:
            if not await self.store.count("document_version", {"owner": owner, "digest": digest}):
                await self._storage().delete(blob_space(owner), digest)
            await self.store.apply([Delete(marker)])
        except Exception:
            log.warning("document blob cleanup will retry for %s", marker, exc_info=True)

    async def retry_blob_cleanup(self) -> None:
        if self.blobs is None:
            return
        for row in await self.store.select("blob_cleanup", limit=None):
            assert isinstance(row, BlobCleanup) and row.id is not None
            async with self.lock(row.owner):
                await self._clean_blob(row.owner, row.digest, row.id)

    async def list(self, caller: Caller, limit: int = 100) -> list[Document]:
        rows = await self.store.select(
            "document",
            {"owner": caller.owner},
            limit=limit,
            order_by="created_at",
            descending=True,
        )
        return [r for r in rows if isinstance(r, Document)]

    async def get(self, caller: Caller, document: RecordId) -> DocumentDetail:
        row = await self._owned(caller, document)
        return await self._detail(row, await self._versions(document))

    async def passages(
        self,
        caller: Caller,
        document: RecordId,
        seq: int | None = None,
        *,
        offset: int = 0,
        limit: int = 100,
    ) -> list[PassageView]:
        """A version's passages in reading order (the newest version unless named)."""
        row = await self._owned(caller, document)
        rows = await self.store.select(
            "passage", {"document": document, "version": seq or row.latest}, limit=None
        )
        found = sorted((r for r in rows if isinstance(r, Passage)), key=lambda p: p.ordinal)
        return [
            PassageView(
                ordinal=p.ordinal,
                text=p.text,
                page=p.page,
                section=p.section,
                table=p.table,
                parsed_by=p.parsed_by,
                locator=passage_locator(p.page, p.section),
            )
            for p in found[offset : offset + limit]
        ]

    async def reparse(
        self,
        caller: Caller,
        document: RecordId,
        seq: int | None = None,
        *,
        extract: Extract | None = None,
        client_parsed: bool = False,
    ) -> DocumentDetail:
        """Queue a version for parsing again: after a failure, or with a better parser. Its
        passages stay until the new ones replace them. With `client_parsed` it waits for the
        caller's own."""
        async with self.lock(caller.owner):
            row = await self._owned(caller, document)
            version = await self.store.get(document_version_id(document, seq or row.latest))
            if not isinstance(version, DocumentVersion):
                raise errors.NotFoundError("no such version")
            assert version.document == document
            job_id = ingest_job_id(document, version.seq)
            previous = await self.store.get(job_id)
            if extract is None:  # as asked for before
                extract = previous.extract if isinstance(previous, IngestJob) else "none"
            await self._prepare(caller, extract)
            job = new_job(version, self.now(), extract=extract, client_parsed=client_parsed)
            assert job.id is not None
            await self.store.apply(
                [Upsert.of(job.id, job), self._audit(caller, "document.reparse", document)]
            )
            return await self._detail(row, await self._versions(document))

    async def content(
        self, caller: Caller, document: RecordId, seq: int | None = None
    ) -> tuple[DocumentVersion, bytes]:
        row = await self._owned(caller, document)
        version = await self.store.get(document_version_id(document, seq or row.latest))
        if not isinstance(version, DocumentVersion):
            raise errors.NotFoundError("no such version")
        try:
            data = await self._storage().get(blob_space(version.owner), version.digest)
        except BlobMissingError:
            raise errors.NotFoundError("the file of this version is missing") from None
        return version, data

    async def delete(self, caller: Caller, document: RecordId) -> None:
        """Erase a document, its versions, passages and files. A person's decision: it cannot
        be undone, so agents may not. Memories drawn from it stay, with the words they quoted,
        and are flagged for review: their source is gone."""
        if caller.actor.kind != "human":
            raise errors.PermissionDeniedError("a human must delete a document")
        self._storage()
        async with self.citing, self._locks[caller.owner]:
            await self._owned(caller, document)
            versions = await self._versions(document)
            jobs = await self._jobs(document)
            flags: list[Write] = []
            if self.flag_citations is not None:
                cited = [document_uri(document, v.seq) for v in versions]
                flags = await self.flag_citations(caller, cited, "the document was deleted")
            markers = {v.digest: self._cleanup_marker(caller.owner, v.digest) for v in versions}
            await self.store.apply(
                [
                    *flags,
                    *markers.values(),
                    Delete(RecordId("extraction_state", document.id)),
                    ErasePassages(document),
                    *(Delete(j.id) for j in jobs if j.id is not None),
                    *(Delete(v.id) for v in versions if v.id is not None),
                    Delete(document),
                    self._audit(caller, "document.delete", document),
                ]
            )
            for digest, marker in markers.items():
                await self._clean_blob(caller.owner, digest, marker.id)
