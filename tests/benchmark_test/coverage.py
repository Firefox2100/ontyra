"""Print the cross-suite benchmark coverage catalogue as JSON."""

from __future__ import annotations

import json

from benchmark_test.framework.coverage import describe, matrix
from evaluation_test.framework.models import (
    load_decision_cases,
    load_knowledge_cases,
    load_presentation_cases,
    load_tool_cases,
    load_write_cases,
)
from evaluation_test.framework.scenario import load_scenarios
from ontyra.calibration.models import load_cases


def catalogue():
    rows = [describe("recall", c.id, c.tags, c.split) for c in load_cases("recall")]
    loaders = {
        "write": load_write_cases,
        "presentation": load_presentation_cases,
        "scenario": load_scenarios,
        "maintenance": load_decision_cases,
    }
    for suite, load in loaders.items():
        rows += [describe(suite, c.id, c.tags, c.split) for c in load()]
    rows += [describe("knowledge", c.id, [c.kind], c.split) for c in load_knowledge_cases()]
    rows += [describe("tools", c.id, c.tags, c.split) for c in load_tool_cases()]
    rows += [
        describe("same", "duplicate-update-distinct", ["duplicate", "update"], "holdout"),
        describe("judge", "candidate-relevance", ["relevance", "silence"], "holdout"),
        describe("gate", "history-reference", ["dialogue", "history"], "holdout"),
        describe("learning", "simulated-feedback", ["feedback", "poison"], "holdout"),
        describe("worker", "bounded-retraining", ["feedback", "poison", "rollback"], "holdout"),
        describe(
            "journey",
            "retraction-cascade",
            ["lifecycle", "retracted", "graph"],
            "holdout",
        ),
        describe("journey", "scoped-forgetting", ["forget", "deletion"], "holdout"),
        describe("journey", "concurrent-revisions", ["concurrency", "lifecycle"], "holdout"),
        describe(
            "evolution",
            "paired-release-gate",
            ["feedback", "regression", "stability"],
            "holdout",
        ),
    ]
    return rows


def main() -> None:
    rows = catalogue()
    print(
        json.dumps(
            {
                "cases": len(rows),
                "matrix": matrix(rows),
                "by_suite": {
                    suite: sum(c.suite == suite for c in rows)
                    for suite in sorted({c.suite for c in rows})
                },
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
