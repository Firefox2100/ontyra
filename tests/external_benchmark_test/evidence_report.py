"""Report answer quality conditional on annotated evidence delivery."""

import json
import sys
from pathlib import Path
from typing import Any


def evidence_report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    report: dict[str, Any] = {}
    for row in rows:
        gold = set(row["gold"])
        hits = gold.intersection(row["delivered"])
        if not gold:
            coverage = "unlabelled"
        elif hits == gold:
            coverage = "complete"
        elif hits:
            coverage = "partial"
        else:
            coverage = "absent"
        arm = report.setdefault(row["variant"], {})
        cell = arm.setdefault(
            coverage, {"cases": 0, "lexical_correct": 0, "judge_correct": 0, "judged": 0}
        )
        cell["cases"] += 1
        cell["lexical_correct"] += bool(row["passed"])
        grade = row.get("judge_passed")
        cell["judge_correct"] += grade is True
        cell["judged"] += isinstance(grade, bool)
    return report


if __name__ == "__main__":
    result = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    print(json.dumps(evidence_report(result["rows"]), indent=2))
