"""Stable stratification for the external retrieval experiments."""

from collections import defaultdict
from collections.abc import Callable, Iterable
from random import Random


def partition[T](
    items: Iterable[T], *, key: Callable[[T], str], stratum: Callable[[T], str]
) -> tuple[list[T], list[T]]:
    groups: dict[str, list[T]] = defaultdict(list)
    for item in items:
        groups[stratum(item)].append(item)
    diagnostic, holdout = [], []
    for name, group in sorted(groups.items()):
        if len(group) <= 20:
            raise ValueError(f"{name} needs more than 20 cases to preserve a holdout")
        ordered = sorted(group, key=key)
        Random(f"ontyra-diagnostic-v1:{name}").shuffle(ordered)
        diagnostic.extend(ordered[:20])
        holdout.extend(ordered[20:])
    return diagnostic, holdout
