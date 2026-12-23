"""Packing-only alternatives for the combined-recall grant holdout."""

from collections.abc import Sequence
from math import sqrt
from typing import Literal

from ontyra.models.recall import RecallItem
from ontyra.services.recall_pack import (
    OVERHEAD_PER_SECTION,
    estimate_tokens,
    render_item,
    section_of,
)

POLICIES = ("merge", "reserve", "rank-cost")


def order_context(
    ranked: Sequence[RecallItem],
    policy: str,
    budget: int,
    profile: Literal["compact", "rich"],
    *,
    event_dates: bool,
) -> Sequence[RecallItem]:
    """Reorder only context positions so directive and knowledge policies stay fixed."""
    if policy == "merge" or not any("shared" in item.flags for item in ranked):
        return ranked
    positions = [index for index, item in enumerate(ranked) if section_of(item) == "context"]
    context = [ranked[index] for index in positions]
    costs = {
        item.revision: estimate_tokens(render_item(item, profile, event_dates=event_dates))
        for item in context
    }
    if policy == "reserve":
        remaining = max(0, budget // 3 - OVERHEAD_PER_SECTION)
        reserved = []
        for item in context:
            cost = costs[item.revision]
            if "shared" in item.flags and cost <= remaining:
                reserved.append(item)
                remaining -= cost
        reserved_ids = {item.revision for item in reserved}
        context = [*reserved, *(item for item in context if item.revision not in reserved_ids)]
    elif policy == "rank-cost":
        context.sort(key=lambda item: -(item.relevance / sqrt(costs[item.revision])))
    else:
        raise ValueError(f"Unknown grant packing policy: {policy}")
    ordered = list(ranked)
    for index, item in zip(positions, context, strict=True):
        ordered[index] = item
    return ordered
