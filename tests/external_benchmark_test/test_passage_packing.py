import pytest

from external_benchmark_test.passage_packing import pack_passages
from external_benchmark_test.session_diversity import session_first
from ontyra.models import RecordId
from ontyra.models.recall import RecallItem


def test_packing_replay_respects_budget_session_cap_and_score_floor() -> None:
    ranked = [
        RecallItem(
            memory=RecordId("memory", f"p{i}"),
            revision=RecordId("event_rev", f"p{i}"),
            kind="event",
            text=f"Passage {i}",
            score=score,
            relevance=score,
        )
        for i, score in enumerate((1.0, 0.95, 0.9, 0.5))
    ]
    parents = {str(item.memory): "one" if i < 3 else "two" for i, item in enumerate(ranked)}
    prefix = pack_passages(ranked, parents, budget=1200, policy="prefix")
    capped = pack_passages(ranked, parents, budget=1200, policy="cap-two")
    filtered = pack_passages(ranked, parents, budget=1200, policy="cap-two-floor")
    assert prefix.items() == ranked
    assert session_first(ranked, parents) == [ranked[0], ranked[3], ranked[1], ranked[2]]
    assert capped.items() == [ranked[0], ranked[1], ranked[3]]
    assert filtered.items() == ranked[:2]
    tight = pack_passages(ranked, parents, budget=filtered.tokens, policy="prefix")
    assert tight.items() == ranked[:2]
    assert tight.tokens == filtered.tokens


@pytest.mark.parametrize("oversized_at", [0, 1, 2])
def test_skip_oversized_keeps_relative_order_of_fitting_items(oversized_at: int) -> None:
    ranked = [
        RecallItem(
            memory=RecordId("memory", f"m{i}"),
            revision=RecordId("event_rev", f"e{i}"),
            kind="event",
            text="Long background. " * 300 if i == oversized_at else f"Short evidence {i}",
            score=1 - i / 10,
            relevance=1,
        )
        for i in range(3)
    ]
    parents = {str(item.memory): "session" for item in ranked}
    packed = pack_passages(ranked, parents, budget=100, policy="skip-oversized")
    assert packed.items() == [item for i, item in enumerate(ranked) if i != oversized_at]
    assert packed.tokens <= 100
