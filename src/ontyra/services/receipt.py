"""Receipts: when a recall's outcome should change what the agent does next.

A recall that delivers memory needs no commentary. Two outcomes do: a message that only makes sense
with the conversation before it ("yes, do it") when nothing that came back rests on its own words,
and a question that reference material (a datasheet, a paper) probably answers. Both are decided
from the literal message and cheap lookups, with no model: the agent has the conversation, so the
receipt sends it to the tool that uses it (`recall` with a standalone query, `consult`) instead of
the daemon guessing a query from older turns (measured: that loses, plans/18).
"""

from __future__ import annotations

import re

from ontyra.models.recall import Receipt
from ontyra.services.text import content_tokens

THIN_WORDS = 6  # fewer content words than this and a back reference: the message leans on context
BACK_REFERENCE = re.compile(
    r"\b(it|its|that|this|those|these|there|them|they|he|she|him|her|one|ones|same|again|"
    r"yes|yeah|ok|okay|sure|ahead|instead)\b|^(and|but|so|then|also)\b",
    re.IGNORECASE,
)
PLEASANTRY = re.compile(
    r"^\W*(thanks?|thank you|thx|ty|great|nice|cool|perfect|awesome|lol|haha|bye|"
    r"good (night|morning)|got it|ok(ay)?|sounds good|no worries)\W*$",
    re.IGNORECASE,
)
REFERENCE_COVERAGE = 0.6  # share of the question's content words a reference entry must contain
REFERENCE_MIN_WORDS = 2


def is_follow_up(message: str) -> bool:
    """A message that cannot be read alone: short and pointing back, and not a pleasantry."""
    text = message.strip()
    if not text or PLEASANTRY.match(text):
        return False
    return len(content_tokens(text)) < THIN_WORDS and bool(BACK_REFERENCE.search(text))


def follow_up_receipt() -> Receipt:
    return Receipt(
        reason="follow_up",
        next="standalone_recall",
        note=(
            "Ontyra: nothing matched this message's own words and it seems to refer back. If "
            "memory may matter here, call `recall` with a standalone `query` naming the subject."
        ),
    )


def reference_receipt(topic_hint: str | None = None) -> Receipt:
    where = f" (topic: {topic_hint})" if topic_hint else ""
    return Receipt(
        reason="reference_available",
        next="consult",
        note=(
            "Ontyra: reference material (a datasheet, paper or notes) seems to cover this and "
            f"recall never delivers it. Call `consult` with a specific `query`{where}."
        ),
    )
