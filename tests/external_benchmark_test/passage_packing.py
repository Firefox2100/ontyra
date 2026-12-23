"""Replay permission passage packing from one ranked, owner-scoped candidate list."""

from collections import Counter
from collections.abc import Mapping, Sequence

from ontyra.models.recall import RecallItem, RecallPack
from ontyra.services.recall_pack import estimate_tokens, render_pack

POLICIES = ("prefix", "cap-two", "cap-two-floor", "skip-oversized")


def pack_passages(
    ranked: Sequence[RecallItem],
    parents: Mapping[str, str],
    *,
    budget: int,
    policy: str,
) -> RecallPack:
    if policy not in POLICIES:
        raise ValueError(f"Unknown passage packing policy: {policy}")
    pack = RecallPack(path="recall")
    counts: Counter[str] = Counter()
    floor = max((item.score for item in ranked), default=0) * 0.85
    for item in ranked:
        session = parents[str(item.memory)]
        if policy in {"cap-two", "cap-two-floor"} and counts[session] >= 2:
            continue
        if policy == "cap-two-floor" and item.score < floor:
            continue
        pack.knowledge.append(item)
        rendered = render_pack(pack, "rich")
        cost = estimate_tokens(rendered)
        if cost > budget:
            pack.knowledge.pop()
            if policy == "skip-oversized":
                continue
            break
        counts[session] += 1
        pack.rendered = rendered
        pack.tokens = cost
    pack.silent = not pack.knowledge
    return pack
