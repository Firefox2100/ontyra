"""Upload, parse in the worker, search with citations: the real worker code against the daemon,
on embedded and server databases."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from ontyra.app import Application
from ontyra.config import IngestWorkerSettings
from ontyra.storage.blobs import open_blob_store
from ontyra.storage.errors import StorageError
from ontyra.transports.rest import create_app
from ontyra.worker import ingest

WORKER = "w" * 40
OCTET = {"Content-Type": "application/octet-stream"}
HUMAN = {**OCTET, "X-Ontyra-Actor-Kind": "human"}

V1 = b"""# Pump manual

## Limits

The maximum inlet pressure of the pump is 6 bar.

## Care

Grease the bearings every two hundred hours.
"""
V2 = V1.replace(b"6 bar", b"8 bar")


@asynccontextmanager
async def daemon(application: Application, tmp_path: Path) -> AsyncIterator[tuple[Any, Any]]:
    """A person's client and the worker's client of one daemon."""
    embedded = application.db.capabilities.mode == "embedded"
    application.documents.blobs = await open_blob_store(
        application.db,
        backend=None if embedded else "memory",
        directory=str(tmp_path / "blobs") if embedded else None,
    )
    asgi = create_app(application, worker_token=WORKER, max_body_bytes=2_000_000)

    def client(**kw: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=asgi), base_url="http://localhost", **kw
        )

    async with client() as person, client(headers={"Authorization": f"Bearer {WORKER}"}) as worker:
        yield person, worker
    await application.ingest_jobs.close()


async def upload(c: httpx.AsyncClient, data: bytes, path: str = "/v1/documents") -> str:
    response = await c.post(path, params={"filename": "pump.md"}, content=data, headers=HUMAN)
    assert response.status_code == 201, response.text
    return response.json()["document"]["id"].split(":")[1]


async def consult(c: httpx.AsyncClient, query: str) -> list[dict[str, Any]]:
    response = await c.post("/v1/consult", json={"query": query})
    assert response.status_code == 200, response.text
    return response.json()["passages"]


async def test_an_upload_is_read_into_cited_passages(make_app, tmp_path: Path) -> None:
    application = await make_app()
    settings = IngestWorkerSettings()
    async with daemon(application, tmp_path) as (c, w):
        ident = await upload(c, V1)
        queued = (await c.get(f"/v1/documents/{ident}")).json()["ingest"]
        assert [j["state"] for j in queued] == ["queued"]
        assert await consult(c, "inlet pressure") == []

        assert await ingest.work_once(w, settings)
        assert not await ingest.work_once(w, settings)
        job = (await c.get(f"/v1/documents/{ident}")).json()["ingest"][0]
        assert (job["state"], job["passages"], job["config"]) == ("done", 2, "builtin:1;chars=1500")

        hit = (await consult(c, "maximum inlet pressure"))[0]
        assert hit["source"] == f"ontyra:document/{ident}/1"
        assert hit["locator"] == "Pump manual > Limits"
        assert "6 bar" in hit["text"]
        assert await consult(c, "the of and") == []  # no content word: nothing
        searched = await c.post("/v1/search", json={"query": "grease bearings"})
        assert "Grease" in searched.json()["passages"][0]["text"]
        listed = (await c.get(f"/v1/documents/{ident}/passages")).json()
        assert [p["ordinal"] for p in listed] == [0, 1]
        # reference material: recall does not deliver it
        recalled = await c.post("/v1/recall", json={"text": "maximum inlet pressure of the pump"})
        assert "6 bar" not in recalled.text

        # the next version replaces what is searched, once it has been read
        await upload(c, V2, f"/v1/documents/{ident}/versions")
        assert "6 bar" in (await consult(c, "inlet pressure"))[0]["text"]
        assert await ingest.work_once(w, settings)
        hits = await consult(c, "inlet pressure")
        assert {h["version"] for h in hits} == {2}
        assert any("8 bar" in h["text"] for h in hits)
        old = (await c.get(f"/v1/documents/{ident}/passages?version=1")).json()
        assert "6 bar" in old[0]["text"]  # what cited it can still be read

        # reading the old version again does not make it the searched one
        assert (await c.post(f"/v1/documents/{ident}/parse?version=1")).status_code == 202
        assert await ingest.work_once(w, settings)
        assert {h["version"] for h in await consult(c, "inlet pressure")} == {2}
        await application.indexer.backfill()
        space = await application.spaces.active()
        assert space is not None
        assert await application.indexer.store.unembedded_passages(space) == []

        assert (await c.delete(f"/v1/documents/{ident}", headers=HUMAN)).status_code == 204
        assert await consult(c, "inlet pressure") == []
        for table in ("passage", "ingest_job", f"p{space}"):
            rows = (await application.db.query(f"SELECT * FROM {table}"))[0]
            assert rows == [], table


async def test_a_job_is_only_the_workers_and_only_for_its_lease(
    make_app, clock, tmp_path: Path
) -> None:
    application = await make_app()
    async with daemon(application, tmp_path) as (c, w):
        await upload(c, V1)
        claim_body = {"worker": "w1"}
        assert (await c.post("/v1/jobs/claim", json=claim_body)).status_code == 401
        first = (await w.post("/v1/jobs/claim", json=claim_body)).json()
        url = f"/v1/jobs/{first['job']}"
        assert (await w.post("/v1/jobs/claim", json=claim_body)).status_code == 204
        wrong = await w.get(f"{url}/content", headers={"X-Ontyra-Lease": "nope"})
        assert wrong.status_code == 403
        right = await w.get(f"{url}/content", headers={"X-Ontyra-Lease": first["lease"]})
        assert right.content == V1

        clock.advance(timedelta(seconds=first["lease_seconds"] + 1))
        second = (await w.post("/v1/jobs/claim", json=claim_body)).json()
        assert second["job"] == first["job"] and second["lease"] != first["lease"]
        body = {"lease": first["lease"], "config": "x", "passages": [{"text": "late"}]}
        assert (await w.post(f"{url}/passages", json=body)).status_code == 403


async def test_failures_are_retried_a_few_times_or_not_at_all(
    make_app, clock, tmp_path: Path
) -> None:
    application = await make_app()
    settings = IngestWorkerSettings()
    async with daemon(application, tmp_path) as (c, w):
        ident = await upload(c, V1)
        for attempt in (1, 2, 3):
            claim = (await w.post("/v1/jobs/claim", json={"worker": "w1"})).json()
            failed = await w.post(
                f"/v1/jobs/{claim['job']}/fail",
                json={"lease": claim["lease"], "error": "parser service down", "retry": True},
            )
            assert failed.status_code == 204, failed.text
            job = (await c.get(f"/v1/documents/{ident}")).json()["ingest"][0]
            assert job["attempts"] == attempt
            assert job["state"] == ("queued" if attempt < 3 else "failed")
            clock.advance(timedelta(minutes=10))

        # a file no parser reads fails at once, with the reason
        response = await c.post(
            "/v1/documents", params={"filename": "a.bin"}, content=b"\x00\x01", headers=HUMAN
        )
        other = response.json()["document"]["id"].split(":")[1]
        assert await ingest.work_once(w, settings)
        job = (await c.get(f"/v1/documents/{other}")).json()["ingest"][0]
        assert job["state"] == "failed"
        assert "does not read .bin files" in job["error"]


async def test_a_space_from_before_passages_does_not_stop_an_erase(
    make_app, tmp_path: Path
) -> None:
    application = await make_app()
    async with daemon(application, tmp_path) as (c, w):
        space = await application.spaces.active()
        ident = await upload(c, V1)
        assert await ingest.work_once(w, IngestWorkerSettings())
        # as an upgraded database holds a space that was retired before passages existed
        await application.db.query(
            "CREATE embedding_space:vec_000000000000 CONTENT { model: 'old', dimension: 8, "
            "document_prefix: '', state: 'retired', created_at: time::now() }"
        )
        assert space is not None
        assert (await c.delete(f"/v1/documents/{ident}", headers=HUMAN)).status_code == 204


async def test_failed_reparse_keeps_published_passages(make_app, tmp_path, monkeypatch) -> None:
    app = await make_app()
    async with daemon(app, tmp_path) as (person, worker):
        ident = await upload(person, V1)
        settings = IngestWorkerSettings()
        assert await ingest.work_once(worker, settings)
        path = f"/v1/documents/{ident}"
        old = (await person.get(f"{path}/passages")).json()
        assert (await person.post(f"{path}/parse")).status_code == 202

        atomic = app.db.run_atomic

        async def fail_publish(statements, params=None):
            if any(statement.startswith("DELETE passage WHERE") for statement in statements):
                # Appending a failing statement forces the actual database transaction to roll back.
                return await atomic([*statements, "THROW 'publish failed'"], params)
            return await atomic(statements, params)

        read_passages = ingest.read_passages

        async def changed_parse(data, filename, config):
            name, passages = await read_passages(data.replace(b"6 bar", b"8 bar"), filename, config)
            return name, passages * 251  # cross a batch boundary before the forced rollback

        with monkeypatch.context() as patch:
            patch.setattr(app.db, "run_atomic", fail_publish)
            patch.setattr(ingest, "read_passages", changed_parse)
            with pytest.raises(StorageError):
                await ingest.work_once(worker, settings)
        assert (await person.get(f"{path}/passages")).json() == old
        assert "6 bar" in (await consult(person, "inlet pressure"))[0]["text"]
