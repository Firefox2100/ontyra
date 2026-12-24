"""One user's data never reaches another: every route that reads or changes memory, called as a
second user with the first user's ids and words, must come back without a trace of them.

The sweep is driven by the app's own route table, so a new route that is not classified below
fails the test (add it to READS, BY_ID or ADMIN)."""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest

from ontyra.app import create_rest_app
from ontyra.config import Settings
from ontyra.models.policy import PolicyRule

ADMIN = "admin-token-for-sweep-0123456789abcdef"
WORKER = "worker-token-for-sweep-0123456789abcdef"
SECRET = "zephyrquartz-owner-secret"  # a word nobody else could have written
PENDING = "pending-xylophone-owner-secret"


# Routes the sweep calls as a second user (the others are listed in EXEMPT).
SWEPT = {
    f"{m} /v1{p}"
    for m, p in [
        ("GET", "/memories"),
        ("GET", "/memories/{memory_id}"),
        ("GET", "/memories/{memory_id}/history"),
        ("GET", "/memories/{memory_id}/detail"),
        ("GET", "/memories/{memory_id}/shared"),
        ("PUT", "/memories/{memory_id}/share"),
        ("DELETE", "/memories/{memory_id}/share/{recipient}"),
        ("GET", "/shares/incoming"),
        ("GET", "/shares/outgoing"),
        ("POST", "/shares/{memory_id}/accept"),
        ("DELETE", "/shares/{memory_id}"),
        ("GET", "/documents"),
        ("POST", "/documents"),
        ("GET", "/documents/{document_id}"),
        ("GET", "/documents/{document_id}/content"),
        ("POST", "/documents/{document_id}/versions"),
        ("DELETE", "/documents/{document_id}"),
        ("GET", "/documents/{document_id}/passages"),
        ("POST", "/documents/{document_id}/parse"),
        ("PUT", "/documents/{document_id}/passages"),
        ("GET", "/documents/capabilities"),
        ("GET", "/neighbors/{table}/{item_id}"),
        ("GET", "/proposals"),
        ("POST", "/proposals"),
        ("GET", "/proposals/{proposal_id}"),
        ("POST", "/proposals/{proposal_id}/approve"),
        ("POST", "/proposals/{proposal_id}/reject"),
        ("POST", "/proposals/{proposal_id}/amend"),
        ("POST", "/proposals/{proposal_id}/withdraw"),
        ("POST", "/proposals/{proposal_id}/request-changes"),
        ("POST", "/recall"),
        ("POST", "/briefing"),
        ("POST", "/check"),
        ("GET", "/deliveries"),
        ("DELETE", "/deliveries"),
        ("POST", "/search"),
        ("POST", "/ask"),
        ("POST", "/overview"),
        ("POST", "/consolidation/scan"),
        ("GET", "/feedback"),
        ("GET", "/feedback/summary"),
        ("POST", "/feedback"),
        ("POST", "/feedback/{feedback_id}/retract"),
        ("GET", "/reranker"),
        ("GET", "/tasks"),
        ("GET", "/tasks/{task_id}"),
        ("POST", "/tasks/{task_id}/claim"),
        ("POST", "/tasks/{task_id}/release"),
        ("POST", "/tasks/{task_id}/complete"),
        ("POST", "/tasks/{task_id}/resolve"),
    ]
}
# Global by design (the ontology and resources are shared, written with `global_write`: see
# test_auth_api), the admin API, and calls that only ever act on the caller's own owner.
EXEMPT = (
    "/v1/jobs",  # the ingestion worker's credential only
    "/v1/concepts",
    "/v1/resources",
    "/v1/ontology",
    "/v1/admin",
    "/v1/account",  # the caller's own account only: see test_account_api for the cross-account checks
    "/v1/episodes",
    "/v1/tasks/detect",
    "/v1/reranker/train",
)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@asynccontextmanager
async def daemon(
    tmp_path: Path, engine: Literal["legacy", "fusion"] = "legacy"
) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    auth = {"multi_user": True, "admin_token": ADMIN, "worker_token": WORKER}
    settings = Settings(_env_file=None, auth=auth)  # type: ignore[call-arg, arg-type]
    settings.db.url = f"surrealkv://{tmp_path}/sweep"
    settings.db.namespace = settings.db.database = "sweep"
    settings.policy.default = "review"
    settings.recall.engine = engine
    settings.policy.rules = [PolicyRule(actor_kinds=["human"], decision="auto_commit")]
    settings.mcp.enabled = False
    settings.ui.enabled = True
    app = create_rest_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield app, client


