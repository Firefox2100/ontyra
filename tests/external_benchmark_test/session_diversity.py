"""Benchmark-only ordering that gives each session one slot before repeating it."""

from collections.abc import Mapping, Sequence

from ontyra.models.recall import RecallItem


def session_first(ranked: Sequence[RecallItem], sessions: Mapping[str, str]) -> list[RecallItem]:
    first, repeated = [], []
    seen: set[str] = set()
    for item in ranked:
        session = sessions[str(item.memory)]
        (repeated if session in seen else first).append(item)
        seen.add(session)
    return first + repeated
