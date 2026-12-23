"""An account's own credentials and data over HTTP, the administrator's account tools, and the
deployment's public-facing switches."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from ontyra.app import create_rest_app
from ontyra.config import Settings

ADMIN = "admin-token-for-tests-0123456789abcdef"
PROPOSAL: dict[str, Any] = {
    "ops": [
        {
            "op": "add",
            "kind": "directive",
            "fields": {"text": "mine", "strength": "must", "rule": "mine", "scope": "universal"},
        }
    ]
}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@asynccontextmanager
async def daemon(
    tmp_path: Path, base: str = "http://test", **settings: Any
) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    values: dict[str, Any] = {
        "auth": {"multi_user": True, "admin_token": ADMIN},
        **settings,
    }
    cfg = Settings.model_validate(values)
    cfg.db.url = f"surrealkv://{tmp_path}/acct"
    cfg.db.namespace = cfg.db.database = "acct"
    cfg.policy.default = "auto_commit"
    cfg.ui.enabled = True
    app = create_rest_app(cfg)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base) as client,
    ):
        yield app, client


async def issue(
    c: httpx.AsyncClient, user: str, name: str, kind: str, **extra: Any
) -> dict[str, Any]:
    reply = await c.post(
        f"/v1/admin/users/{user}/credentials",
        json={"name": name, "kind": kind, **extra},
        headers=bearer(ADMIN),
    )
    assert reply.status_code == 201, reply.text
    return reply.json()


async def user(c: httpx.AsyncClient, name: str) -> tuple[dict[str, str], dict[str, str]]:
    await c.post("/v1/admin/users", json={"name": name}, headers=bearer(ADMIN))
    human = await issue(c, name, "human", "human")
    agent = await issue(c, name, "agent", "agent")
    return bearer(human["token"]), bearer(agent["token"])


async def test_an_account_sees_itself_and_manages_its_own_agent_credentials(tmp_path: Path) -> None:
    async with daemon(tmp_path) as (_, c):
        human, agent = await user(c, "alice")
        me = (await c.get("/v1/account", headers=human)).json()
        assert me["name"] == "alice" and me["credential"]["name"] == "human"
        made = await c.post(
            "/v1/account/credentials",
            json={"name": "codex", "harness": "codex", "expires_in_days": 30},
            headers=human,
        )
        assert made.status_code == 201
        cred = made.json()["credential"]
        assert cred["kind"] == "agent" and cred["expires_at"] is not None
        listed = (await c.get("/v1/account/credentials", headers=human)).json()
        assert {x["name"] for x in listed} == {"human", "agent", "codex"}
        assert "token_hash" not in str(listed) and made.json()["token"] not in str(listed)
        rotated = await c.post(
            f"/v1/account/credentials/{cred['id'].split(':')[1]}/rotate", headers=human
        )
        assert rotated.status_code == 200 and rotated.json()["token"] != made.json()["token"]
        assert (await c.get("/v1/account", headers=bearer(made.json()["token"]))).status_code == 401
        new = bearer(rotated.json()["token"])
        assert (await c.get("/v1/account", headers=new)).status_code == 200
        new_id = rotated.json()["credential"]["id"].split(":")[1]
        assert (
            await c.post(f"/v1/account/credentials/{new_id}/revoke", headers=human)
        ).status_code == 200
        assert (await c.get("/v1/account", headers=new)).status_code == 401
        # an agent can read who it is but cannot mint credentials
        assert (await c.get("/v1/account", headers=agent)).status_code == 200
        denied = await c.post("/v1/account/credentials", json={"name": "x"}, headers=agent)
        assert denied.status_code == 403


async def test_a_person_cannot_issue_themselves_a_human_credential_or_touch_anothers(
    tmp_path: Path,
) -> None:
    async with daemon(tmp_path) as (_, c):
        alice, _ = await user(c, "alice")
        bob, _ = await user(c, "bob")
        asked = await c.post(
            "/v1/account/credentials", json={"name": "more", "kind": "human"}, headers=alice
        )
        assert asked.status_code == 403
        bobs = (await c.get("/v1/account/credentials", headers=bob)).json()[0]["id"].split(":")[1]
        for action in ("revoke", "rotate"):
            r = await c.post(f"/v1/account/credentials/{bobs}/{action}", headers=alice)
            assert r.status_code == 404  # someone else's credential does not exist for alice
        assert (await c.get("/v1/account", headers=bob)).status_code == 200  # untouched


async def test_an_account_exports_its_own_data_and_only_its_own(tmp_path: Path) -> None:
    async with daemon(tmp_path) as (_, c):
        alice, _ = await user(c, "alice")
        bob, _ = await user(c, "bob")
        assert (await c.post("/v1/proposals", json=PROPOSAL, headers=alice)).status_code == 201
        document = (await c.get("/v1/account/export", headers=alice)).json()
        assert document["account"]["name"] == "alice" and len(document["memories"]) == 1
        assert "token_hash" not in str(document)
        theirs = (await c.get("/v1/account/export", headers=bob)).json()
        assert theirs["memories"] == []
        audited = (
            await c.get("/v1/admin/audit?action=account.export", headers=bearer(ADMIN))
        ).json()
        assert {e["by_user"] for e in audited} == {"alice", "bob"}


async def test_the_administrator_retires_an_account_and_reads_the_audit_trail(
    tmp_path: Path,
) -> None:
    async with daemon(tmp_path) as (_, c):
        alice, agent = await user(c, "alice")
        admin = bearer(ADMIN)
        assert (await c.post("/v1/proposals", json=PROPOSAL, headers=alice)).status_code == 201
        exported = await c.get("/v1/admin/users/alice/export", headers=admin)
        assert exported.status_code == 200 and len(exported.json()["memories"]) == 1
        retired = await c.post("/v1/admin/users/alice/retire", headers=admin)
        assert retired.status_code == 200 and retired.json()["disabled"] is True
        assert (await c.get("/v1/account", headers=alice)).status_code == 401
        assert (await c.get("/v1/account", headers=agent)).status_code == 401
        assert (await c.post("/v1/admin/users/admin/retire", headers=admin)).status_code == 422
        trail = (await c.get("/v1/admin/audit?limit=200", headers=admin)).json()
        actions = [e["action"] for e in trail]
        for expected in ("user.create", "credential.issue", "user.retire", "account.export"):
            assert expected in actions
        assert ADMIN not in str(trail)
        # the trail itself is for administrators
        other, _ = await user(c, "carol")
        assert (await c.get("/v1/admin/audit", headers=other)).status_code == 403
        assert (await c.post("/v1/admin/users/carol/retire", headers=other)).status_code == 403


async def test_an_admin_links_an_external_identity_by_subject(tmp_path: Path) -> None:
    async with daemon(tmp_path) as (_, c):
        await user(c, "alice")
        admin = bearer(ADMIN)
        link = await c.post(
            "/v1/admin/users/alice/identities",
            json={"subject": "sub-1", "issuer": "https://id.test"},
            headers=admin,
        )
        assert link.status_code == 201
        again = await c.post(
            "/v1/admin/users/alice/identities",
            json={"subject": "sub-1", "issuer": "https://id.test"},
            headers=admin,
        )
        assert again.status_code == 409
        missing_issuer = await c.post(
            "/v1/admin/users/alice/identities", json={"subject": "sub-2"}, headers=admin
        )
        assert missing_issuer.status_code == 422  # OIDC is not configured: say which issuer
        listed = (await c.get("/v1/admin/identities", headers=admin)).json()
        assert [i["subject"] for i in listed] == ["sub-1"]
        gone = await c.delete(
            f"/v1/admin/identities/{listed[0]['id'].split(':')[1]}", headers=admin
        )
        assert gone.status_code == 204
        assert (await c.get("/v1/admin/identities", headers=admin)).json() == []


async def test_credential_limits_answer_429(tmp_path: Path) -> None:
    async with daemon(tmp_path, limits={"max_credentials": 2}) as (_, c):
        await c.post("/v1/admin/users", json={"name": "alice"}, headers=bearer(ADMIN))
        await issue(c, "alice", "one", "human")
        await issue(c, "alice", "two", "agent")
        over = await c.post(
            "/v1/admin/users/alice/credentials",
            json={"name": "three", "kind": "agent"},
            headers=bearer(ADMIN),
        )
        assert over.status_code == 429 and "limit" in over.json()["detail"]


async def test_the_scan_cooldown_answers_429_with_retry_after(tmp_path: Path) -> None:
    async with daemon(tmp_path, limits={"scan_cooldown_seconds": 120}) as (_, c):
        alice, _ = await user(c, "alice")
        first = await c.post("/v1/consolidation/scan", json={}, headers=alice)
        assert first.status_code == 200
        second = await c.post("/v1/consolidation/scan", json={}, headers=alice)
        assert second.status_code == 429 and int(second.headers["retry-after"]) > 0


async def test_a_credential_with_an_expiry_in_the_past_never_authenticates(tmp_path: Path) -> None:
    async with daemon(tmp_path) as (app, c):
        await c.post("/v1/admin/users", json={"name": "alice"}, headers=bearer(ADMIN))
        short = await issue(c, "alice", "short", "human", expires_in_days=1)
        assert (await c.get("/v1/account", headers=bearer(short["token"]))).status_code == 200
        zero = await c.post(
            "/v1/admin/users/alice/credentials",
            json={"name": "bad", "kind": "human", "expires_in_days": 0},
            headers=bearer(ADMIN),
        )
        assert zero.status_code == 422
        # the clock the service uses is the real one here: move the stored expiry back instead
        from datetime import UTC, datetime, timedelta

        from ontyra.models import RecordId
        from ontyra.ports import Update

        services = app.state.services
        cred_id = RecordId("credential", short["credential"]["id"].split(":")[1])
        await services.auth.store.apply(
            [Update(cred_id, {"expires_at": datetime.now(UTC) - timedelta(seconds=1)})]
        )
        assert (await c.get("/v1/account", headers=bearer(short["token"]))).status_code == 401


async def test_the_console_issues_a_token_once_and_hides_administration_from_others(
    tmp_path: Path,
) -> None:
    async with daemon(tmp_path, base="http://127.0.0.1:8787") as (_, c):
        origin = {"Origin": "http://127.0.0.1:8787"}
        await user(c, "alice")
        human = (await issue(c, "alice", "console", "human"))["token"]
        assert (await c.post("/ui/login", data={"token": human}, headers=origin)).status_code == 303
        page = await c.get("/ui/account")
        assert page.status_code == 200 and "alice" in page.text and "Audit trail" not in page.text
        made = await c.post(
            "/ui/account/credentials", data={"name": "claude-code", "days": "7"}, headers=origin
        )
        assert made.status_code == 200 and "ont_" in made.text
        assert made.headers["cache-control"] == "no-store"
        again = await c.get("/ui/account")
        assert "ont_" not in again.text and "claude-code" in again.text  # only the hint remains
        # an ordinary account cannot reach the administrator's actions
        forbidden = await c.post("/ui/account/users", data={"name": "mallory"}, headers=origin)
        assert forbidden.status_code == 403
        export = await c.get("/ui/account/export")
        assert export.status_code == 200 and export.json()["account"]["name"] == "alice"


async def test_the_api_docs_are_served_locally_and_absent_when_public(tmp_path: Path) -> None:
    async with daemon(tmp_path) as (_, c):
        assert (await c.get("/openapi.json")).status_code == 200
        assert (await c.get("/docs")).status_code == 200
    async with daemon(
        tmp_path / "public",
        server={"deployment": "public"},
        ui={"enabled": False},
    ) as (_, c):
        for path in ("/openapi.json", "/docs", "/redoc"):
            assert (await c.get(path)).status_code == 404  # no documentation is served at all
        assert (await c.get("/health")).status_code == 200


@pytest.mark.parametrize("days", ["30d", "-5", "0", "1.5"])
async def test_the_console_refuses_a_mistyped_expiry(tmp_path: Path, days: str) -> None:
    async with daemon(tmp_path, base="http://localhost") as (_, c):
        origin = {"origin": "http://localhost"}
        signed_in = await c.post("/ui/login", data={"token": ADMIN}, headers=origin)
        assert signed_in.status_code == 303
        reply = await c.post(
            "/ui/account/credentials", data={"name": "typo", "days": days}, headers=origin
        )
        assert reply.status_code == 422
        listed = await c.get("/v1/account/credentials", headers=bearer(ADMIN))
        assert "typo" not in {x["name"] for x in listed.json()}