async def account(c: httpx.AsyncClient, user: str) -> tuple[dict[str, str], dict[str, str]]:
    """A user with a human credential and an agent credential (whose writes wait for review)."""
    admin = bearer(ADMIN)
    assert (await c.post("/v1/admin/users", json={"name": user}, headers=admin)).status_code == 201
    out: list[dict[str, str]] = []
    for kind in ("human", "agent"):
        r = await c.post(
            f"/v1/admin/users/{user}/credentials", json={"name": kind, "kind": kind}, headers=admin
        )
        assert r.status_code == 201
        out.append(bearer(r.json()["token"]))
    return out[0], out[1]


def leaks(reply: httpx.Response, sent: Any) -> bool:
    """Does the reply carry the secret words, apart from echoing what the caller sent?"""
    text = reply.text
    for value in sorted(strings(sent), key=len, reverse=True):
        text = text.replace(value, "")
    return SECRET in text or PENDING in text


def strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in strings(v)]  # type: ignore[misc]
    if isinstance(value, list):
        return [s for v in value for s in strings(v)]  # type: ignore[misc]
    return []


def directive(text: str) -> dict[str, Any]:
    return {
        "ops": [
            {
                "op": "add",
                "ref": "m",
                "kind": "directive",
                "fields": {"text": text, "strength": "must", "rule": text, "scope": "universal"},
            }
        ]
    }


