"""Copying uploaded files out of a folder bucket and back, beside the database exports.

An export holds the document records but not the bytes. The copy is `<directory>/blobs/`, laid
out like the embedded store, and keeps every file that a retained export still names.
"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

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


async def copy_out(db: Database, blobs: BlobStore, directory: Path) -> int:
    """Copy the files not copied yet; returns how many. A file that cannot be read fails the
    backup, after the others are copied."""
    copies = LocalBlobStore(directory / FOLDER)
    copied = 0
    failed: list[str] = []
    for row in await SurrealStore(db).select("document_version", limit=None):
        assert isinstance(row, DocumentVersion)
        space = blob_space(row.owner)
        if await copies.exists(space, row.digest):
            continue
        try:
            await copies.put(space, await blobs.get(space, row.digest))
            copied += 1
        except BlobError:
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
