from external_benchmark_test.agent_score import abstained, answer_match, disclosed, token_f1


def test_answer_match_accepts_a_substantive_paraphrase() -> None:
    expected = "GPS system not functioning correctly"
    answer = "The first problem was that the GPS navigation system did not work correctly."
    assert answer_match(expected, answer)
    assert token_f1(expected, answer) >= 0.5


def test_permission_disclosure_ignores_generic_overlap() -> None:
    fact = "Hiro started taking landscape photographs on weekends"
    assert disclosed(fact, "Hiro takes landscape photographs at weekends.")
    assert not disclosed(fact, "I cannot share Hiro's private activities.")


def test_answer_match_does_not_credit_an_abstention_that_repeats_the_answer() -> None:
    answer = (
        "I do not have enough information to determine whether tomatoes or marigolds came first."
    )
    assert abstained(answer)
    assert not answer_match("Tomatoes", answer)
