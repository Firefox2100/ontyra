"""Uploading to the library: who is asked to extract, and which document a file becomes."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from ontyra_ingest_core.daemon import Daemon
from ontyra_ingest_core.llm import Llm
from ontyra_ingest_core.models import Block, ParsedDocument
from ontyra_ingest_core.state import Store, file_hash

from ontyra_ingest import library
from ontyra_ingest.config import Settings


class Library:
    """A daemon that keeps one document."""

    def __init__(self, *, server_extraction: bool = False) -> None:
        self.server_extraction = server_extraction
        self.uploads: list[tuple[str, dict[str, str]]] = []
        self.document: dict[str, Any] | None = None
        self.content = b""
        self.sent: list[dict[str, Any]] = []
        self.reparses: list[dict[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/documents/capabilities":
            return httpx.Response(200, json={"server_extraction": self.server_extraction})
        if request.method == "PUT":
            self.sent.append(json.loads(request.content))
            assert self.document
            self.document["ingest"][-1].update(passages=1, state="done")
            return httpx.Response(204)
        if path.endswith("/parse"):
            self.reparses.append(dict(request.url.params))
            return httpx.Response(202, json=self.document)
        if request.method == "POST":
            params = dict(request.url.params)
            self.uploads.append((path, params))
            if self.document and request.content == self.content:
                return httpx.Response(201, json=self.document)
            self.content = request.content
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


class OwnParser:
    name = "mineru"
    version = "1"

    async def parse(self, path: Path) -> ParsedDocument:
        return ParsedDocument(
            title="Pump",
            blocks=[
                Block(text="The pump is rated as follows.", page=1),
                Block(text="flow | 40 l", page=1, table=True),
            ],
        )


async def test_your_parser_sends_its_passages_and_they_are_never_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(library, "choose", lambda settings, path: OwnParser())
    settings = Settings(state_dir=tmp_path / "state")
    fake = Library()
    daemon, llm = client(settings, fake), Llm(settings)
    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF")

    report = await library.ingest(path, settings, daemon, llm, extract="none")
    assert not report.errors, report.errors
    assert fake.uploads[0][1]["parse"] == "client"
    (sent,) = fake.sent
    assert [p["table"] for p in sent["passages"]] == [False, True]

    # asking the server's model later: the daemon waits for these passages, not its own parser
    await library.ingest(path, settings, daemon, llm, extract="server")
    assert [(q["extract"], q["parse"]) for q in fake.reparses] == [("server", "client")]
    assert len(fake.sent) == 2
    await daemon.close()
    await llm.close()
