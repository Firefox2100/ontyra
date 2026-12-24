"""Uploading to the library: who is asked to extract, and which document a file becomes."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from ontyra_ingest_core.daemon import Daemon
from ontyra_ingest_core.llm import Llm
from ontyra_ingest_core.state import Store, file_hash

from ontyra_ingest import library
from ontyra_ingest.config import Settings


class Library:
    """A daemon that keeps one document."""

    def __init__(self, *, server_extraction: bool = False) -> None:
        self.server_extraction = server_extraction
        self.uploads: list[tuple[str, dict[str, str]]] = []
        self.document: dict[str, Any] | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/documents/capabilities":
            return httpx.Response(200, json={"server_extraction": self.server_extraction})
        if request.method == "POST":
            params = dict(request.url.params)
            self.uploads.append((path, params))
            seq = len(self.uploads)
            self.document = {
                "document": {"id": "document:d1", "latest": seq, "title": "a.md"},
                "ingest": [
                    {"version": seq, "state": "queued", "extract": params["extract"], "passages": 0}
                ],
            }
            return httpx.Response(201, json=self.document)
        return httpx.Response(200 if self.document else 404, json=self.document or {})


def client(settings: Settings, fake: Callable[[httpx.Request], httpx.Response]) -> Daemon:
    return Daemon(
        settings, httpx.AsyncClient(transport=httpx.MockTransport(fake), base_url="http://d")
    )


async def test_a_file_is_uploaded_and_its_next_reading_is_a_new_version(tmp_path: Path) -> None:
    settings = Settings(state_dir=tmp_path / "state")
    fake = Library(server_extraction=True)
    daemon, llm = client(settings, fake), Llm(settings)
    path = tmp_path / "a.md"
    path.write_text("one")

    first = await library.ingest(path, settings, daemon, llm)
    assert not first.errors and first.uri == "ontyra:document/d1"
    assert "the worker proposes facts" in first.line()
    path.write_text("two")
    await library.ingest(path, settings, daemon, llm, extract="none")
    assert [(p, q["extract"]) for p, q in fake.uploads] == [
        ("/v1/documents", "server"),
        ("/v1/documents/d1/versions", "none"),
    ]
    await daemon.close()
    await llm.close()


async def test_your_own_model_is_preferred_only_when_you_named_one(tmp_path: Path) -> None:
    plain = Settings(state_dir=tmp_path)
    named = Settings(state_dir=tmp_path, llm_model="mine")
    for settings, server, expected in (
        (named, True, "client"),
        (plain, True, "server"),
        (plain, False, "none"),
    ):
        daemon = client(settings, Library(server_extraction=server))
        assert await library.choose_extractor(settings, daemon, "auto") == expected
        await daemon.close()


def test_a_file_read_without_the_library_stays_that_way(tmp_path: Path) -> None:
    store = Store(tmp_path / "state")
    path = tmp_path / "a.md"
    path.write_text("one")
    assert not library.read_locally_before(store, path)
    store.remember(path.as_uri(), file_hash(path), str(path))
    assert library.read_locally_before(store, path)
    store.remember("ontyra:document/d1", file_hash(path), str(path))
    assert not library.read_locally_before(store, path)
