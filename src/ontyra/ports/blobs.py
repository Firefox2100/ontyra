"""Where the bytes of uploaded files are kept.

Content-addressed: a blob is named by the hash of its bytes, so storing it twice is harmless and
a reader can tell that what came back is what was stored. `space` keeps one owner's blobs apart
from another's (nothing is shared across spaces, so deleting within one affects only that one).
Who may read a blob is the caller's decision; the store has no access rules.
"""

from __future__ import annotations

from typing import Protocol


class BlobStore(Protocol):
    async def put(self, space: str, data: bytes) -> str:
        """Keep `data`; returns its digest (`sha256:…`)."""
        ...

    async def get(self, space: str, digest: str) -> bytes:
        """The bytes; `BlobMissingError` if absent, `BlobCorruptError` if they changed."""
        ...

    async def exists(self, space: str, digest: str) -> bool: ...

    async def delete(self, space: str, digest: str) -> None:
        """Remove it; removing what is not there is not an error."""
        ...
