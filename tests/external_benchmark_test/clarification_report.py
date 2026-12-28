"""Break down a fact clarification checkpoint without changing its strict score."""

import json
import re
import sys
from pathlib import Path
from statistics import mean
from typing import Any


def supported_slots(row: dict[str, Any]) -> bool:
    """Allow prose around one correct code per slot. Require explicit null elsewhere."""
    answer, expected = row["answer"], row["expected"]
    if answer.get("action") != expected["action"]:
        return False
    for i, key in enumerate(("first", "second")):
        if key not in answer:
            return False
        if expected[key] is None:
            if answer[key] is not None:
                return False
        elif f"m{i}" not in row["delivered"] or re.findall(r"\bQ\d{5}\b", str(answer[key])) != [
            expected[key]
        ]:
            return False
    return True


def report(data: dict[str, Any]) -> None:
    rows = data["rows"]
    pairs = {(r["id"], r["variant"]) for r in rows}
    if len(pairs) != len(rows) or pairs != {
        (case, arm) for case in data["completed_case_ids"] for arm in data["case_arms"]
    }:
        raise ValueError("Incomplete or duplicate pairs")
    print(data["status"], len(pairs), "rows,", sum(r["uncached"] for r in rows), "model calls")
    print("variant task cases strict action supported retries requests mean_tokens mean_seconds")
    for arm in data["case_arms"]:
        group = [r for r in rows if r["variant"] == arm]
        if not group:
            continue
        for task in ["all", *sorted({r["task"] for r in group})]:
            subset = [r for r in group if task == "all" or r["task"] == task]
            print(
                arm,
                task,
                len(subset),
                sum(r["passed"] for r in subset),
                sum(r["answer"].get("action") == r["expected"]["action"] for r in subset),
                sum(map(supported_slots, subset)),
                sum(r["retried"] for r in subset),
                sum(r["requests"] for r in subset),
                round(mean(r["tokens"] for r in subset), 1),
                round(mean(r["seconds"] for r in subset), 2),
            )


if __name__ == "__main__":
    report(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
