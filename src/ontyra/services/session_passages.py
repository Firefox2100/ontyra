"""Build searchable session passages with citations to the original conversation."""

from collections.abc import Iterator
from urllib.parse import quote

from ontyra.models.sources import SourceRef


def passages(text: str, words: int = 180) -> Iterator[tuple[int, str]]:
    if words < 1:
        raise ValueError("Passage size must be positive")
    tokens = text.split()
    for offset in range(0, len(tokens), words):
        yield offset + 1, " ".join(tokens[offset : offset + words])


def session_source(session: str, first_word: int | None = None) -> SourceRef:
    return SourceRef(
        uri=f"session:{quote(session, safe='')}",
        medium="data",
        locator=f"Word {first_word}" if first_word is not None else None,
    )
