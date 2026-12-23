"""What the client remembers on disk, so an interrupted, repeated or edited run pays only for
what is new.

Per document (one per source URI, across its versions): the model's answers per chunk, kept by
what the chunk says, and the statements already sent. Parsed documents are kept per file content.
Across documents: which URI each file content was read as and where the file was, so a file that
moved is still the same source."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return f"sha256:{digest.hexdigest()}"


def short(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:20]


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


class DocState:
    """One source, whatever version of it is being read.

    `chunks`: key -> what the model found in that chunk (the key follows the chunk's words, so an
    edit redoes only the chunks it touched). `claims`: key -> a statement sent to the daemon
    (`proposal`, `text`, `quote`, `profile`); the key is derived from the source, statement and
    quote, so the same statement is never sent twice and one no longer found can be told apart.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, Any] = {"chunks": {}, "claims": {}}
        if path.exists():
            self.data = json.loads(path.read_text(encoding="utf-8"))

    @property
    def chunks(self) -> dict[str, Any]:
        return self.data["chunks"]

    @property
    def claims(self) -> dict[str, dict[str, str]]:
        return self.data["claims"]

    def save(self) -> None:
        _write(self.path, self.data)


class Store:
    def __init__(self, root: Path) -> None:
        self.root = root

    def doc(self, uri: str) -> DocState:
        return DocState(self.root / "docs" / f"{short(uri)}.json")

    def parsed(self, key: str) -> dict[str, Any] | None:
        path = self.root / "parsed" / f"{key}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def keep_parsed(self, key: str, data: dict[str, Any]) -> None:
        _write(self.root / "parsed" / f"{key}.json", data)

    def sources(self) -> dict[str, dict[str, str]]:
        """Every source read so far: URI -> `hash` (of the content read) and `path` (where)."""
        path = self.root / "sources.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def uri_of(self, content_hash: str) -> str | None:
        """The URI a file with this content was read as before, wherever it was."""
        for uri, known in self.sources().items():
            if known.get("hash") == content_hash:
                return uri
        return None

    def remember(self, uri: str, content_hash: str, path: str) -> None:
        sources = self.sources()
        sources[uri] = {"hash": content_hash, "path": path}
        _write(self.root / "sources.json", sources)

    def rejected_log(self, key: str) -> Path:
        return self.root / "rejected" / f"{key}.jsonl"
