"""Uploading, versioning, reading and deleting documents. An account sees only its own.

Files are put into the blob store before their records are written and removed after their
records are gone, so a failure in between can leave an unreferenced file but never a record
whose file is missing. A per-owner lock keeps an upload and a delete of the same bytes apart
(one daemon writes to a database).
"""

from __future__ import annotations

import asyncio
import mimetypes
import re
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime

from ontyra.models import Model, RecordId, new_id
from ontyra.models.core import AuditEvent
from ontyra.models.documents import Document, DocumentVersion, blob_space, document_version_id
from ontyra.ports import Create, Delete, Store, Update
from ontyra.ports.blobs import BlobStore
from ontyra.ports.errors import BlobMissingError, BlobTooLargeError
from ontyra.services import errors
from ontyra.services.context import Caller
from ontyra.services.quotas import Quotas

DEFAULT_MAX_UPLOAD = 50 * 1024 * 1024
_MEDIA_TYPE = re.compile(r"[\w.+-]{1,60}/[\w.+-]{1,60}", re.ASCII)


class DocumentDetail(Model):
    document: Document
    versions: list[DocumentVersion]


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
    ) -> None:
        self.store = store
        self.now = now
        self.quotas = quotas
        self.blobs = blobs
        self.max_upload_bytes = max_upload_bytes
        self._locks: defaultdict[RecordId, asyncio.Lock] = defaultdict(asyncio.Lock)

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
            try:
                digest = await blobs.put(blob_space(caller.owner), data)
            except BlobTooLargeError as exc:
                raise errors.InvalidRequestError(str(exc)) from exc
            if existing is not None and versions and versions[-1].digest == digest:
                return DocumentDetail(document=existing, versions=versions)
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
            await self.store.apply(
                [
                    change,
                    Create.of(version.id, version),
                    self._audit(caller, "document.upload", ident),
                ]
            )
            return DocumentDetail(document=record, versions=[*versions, version])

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
        return DocumentDetail(document=row, versions=await self._versions(document))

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
        """Erase a document, its versions and their files. A person's decision: it cannot be
        undone, so agents may not."""
        if caller.actor.kind != "human":
            raise errors.PermissionDeniedError("a human must delete a document")
        blobs = self._storage()
        async with self._locks[caller.owner]:
            await self._owned(caller, document)
            versions = await self._versions(document)
            await self.store.apply(
                [
                    *(Delete(v.id) for v in versions if v.id is not None),
                    Delete(document),
                    self._audit(caller, "document.delete", document),
                ]
            )
            for digest in {v.digest for v in versions}:
                where = {"owner": caller.owner, "digest": digest}
                if not await self.store.count("document_version", where):
                    await blobs.delete(blob_space(caller.owner), digest)
