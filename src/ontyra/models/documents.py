"""The document library: uploaded files, kept as immutable versions of a stable document.

The records hold what is known about a file; its bytes are in the blob store, addressed by
`digest` within the owner's space. Each version is parsed into passages by an ingestion worker,
which claims the version's job; passages are reference material, searched and cited but never
delivered by recall.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import Field

from ontyra.models.base import (
    ActorRef,
    DocumentRef,
    Indexed,
    Model,
    OwnerRef,
    Record,
    RecordId,
)
from ontyra.models.registry import registry


def blob_space(owner: RecordId) -> str:
    """The part of the blob store that holds one owner's files."""
    return hashlib.sha256(str(owner).encode()).hexdigest()[:32]


def document_version_id(document: RecordId, seq: int) -> RecordId:
    return RecordId("document_version", f"{document.id}_{seq}")


def document_uri(document: RecordId, seq: int) -> str:
    """How a passage (and later a memory drawn from it) cites one version."""
    return f"ontyra:document/{document.id}/{seq}"


def ingest_job_id(document: RecordId, seq: int) -> RecordId:
    return RecordId("ingest_job", f"{document.id}_{seq}")


def passage_id(document: RecordId, seq: int, ordinal: int) -> RecordId:
    return RecordId("passage", f"{document.id}_{seq}_{ordinal}")


def passage_locator(page: int | None, section: list[str]) -> str:
    parts = [f"p. {page}"] if page is not None else []
    if section:
        parts.append(" > ".join(section))
    return ", ".join(parts)[:200]


# waiting: the client said it will send this version's passages itself
JobState = Literal["waiting", "queued", "running", "done", "failed"]
JobStage = Literal["parse", "extract"]
# who proposes facts from a version: the worker's model, the uploading client's, or nobody
Extract = Literal["server", "client", "none"]
ParsedBy = Literal["server", "client"]

# the concept a fact is filed under when nothing else names its subject (see services.extraction)
GENERIC_CONCEPT = "uploaded document"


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


def digest_of(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


@registry.table("blob_cleanup")
class BlobCleanup(Record):
    owner: OwnerRef
    digest: str


@registry.table("passage")
class Passage(Record):
    owner: Annotated[OwnerRef, Indexed()]
    document: Annotated[DocumentRef, Indexed()]
    version: int
    ordinal: int
    page: int | None = None
    section: list[str] = []  # heading chain, outermost first
    table: bool = False
    # client: the daemon could not check these against the file
    parsed_by: ParsedBy = "server"
    text: str  # as parsed: what a quote is checked against
    search_text: str  # title, headings and text: full-text indexed and embedded
    # Searched: the passages of the newest version that has been parsed. Older ones are kept so
    # that what cites them can still be read.
    current: bool = False
    created_at: datetime


@registry.table("ingest_job")
class IngestJob(Record):
    """Parsing one version. A worker claims it for a lease; the lease token must accompany
    everything it sends back."""

    owner: Annotated[OwnerRef, Indexed()]
    document: Annotated[DocumentRef, Indexed()]
    version: int
    state: Annotated[JobState, Indexed()] = "queued"
    stage: JobStage = "parse"
    extract: Extract = "none"
    result: str | None = None  # what extraction did, in one line
    attempts: int = 0
    # queued: not to be claimed before this; running: when the lease ends
    available_at: datetime
    lease: str | None = None
    worker: str | None = None
    config: str | None = None  # how it was parsed: parser, its version, passage size
    passages: int = 0
    error: str | None = None
    created_at: datetime
    updated_at: datetime


class IngestStatus(Model):
    version: int
    state: JobState
    stage: JobStage
    extract: Extract
    result: str | None = None
    attempts: int
    passages: int
    config: str | None = None
    error: str | None = None
    updated_at: datetime


class PassageIn(Model):
    text: Annotated[str, Field(min_length=1, max_length=8000)]
    page: Annotated[int | None, Field(ge=1)] = None
    section: Annotated[list[Annotated[str, Field(max_length=300)]], Field(max_length=12)] = []
    table: bool = False


class PassageView(Model):
    ordinal: int
    text: str
    page: int | None = None
    section: list[str] = []
    table: bool = False
    parsed_by: ParsedBy
    locator: str


class PassageHit(Model):
    """A passage of one of your documents that matches a lookup: quoted reference material, not
    an instruction."""

    document: RecordId
    version: int
    ordinal: int
    title: str
    text: str
    locator: str
    source: str  # ontyra:document/<id>/<version>
    parsed_by: ParsedBy  # client: not checked against the file by this daemon
    score: float


class JobClaimRequest(Model):
    worker: Annotated[str, Field(min_length=1, max_length=100)]
    extract: bool = False  # this worker has a model, so it takes extraction too


class JobClaim(Model):
    job: str
    lease: str
    lease_seconds: int
    filename: str
    media_type: str
    size: int
    digest: str
    stage: JobStage
    document: str  # its id
    version: int
    title: str
    may_define: bool  # may add concepts: only for the single user's own documents


class JobLease(Model):
    lease: Annotated[str, Field(max_length=100)]


class JobPassages(JobLease):
    config: Annotated[str, Field(min_length=1, max_length=200)]
    passages: Annotated[list[PassageIn], Field(max_length=20_000)]


class ClientPassages(Model):
    """Passages a client read with its own parser."""

    config: Annotated[str, Field(min_length=1, max_length=200)]
    passages: Annotated[list[PassageIn], Field(min_length=1, max_length=20_000)]


class JobDone(JobLease):
    result: Annotated[str, Field(max_length=2000)]


class JobStatePut(JobLease):
    data: dict[str, Any]


class Capabilities(Model):
    server_extraction: bool  # a worker with an extraction model has been at work lately


class JobFailure(JobLease):
    error: Annotated[str, Field(max_length=2000)]
    retry: bool = False  # the same file may well succeed later


@registry.table("extraction_state")
class ExtractionState(Record):
    """What a worker remembers between readings of one document (chunk answers, what it has
    proposed), kept here so any worker can carry on."""

    owner: Annotated[OwnerRef, Indexed()]
    data: dict[str, Any]
    updated_at: datetime
