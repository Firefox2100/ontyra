"""The benchmark portfolio has an explicit evidence-to-action coverage contract."""

from benchmark_test.coverage import catalogue
from benchmark_test.framework.coverage import Authority, Failure, Stage, matrix


def test_every_stage_has_synthetic_cases() -> None:
    coverage = matrix(catalogue())
    assert all(coverage[stage]["synthetic"] for stage in Stage), coverage


def test_high_risk_boundaries_have_holdout_cases() -> None:
    holdout = [c for c in catalogue() if c.split == "holdout"]
    assert {Stage.OBSERVE, Stage.RETAIN, Stage.RETRIEVE, Stage.DELIVER, Stage.USE, Stage.ACT} <= {
        stage for case in holdout for stage in case.stages
    }
    assert {Failure.INELIGIBLE, Failure.NOT_RETRIEVED, Failure.NOT_USED, Failure.MISUSED} <= {
        failure for case in holdout for failure in case.failures
    }


def test_authority_is_not_reduced_to_facts_and_rules() -> None:
    authorities = {authority for case in catalogue() for authority in case.authorities}
    assert {
        Authority.OBSERVATION,
        Authority.INFERENCE,
        Authority.PREFERENCE,
        Authority.DIRECTIVE,
    } <= authorities
