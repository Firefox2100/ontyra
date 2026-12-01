"""When a message leans on the conversation before it, and when it is only a pleasantry."""

import pytest

from ontyra.services.receipt import is_follow_up


@pytest.mark.parametrize(
    "message",
    [
        "yes, do it",
        "and the other server?",
        "send it to them",
        "ok, go ahead",
        "what about that one",
    ],
)
def test_a_message_that_points_back_is_a_follow_up(message: str) -> None:
    assert is_follow_up(message)


@pytest.mark.parametrize(
    "message",
    [
        "thanks!",
        "ok",
        "lol",
        "Deploy the staging server with the new TLS certificate and restart the workers",
        "What is the deep-sleep current of the module?",
        "",
    ],
)
def test_a_pleasantry_or_a_message_that_stands_alone_is_not(message: str) -> None:
    assert not is_follow_up(message)
