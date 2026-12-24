"""Facts proposed from an uploaded document: the real engine and worker against the daemon,
with a model that answers from a script."""

from pathlib import Path
from typing import Any

import httpx

from integration_test.worker.test_ingest import HUMAN, V1, V2, consult, daemon, upload
from ontyra.config import IngestWorkerSettings
from ontyra.models import PolicyConfig
from ontyra.worker import ingest

SETTINGS = IngestWorkerSettings(llm_model="scripted")


class Scripted:
    """Claims whatever of these sentences the excerpt holds."""

    CLAIMS = (
        "The maximum inlet pressure of the pump is 6 bar.",
        "The maximum inlet pressure of the pump is 8 bar.",
        "Grease the bearings every two hundred hours.",
    )

    def __init__(self) -> None:
        self.excerpts: list[str] = []

    async def json(self, system: str, user: str) -> Any:
        if "Excerpt:" in user:
            self.excerpts.append(user)
        claims = [
            {"text": s, "subject": "pump", "predicate": "has", "object": s, "quote": s}
            for s in self.CLAIMS
            if s in user and "Excerpt:" in user
        ]
        return {"topic": "pump", "aliases": [], "summary": "About a pump.", "claims": claims}

    async def close(self) -> None:
        pass


async def extract_upload(c: httpx.AsyncClient, data: bytes, path: str = "/v1/documents") -> str:
    response = await c.post(
        path,
        params={"filename": "pump.md", "extract": "server"},
        content=data,
        headers=HUMAN,
    )
    assert response.status_code == 201, response.text
    return response.json()["document"]["id"].split(":")[1]


async def work(w: httpx.AsyncClient, model: Scripted) -> int:
    done = 0
    while await ingest.work_once(w, SETTINGS, model):  # type: ignore[arg-type]
        done += 1
        assert done < 10
    return done


async def status(c: httpx.AsyncClient, ident: str) -> dict[str, Any]:
    return (await c.get(f"/v1/documents/{ident}")).json()["ingest"][-1]


async def test_the_worker_proposes_cited_facts(make_app, tmp_path: Path) -> None:
    application = await make_app(PolicyConfig())  # everything waits for review
    model = Scripted()
    async with daemon(application, tmp_path) as (c, w):
        assert not (await c.get("/v1/documents/capabilities")).json()["server_extraction"]
        ident = await extract_upload(c, V1)

        # a worker without a model reads it and leaves the extraction waiting
        assert await ingest.work_once(w, IngestWorkerSettings())
        assert not await ingest.work_once(w, IngestWorkerSettings())
        waiting = await status(c, ident)
        assert (waiting["state"], waiting["stage"]) == ("queued", "extract")
        assert model.excerpts == []

        assert await work(w, model) == 1
        assert (await c.get("/v1/documents/capabilities")).json()["server_extraction"]
        done = await status(c, ident)
        assert done["state"] == "done", done
        assert "2/2 grounded" in done["result"] and "rejected" not in done["result"], done

        proposals = (await c.get("/v1/proposals", headers=HUMAN)).json()
        assert {p["status"] for p in proposals} == {"pending"}
        cited = [e["source"] for p in proposals for op in p["ops"] for e in op["evidence"]]
        assert {s["uri"] for s in cited} == {f"ontyra:document/{ident}/1"}
        assert "Pump manual > Limits" in {s.get("locator") for s in cited}

        # approving checks the citation again, and the memory is then committed
        first = proposals[0]["id"].split(":")[1]
        approved = await c.post(
            f"/v1/proposals/{first}/approve", json={}, headers={"X-Ontyra-Actor-Kind": "human"}
        )
        assert approved.status_code == 200 and approved.json()["status"] == "committed"
        proposals = (await c.get("/v1/proposals", headers=HUMAN)).json()

        # reading it again proposes nothing twice: the notes are kept by the daemon
        before = len(model.excerpts)
        assert (await c.post(f"/v1/documents/{ident}/parse")).status_code == 202
        assert await work(w, model) == 2
        assert len(model.excerpts) == before
        assert len((await c.get("/v1/proposals", headers=HUMAN)).json()) == len(proposals)

        await extract_upload(c, V2, f"/v1/documents/{ident}/versions")
        assert await work(w, model) == 2
        assert (await status(c, ident))["state"] == "done"
        uris = {
            e["source"]["uri"]
            for p in (await c.get("/v1/proposals", headers=HUMAN)).json()
            for op in p["ops"]
            for e in op["evidence"]
        }
        assert f"ontyra:document/{ident}/2" in uris

        assert (await c.delete(f"/v1/documents/{ident}", headers=HUMAN)).status_code == 204
        for table in ("extraction_state", "ingest_job", "passage"):
            assert (await application.db.query(f"SELECT * FROM {table}"))[0] == [], table