async def test_a_second_user_sees_nothing_of_the_first(tmp_path: Path) -> None:
    async with daemon(tmp_path) as (app, c):
        (alice, alice_agent), (bob, _) = await account(c, "alice"), await account(c, "bob")

        # alice's data: a committed memory, a pending proposal, an episode, a recall trace, a task
        made = await c.post("/v1/proposals", json=directive(f"Always use {SECRET}."), headers=alice)
        assert made.status_code == 201, made.text
        memory = made.json()["created"]["m"]
        waiting = await c.post(
            "/v1/proposals",
            json=directive(PENDING),
            headers=alice_agent,
        )
        assert waiting.status_code == 202, waiting.text
        proposal = made.json()["proposal"]
        pending = waiting.json()["proposal"]
        episode = await c.post(
            "/v1/episodes",
            json={"session": "s1", "role": "user", "content": f"about {SECRET}"},
            headers=alice,
        )
        assert episode.status_code == 201
        recalled = await c.post(
            "/v1/recall",
            json={"query": f"what about {SECRET}", "context": {"session": "s1"}},
            headers=alice,
        )
        assert recalled.status_code == 200 and SECRET in recalled.text  # alice does see her own
        uploaded = await c.post(
            "/v1/documents",
            params={"filename": f"{SECRET}.txt"},
            content=SECRET.encode(),
            headers={**alice, "Content-Type": "application/octet-stream"},
        )
        assert uploaded.status_code == 201, uploaded.text
        document = uploaded.json()["document"]["id"]
        worker = {"Authorization": f"Bearer {WORKER}"}
        job = (await c.post("/v1/jobs/claim", json={"worker": "w"}, headers=worker)).json()
        delivered = await c.post(
            f"/v1/jobs/{job['job']}/passages",
            json={"lease": job["lease"], "config": "t", "passages": [{"text": SECRET}]},
            headers=worker,
        )
        assert delivered.status_code == 204, delivered.text
        found = await c.post("/v1/consult", json={"query": SECRET}, headers=alice)
        assert found.json()["passages"], "the seed must cover passages"
        # the job routes are the worker's alone
        for headers in (alice, bob):
            refused = await c.post("/v1/jobs/claim", json={"worker": "w"}, headers=headers)
            assert refused.status_code == 401, refused.text
        trace = recalled.json().get("trace")
        assert trace  # the seed must cover traces, or the sweep proves nothing about them
        given = await c.post(
            "/v1/feedback", json={"memory": memory, "query": "q", "label": "helpful"}, headers=alice
        )
        assert given.status_code == 201, given.text
        feedback = given.json()["id"]
        await c.post("/v1/tasks/detect", headers=alice)
        tasks = (await c.get("/v1/tasks", headers=alice)).json()
        assert tasks, "the seed must cover tasks"
        mine = {memory, proposal, pending, episode.json()["id"]} | {t["id"] for t in tasks}
        mine |= {trace, document}

        # what bob may read
        context = {"context": {"session": "s2"}}
        for method, path, body in [
            ("GET", "/v1/memories", None),
            ("GET", "/v1/memories?status=superseded", None),
            ("GET", "/v1/proposals", None),
            ("GET", "/v1/shares/incoming", None),
            ("GET", "/v1/shares/outgoing", None),
            ("GET", "/v1/tasks", None),
            ("GET", "/v1/documents", None),
            ("GET", "/v1/documents/capabilities", None),
            ("GET", "/v1/feedback", None),
            ("GET", "/v1/feedback/summary", None),
            ("GET", "/v1/reranker", None),
            ("GET", "/v1/deliveries?session=s1", None),
            ("GET", "/v1/recall/sessions/s1", None),
            ("GET", "/v1/recall/usage", None),
            ("DELETE", "/v1/deliveries?session=s1", None),
            ("GET", "/v1/ontology/changes", None),
            ("POST", "/v1/recall", {"query": SECRET, **context}),
            ("POST", "/v1/recall", {"query": f"always use {SECRET}", "redeliver": True, **context}),
            ("POST", "/v1/briefing", context),
            ("POST", "/v1/check", {"intent": f"deploy {SECRET}", **context}),
            ("POST", "/v1/search", {"query": SECRET, **context}),
            ("POST", "/v1/search", {"query": PENDING, **context}),
            ("POST", "/v1/consult", {"query": SECRET}),
            ("POST", "/v1/overview", context),
            ("POST", "/v1/consolidation/scan", {}),
            ("POST", "/v1/ask", {"question": "absence", "topic": SECRET, **context}),
            ("POST", "/v1/ask", {"question": "as_of", "at": "2100-01-01T00:00:00Z", **context}),
            (
                "POST",
                "/v1/ask",
                {"question": "changes_since", "since": "2000-01-01T00:00:00Z", **context},
            ),
            ("POST", "/v1/ask", {"question": "conflicts", **context}),
        ]:
            r = await c.request(method, path, json=body, headers=bob)
            assert r.status_code < 500, (path, r.status_code, r.text)
            assert not leaks(r, body), (method, path, r.text[:300])
            if path in ("/v1/search", "/v1/consult"):  # a match would echo the query
                assert r.json()["passages"] == [], (path, r.text[:300])
            if r.status_code == 200 and path in ("/v1/memories", "/v1/proposals", "/v1/tasks"):
                assert not any(i in r.text for i in mine), (path, r.text[:300])

        # what bob may not touch, by id
        ids = {"memory": memory, "proposal": proposal, "pending": pending, "episode": mine - set()}
        bare = lambda rid: rid.split(":", 1)[1]  # noqa: E731
        calls: list[tuple[str, str, Any]] = [
            ("GET", f"/v1/memories/{bare(memory)}", None),
            ("GET", f"/v1/memories/{bare(memory)}/history", None),
            ("GET", f"/v1/memories/{bare(memory)}/detail?expand=revisions", None),
            ("GET", f"/v1/memories/{bare(memory)}/shared", None),
            ("PUT", f"/v1/memories/{bare(memory)}/share", {"recipient": "bob"}),
            ("DELETE", f"/v1/memories/{bare(memory)}/share/bob", None),
            ("POST", f"/v1/shares/{bare(memory)}/accept", {"revision": "fact_rev:unknown"}),
            ("DELETE", f"/v1/shares/{bare(memory)}", None),
            ("GET", f"/v1/neighbors/memory/{bare(memory)}", None),
            ("GET", f"/v1/documents/{bare(document)}", None),
            ("GET", f"/v1/documents/{bare(document)}/content", None),
            ("DELETE", f"/v1/documents/{bare(document)}", None),
            ("GET", f"/v1/documents/{bare(document)}/passages", None),
            ("POST", f"/v1/documents/{bare(document)}/parse", None),
            (
                "PUT",
                f"/v1/documents/{bare(document)}/passages?version=1",
                {"config": "bob", "passages": [{"text": "bob"}]},
            ),
            ("GET", f"/v1/proposals/{bare(pending)}", None),
            ("POST", f"/v1/proposals/{bare(pending)}/approve", {}),
            ("POST", f"/v1/proposals/{bare(pending)}/reject", {"reason": "no"}),
            ("POST", f"/v1/proposals/{bare(pending)}/withdraw", {}),
            ("POST", f"/v1/proposals/{bare(pending)}/amend", directive("changed by bob")),
            ("POST", f"/v1/proposals/{bare(pending)}/request-changes", {"comment": "no"}),
            ("POST", "/v1/ask", {"question": "supersession_chain", "memory": memory, **context}),
            ("POST", "/v1/ask", {"question": "applies_here", "memory": memory, **context}),
            ("POST", "/v1/ask", {"question": "prerequisites_of", "memory": memory, **context}),
            ("POST", "/v1/feedback", {"memory": memory, "query": "x", "label": "wrong"}),
            ("POST", f"/v1/feedback/{bare(feedback)}/retract", {}),
        ]
        calls.append(("POST", "/v1/ask", {"question": "explain", "trace": trace, **context}))
        for task in tasks:
            tid = bare(task["id"])
            calls += [
                ("GET", f"/v1/tasks/{tid}", None),
                ("POST", f"/v1/tasks/{tid}/claim", {}),
                ("POST", f"/v1/tasks/{tid}/complete", {"decision": "keep"}),
                ("POST", f"/v1/tasks/{tid}/release", {}),
                ("POST", f"/v1/tasks/{tid}/resolve", {"decision": "retract"}),
            ]
        for method, path, body in calls:
            r = await c.request(method, path, json=body, headers=bob)
            assert 400 <= r.status_code < 500, (method, path, r.status_code, r.text[:300])
            assert not leaks(r, body), (method, path, r.text[:300])

        added = await c.post(
            f"/v1/documents/{bare(document)}/versions",
            params={"filename": "bob.txt"},
            content=b"bob",
            headers={**bob, "Content-Type": "application/octet-stream"},
        )
        assert added.status_code == 404, added.text

        # and bob cannot change alice's memory by proposing about it
        for op in (
            {"op": "retract", "memory": memory, "reason": "bob says so"},
            {
                "op": "revise",
                "target": memory,
                "fields": {"text": "bob", "strength": "must", "rule": "bob"},
            },
            {"op": "supersede", "new": memory, "target": memory, "reason_code": "outdated"},
        ):
            r = await c.post("/v1/proposals", json={"ops": [op]}, headers=bob)
            assert r.status_code in (404, 422), (op["op"], r.status_code, r.text[:300])

        # every route is either swept above or global / own-data-only by design
        for route in app.routes:
            path = getattr(route, "path", "")
            if not path.startswith("/v1/") or path.startswith(EXEMPT):
                continue
            for method in set(getattr(route, "methods", ())) - {"HEAD"}:
                assert f"{method} {path}" in SWEPT, f"{method} {path}: not in the isolation sweep"

        # alice's data is intact and still hers
        still = await c.get(f"/v1/memories/{bare(memory)}", headers=alice)
        assert still.status_code == 200 and SECRET in still.text
        kept = await c.get(f"/v1/documents/{bare(document)}/content", headers=alice)
        assert kept.status_code == 200 and kept.content == SECRET.encode()
        alice_ledger = await c.get("/v1/deliveries", params={"session": "s1"}, headers=alice)
        assert alice_ledger.status_code == 200 and alice_ledger.json()["count"] == 1
        assert ids and re.search(SECRET, still.text)


