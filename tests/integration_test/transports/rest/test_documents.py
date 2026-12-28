"""Uploading, versioning, downloading and erasing documents through the daemon."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx

from ontyra.app import create_rest_app
from ontyra.config import Settings
from ontyra.services import errors
from ontyra.services.documents import DocumentService
from ontyra.storage.blobs import LocalBlobStore

OCTET = {"Content-Type": "application/octet-stream"}
HUMAN = {**OCTET, "X-Ontyra-Actor-Kind": "human"}
AGENT = {**OCTET, "X-Ontyra-Actor-Kind": "agent"}


@asynccontextmanager
async def daemon(tmp_path: Path, **overrides: Any) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(_env_file=None, **overrides)  # type: ignore[call-arg]
    settings.db.url = f"surrealkv://{tmp_path}/db"
    settings.mcp.enabled = False
    app = create_rest_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as client,
    ):
        yield client


def files(tmp_path: Path) -> list[Path]:
    return [p for p in (tmp_path / "db.blobs").rglob("*") if p.is_file()]


async def test_a_document_keeps_every_version_until_it_is_erased(tmp_path: Path) -> None:
    async with daemon(tmp_path) as c:
        first = await c.post(
            "/v1/documents",
            params={"filename": "../notes/spec ü.md", "title": "Spec"},
            content=b"one",
            headers=AGENT,
        )
        assert first.status_code == 201, first.text
        body = first.json()
        ident = body["document"]["id"].split(":")[1]
        assert body["versions"][0]["filename"] == "spec ü.md"
        assert body["versions"][0]["media_type"] == "text/markdown"

        url = f"/v1/documents/{ident}/versions"
        same = await c.post(url, params={"filename": "spec.md"}, content=b"one", headers=AGENT)
        assert len(same.json()["versions"]) == 1  # nothing changed
        second = await c.post(url, params={"filename": "spec.md"}, content=b"two", headers=AGENT)
        assert [v["seq"] for v in second.json()["versions"]] == [1, 2]
        assert second.json()["document"]["latest"] == 2

        newest = await c.get(f"/v1/documents/{ident}/content")
        assert newest.content == b"two"
        assert newest.headers["content-disposition"].startswith("attachment;")
        assert newest.headers["content-type"] == "application/octet-stream"
        assert (await c.get(f"/v1/documents/{ident}/content?version=1")).content == b"one"
        assert (await c.get(f"/v1/documents/{ident}/content?version=3")).status_code == 404
        assert [d["title"] for d in (await c.get("/v1/documents")).json()] == ["Spec"]

        refused = await c.delete(f"/v1/documents/{ident}", headers=AGENT)
        assert refused.status_code == 403
        assert len(files(tmp_path)) == 2
        assert (await c.delete(f"/v1/documents/{ident}", headers=HUMAN)).status_code == 204
        assert files(tmp_path) == []
        assert (await c.get(f"/v1/documents/{ident}")).status_code == 404


async def test_bytes_shared_by_two_documents_stay_until_both_are_gone(tmp_path: Path) -> None:
    async with daemon(tmp_path) as c:
        ids = []
        for name in ("a.txt", "b.txt"):
            r = await c.post(
                "/v1/documents", params={"filename": name}, content=b"same", headers=HUMAN
            )
            ids.append(r.json()["document"]["id"].split(":")[1])
        assert len(files(tmp_path)) == 1
        await c.delete(f"/v1/documents/{ids[0]}", headers=HUMAN)
        assert (await c.get(f"/v1/documents/{ids[1]}/content")).content == b"same"
        await c.delete(f"/v1/documents/{ids[1]}", headers=HUMAN)
        assert files(tmp_path) == []


async def test_what_is_refused(tmp_path: Path) -> None:
    overrides: dict[str, Any] = {
        "server": {"max_body_bytes": 100},
        "blobs": {"max_upload_bytes": 1000},
        "limits": {"max_document_bytes": 1500},
    }
    async with daemon(tmp_path, **overrides) as c:

        async def send(data: bytes, headers: dict[str, str] = HUMAN) -> int:
            r = await c.post(
                "/v1/documents", params={"filename": "a.txt"}, content=data, headers=headers
            )
            return r.status_code

        # a type a web page could send to another origin without asking first
        assert await send(b"x", {"Content-Type": "text/plain"}) == 422
        assert await send(b"") == 422
        assert await send(b"x" * 900) == 201  # uploads may exceed the general body limit
        assert await send(b"y" * 1001) == 413
        assert await send(b"y" * 900) == 429  # over the account's quota
        other = await c.post("/v1/proposals", content=b"x" * 200, headers=OCTET)
        assert other.status_code == 413  # only uploads get the larger limit


async def test_failed_blob_delete_is_retried_on_restart(tmp_path, monkeypatch) -> None:
    async def failed_delete(self, space, digest):
        raise OSError("temporary blob store failure")

    async with daemon(tmp_path) as client:
        response = await client.post(
            "/v1/documents", params={"filename": "a.txt"}, content=b"pending", headers=HUMAN
        )
        assert response.status_code == 201
        ident = response.json()["document"]["id"].split(":")[1]
        with monkeypatch.context() as patch:
            patch.setattr(LocalBlobStore, "delete", failed_delete)
            assert (await client.delete(f"/v1/documents/{ident}", headers=HUMAN)).status_code == 204
        assert len(files(tmp_path)) == 1
        assert (await client.get(f"/v1/documents/{ident}/content")).status_code == 404

    deleted = asyncio.Event()
    delete = LocalBlobStore.delete

    async def observed_delete(self, space, digest):
        await delete(self, space, digest)
        deleted.set()

    monkeypatch.setattr(LocalBlobStore, "delete", observed_delete)
    async with daemon(tmp_path):
        await asyncio.wait_for(deleted.wait(), timeout=5)
        assert files(tmp_path) == []


async def test_extraction_preparation_failure_leaves_no_upload(tmp_path, monkeypatch) -> None:
    async def fail_preparation(self, caller, extract):
        raise errors.InvalidRequestError("extraction is unavailable")

    monkeypatch.setattr(DocumentService, "_prepare", fail_preparation)
    async with daemon(tmp_path) as client:
        response = await client.post(
            "/v1/documents",
            params={"filename": "a.txt", "extract": "client"},
            content=b"abandoned",
            headers=HUMAN,
        )
        assert response.status_code == 422
        assert "extraction is unavailable" in response.text
        assert files(tmp_path) == []
        assert (await client.get("/v1/documents")).json() == []
