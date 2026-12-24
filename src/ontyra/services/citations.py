"""Citations of the document library are checked, unlike other sources (which are pointers the
daemon never reads): the memory's owner must have the version, and the quote must occur in it."""

from __future__ import annotations

from ontyra.models import RecordId
from ontyra.models.documents import (
    Document,
    DocumentVersion,
    Passage,
    document_uri,
    document_version_id,
    passage_locator,
)
from ontyra.models.sources import SourceRef
from ontyra.ports import Store

PREFIX = "ontyra:document/"


def _solid(text: str) -> str:
    return "".join(text.split()).casefold()


async def verify(store: Store, owner: RecordId, source: SourceRef) -> SourceRef:
    """The citation with what the daemon knows filled in; `ValueError` says what is wrong."""
    ident, _, number = source.uri.removeprefix(PREFIX).partition("/")
    if not ident or not number.isdigit():
        raise ValueError(f"cite a version as {PREFIX}<id>/<version>")
    document = RecordId("document", ident)
    version = await store.get(document_version_id(document, int(number)))
    if not isinstance(version, DocumentVersion) or version.owner != owner:
        raise ValueError("no such document version in this memory space")
    if not source.quote or not _solid(source.quote):
        raise ValueError("a citation of a document needs a quote from it")
    rows = await store.select("passage", {"document": document, "version": version.seq}, limit=None)
    passages = sorted((r for r in rows if isinstance(r, Passage)), key=lambda p: p.ordinal)
    # as one text, so a quote may run from one passage into the next
    parts = [_solid(p.text) for p in passages]
    at = "".join(parts).find(_solid(source.quote))
    if at < 0:
        raise ValueError("the quote does not occur in that version")
    index = 0
    while at >= len(parts[index]):  # the passage the quote starts in
        at -= len(parts[index])
        index += 1
    passage = passages[index]
    found = await store.get(document)
    return source.model_copy(
        update={
            "uri": document_uri(document, version.seq),
            "locator": passage_locator(passage.page, passage.section) or None,
            "content_hash": version.digest,
            "title": source.title or (found.title if isinstance(found, Document) else None),
        }
    )