async def test_credential_revocation_blocks_warm_recall_and_direct_reads(tmp_path: Path) -> None:
    async with daemon(tmp_path) as (_, c):
        alice, alice_agent = await account(c, "alice")
        made = await c.post("/v1/proposals", json=directive(f"Always use {SECRET}."), headers=alice)
        assert made.status_code == 201, made.text
        memory = made.json()["created"]["m"].split(":", 1)[1]
        lookup = f"/v1/memories/{memory}"
        query = {"query": f"what about {SECRET}", "context": {"session": "s1"}, "preview": True}
        admin = bearer(ADMIN)
        listed = await c.get("/v1/admin/credentials", params={"user": "alice"}, headers=admin)
        assert listed.status_code == 200, listed.text
        credential = next(row for row in listed.json() if row["name"] == "agent")
        key = credential["id"].split(":", 1)[1]

        for reply in (
            await c.get(lookup, headers=alice_agent),
            await c.post("/v1/recall", json=query, headers=alice_agent),
        ):
            assert reply.status_code == 200 and SECRET in reply.text

        revoked = await c.post(f"/v1/admin/credentials/{key}/revoke", headers=admin)
        assert revoked.status_code == 200, revoked.text
        for reply in (
            await c.get(lookup, headers=alice_agent),
            await c.post("/v1/recall", json=query, headers=alice_agent),
        ):
            assert reply.status_code == 401 and SECRET not in reply.text

        still = await c.post("/v1/recall", json=query, headers=alice)
        assert still.status_code == 200 and SECRET in still.text


