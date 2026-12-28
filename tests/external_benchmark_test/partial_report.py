"""Check pairing, coverage, unsupported deliveries and selection failure modes."""

import json
import sys
from collections import Counter
from pathlib import Path
from statistics import mean
from typing import Any


def report(data: dict[str, Any]) -> None:
    rows = data["rows"]
    pairs = {(r["id"], r["variant"]) for r in rows}
    if len(pairs) != len(rows) or pairs != {
        (case, arm) for case in data["completed_case_ids"] for arm in data["case_arms"]
    }:
        raise ValueError("Incomplete or duplicate pairs")
    print(data["status"], len(rows), "rows")
    print("split arm cases passed unsupported mean_tokens")
    for split in ("all", "fresh"):
        for arm in data["case_arms"]:
            group = [r for r in rows if r["variant"] == arm and (split == "all" or r.get("fresh"))]
            if not group:
                continue
            print(
                split,
                arm,
                len(group),
                sum(r["passed"] for r in group),
                sum(not set(r["delivered"]) <= set(r["expected"]) for r in group),
                round(mean(r["tokens"] for r in group), 1),
            )
            print("passes", dict(Counter(r["task"] for r in group if r["passed"])))
            if arm == "confirm":
                print(Counter((r["selection"], r.get("confirmation")) for r in group))
                print("failed", [r["id"] for r in group if not r["passed"]])


if __name__ == "__main__":
    for path in sys.argv[1:]:
        report(json.loads(Path(path).read_text(encoding="utf-8")))
