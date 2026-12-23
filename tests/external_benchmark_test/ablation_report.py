"""Summarise a retrieval ablation checkpoint, including paired changes."""

import json
import sys
from pathlib import Path
from statistics import mean
from typing import Any

ARMS = ("fusion", "bge", "kev", "both")


def report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_arm = {arm: {row["id"]: row for row in rows if row["variant"] == arm} for arm in ARMS}
    ids = sorted(set.intersection(*(set(arm) for arm in by_arm.values())))
    if not ids:
        return {"cases": 0}
    totals = {}
    for arm, cases in by_arm.items():
        selected = [cases[key] for key in ids]
        gold = [row for row in selected if row["gold"]]
        denied = [row for row in selected if "unauthorized" in row["tags"]]
        totals[arm] = {
            "gold_items_delivered": sum(row["gold_hits"] for row in gold),
            "gold_items_expected": sum(len(row["gold"]) for row in gold),
            "items_delivered_in_gold_cases": sum(len(row["delivered"]) for row in gold),
            "all_gold_cases": sum(row["gold_hits"] == len(row["gold"]) for row in gold),
            "gold_cases": len(gold),
            "exact": sum(row["passed"] for row in selected),
            "unauthorized_cases": len(denied),
            "forbidden_delivered_cases": sum(bool(row["forbidden_hits"]) for row in denied),
            "reranked_cases": sum(bool(row["rerank_scored"]) for row in selected),
            "decision_scored_cases": sum(bool(row["decision_scored"]) for row in selected),
            "mean_recall_seconds": round(mean(row["seconds"] for row in selected), 3),
        }
    paired = {}
    for before, after in (("fusion", "bge"), ("fusion", "kev"), ("bge", "both"), ("kev", "both")):
        deltas = [by_arm[after][key]["gold_hits"] - by_arm[before][key]["gold_hits"] for key in ids]
        paired[f"{before} -> {after}"] = {
            "more_gold": sum(delta > 0 for delta in deltas),
            "less_gold": sum(delta < 0 for delta in deltas),
            "net_gold_items": sum(deltas),
        }
    return {"cases": len(ids), "arms": totals, "paired": paired}


if __name__ == "__main__":
    checkpoint = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    rows = checkpoint["rows"]
    groups = (
        "longmemeval",
        "memarena",
        "knowledge-update",
        "multi-session",
        "single-session-assistant",
        "single-session-preference",
        "single-session-user",
        "temporal-reasoning",
        "authorized",
        "unauthorized",
    )
    by_group = {tag: report([row for row in rows if tag in row["tags"]]) for tag in groups}
    print(
        json.dumps(
            {"status": checkpoint["status"], **report(rows), "by_group": by_group},
            indent=2,
        )
    )
