from ontyra.services.recall_fusion import _passes_cut  # pyright: ignore[reportPrivateUsage]


def test_reranker_may_extend_but_not_erase_the_deterministic_cut() -> None:
    # A reranker promoted a different candidate, putting this one below the final-score margin.
    assert _passes_cut(standing=0.74, best=0.94, margin=0.1, final=0.74, protected=True)
    # A candidate that passed neither score remains out.
    assert not _passes_cut(standing=0.74, best=0.94, margin=0.1, final=0.74, protected=False)
    # Protection never revives a zero/invalid final score.
    assert not _passes_cut(standing=0.0, best=0.94, margin=0.1, final=0.0, protected=True)
