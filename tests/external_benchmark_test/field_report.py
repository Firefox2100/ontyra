"""Summarise exact output and retained values by task for a field benchmark."""

import json
import sys
from pathlib import Path
from statistics import mean
from typing import Any


def retained(row: dict[str, Any]) -> bool:
    """Allow surrounding prose, but require the right value in each supported field."""
    expected = row["expected"]
    answer = row["answer"]
    return (
        row["action"] == row["expected_action"]
        and expected.keys() == answer.keys()
        and expected.items() <= row["supported"].items()
        and all(
            isinstance(answer[k], str)
            and v in answer[k]
            and all(other not in answer[k] for other in expected.values() if other != v)
            for k, v in expected.items()
        )
    )


def report(data: dict[str, Any]) -> None:
    rows = data["rows"]
    pairs = {(r["id"], r["variant"]) for r in rows}
    if len(pairs) != len(rows) or pairs != {
        (case, arm) for case in data["completed_case_ids"] for arm in data["case_arms"]
    }:
        raise ValueError("Incomplete or duplicate pairs")
    print(data["status"], len(rows), "rows", sum(r["uncached"] for r in rows), "calls")
    print("arm task cases exact retained tokens seconds")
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
                sum(map(retained, subset)),
                round(mean(r["tokens"] for r in subset), 1),
                round(mean(r["seconds"] for r in subset), 2),
            )


if __name__ == "__main__":
    for path in sys.argv[1:]:
        report(json.loads(Path(path).read_text(encoding="utf-8")))
