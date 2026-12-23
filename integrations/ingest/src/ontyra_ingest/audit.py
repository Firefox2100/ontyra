"""Where the sources read earlier are now: unchanged, moved, edited or gone. Offline: it reads the
files, never the daemon."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ontyra_ingest_core.state import Store, file_hash

State = Literal["ok", "moved", "changed", "missing", "unplaced"]


@dataclass
class Found:
    uri: str
    path: str  # where it was read
    state: State
    now: str | None = None  # `moved`: where a file with the same content is now


def audit(
    store: Store, search: Iterable[Path] = (), suffixes: frozenset[str] = frozenset()
) -> list[Found]:
    """Compare every known source with the disk.

    `ok`: the file is where it was, with the content that was read. `changed`: same path, other
    content (run the ingest again to reconcile). `moved`: not at its path, but a file under one of
    the `search` folders has the same content. `missing`: neither. `unplaced`: the source has no
    file (read from a stream or a URL), nothing to check.
    """
    known = store.sources()
    found: list[Found] = []
    lost: list[Found] = []
    for uri, entry in known.items():
        path = entry.get("path")
        if not path:
            found.append(Found(uri, "", "unplaced"))
        elif Path(path).is_file():
            same = file_hash(Path(path)) == entry.get("hash")
            found.append(Found(uri, path, "ok" if same else "changed"))
        else:
            lost.append(Found(uri, path, "missing"))
    if lost:
        index = _by_content(search, suffixes)
        for gone in lost:
            now = index.get(known[gone.uri].get("hash", ""))
            if now is not None:
                gone.state, gone.now = "moved", str(now)
        found += lost
    return found


def _by_content(folders: Iterable[Path], suffixes: frozenset[str]) -> dict[str, Path]:
    index: dict[str, Path] = {}
    for folder in folders:
        for path in sorted(folder.rglob("*")):
            if path.is_file() and (not suffixes or path.suffix.lower() in suffixes):
                index.setdefault(file_hash(path), path.resolve())
    return index
