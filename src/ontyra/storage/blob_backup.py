"""Copying uploaded files out of a folder bucket and back, beside the database exports.

An export holds the document records but not the bytes. The copy is `<directory>/blobs/`, laid
out like the embedded store, and keeps every file that a retained export still names.
"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

from ontyra.models import RecordId
from ontyra.models.documents import DocumentVersion, blob_space
from ontyra.ports.blobs import BlobStore
from ontyra.ports.errors import BlobError
from ontyra.storage import errors
from ontyra.storage.blobs import LocalBlobStore
from ontyra.storage.database import Database
from ontyra.storage.repository import SurrealStore

FOLDER = "blobs"
log = logging.getLogger(__name__)
_NAMED = re.compile(r"sha256:([0-9a-f]{64})")

_VERSION_DATA = re.compile(r"^-- TABLE DATA: document_version\r?\n", re.MULTILINE)
_TABLE_HEADER = re.compile(r"^-- TABLE(?: DATA)?:", re.MULTILINE)
# A document version has scalar fields only. Match quoted values as a unit so
# filenames containing commas, braces or other field names cannot change parsing.
_SCALAR = r"""(?:d?'(?:\\.|[^'\\])*'|d?"(?:\\.|[^"\\])*"|[^\s,{}'"]+)"""
_ROW = re.compile(r"\{\s*((?:\w+:\s*" + _SCALAR + r"(?:,\s*|\s*(?=\})))*?)\}")
_FIELD = re.compile(r"(\w+):\s*(" + _SCALAR + r")")
_INSERT = re.compile(r"INSERT\s*\[(.*?)\]\s*;", re.DOTALL)


async def verify_export(text: str, directory: Path) -> None:
    """Require a saved copy for every owner/digest pair in this snapshot."""
    section = _VERSION_DATA.search(text)
    if section is None:
        if re.search(r"^DEFINE TABLE (?:OVERWRITE )?document_version\b", text, re.MULTILINE):
            raise errors.StorageError("export is missing the document version data section")
        return
    following = _TABLE_HEADER.search(text, section.end())
    data = text[section.end() : following.start() if following else len(text)]
    body = re.sub(r"^--[^\n]*", "", data, flags=re.MULTILINE).strip()
    addresses: set[tuple[str, str]] = set()
    # Export writes one INSERT per record with current SurrealDB versions.
    # Parse scalar rows first, so a closing bracket inside a filename stays data.
    for match in _ROW.finditer(body):
        fields = dict(_FIELD.findall(match[1]))
        digest = fields.get("digest", "").strip("\"'")
        owner = fields.get("owner", "")
        if not _NAMED.fullmatch(digest) or not re.fullmatch(
            r"owner:(?:[a-z0-9_-]+|`[a-z0-9_-]+`|⟨[a-z0-9_-]+⟩)", owner
        ):
            raise errors.StorageError("could not read the document version in the export")
        addresses.add((blob_space(RecordId.parse(owner)), digest))
    skeleton = _ROW.sub("{}", body)
    if _INSERT.sub(
        lambda match: "" if re.fullmatch(r"\s*\{\}(?:\s*,\s*\{\})*\s*", match[1]) else match[0],
        skeleton,
    ).strip():
        raise errors.StorageError("unrecognised document version data in the export")
    copies = LocalBlobStore(directory / FOLDER)
    for space, digest in addresses:
        try:
            valid = await copies.verified(space, digest)
        except OSError as exc:
            raise errors.StorageError(f"cannot read document backup: {digest}") from exc
        if not valid:
            raise errors.StorageError(
                f"backup is missing a document file or has a corrupt copy: {digest}"
            )


async def copy_out(db: Database, blobs: BlobStore, directory: Path) -> int:
    """Copy the files not copied yet; returns how many. A file that cannot be read fails the
    backup, after the others are copied."""
    copies = LocalBlobStore(directory / FOLDER)
    copied = 0
    failed: list[str] = []
    for row in await SurrealStore(db).select("document_version", limit=None):
        assert isinstance(row, DocumentVersion)
        space = blob_space(row.owner)
        try:
            if await copies.verified(space, row.digest):
                continue
            if await copies.put(space, await blobs.get(space, row.digest)) != row.digest:
                raise BlobError("document digest mismatch")
            copied += 1
        except (BlobError, OSError):
            log.warning("could not back up the file of %s", row.id, exc_info=True)
            failed.append(str(row.id))
    if failed:
        raise errors.StorageError(f"{len(failed)} file(s) could not be backed up: {failed[0]}")
    return copied


def _files(directory: Path) -> list[Path]:
    return [p for p in (directory / FOLDER).glob("*/*/*") if p.is_file()]


def prune(directory: Path) -> int:
    """Remove the copies that no export in `directory` names any more."""
    files = _files(directory)
    if not files:
        return 0
    named: set[str] = set()
    for export in directory.glob("*.surql"):
        with export.open(encoding="utf-8") as handle:
            for line in handle:
                named.update(_NAMED.findall(line))
    stale = [p for p in files if p.name not in named and not p.name.endswith(".tmp")]
    for path in stale:
        path.unlink(missing_ok=True)
    return len(stale)


async def copy_in(blobs: BlobStore, directory: Path) -> int:
    """Put the copied files back into the store (restoring after `db import`)."""
    copies = LocalBlobStore(directory / FOLDER)
    files = [p for p in await asyncio.to_thread(_files, directory) if not p.name.endswith(".tmp")]
    for path in files:
        space, digest = path.parent.parent.name, f"sha256:{path.name}"
        await blobs.put(space, await copies.get(space, digest))
    return len(files)