def fact(uri: str, quote: str | None, **fields: Any) -> dict[str, Any]:
    source: dict[str, Any] = {"uri": uri} | ({"quote": quote} if quote else {})
    body = {
        "text": "The pump takes 6 bar.",
        "subject": "concept:uploaded_document",
        "predicate": "takes",
        "object": "6 bar",
    }
    return {"op": "add", "kind": "fact", "fields": body | fields, "evidence": [{"source": source}]}


async def test_a_citation_of_a_document_is_checked(make_app, tmp_path: Path) -> None:
    application = await make_app()
    async with daemon(application, tmp_path) as (c, w):
        ident = await extract_upload(c, V1)
        assert await ingest.work_once(w, IngestWorkerSettings())
        uri = f"ontyra:document/{ident}/1"

        async def propose(op: dict[str, Any]) -> httpx.Response:
            person = {"X-Ontyra-Actor-Kind": "human"}
            return await c.post("/v1/proposals", json={"ops": [op]}, headers=person)

        # across the two passages, however it is spaced
        spanning = "6 bar.   Grease the BEARINGS"
        good = await propose(fact(uri, spanning))
        assert good.status_code == 201, good.text
        # the memory's citation says where the quote is, by the daemon's own reckoning
        memory = good.json()["created"]["op0"].split(":")[1]
        view = (await c.get(f"/v1/memories/{memory}/detail?expand=evidence")).json()
        (source,) = [e for e in view["evidence"] if e["source"] == uri]
        assert source["locator"] == "Pump manual > Limits"
        assert source["title"] == "pump.md" and source["content_hash"]
        for op in (
            fact(uri, "The pump takes 9 bar."),
            fact(uri, None),
            fact(f"ontyra:document/{ident}/2", "6 bar."),
            fact("ontyra:document/unknown/1", "6 bar."),
        ):
            refused = await propose(op)
            assert refused.status_code == 422, refused.text
            assert refused.json()["findings"][0]["code"] == "bad_source"


async def test_a_job_proposes_only_about_its_own_document(make_app, tmp_path: Path) -> None:
    application = await make_app()
    async with daemon(application, tmp_path) as (c, w):
        ident = await extract_upload(c, V1)
        assert await ingest.work_once(w, IngestWorkerSettings())
        claim = (await w.post("/v1/jobs/claim", json={"worker": "x", "extract": True})).json()
        url = f"/v1/jobs/{claim['job']}"
        lease = {"X-Ontyra-Lease": claim["lease"]}
        uri = f"ontyra:document/{ident}/1"
        quote = "maximum inlet pressure"
        for op in (
            fact("file:///etc/passwd", quote),
            fact(uri, quote, scope="universal"),
            fact(uri, quote, anchors=[{"uri": "file:///x"}]),
            {"op": "retract", "memory": "memory:x", "reason": "no"},
        ):
            refused = await w.post(f"{url}/proposals", json={"ops": [op]}, headers=lease)
            assert refused.status_code == 403, (op, refused.text)
        other = await w.post(
            f"{url}/stale",
            json={"uri": "file:///x", "state": "changed"},
            headers=lease,
        )
        assert other.status_code == 403
        without = await w.get(f"{url}/passages", headers={"X-Ontyra-Lease": "no"})
        assert without.status_code == 403
        ok = await w.post(f"{url}/proposals", json={"ops": [fact(uri, quote)]}, headers=lease)
        assert ok.status_code == 201, ok.text


async def test_passages_a_client_read_itself_are_marked(make_app, tmp_path: Path) -> None:
    application = await make_app()
    async with daemon(application, tmp_path) as (c, w):
        response = await c.post(
            "/v1/documents",
            params={"filename": "scan.pdf", "parse": "client"},
            content=b"%PDF scanned",
            headers=HUMAN,
        )
        ident = response.json()["document"]["id"].split(":")[1]
        assert not await ingest.work_once(w, IngestWorkerSettings())  # it waits for the client
        sent = await c.put(
            f"/v1/documents/{ident}/passages",
            params={"version": 1},
            json={"config": "mineru", "passages": [{"text": "Rated flow is 40 litres."}]},
        )
        assert sent.status_code == 204, sent.text
        assert [h["parsed_by"] for h in await consult(c, "rated flow")] == ["client"]
        assert (await status(c, ident))["state"] == "done"
        # asking the server's model for facts keeps the client's passages
        again = await c.post(
            f"/v1/documents/{ident}/parse", params={"extract": "server", "parse": "client"}
        )
        assert again.status_code == 202, again.text
        assert not await ingest.work_once(w, SETTINGS, Scripted())  # type: ignore[arg-type]
        sent = await c.put(
            f"/v1/documents/{ident}/passages",
            params={"version": 1},
            json={"config": "mineru", "passages": [{"text": "Rated flow is 40 litres."}]},
        )
        assert sent.status_code == 204, sent.text
        assert await work(w, Scripted()) == 1
        assert [h["parsed_by"] for h in await consult(c, "rated flow")] == ["client"]
        assert await upload(c, V1)  # an ordinary upload still goes to the worker
