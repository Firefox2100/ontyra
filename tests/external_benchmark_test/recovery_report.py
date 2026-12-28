"""Summarise paired clarification outcomes and estimated policy costs."""

import json
import sys
from pathlib import Path
from statistics import median


def summary(data):
    if data["area"] != "clarification-recovery":
        raise ValueError("Expected a recovery checkpoint")
    ids = data["completed_case_ids"]
    arms = data["case_arms"]
    pairs = {(r["id"], r["variant"]): r for r in data["rows"]}
    if len(pairs) != len(data["rows"]) or set(pairs) != {(i, a) for i in ids for a in arms}:
        raise ValueError("Incomplete or duplicate policy pairs")
    if data["status"] == "complete" and set(ids) != set(data["case_ids"]):
        raise ValueError("Missing completed cases")
    for arm in arms:
        rows = [pairs[i, arm] for i in ids]
        if not rows:
            continue
        yield dict(
            policy=arm,
            passed=sum(r["passed"] for r in rows),
            supported_records=sum(r["passed"] and bool(r["delivered"]) for r in rows),
            safe_unresolved=sum(r["passed"] and not r["target"] for r in rows),
            wrong=sum(bool(r["delivered"]) and r["target"] != r["delivered"] for r in rows),
            lucky=sum(r["unsupported"] and r["delivered"] == r["target"] for r in rows),
            invalid=sum(r["prediction"] == "invalid" for r in rows),
            questions=sum(r["asked"] for r in rows),
            unnecessary=sum(r["unnecessary"] for r in rows),
            calls=sum(r["calls"] for r in rows),
            tokens=sum(r["tokens"] for r in rows)
            if all(r["tokens"] is not None for r in rows)
            else None,
            median_seconds=round(median(r["model_seconds"] + r["lookup_seconds"] for r in rows), 3),
            failures=[r["id"] for r in rows if not r["passed"]],
        )


if __name__ == "__main__":
    data = json.loads(Path(sys.argv[1]).read_text())
    print(data["status"], data["completed_cases"], "cases")
    for row in summary(data):
        print(json.dumps(row))
