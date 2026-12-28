"""Document verification is confined to the exported version table."""

from pathlib import Path

import pytest

from ontyra.storage.blob_backup import verify_export
from ontyra.storage.errors import StorageError


@pytest.mark.parametrize("boundary", ["-- TABLE: actor", "-- TABLE DATA: actor", ""])
async def test_version_data_boundaries(tmp_path: Path, boundary: str) -> None:
    header = "-- TABLE DATA: document_version\r\n"
    following = f"{boundary}\r\nINSERT [{{ name: 'Alice' }}];" if boundary else ""
    await verify_export(header + following, tmp_path)

    row = f"INSERT [{{ owner: owner:global, digest: 'sha256:{'a' * 64}' }}];"
    with pytest.raises(StorageError, match="missing a document file"):
        await verify_export(header + row + ("\r\n" + following if following else ""), tmp_path)