@pytest.mark.parametrize("engine", ["legacy", "fusion"])
async def test_revision_grant_is_revocable_and_does_not_share_history(
    tmp_path: Path, engine: Literal["legacy", "fusion"]
) -> None:
    async with daemon(tmp_path, engine) as (app, c):
        alice, alice_agent = await account(c, "alice")
        bob, bob_agent = await account(c, "bob")
        outsider, _ = await account(c, "outsider")
        made = await c.post("/v1/proposals", json=directive(f"Always use {SECRET}."), headers=alice)
        assert made.status_code == 201, made.text
        memory = made.json()["created"]["m"]
        route = f"/v1/memories/{memory.split(':', 1)[1]}"
        share = {"recipient": "bob"}
        assert (await c.get(f"{route}/shared", headers=bob)).status_code == 404
        assert (await c.put(f"{route}/share", json=share, headers=alice_agent)).status_code == 403
        other = await c.post(
            "/v1/proposals", json=directive(f"Never record {SECRET} in logs."), headers=alice
        )
        assert other.status_code == 201, other.text
        other_memory = other.json()["created"]["m"]
        shared_query = {"query": SECRET, "shared_only": True}
        granted = await c.put(f"{route}/share", json=share, headers=alice)
        assert granted.status_code == 204, granted.text

        for recipient in (bob, bob_agent):
            visible = await c.get(f"{route}/shared", headers=recipient)
            assert visible.status_code == 200 and SECRET in visible.json()["text"]
            assert visible.headers["Cache-Control"] == "no-store"
            assert set(visible.json()) == {"memory", "revision", "kind", "text"}
        assert (await c.get(f"{route}/shared", headers=outsider)).status_code == 404
        unaccepted = await c.post("/v1/search", json=shared_query, headers=bob_agent)
        assert unaccepted.status_code == 200 and not unaccepted.json()["hits"]
        offered = (await c.get("/v1/shares/incoming", headers=bob)).json()
        accept = f"/v1/shares/{memory}/accept"
        body = {"revision": offered[0]["revision"]}
        assert (await c.post(accept, json=body, headers=bob_agent)).status_code == 403
        assert (await c.post(accept, json=body, headers=bob)).status_code == 204
        search = await c.post("/v1/search", json=shared_query, headers=bob_agent)
        assert search.status_code == 200 and search.headers["Cache-Control"] == "no-store"
        assert [hit["memory"] for hit in search.json()["hits"]] == [memory]
        shared_pack = await c.post("/v1/recall", json=shared_query, headers=bob_agent)
        assert shared_pack.status_code == 200
        assert shared_pack.headers["Cache-Control"] == "no-store"
        assert [item["memory"] for item in shared_pack.json()["context"]] == [memory]
        assert shared_pack.json()["trace"] is None and other_memory not in shared_pack.text
        assert not shared_pack.json()["must_follow"]
        for path in (route, f"{route}/history", f"{route}/detail?expand=revisions"):
            assert (await c.get(path, headers=bob)).status_code == 404
        neighbors = await c.get(f"/v1/neighbors/memory/{memory.split(':', 1)[1]}", headers=bob)
        assert neighbors.status_code == 404
        pack = await c.post("/v1/recall", json={"query": SECRET, "gate": False}, headers=bob)
        assert pack.status_code == 200 and pack.json()["silent"]
        owner_pack = await c.post(
            "/v1/recall", json={"query": SECRET, "gate": False}, headers=alice
        )
        trace = owner_pack.json()["trace"]
        assert trace
        explained = await c.post(
            "/v1/ask", json={"question": "explain", "trace": trace}, headers=bob
        )
        assert explained.status_code == 404

        own = await c.post("/v1/proposals", json=directive(f"Check {SECRET} first."), headers=bob)
        assert own.status_code == 201, own.text
        owned = own.json()["created"]["m"]
        combined_query = {"query": SECRET, "include_shared": True}
        combined_search = await c.post("/v1/search", json=combined_query, headers=bob_agent)
        assert combined_search.status_code == 200, combined_search.text
        assert combined_search.headers["Cache-Control"] == "no-store"
        assert [hit["memory"] for hit in combined_search.json()["hits"]] == [owned, memory]
        combined_pack = await c.post("/v1/recall", json=combined_query, headers=bob_agent)
        assert combined_pack.status_code == 200, combined_pack.text
        assert combined_pack.headers["Cache-Control"] == "no-store"
        assert combined_pack.json()["trace"]
        assert [item["memory"] for item in combined_pack.json()["must_follow"]] == [owned]
        assert [item["memory"] for item in combined_pack.json()["context"]] == [memory]

        revoked = await c.delete(f"{route}/share/bob", headers=alice)
        assert revoked.status_code == 204, revoked.text
        assert (await c.get(f"{route}/shared", headers=bob_agent)).status_code == 404
        search = await c.post("/v1/search", json=shared_query, headers=bob_agent)
        assert search.status_code == 200 and not search.json()["hits"]
        shared_pack = await c.post("/v1/recall", json=shared_query, headers=bob_agent)
        assert shared_pack.status_code == 200 and shared_pack.json()["silent"]
        assert memory not in shared_pack.text and SECRET not in shared_pack.text
        for endpoint in ("search", "recall"):
            result = await c.post(f"/v1/{endpoint}", json=combined_query, headers=bob_agent)
            assert result.status_code == 200, result.text
            assert owned in result.text and memory not in result.text
        events = await app.state.services.audit.events(action="memory.revoke")
        assert [(event.by_user, event.target) for event in events] == [("alice", memory)]
        assert (await c.put(f"{route}/share", json=share, headers=alice)).status_code == 204
        revised = await c.post(
            f"{route}/correct", json={"fields": {"text": "new private text"}}, headers=alice
        )
        assert revised.status_code == 200, revised.text
        assert (await c.get(f"{route}/shared", headers=bob)).status_code == 404
