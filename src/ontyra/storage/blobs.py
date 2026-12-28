"""The two blob stores.

- Embedded database: a content-addressed directory beside it. The engine reads no environment,
  so it cannot be allowed to open a folder bucket.
- SurrealDB server: a bucket, whose backend is a folder on the database host or S3-compatible
  object storage. An in-memory database uses an in-memory bucket, so nothing outlives it.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import re
import tempfile
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

from ontyra.models.documents import digest_of
from ontyra.ports.blobs import BlobStore
from ontyra.ports.errors import BlobCorruptError, BlobMissingError, BlobTooLargeError
from ontyra.storage import errors
from ontyra.storage.database import Database

BUCKET = "blobs"
# A write travels as one message: the server's default limit is 128 MiB over WebSocket (and only
# 4 MiB over HTTP, see SURREAL_HTTP_MAX_RPC_BODY_SIZE).
MAX_BUCKET_BYTES = 120 * 1024 * 1024

_SPACE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_DIGEST = re.compile(r"sha256:([0-9a-f]{64})")


def _without_credentials(text: str) -> str:
    """`text` with the user and password of the URL in it left out."""
    head, scheme, rest = text.partition("://")
    authority, slash, path = rest.partition("/")
    return f"{head}{scheme}{authority.rpartition('@')[2]}{slash}{path}"


def _parts(space: str, digest: str) -> tuple[str, str]:
    """Both end up in a path or an object key, so only their exact shapes are accepted."""
    match = _DIGEST.fullmatch(digest)
    if not _SPACE.fullmatch(space) or match is None:
        raise ValueError(f"not a blob address: {space!r} {digest!r}")
    return space, match[1]


def _verified(data: bytes, digest: str) -> bytes:
    if not hmac.compare_digest(digest_of(data).encode(), digest.encode()):
        raise BlobCorruptError(f"stored bytes do not match {digest}")
    return data


class LocalBlobStore:
    """`root/<space>/<first two of the hash>/<hash>`, readable by the owner only."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, space: str, digest: str) -> Path:
        space, name = _parts(space, digest)
        return self.root / space / name[:2] / name

    def _write(self, path: Path, data: bytes) -> None:
        """A temporary file renamed into place, so a crash never leaves a partial blob."""
        for folder in (self.root, path.parent.parent, path.parent):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")  # created 0600
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise

    async def put(self, space: str, data: bytes) -> str:
        digest = digest_of(data)
        await asyncio.to_thread(self._write, self._path(space, digest), data)
        return digest

    async def get(self, space: str, digest: str) -> bytes:
        path = self._path(space, digest)
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError:
            raise BlobMissingError(digest) from None
        return _verified(data, digest)

    async def verified(self, space: str, digest: str) -> bool:
        """Stream a backup file without materialising it in memory."""
        path = self._path(space, digest)

        def check() -> bool:
            try:
                with path.open("rb") as handle:
                    return "sha256:" + hashlib.file_digest(handle, "sha256").hexdigest() == digest
            except FileNotFoundError:
                return False

        return await asyncio.to_thread(check)

    async def exists(self, space: str, digest: str) -> bool:
        return await asyncio.to_thread(self._path(space, digest).is_file)

    async def delete(self, space: str, digest: str) -> None:
        await asyncio.to_thread(self._path(space, digest).unlink, missing_ok=True)


class BucketBlobStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    @classmethod
    async def open(cls, db: Database, backend: str) -> BucketBlobStore:
        """Define the bucket, or check that the one already there has this backend: pointing the
        setting elsewhere would not move the files, only hide them."""
        await db.query(
            f"DEFINE BUCKET IF NOT EXISTS {BUCKET} BACKEND $backend PERMISSIONS NONE",
            {"backend": backend},
        )
        info = cast("dict[str, Any]", (await db.query("INFO FOR DB"))[0])
        definition = str(info.get("buckets", {}).get(BUCKET, ""))
        stored = re.search(r"BACKEND '((?:[^'\\]|\\.)*)'", definition)
        if stored is None or _without_credentials(stored[1]) != _without_credentials(backend):
            raise errors.StorageError(
                "the database already keeps its files in another place than "
                f"ONTYRA_BLOBS__BACKEND says: {_without_credentials(definition)}. "
                "Restore the old value, or move the files and redefine the bucket."
            )
        return cls(db)

    async def _call(self, method: str, space: str, digest: str, data: bytes | None = None) -> Any:
        space, name = _parts(space, digest)
        argument = "" if data is None else "$data"
        sql = f"RETURN type::file('{BUCKET}', $key).{method}({argument})"
        variables: dict[str, Any] = {"key": f"{space}/{name}"}
        if data is not None:
            variables["data"] = data
        return (await self.db.query(sql, variables))[0]

    async def put(self, space: str, data: bytes) -> str:
        if len(data) > MAX_BUCKET_BYTES:
            raise BlobTooLargeError(f"{len(data)} bytes; the limit is {MAX_BUCKET_BYTES}")
        digest = digest_of(data)
        try:
            await self._call("put", space, digest, data)
        except errors.StorageError as exc:
            if "HTTP 413" not in str(exc):
                raise
            raise BlobTooLargeError(
                f"the server refused {len(data)} bytes over HTTP: connect with ws:// or raise "
                "its SURREAL_HTTP_MAX_RPC_BODY_SIZE"
            ) from exc
        return digest

    async def get(self, space: str, digest: str) -> bytes:
        data = await self._call("get", space, digest)
        if data is None:
            raise BlobMissingError(digest)
        return _verified(bytes(data), digest)

    async def exists(self, space: str, digest: str) -> bool:
        return bool(await self._call("exists", space, digest))

    async def delete(self, space: str, digest: str) -> None:
        await self._call("delete", space, digest)


async def open_blob_store(
    db: Database, *, backend: str | None, directory: str | None
) -> BlobStore | None:
    """The store for this database, or None on a server with no backend configured."""
    if db.capabilities.mode != "embedded":
        if directory:
            raise errors.StorageError(
                "ONTYRA_BLOBS__DIR is for an embedded database; with a SurrealDB server set "
                "ONTYRA_BLOBS__BACKEND"
            )
        return await BucketBlobStore.open(db, backend) if backend else None
    if backend:
        raise errors.StorageError(
            "ONTYRA_BLOBS__BACKEND needs a SurrealDB server; with an embedded database set "
            "ONTYRA_BLOBS__DIR"
        )
    if directory:
        return LocalBlobStore(Path(directory))
    parsed = urlparse(db.url)
    path = parsed.netloc + parsed.path
    if parsed.scheme in ("mem", "memory") or not path:
        return await BucketBlobStore.open(db, "memory")
    return LocalBlobStore(Path(f"{path.rstrip('/')}.blobs"))
