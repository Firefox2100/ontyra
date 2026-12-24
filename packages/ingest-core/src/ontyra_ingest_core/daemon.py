"""The daemon, over REST. Nothing else in this package knows its routes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

from ontyra_ingest_core.options import Options


class ApiError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


@dataclass
class Outcome:
    """What the daemon did with one proposal."""

    status: str  # committed | held | rejected | failed
    proposal: str | None = None
    findings: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    detail: str = ""


class Daemon:
    def __init__(self, settings: Options, client: httpx.AsyncClient | None = None) -> None:
        headers = {
            "X-Ontyra-Actor": settings.actor,
            "X-Ontyra-Actor-Kind": "agent",
            "X-Ontyra-Harness": "ontyra-ingest",
        }
        if settings.token:
            headers["Authorization"] = f"Bearer {settings.token.get_secret_value()}"
        self._space = settings.space
        self._client = client or httpx.AsyncClient(
            base_url=settings.url.rstrip("/"), headers=headers, timeout=60.0
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            return await self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise ApiError(0, f"cannot reach the daemon: {exc}") from exc

    async def health(self) -> None:
        response = await self._call("GET", "/health")
        if response.status_code != 200:
            raise ApiError(response.status_code, "the daemon is not healthy")

    async def find_concept(self, term: str) -> str | None:
        response = await self._call("GET", "/v1/concepts", params={"term": term})
        if response.status_code == 422:  # ambiguous term: not a safe subject
            return None
        _ok(response)
        found = response.json()
        return str(found[0]["id"]) if len(found) == 1 else None

    async def define_concept(
        self, label: str, is_a: list[str], definition: str | None, aliases: list[str] | None = None
    ) -> str:
        body: dict[str, Any] = {"label": label, "is_a": is_a, "value_type": "bool"}
        if aliases:
            body["aliases"] = aliases
        if definition:
            body["definition"] = definition
        response = await self._call("POST", "/v1/concepts", json=body)
        _ok(response)
        return str(response.json()["id"])

    async def server_extraction(self) -> bool:
        """Is a worker with an extraction model at work on this daemon?"""
        response = await self._call("GET", "/v1/documents/capabilities")
        _ok(response)
        return bool(response.json()["server_extraction"])

    async def upload(
        self,
        data: bytes,
        filename: str,
        *,
        extract: str,
        client_parsed: bool = False,
        document: str | None = None,
    ) -> dict[str, Any]:
        """A new document, or with `document` (its id) its next version."""
        path = f"/v1/documents/{document}/versions" if document else "/v1/documents"
        response = await self._call(
            "POST",
            path,
            params={
                "filename": filename,
                "extract": extract,
                "parse": "client" if client_parsed else "server",
            },
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        _ok(response)
        return response.json()

    async def document(self, document: str) -> dict[str, Any] | None:
        response = await self._call("GET", f"/v1/documents/{document}")
        if response.status_code == 404:
            return None
        _ok(response)
        return response.json()

    async def passages(self, document: str, version: int) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        while True:
            response = await self._call(
                "GET",
                f"/v1/documents/{document}/passages",
                params={"version": version, "offset": len(found), "limit": 500},
            )
            _ok(response)
            page: list[dict[str, Any]] = response.json()
            found += page
            if len(page) < 500:
                return found

    async def put_passages(
        self, document: str, version: int, config: str, passages: list[dict[str, Any]]
    ) -> None:
        response = await self._call(
            "PUT",
            f"/v1/documents/{document}/passages",
            params={"version": version},
            json={"config": config, "passages": passages},
        )
        _ok(response)

    async def reparse(
        self, document: str, version: int, *, extract: str, client_parsed: bool = False
    ) -> None:
        params: dict[str, Any] = {"version": version, "extract": extract}
        if client_parsed:
            params["parse"] = "client"
        response = await self._call("POST", f"/v1/documents/{document}/parse", params=params)
        _ok(response)

    async def submit(self, ops: list[dict[str, Any]], key: str, note: str) -> Outcome:
        body = {"ops": ops, "space": self._space, "idempotency_key": key, "note": note}
        response = await self._call("POST", "/v1/proposals", json=body)
        if response.status_code not in (201, 202, 422):
            return Outcome("failed", detail=_detail(response))
        data = response.json()
        status = {201: "committed", 202: "held", 422: "rejected"}[response.status_code]
        return Outcome(status, data.get("proposal"), data.get("findings") or [])

    async def memories(self, proposal: str) -> dict[str, str]:
        """The memories a committed proposal created, by the text of the op that created each
        (empty while it waits for review or if it was refused)."""
        response = await self._call("GET", f"/v1/proposals/{proposal.removeprefix('proposal:')}")
        if response.status_code == 404:
            return {}
        _ok(response)
        data: dict[str, Any] = response.json()
        result: dict[str, Any] = data.get("result") or {}
        created: dict[str, str] = result.get("created") or {}
        ops: list[dict[str, Any]] = data.get("ops") or []
        found: dict[str, str] = {}
        for i, op in enumerate(ops):
            memory = created.get(str(op.get("ref") or f"op{i}"))
            fields: dict[str, Any] = op.get("fields") or {}
            text = fields.get("text")
            if memory and isinstance(text, str):
                found[text] = memory
        return found

    async def check_source(
        self,
        uri: str,
        state: str,
        content_hash: str | None,
        texts: list[str] | None = None,
        note: str | None = None,
    ) -> int:
        """Report what was found at a source; returns the number of review tasks opened. `texts`
        limits it to the statements that no longer hold (else every one citing the source)."""
        body: dict[str, Any] = {"uri": uri, "state": state}
        if content_hash:
            body["content_hash"] = content_hash
        if texts is not None:
            body["texts"] = texts
        if note:
            body["note"] = note
        response = await self._call("POST", "/v1/sources/check", json=body)
        _ok(response)
        return int(response.json().get("tasks", 0))


def _detail(response: httpx.Response) -> str:
    try:
        return str(response.json().get("detail", response.text))
    except ValueError:
        return response.text[:300]


def _ok(response: httpx.Response) -> None:
    if response.status_code >= 400:
        raise ApiError(response.status_code, _detail(response))
