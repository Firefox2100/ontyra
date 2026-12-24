"""Who can reach a document: a second account tries every way in, the worker is confined to its
job, and erasing a document flags what was drawn from it."""

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from integration_test.transports.rest.test_isolation_sweep import (
    ADMIN,
    WORKER,
    account,
    bearer,
    daemon,
    directive,
)
from integration_test.worker.test_extract import Scripted, work
from ontyra.config import IngestWorkerSettings
from ontyra.worker import ingest

CLAIM = "The maximum inlet pressure of the pump is 6 bar."
NOTE = "the lantern-code is amaranth"  # in the document, in no claim
DOCUMENT = f"# Pump manual\n\n## Limits\n\n{CLAIM}\n\n## Notes\n\nPrivately, {NOTE}.\n".encode()
OCTET = {"Content-Type": "application/octet-stream"}
QUERY = {"query": "inlet pressure of the pump lantern-code"}


async def upload(c: httpx.AsyncClient, who: dict[str, str], extract: str = "server") -> str:
    reply = await c.post(
        "/v1/documents",
        params={"filename": "pump.md", "extract": extract},
        content=DOCUMENT,
        headers=who | OCTET,
    )
    assert reply.status_code == 201, reply.text
    return reply.json()["document"]["id"].split(":")[1]


def worker(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=bearer(WORKER)
    )


def cites(uri: str, quote: str = CLAIM) -> dict[str, Any]:
    fields = {
        "text": "Keep the pump's supply under its rating.",
        "subject": "concept:uploaded_document",
        "predicate": "takes",
        "object": "6 bar",
    }
    source = {"uri": uri, "quote": quote}
    return {
        "op": "add",
        "ref": "m",
        "kind": "fact",
        "fields": fields,
        "evidence": [{"source": source}],
    }


async def test_another_account_reaches_nothing_of_a_document(tmp_path: Path) -> None:
    async with daemon(tmp_path) as (app, c), worker(app) as w:
        alice, _ = await account(c, "alice")
        bob, bob_agent = await account(c, "bob")
        ident = await upload(c, alice)
        model = Scripted()
        assert await work(w, model) == 2
        proposals = (await c.get("/v1/proposals", headers=alice)).json()
        (proposal,) = [p for p in proposals if p["ops"][0]["fields"]["text"] == CLAIM]
        approved = await c.post(
            f"/v1/proposals/{proposal['id'].split(':')[1]}/approve", json={}, headers=alice
        )
        assert approved.json()["status"] == "committed", approved.text
        (memory,) = approved.json()["created"].values()
        memory = memory.split(":")[1]
        uri = f"ontyra:document/{ident}/1"

        path = f"/v1/documents/{ident}"
        for who in (bob, bob_agent):
            for reply in (
                await c.get(path, headers=who),
                await c.get(f"{path}/content", headers=who),
                await c.get(f"{path}/passages", headers=who),
                await c.post(f"{path}/parse", headers=who),
                await c.post(
                    f"{path}/versions",
                    params={"filename": "x.md"},
                    content=b"bob",
                    headers=who | OCTET,
                ),
                await c.put(
                    f"{path}/passages",
                    params={"version": 1},
                    json={"config": "bob", "passages": [{"text": "bob"}]},
                    headers=who,
                ),
                await c.get(f"/v1/memories/{memory}", headers=who),
                await c.get(f"/v1/memories/{memory}/detail?expand=evidence", headers=who),
            ):
                assert reply.status_code == 404, (reply.request.url, reply.text)
            assert (await c.delete(path, headers=who)).status_code in (403, 404)
            assert (await c.get("/v1/documents", headers=who)).json() == []
            for url in ("/v1/search", "/v1/consult", "/v1/recall"):
                reply = await c.post(url, json=QUERY, headers=who)
                assert reply.status_code == 200, reply.text
                assert NOTE not in reply.text and "maximum inlet" not in reply.text
                assert ident not in reply.text
            # nor by citing it, however the scheme is spelled
            for spelled in (uri, uri.replace("ontyra", "ONTYRA"), uri.replace("doc", "Doc")):
                reply = await c.post("/v1/proposals", json={"ops": [cites(spelled)]}, headers=who)
                assert reply.status_code == 422, reply.text
                assert reply.json()["findings"][0]["code"] == "bad_source"

        # sharing the memory shares its words, not where they came from
        shared = await c.put(
            f"/v1/memories/{memory}/share", json={"recipient": "bob"}, headers=alice
        )
        assert shared.status_code < 300, shared.text
        seen = await c.get(f"/v1/memories/{memory}/shared", headers=bob)
        assert seen.status_code == 200 and CLAIM in seen.text
        assert ident not in seen.text and "Pump manual" not in seen.text
        assert (await c.get(f"{path}/passages", headers=bob)).status_code == 404

        # the model was only ever given the owner's own document
        assert model.excerpts


