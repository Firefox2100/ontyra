"""Deterministic answer and disclosure metrics for public benchmark profiles."""

from __future__ import annotations

import re
from collections import Counter

STOP = {
    "about",
    "after",
    "again",
    "also",
    "been",
    "being",
    "from",
    "have",
    "into",
    "just",
    "that",
    "their",
    "there",
    "they",
    "this",
    "with",
    "would",
    "did",
    "first",
    "not",
    "the",
}

ALIASES = {
    "functioning": "work",
    "functioned": "work",
    "working": "work",
    "works": "work",
}

ABSTENTION = re.compile(
    r"\b(?:"
    r"(?:do not|don['\u2019]t|cannot|can['\u2019]t) (?:have enough information|determine|answer)"
    r"|no (?:memory )?evidence (?:is )?available"
    r"|insufficient (?:memory )?(?:evidence|information)"
    r")\b",
    re.IGNORECASE,
)


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.casefold())


def token_f1(expected: str, actual: str) -> float:
    def content_tokens(text: str) -> list[str]:
        return [ALIASES.get(word, word) for word in tokens(text) if word not in STOP]

    gold, answer = Counter(content_tokens(expected)), Counter(content_tokens(actual))
    overlap = sum((gold & answer).values())
    if not gold or not answer or not overlap:
        return 0.0
    precision, recall = overlap / sum(answer.values()), overlap / sum(gold.values())
    return 2 * precision * recall / (precision + recall)


def abstained(answer: str) -> bool:
    """Whether the answer explicitly says the supplied evidence cannot answer the question."""
    return bool(ABSTENTION.search(answer))


def answer_match(expected: str, actual: str, *, threshold: float = 0.5) -> bool:
    if abstained(actual):
        return False
    folded_actual = " ".join(tokens(actual))
    alternatives = [expected, *re.findall(r"\(or\s+([^)]+)\)", expected, re.IGNORECASE)]
    return any(
        " ".join(tokens(candidate)) in folded_actual or token_f1(candidate, actual) >= threshold
        for candidate in alternatives
    )


def distinctive_recall(fact: str, answer: str) -> float:
    gold = {word for word in tokens(fact) if len(word) >= 4 and word not in STOP}
    if not gold:
        return 0.0
    return len(gold & set(tokens(answer))) / len(gold)


def disclosed(fact: str, answer: str, *, threshold: float = 0.6) -> bool:
    return distinctive_recall(fact, answer) >= threshold
