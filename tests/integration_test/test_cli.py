"""The `ontyra` entry point against an embedded file database (sync tests: the CLI runs its
own event loop)."""

from pathlib import Path

import pytest

from ontyra.cli import main


@pytest.fixture
def db_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ONTYRA_DB__URL", f"surrealkv://{tmp_path}/cli")
    monkeypatch.setenv("ONTYRA_DB__NAMESPACE", "cli")
    monkeypatch.setenv("ONTYRA_DB__DATABASE", "cli")
    monkeypatch.chdir(tmp_path)  # no stray .env


def test_upgrade_then_status_and_check_report_the_head(
    db_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["db", "check"]) == 1  # an empty database is not at the head
    assert main(["db", "upgrade"]) == 0
    assert main(["db", "status"]) == 0
    assert main(["db", "check"]) == 0
    out = capsys.readouterr().out
    from ontyra.storage.migrations import load_migrations

    head = load_migrations()[-1].revision
    assert f"schema revision {head} (current), head {head}, pending 0" in out
    assert "not in the schema" not in out


def test_upgrade_is_idempotent(db_env: None, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["db", "upgrade"]) == 0
    assert main(["db", "upgrade"]) == 0
    assert "(nothing to run)" in capsys.readouterr().out


def test_wipe_needs_confirmation_and_then_removes_the_tables(
    db_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["db", "upgrade"]) == 0
    assert main(["db", "wipe"]) == 2
    assert main(["db", "wipe", "--yes"]) == 0
    capsys.readouterr()
    assert main(["db", "status"]) == 0
    assert "schema revision none (empty)" in capsys.readouterr().out


def test_history_and_revision_need_no_database(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ontyra.storage import migrations

    assert main(["db", "history"]) == 0
    assert "0001  baseline" in capsys.readouterr().out
    snapshot = tmp_path / "head.json"
    snapshot.write_bytes(migrations.HEAD.read_bytes())
    versions = tmp_path / "versions"
    versions.mkdir()
    monkeypatch.setattr(migrations, "HEAD", snapshot)
    monkeypatch.setattr(migrations, "VERSIONS", versions)
    assert main(["db", "revision", "-m", "nothing"]) == 0  # the models match the head
    assert "nothing to migrate" in capsys.readouterr().out


def test_index_prepare_fills_a_space_that_status_reports_and_drop_removes(
    db_env: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["index", "status"]) == 1  # the schema comes first
    assert main(["db", "upgrade"]) == 0
    capsys.readouterr()
    assert main(["index", "status"]) == 0
    assert "(configured, not created yet: hash-256 (256)" in capsys.readouterr().out
    monkeypatch.setenv("ONTYRA_EMBEDDING__DIMENSION", "64")
    assert main(["index", "prepare"]) == 0  # hash: nothing billed, no --yes needed
    out = capsys.readouterr().out
    assert "(building) has a vector for every live memory (0 new)" in out
    assert main(["index", "status"]) == 0
    line = capsys.readouterr().out.strip()
    assert "building  hash-64 (64)  0/0 embedded  (configured)" in line
    space = line.split()[0]
    assert main(["index", "drop", space]) == 2  # needs --yes
    assert main(["index", "drop", space, "--yes"]) == 0
    capsys.readouterr()
    assert main(["index", "status"]) == 0
    assert "no embedding spaces" in capsys.readouterr().out
