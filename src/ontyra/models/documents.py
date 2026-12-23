"""The document library: uploaded files, kept as immutable versions of a stable document.

The records hold what is known about a file; its bytes are in the blob store, addressed by
`digest` within the owner's space.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated

from ontyra.models.base import ActorRef, DocumentRef, Indexed, OwnerRef, Record, RecordId
from ontyra.models.registry import registry


def blob_space(owner: RecordId) -> str:
    """The part of the blob store that holds one owner's files."""
    return hashlib.sha256(str(owner).encode()).hexdigest()[:32]


def document_version_id(document: RecordId, seq: int) -> RecordId:
    return RecordId("document_version", f"{document.id}_{seq}")


@registry.table("document")
class Document(Record):
    owner: Annotated[OwnerRef, Indexed()]
    title: str
    latest: int  # the newest version's number
    created_at: datetime
    created_by: ActorRef


@registry.table("document_version", prunable=True)  # never changed; deleted with its document
class DocumentVersion(Record):
    document: Annotated[DocumentRef, Indexed()]
    owner: Annotated[OwnerRef, Indexed()]
    seq: int
    digest: str
    size: int
    media_type: str
    filename: str
    created_at: datetime
    created_by: ActorRef
