import pytest

from ontyra.models.hosts import is_loopback_host


@pytest.mark.parametrize(
    "header", ["localhost", "LocalHost:8787", "127.0.0.1", "127.1.2.3:80", "[::1]:8787"]
)
def test_loopback_names_are_this_machine(header: str) -> None:
    assert is_loopback_host(header)


@pytest.mark.parametrize(
    "header",
    [
        "",
        "evil.example",
        "127.evil.example",
        "127.0.0.1.evil.example",
        "localhost.evil.example",
        "evil.example@localhost",
        "localhost:port",
        "[::1",
        "192.168.1.2",
    ],
)
def test_other_names_are_not(header: str) -> None:
    assert not is_loopback_host(header)


def test_listed_names_are_served_too() -> None:
    assert is_loopback_host("Ontyra.lan:8787", ["ontyra.lan"])
