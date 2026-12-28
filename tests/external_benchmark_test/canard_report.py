"""Separate routing, clarification, and exact record retrieval on CANARD."""

import json
import sys
from collections import Counter
from pathlib import Path
from statistics import mean
from typing import Any


def report(data: dict[str, Any]) -> None:
    rows = data["rows"]
    arms = data["case_arms"]
    cases = data["completed_case_ids"]
    pairs = {(r["id"], r["variant"]): r for r in rows}
    if len(pairs) != len(rows) or set(pairs) != {(i, a) for i in cases for a in arms}:
        raise ValueError("Incomplete or duplicate pairs")
    if data["area"] == "canard-dialogues":
        print(data["status"], len(cases), "turns", len({r["dialogue"] for r in rows}), "dialogues")
        print("arm group turns correct missed_subject wrong_subject previous_target invalid")
        for arm in arms:
            group = [r for r in rows if r["variant"] == arm]
            for tag in ["all", "start", "stay", "switch", "return", "open", "restart"]:
                subset = [r for r in group if tag == "all" or tag in r["tags"]]
                wrong = [r for r in subset if not r["passed"]]
                print(
                    arm,
                    tag,
                    len(subset),
                    len(subset) - len(wrong),
                    sum(r["prediction"] is None for r in wrong),
                    sum(r["prediction"] not in (None, "invalid") for r in wrong),
                    sum(r["stale"] for r in wrong),
                    sum(r["prediction"] == "invalid" for r in wrong),
                )
            print(
                "wrong routes",
                [
                    r["id"]
                    for r in group
                    if not r["passed"] and r["prediction"] not in (None, "invalid")
                ],
            )
        for left, right in [("isolated", "tracked"), ("last", "full"), ("last", "roles")]:
            if left not in arms or right not in arms:
                continue
            for label, expected in [("gains", True), ("losses", False)]:
                print(
                    right,
                    "vs",
                    left,
                    label,
                    [
                        i
                        for i in sorted(cases, key=int)
                        if pairs[i, right]["passed"] == expected
                        and pairs[i, left]["passed"] != expected
                    ],
                )
        return
    if data["area"] == "canard-replay":
        print(data["status"], len(rows), "replayed", sum(r["passed"] for r in rows), "correct")
        print("estimated previous output", Counter(r["estimated_previous_output"] for r in rows))
        print("replay outcomes", Counter(r["status"] for r in rows))
        return
    print(
        data["status"],
        len(cases),
        "cases",
        len(rows),
        "rows",
        sum(r["calls"] for r in rows),
        "chat calls",
    )
    if not rows:
        return
    print(
        "arm pass person event pair correct_lookup correct_clarify wrong_record guessed no_match invalid tokens seconds"
    )
    for arm in arms:
        group = [pairs[i, arm] for i in cases]
        parts = Counter(r["group"] for r in group if r["passed"])

        def cost(key, arm=arm, group=group):
            return round(
                mean(
                    r[key]
                    + (
                        pairs[r["id"], arm.removesuffix("_checked")][key]
                        if arm.endswith("_checked")
                        else 0
                    )
                    for r in group
                ),
                2,
            )

        print(
            arm,
            sum(parts.values()),
            *(parts[g] for g in ("person", "event", "pair")),
            sum(r["passed"] and not r["needs_clarification"] for r in group),
            sum(r["passed"] and r["needs_clarification"] for r in group),
            sum(bool(r["delivered"]) and r["delivered"] != r["target"] for r in group),
            sum(r["needs_clarification"] and r["status"] == "lookup" for r in group),
            sum(r["status"] == "lookup" and not r["delivered"] for r in group),
            sum(r["status"] == "invalid" for r in group),
            cost("tokens"),
            cost("seconds"),
        )
        if arm.endswith("_checked"):
            before = [pairs[i, arm.removesuffix("_checked")]["passed"] for i in cases]
            print(
                "gains/losses",
                sum(not p and r["passed"] for p, r in zip(before, group, strict=True)),
                sum(p and not r["passed"] for p, r in zip(before, group, strict=True)),
            )
        answerable = [r for r in group if not r["needs_clarification"]]
        if answerable:
            print(
                "answerable",
                len(answerable),
                "need clarification",
                len(group) - len(answerable),
                "misses by stage",
                dict(
                    Counter(
                        r["status"]
                        if r["status"] != "lookup"
                        else "subject"
                        if not r["subject_correct"]
                        else "field"
                        if not r["field_correct"]
                        else "retrieval"
                        for r in answerable
                        if not r["passed"]
                    )
                ),
            )
        if arm in ("last", "full", "rewrite", "turns"):
            print(
                "misses", [(r["id"], r["status"], r["proposed"]) for r in group if not r["passed"]]
            )


if __name__ == "__main__":
    report(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
