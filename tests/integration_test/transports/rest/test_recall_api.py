"""Recall, exploration, ontology and resource endpoints over HTTP."""

from typing import Any

import httpx

AGENT = {"X-Ontyra-Actor": "claude", "X-Ontyra-Actor-Kind": "agent"}
HUMAN = {"X-Ontyra-Actor": "owner", "X-Ontyra-Actor-Kind": "human"}
PROJECT = "file://m/home/x/proj"


async def propose(
    client: httpx.AsyncClient, kind: str, text: str, ref: str = "m", **fields: Any
) -> str:
    body = {"text": text, **fields}
    r = await client.post(
        "/v1/proposals",
        json={"ops": [{"op": "add", "ref": ref, "kind": kind, "fields": body}]},
        headers=AGENT,
    )
    assert r.status_code == 201, r.text
    return r.json()["created"][ref]


async def test_ontology_endpoints(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/v1/concepts", json={"label": "Linux", "aliases": ["gnu/linux"]}, headers=HUMAN
    )
    assert r.status_code == 201 and r.json()["id"] == "concept:linux"
    r = await client.post(
        "/v1/concepts", json={"label": "Ubuntu", "is_a": ["linux"]}, headers=HUMAN
    )
    assert r.json()["relations"][0]["relation"] == "is_a"
    assert (
        await client.post("/v1/concepts", json={"label": "linux"}, headers=HUMAN)
    ).status_code == 409
    found = (await client.get("/v1/concepts", params={"term": "GNU/Linux"}, headers=AGENT)).json()
    assert [c["id"] for c in found] == ["concept:linux"]
    one = (await client.get("/v1/concepts/ubuntu", headers=AGENT)).json()
    assert one["label"] == "Ubuntu"
    assert (await client.get("/v1/concepts/nope", headers=AGENT)).status_code == 404
    rel = await client.post(
        "/v1/concepts/relations",
        json={"source": "linux", "relation": "is_a", "target": "ubuntu"},
        headers=HUMAN,
    )
    assert rel.status_code == 409  # cycle


async def test_resources_endpoint(client: httpx.AsyncClient) -> None:
    r = await client.post("/v1/resources", json={"uri": "SSH://me@Host.com/", "kind": "account"})
    assert r.status_code == 201 and r.json()["uri"] == "ssh://me@host.com"
    assert (
        await client.post("/v1/resources", json={"uri": "ssh://me@host.com"})
    ).status_code == 409
    assert (await client.post("/v1/resources", json={"uri": "garbage"})).status_code == 422
    assert [x["uri"] for x in (await client.get("/v1/resources")).json()] == ["ssh://me@host.com"]


async def test_recall_briefing_and_check(client: httpx.AsyncClient) -> None:
    await client.post("/v1/concepts", json={"label": "Docker"}, headers=HUMAN)
    await propose(
        client,
        "directive",
        "never prune docker networks without asking the owner",
        strength="must",
        rule="x",
        polarity="avoid",
        about=["concept:docker"],
        anchors=[{"uri": PROJECT}],
    )
    ctx = {"uris": [f"{PROJECT}/src/a.py"], "session": "s1", "workspace": PROJECT}
    r = await client.post(
        "/v1/recall", json={"query": "clean up docker networks", "context": ctx}, headers=AGENT
    )
    assert r.status_code == 200, r.text
    pack = r.json()
    assert pack["silent"] is False and pack["must_follow"][0]["anchor"] == PROJECT
    assert "Must follow" in pack["rendered"] and pack["trace"].startswith("recall_trace:")
    # the same session does not get it twice, a briefing with redeliver does
    again = (
        await client.post(
            "/v1/recall", json={"query": "docker networks", "context": ctx}, headers=AGENT
        )
    ).json()
    assert again["silent"] is True
    ledger = (
        await client.get("/v1/deliveries", params={"workspace": PROJECT}, headers=AGENT)
    ).json()
    assert ledger["count"] == 1 and ledger["deliveries"][0]["session"] == "s1"
    assert (await client.delete("/v1/deliveries", headers=AGENT)).status_code == 422
    cleared = await client.delete(
        "/v1/deliveries", params={"session": "s1", "workspace": PROJECT}, headers=AGENT
    )
    assert cleared.status_code == 200 and cleared.json() == {"cleared": 1}
    replay = (
        await client.post(
            "/v1/recall", json={"query": "docker networks", "context": ctx}, headers=AGENT
        )
    ).json()
    assert replay["silent"] is False
    brief = (
        await client.post(
            "/v1/briefing",
            json={"context": ctx, "redeliver": True, "profile": "compact"},
            headers=AGENT,
        )
    ).json()
    assert [i["strength"] for i in brief["must_follow"]] == ["must"]
    check = (
        await client.post(
            "/v1/check", json={"intent": "docker network prune", "context": ctx}, headers=AGENT
        )
    ).json()
    assert check["verdict"] == "caution" and check["pack"]["path"] == "check"
    other = (
        await client.post(
            "/v1/briefing", json={"context": {"uris": ["file://m/else"]}}, headers=AGENT
        )
    ).json()
    assert other["silent"] is True


