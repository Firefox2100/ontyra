"""Deterministic helpers for telling a restatement from an update (no model, no I/O).

A pair of near-identical memories is usually one of two things: the same statement worded
twice (a duplicate), or the same statement with a changed value (PostgreSQL 14 -> 16, a 300 EUR
limit -> 500 EUR). Cosine similarity cannot tell them apart; the values can.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence

from ontyra.models import RecordId

_NUMBER_WORDS = {
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
    "twelve": "12",
    "fifteen": "15",
    "twenty": "20",
    "thirty": "30",
    "sixty": "60",
}
_MONTH_NAMES = (
    "january february march april may june july august september october november december"
)
_MONTHS = {name: i for i, name in enumerate(_MONTH_NAMES.split(), 1)}
_TOKEN = re.compile(r"[a-z0-9][a-z0-9.\-]*")


def values(text: str) -> set[str]:
    """The numbers, versions, dates and identifiers with digits in a text, normalised
    (`450k` = `450,000`, `3rd` = `3`, `three` = `3`, `March` = `m3`)."""
    t = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text.casefold())  # 450,000 is one number; 1,2 is two
    out: set[str] = set()
    for raw in _TOKEN.findall(t):
        parts = raw.split("-") if "-" in raw and not any(char.isdigit() for char in raw) else [raw]
        for part in parts:
            word = part.strip(".-")
            if word.endswith("k") and word[:-1].isdigit():
                word = str(int(word[:-1]) * 1000)
            elif len(word) > 2 and word[-2:] in {"st", "nd", "rd", "th"} and word[:-2].isdigit():
                word = word[:-2]
            if word in _NUMBER_WORDS:
                out.add(_NUMBER_WORDS[word])
            elif word in _MONTHS:
                out.add(f"m{_MONTHS[word]}")
            elif any(char.isdigit() for char in word):
                out.add(word)
    return out


def claim_values(text: str, about: Sequence[object]) -> set[str]:
    """The values a statement claims, without its subject's own name. A product called `Q3` or
    `ESP32-S3-WROOM-1` carries digits that `values` would count, so the same claim about a chip
    and about its module would never agree. A name is the words of the concepts the memory is
    `about`; a bare number is never part of one."""
    words = {w for concept in about for w in str(concept).partition(":")[2].split("_") if w}

    def keep(match: re.Match[str]) -> str:
        token = match.group(0)
        if not any(char.isalpha() for char in token):
            return token
        pieces = [p for p in token.split("-") if p]
        return " " if pieces and all(p in words for p in pieces) else token

    return values(_TOKEN.sub(keep, text.casefold()))


def conflicting_values(a: str, b: str) -> bool:
    """Each text carries a value the other lacks. A paraphrase that merely adds or spells out a
    number (one side only) is not a conflict."""
    x, y = values(a), values(b)
    return bool(x - y) and bool(y - x)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{3,}", re.sub(r"\d[\w.\-]*", "", text.lower())))


def is_update(a: str, b: str, floor: float = 0.5) -> bool:
    """The same wording with a changed value: the values conflict and the other words (without
    the values) overlap by at least `floor` (Jaccard). Two different facts that merely contain
    different numbers fail the overlap and are not updates."""
    if not conflicting_values(a, b):
        return False
    x, y = _words(a), _words(b)
    return bool(x | y) and len(x & y) / len(x | y) >= floor


def anchors_compatible(a: Sequence[str], b: Sequence[str]) -> bool:
    """Do two memories apply in a common place? Unanchored applies everywhere; otherwise some
    anchor of one must contain (or equal) some anchor of the other, by path."""
    if not a or not b:
        return True

    def within(x: str, y: str) -> bool:
        x, y = x.rstrip("/"), y.rstrip("/")
        return x == y or x.startswith(y + "/") or y.startswith(x + "/")

    return any(within(x, y) for x in a for y in b)


def same_subject(a: Sequence[object], b: Sequence[object]) -> bool:
    """Are two memories about the same thing? Memories that name no concept are not told apart;
    otherwise they must share one. A module and the chip it carries, or two boards of one family,
    state the same kind of fact with different values, and neither replaces the other."""
    if not a or not b:
        return True
    return bool({str(x) for x in a} & {str(y) for y in b})


def one_document(a: Sequence[str], b: Sequence[str]) -> bool:
    """Do both cite exactly the same sources? Two entries read out of one document at once are
    its rows or its sections, not an older and a newer statement of one claim."""
    return bool(a) and set(a) == set(b)


_WORD = re.compile(r"[a-z0-9][a-z0-9_.\-]+")


def lexical_pairs(
    texts: Sequence[tuple[RecordId, str]], *, neighbours: int, floor: float, common: float
) -> list[tuple[RecordId, RecordId, float]]:
    """Pairs that talk about the same thing by their words: an IDF-weighted overlap (Jaccard over
    the words, each weighted by how rare it is in this store), found through the rare words only.

    A word in more than `common` of the memories (never fewer than three) points at nothing and
    is not followed, so a datasheet's own name or "the" cannot pair everything with everything;
    the weights still count it. Each memory keeps its `neighbours` best partners at or above
    `floor`. The result says nothing about meaning: use it next to the embedding index."""
    n = len(texts)
    words = [set(_WORD.findall(text.lower())) for _, text in texts]
    frequency = Counter(w for ws in words for w in ws)
    weight = {w: math.log((n + 1) / (c + 1)) + 1.0 for w, c in frequency.items()}
    cap = max(3.0, common * n)
    postings: dict[str, list[int]] = {}
    for i, ws in enumerate(words):
        for w in ws:
            if frequency[w] <= cap:
                postings.setdefault(w, []).append(i)
    found: dict[tuple[int, int], float] = {}
    for i, ws in enumerate(words):
        shared: set[int] = set()
        for w in ws:
            shared.update(postings.get(w, ()))
        shared.discard(i)
        scored: list[tuple[float, int]] = []
        for j in shared:
            other = words[j]
            union = sum(weight[w] for w in ws | other)
            overlap = sum(weight[w] for w in ws & other) / union if union else 0.0
            if overlap >= floor:
                scored.append((overlap, j))
        scored.sort(reverse=True)
        for overlap, j in scored[:neighbours]:
            found[(min(i, j), max(i, j))] = overlap
    return [(texts[i][0], texts[j][0], v) for (i, j), v in found.items()]
