"""What is the client's own: its environment settings and the audit of files read earlier. The
engine is tested in packages/ingest-core."""

from __future__ import annotations

from pathlib import Path

import pytest

from ontyra_ingest.config import Settings


def test_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONTYRA_URL", "http://daemon:1")
    monkeypatch.setenv("ONTYRA_TOKEN", "secret")
    monkeypatch.setenv("ONTYRA_INGEST_LLM_MODEL", "mine")
    s = Settings()
    assert (s.url, s.llm_model) == ("http://daemon:1", "mine")
    assert s.token is not None and s.token.get_secret_value() == "secret"
    assert Settings(url="http://other").url == "http://other"


def test_audit_finds_sources_that_moved_changed_or_went(tmp_path: Path) -> None:
    from ontyra_ingest_core.state import Store, file_hash

    from ontyra_ingest.audit import audit

    store = Store(tmp_path / "state")
    kept, edited, moved, gone = (
        tmp_path / n for n in ("kept.md", "edited.md", "moved.md", "gone.md")
    )
    for path, text in ((kept, "one"), (edited, "two"), (moved, "three"), (gone, "four")):
        path.write_text(text)
        store.remember(path.as_uri(), file_hash(path), str(path))
    edited.write_text("two, revised")
    archive = tmp_path / "archive"
    archive.mkdir()
    moved.rename(archive / "renamed.md")
    gone.unlink()

    states = {Path(f.path).name: f for f in audit(store, [archive], frozenset({".md"}))}
    assert {n: f.state for n, f in states.items()} == {
        "kept.md": "ok", "edited.md": "changed", "moved.md": "moved", "gone.md": "missing",
    }  # fmt: skip
    assert states["moved.md"].now == str((archive / "renamed.md").resolve())
    # without a folder to look in, a moved file is simply missing
    assert {f.state for f in audit(store) if f.path.endswith("moved.md")} == {"missing"}