async def test_search_ask_overview_detail_neighbors(client: httpx.AsyncClient) -> None:
    await client.post("/v1/concepts", json={"label": "pytest"}, headers=HUMAN)
    mem = await propose(
        client,
        "fact",
        "pytest fixtures live in conftest",
        subject="concept:pytest",
        predicate="has",
        object="conftest",
        about=["concept:pytest"],
    )
    search = (
        await client.post("/v1/search", json={"query": "pytest fixtures"}, headers=AGENT)
    ).json()
    assert search["hits"][0]["memory"] == mem and search["facets"]["kind"] == {"fact": 1}
    ask = (
        await client.post(
            "/v1/ask", json={"question": "absence", "topic": "kubernetes"}, headers=AGENT
        )
    ).json()
    assert ask["answer"]["found"] == [] and "envelope" in ask["answer"]
    bad = await client.post("/v1/ask", json={"question": "applies_here"}, headers=AGENT)
    assert bad.status_code == 422
    ov = (await client.post("/v1/overview", json={}, headers=AGENT)).json()
    assert ov["counts"] == {"fact": 1} and ov["concepts"] == ["pytest (1)"]
    mid = mem.split(":", 1)[1]
    detail = (
        await client.get(
            f"/v1/memories/{mid}/detail",
            params=[("expand", "history"), ("expand", "links")],
            headers=AGENT,
        )
    ).json()
    assert detail["history"]["revisions"][0]["seq"] == 1 and detail["links"] == []
    nb = (await client.get("/v1/neighbors/concept/pytest", headers=AGENT)).json()
    assert nb["memories"][0]["memory"] == mem
    assert (await client.get("/v1/neighbors/memory/nope", headers=AGENT)).status_code == 404


async def test_recall_usage_counts_silent_and_repeated_calls_per_transport(
    client: httpx.AsyncClient,
) -> None:
    await propose(
        client, "directive", "run the linter before every commit", strength="must", rule="x"
    )
    ctx = {"uris": [f"{PROJECT}/src/a.py"], "session": "s1"}
    for query in ("lint before commit", "lint before commit", "what is the weather like"):
        await client.post("/v1/recall", json={"query": query, "context": ctx}, headers=AGENT)
    await client.post("/v1/recall", json={"query": "lint before commit"}, headers=AGENT)

    usage = (await client.get("/v1/recall/usage", headers=AGENT)).json()
    [row] = [r for r in usage["rows"] if r["path"] == "recall"]
    assert row["via"] == "rest" and row["calls"] == 4
    assert row["silent"] == row["no_match"] + row["not_applicable"] + row["already_delivered"] == 2
    assert row["already_delivered"] == 1  # the repeat in the same session
    assert row["repeated"] == 1 and row["without_session"] == 1


