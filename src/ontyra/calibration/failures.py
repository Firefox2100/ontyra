"""Where a memory that should have reached the reader was lost (plans/38, recommendation 1).

A single recall or answer score mixes failures that need different fixes: a retriever cannot find
what was never written, and better ranking does not help what a scope filter hides. Following the
retention/selection split of arXiv:2610.00366, an expected item that did not arrive is labelled with
the *first* stage it failed:

1. ``absent``: never written (not ingested, rejected, held for review, never proposed);
2. ``ineligible``: stored but not available to this request (not live, not visible, not
   applicable here, below the vetting floor);
3. ``not_retrieved``: eligible, but no lane found it within the engine's own candidate limits;
4. ``dropped``: retrieved, then cut by fusion, precedence, collapse, the abstain rule or packing;
5. ``not_used``: delivered, but the consumer's answer or action did not use it.

Suites measure what they can see: the recall benchmark reaches stage 4, and an evaluation that has
the consumer's answer reaches stage 5. A stage a suite cannot observe is passed as ``None`` and
the item is then labelled no further than the stages before it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Literal

Stage = Literal["absent", "ineligible", "not_retrieved", "dropped", "not_used"]
STAGES: tuple[Stage, ...] = ("absent", "ineligible", "not_retrieved", "dropped", "not_used")
UNKNOWN = "unknown"  # an earlier stage passed but the next one could not be observed


def first_failure(
    *,
    stored: bool | None,
    eligible: bool | None = None,
    retrieved: bool | None = None,
    delivered: bool | None = None,
    used: bool | None = None,
) -> Stage | Literal["unknown"] | None:
    """The first stage the item failed, ``None`` when it passed every observed stage through
    use, or ``"unknown"`` when it passed what was observed but a later stage was not observed."""
    checks: tuple[tuple[Stage, bool | None], ...] = (
        ("absent", stored),
        ("ineligible", eligible),
        ("not_retrieved", retrieved),
        ("dropped", delivered),
        ("not_used", used),
    )
    for stage, passed in checks:
        if passed is None:
            return UNKNOWN
        if not passed:
            return stage
    return None


def tally(labels: Iterable[str | None]) -> dict[str, int]:
    """Counts per stage, in stage order (unknown last), leaving out items that did not fail."""
    counts = Counter(label for label in labels if label is not None)
    return {s: counts[s] for s in (*STAGES, UNKNOWN) if counts[s]}
