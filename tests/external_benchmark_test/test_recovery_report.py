"""Offline tests for clarification scoring."""

import pytest

from external_benchmark_test.recovery_report import summary
from external_benchmark_test.subject_selection import choice


def test_invalid_selection_cannot_count_as_abstention():
    assert choice('{"clarify":true}', ["Ada"]) is None
    for answer in ['{"clarify":1}', '{"subject":"Other"}', '{"subject":"Ada","clarify":true}', ""]:
        assert choice(answer, ["Ada"]) == "invalid"


def test_recovery_cost_and_unsupported_guess():
    rows = [
        dict(
            id="case",
            variant=arm,
            delivered=["record"],
            target=["record"],
            prediction="Ada",
            passed=asked,
            asked=asked,
            unnecessary=False,
            unsupported=not asked,
            calls=1 + int(asked),
            tokens=None,
            lookup_seconds=0.1,
            model_seconds=1 + int(asked),
        )
        for arm, asked in [("direct", False), ("always", True)]
    ]
    data = dict(
        area="clarification-recovery",
        case_ids=["case"],
        completed_case_ids=["case"],
        case_arms=["direct", "always"],
        status="complete",
        rows=rows,
    )
    direct, always = summary(data)
    assert direct["lucky"] == 1 and direct["supported_records"] == 0
    assert always["supported_records"] == 1 and always["median_seconds"] == 2.1
    assert always["tokens"] is None
    rows.pop()
    with pytest.raises(ValueError, match="Incomplete"):
        list(summary(data))