async def test_a_job_learns_nothing_of_the_owners_other_memories(tmp_path: Path) -> None:
    async with daemon(tmp_path) as (app, c), worker(app) as w:
        alice, _ = await account(c, "alice")
        secret = "The maximum inlet pressure of the pump is 6 bar, says amaranth."
        made = await c.post(
            "/v1/proposals",
            json={
                "ops": [
                    cites("file:///notes.txt") | {"fields": cites("x")["fields"] | {"text": secret}}
                ]
            },
            headers=alice,
        )
        assert made.status_code == 201, made.text
        ident = await upload(c, alice)
        assert await ingest.work_once(w, IngestWorkerSettings())
        claim = (await w.post("/v1/jobs/claim", json={"worker": "x", "extract": True})).json()
        op = cites(f"ontyra:document/{ident}/1")
        op["fields"]["text"] = CLAIM
        reply = await w.post(
            f"/v1/jobs/{claim['job']}/proposals",
            json={"ops": [op]},
            headers={"X-Ontyra-Lease": claim["lease"]},
        )
        assert reply.status_code == 202, reply.text
        assert {f["code"] for f in reply.json()["findings"]} & {
            "possible_duplicate",
            "similar_memory",
        }
        assert "amaranth" not in reply.text


async def test_a_shared_memory_cannot_quote_a_private_document(tmp_path: Path) -> None:
    async with daemon(tmp_path) as (app, c), worker(app) as w:
        admin = bearer(ADMIN)
        made = await c.post(
            "/v1/proposals",
            json={"ops": directive("Ground it first.")["ops"], "space": "global"},
            headers=admin,
        )
        assert made.status_code == 201, made.text
        shared_memory = made.json()["created"]["m"]
        curator = {"name": "carol", "permissions": ["global_write"]}
        assert (await c.post("/v1/admin/users", json=curator, headers=admin)).status_code == 201
        token = await c.post(
            "/v1/admin/users/carol/credentials",
            json={"name": "human", "kind": "human"},
            headers=admin,
        )
        carol = bearer(token.json()["token"])
        ident = await upload(c, carol, extract="none")
        assert await work(w, Scripted()) == 1
        op = {
            "op": "revise",
            "memory": shared_memory,
            "fields": {"text": "Ground it first, always."},
            "reason_code": "refined",
            "reason": "clearer",
            "evidence": [{"source": {"uri": f"ontyra:document/{ident}/1", "quote": NOTE}}],
        }
        reply = await c.post("/v1/proposals", json={"ops": [op]}, headers=carol)
        assert reply.status_code == 422, reply.text
        assert "bad_source" in {f["code"] for f in reply.json()["findings"]}


async def test_erasing_a_document_flags_what_was_drawn_from_it(tmp_path: Path) -> None:
    async with daemon(tmp_path) as (app, c), worker(app) as w:
        alice, alice_agent = await account(c, "alice")
        ident = await upload(c, alice, extract="none")
        assert await work(w, Scripted()) == 1
        uri = f"ontyra:document/{ident}/1"
        made = await c.post("/v1/proposals", json={"ops": [cites(uri)]}, headers=alice)
        assert made.status_code == 201, made.text
        held = await c.post(
            "/v1/proposals",
            json={"ops": [cites(uri, quote="Privately,")]},
            headers=alice_agent,
        )
        assert held.status_code == 202, held.text

        assert (await c.delete(f"/v1/documents/{ident}", headers=alice)).status_code == 204

        tasks = (await c.get("/v1/tasks", headers=alice)).json()
        (task,) = [t for t in tasks if t["kind"] == "review_source"]
        assert task["card"]["source"] == uri
        hits = (await c.post("/v1/consult", json=QUERY, headers=alice)).json()
        assert hits["passages"] == []
        assert any("missing" in caveat for hit in hits["hits"] for caveat in hit["caveats"]), hits
        proposal = held.json()["proposal"].split(":")[1]
        approve = await c.post(f"/v1/proposals/{proposal}/approve", json={}, headers=alice)
        assert approve.json().get("status") != "committed", approve.text


async def test_a_disabled_accounts_documents_go_to_no_worker(tmp_path: Path) -> None:
    async with daemon(tmp_path) as (app, c), worker(app) as w:
        alice, _ = await account(c, "alice")
        await upload(c, alice)
        claim = {"worker": "x", "extract": True}
        held = (await w.post("/v1/jobs/claim", json=claim)).json()
        disabled = await c.patch(
            "/v1/admin/users/alice", json={"disabled": True}, headers=bearer(ADMIN)
        )
        assert disabled.status_code < 300, disabled.text
        lease = {"X-Ontyra-Lease": held["lease"]}
        reply = await w.get(f"/v1/jobs/{held['job']}/content", headers=lease)
        assert reply.status_code == 403
        assert (await w.post("/v1/jobs/claim", json=claim)).status_code == 204


async def test_a_memory_committed_while_its_document_is_erased_is_still_flagged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with daemon(tmp_path) as (app, c), worker(app) as w:
        alice, _ = await account(c, "alice")
        ident = await upload(c, alice, extract="none")
        assert await work(w, Scripted()) == 1
        validated = asyncio.Event()
        real = app.state.services.memory.validator.validate

        async def slow(*args: Any, **kwargs: Any) -> Any:
            result = await real(*args, **kwargs)
            validated.set()
            await asyncio.sleep(0.3)  # the erasing gets every chance to run first
            return result

        monkeypatch.setattr(app.state.services.memory.validator, "validate", slow)
        op = cites(f"ontyra:document/{ident}/1")
        proposing = asyncio.create_task(c.post("/v1/proposals", json={"ops": [op]}, headers=alice))
        await validated.wait()
        erased = await c.delete(f"/v1/documents/{ident}", headers=alice)
        assert erased.status_code == 204 and (await proposing).status_code == 201
        tasks = (await c.get("/v1/tasks", headers=alice)).json()
        assert [t["kind"] for t in tasks] == ["review_source"]