async def test_a_session_view_shows_what_was_delivered_and_what_was_used(
    client: httpx.AsyncClient,
) -> None:
    mem = await propose(
        client, "directive", "run the linter before every commit", strength="must", rule="x"
    )
    ctx = {"uris": [f"{PROJECT}/src/a.py"], "session": "s-view"}
    first = (
        await client.post(
            "/v1/recall", json={"query": "lint before commit", "context": ctx}, headers=AGENT
        )
    ).json()
    await client.post(
        "/v1/recall", json={"query": "what is the weather like", "context": ctx}, headers=AGENT
    )
    await client.post(
        "/v1/feedback",
        json={
            "memory": mem,
            "query": "lint before commit",
            "label": "applied",
            "trace": first["trace"],
            "session": "s-view",
        },
        headers=AGENT,
    )
    view = (await client.get("/v1/recall/sessions/s-view", headers=AGENT)).json()
    delivered, silent = view["calls"]
    assert delivered["query"] == "lint before commit" and delivered["via"] == "rest"
    assert delivered["items"][0]["text"] == "run the linter before every commit"
    assert delivered["items"][0]["feedback"] == "applied"
    assert silent["items"] == [] and silent["abstain"]
    assert (await client.get("/v1/recall/sessions/nobody", headers=AGENT)).json()["calls"] == []
    usage = (await client.get("/v1/recall/usage", headers=AGENT)).json()
    [row] = [r for r in usage["rows"] if r["path"] == "recall"]
    assert row["used"] == 1


async def test_a_preview_is_not_a_call_the_session_received(client: httpx.AsyncClient) -> None:
    """Looking at the answer spends nothing, so it must not count as pull either."""
    await propose(
        client,
        "directive",
        "read the ledger before clearing it",
        strength="must",
        rule="x",
        polarity="avoid",
        anchors=[{"uri": PROJECT}],
    )
    ctx = {"uris": [PROJECT], "session": "preview-s"}
    preview = {"query": "ledger", "context": ctx, "preview": True, "profile": "compact"}
    shown = (await client.post("/v1/recall", json=preview, headers=AGENT)).json()
    assert shown["preview"] is True and shown["silent"] is False
    view = (await client.get("/v1/recall/sessions/preview-s", headers=AGENT)).json()
    assert view["calls"] == []
    real = (
        await client.post("/v1/recall", json={"query": "ledger", "context": ctx}, headers=AGENT)
    ).json()
    assert real["silent"] is False
    usage = (await client.get("/v1/recall/usage", params={"days": 7}, headers=AGENT)).json()
    [row] = [r for r in usage["rows"] if r["path"] == "recall"]
    assert row["calls"] == 1 and row["repeated"] == 0


async def test_a_caller_may_say_how_it_was_called(client: httpx.AsyncClient) -> None:
    """A native tool over REST is a pull, not a hook's push; the counters keep them apart."""
    await propose(
        client,
        "directive",
        "the tool path is a pull",
        strength="must",
        rule="x",
        polarity="avoid",
        anchors=[{"uri": PROJECT}],
    )
    ctx = {"uris": [PROJECT], "session": "via-s"}
    tool = {**AGENT, "X-Ontyra-Via": "tool"}
    answer = await client.post("/v1/recall", json={"query": "pull", "context": ctx}, headers=tool)
    assert answer.status_code == 200 and answer.json()["silent"] is False
    usage = (await client.get("/v1/recall/usage", params={"days": 7}, headers=AGENT)).json()
    assert [row["via"] for row in usage["rows"]] == ["tool"]
    unknown = {**AGENT, "X-Ontyra-Via": "telepathy"}
    bad = await client.post("/v1/recall", json={"query": "pull", "context": ctx}, headers=unknown)
    assert bad.status_code == 422


async def test_silent_clarification(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/v1/recall",
        json={"query": "Where is the hatch on Zorion?", "infer_facts": "excerpt"},
        headers=AGENT,
    )
    assert response.status_code == 200
    pack = response.json()
    assert pack["silent"]
    info = pack["fact_resolution"]
    assert info["action"] == "clarify_subject"
    assert info["question"] and not info["available_predicates"]
