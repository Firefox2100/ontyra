"""The document library over REST. Files travel as the raw request and response body."""

from __future__ import annotations

from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Header, Query, Request, Response

from ontyra.models import RecordId
from ontyra.models.documents import (
    Capabilities,
    ClientPassages,
    Document,
    Extract,
    PassageView,
)
from ontyra.services import errors
from ontyra.services.documents import DocumentDetail
from ontyra.transports.rest.deps import CallerDep, DocumentServiceDep, IngestJobServiceDep

router = APIRouter(prefix="/documents", tags=["documents"])

_BODY = {
    "requestBody": {
        "required": True,
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
    }
}
Filename = Annotated[str, Query(min_length=1, max_length=500)]
Title = Annotated[str | None, Query(max_length=300)]
MediaType = Annotated[str | None, Query(max_length=120)]
ExtractBy = Annotated[
    Extract,
    Query(
        description="Who proposes facts from it: `server` (the worker's model), `client` (you; "
        "the worker's model never sees the text) or `none`."
    ),
]
Parse = Annotated[
    Literal["server", "client"],
    Query(description="`client`: you send the passages yourself (PUT .../passages)."),
]


def _document(value: str) -> RecordId:
    head, sep, ident = value.partition(":")
    return RecordId("document", ident if sep and head == "document" else value)


async def _body(request: Request, content_type: str | None) -> bytes:
    # A web page cannot send this type to another origin without a preflight, which this API
    # refuses: a site open in the operator's browser cannot upload into an open daemon.
    if (content_type or "").split(";")[0].strip().lower() != "application/octet-stream":
        raise errors.InvalidRequestError("send the file as application/octet-stream")
    return await request.body()


@router.post("", status_code=201, summary="Upload a new document", openapi_extra=_BODY)
async def upload(
    request: Request,
    caller: CallerDep,
    documents: DocumentServiceDep,
    filename: Filename,
    title: Title = None,
    media_type: MediaType = None,
    extract: ExtractBy = "none",
    parse: Parse = "server",
    content_type: Annotated[str | None, Header()] = None,
) -> DocumentDetail:
    data = await _body(request, content_type)
    return await documents.upload(
        caller,
        data,
        filename,
        title=title,
        media_type=media_type,
        extract=extract,
        client_parsed=parse == "client",
    )


@router.post(
    "/{document_id}/versions",
    status_code=201,
    summary="Upload the next version of a document",
    openapi_extra=_BODY,
)
async def add_version(
    document_id: str,
    request: Request,
    caller: CallerDep,
    documents: DocumentServiceDep,
    filename: Filename,
    title: Title = None,
    media_type: MediaType = None,
    extract: ExtractBy = "none",
    parse: Parse = "server",
    content_type: Annotated[str | None, Header()] = None,
) -> DocumentDetail:
    data = await _body(request, content_type)
    return await documents.upload(
        caller,
        data,
        filename,
        title=title,
        media_type=media_type,
        document=_document(document_id),
        extract=extract,
        client_parsed=parse == "client",
    )


@router.get("", summary="Your documents, newest first")
async def list_documents(
    caller: CallerDep,
    documents: DocumentServiceDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[Document]:
    return await documents.list(caller, limit)


@router.get("/capabilities", summary="What this daemon can do with an upload")
async def capabilities(caller: CallerDep, jobs: IngestJobServiceDep) -> Capabilities:
    return Capabilities(server_extraction=jobs.server_extraction())


@router.get("/{document_id}", summary="One document and its versions")
async def get_document(
    document_id: str, caller: CallerDep, documents: DocumentServiceDep
) -> DocumentDetail:
    return await documents.get(caller, _document(document_id))


@router.get(
    "/{document_id}/content",
    summary="Download a version (the newest unless named)",
    response_class=Response,
    responses={200: {"content": {"application/octet-stream": {}}}},
)
async def download(
    document_id: str,
    caller: CallerDep,
    documents: DocumentServiceDep,
    version: Annotated[int | None, Query(ge=1)] = None,
) -> Response:
    found, data = await documents.content(caller, _document(document_id), version)
    # Always a download, never rendered: an uploaded page must not run as this origin.
    return Response(
        data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(found.filename, safe='')}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
            "X-Ontyra-Digest": found.digest,
        },
    )


@router.get("/{document_id}/passages", summary="The passages a version was parsed into")
async def passages(
    document_id: str,
    caller: CallerDep,
    documents: DocumentServiceDep,
    version: Annotated[int | None, Query(ge=1)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[PassageView]:
    return await documents.passages(
        caller, _document(document_id), version, offset=offset, limit=limit
    )


@router.put(
    "/{document_id}/passages",
    status_code=204,
    summary="Passages you read with your own parser",
)
async def put_passages(
    document_id: str,
    request: ClientPassages,
    caller: CallerDep,
    jobs: IngestJobServiceDep,
    version: Annotated[int, Query(ge=1)],
) -> None:
    await jobs.submit_client_passages(
        caller, _document(document_id), version, request.config, request.passages
    )


@router.post("/{document_id}/parse", status_code=202, summary="Parse a version again")
async def reparse(
    document_id: str,
    caller: CallerDep,
    documents: DocumentServiceDep,
    version: Annotated[int | None, Query(ge=1)] = None,
    extract: Extract | None = None,
    parse: Parse = "server",
) -> DocumentDetail:
    return await documents.reparse(
        caller,
        _document(document_id),
        version,
        extract=extract,
        client_parsed=parse == "client",
    )


@router.delete("/{document_id}", status_code=204, summary="Erase a document and its files")
async def delete_document(
    document_id: str, caller: CallerDep, documents: DocumentServiceDep
) -> None:
    await documents.delete(caller, _document(document_id))
