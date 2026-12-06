"""Release tooling: one version across the artifacts, a publishable DSH package, a changelog."""

import importlib.util
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]


def _script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_artifact_states_the_same_version() -> None:
    assert _script("sync_versions").check(None) == []


def test_the_dsh_package_carries_the_project_license() -> None:
    assert (ROOT / "integrations/dsh/LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()


def test_the_repository_url_is_compared_as_npm_provenance_reads_it() -> None:
    normalised = _script("check_npm_package").normalised
    for url in (
        "git+https://github.com/Firefox2100/ontyra.git",
        "https://github.com/Firefox2100/ontyra",
        "git+ssh://git@github.com/Firefox2100/ontyra.git",
    ):
        assert normalised(url) == "github.com/Firefox2100/ontyra"
    assert normalised("") != "github.com/Firefox2100/ontyra"


def test_the_changelog_has_an_unreleased_section() -> None:
    changelog = _script("changelog")
    assert "Unreleased" in changelog.sections(changelog.CHANGELOG.read_text(encoding="utf-8"))
