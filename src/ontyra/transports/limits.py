"""A request body cap, the first thing every request meets (REST, MCP, console).

The edge normally limits bodies; this is the same rule inside the daemon, so a loopback client
or a misconfigured proxy cannot make it buffer an unbounded request. Pure ASGI: the declared
`Content-Length` is checked up front, and bytes are counted as they stream in for chunked bodies.
"""

from __future__ import annotations

import json
import re
from collections.abc import MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]


class BodyTooLarge(Exception):
    pass


_UPLOAD = re.compile(
    r"/v1/(documents(/[^/]+/versions)?|jobs/[^/]+/(passages|state)|documents/[^/]+/passages)"
)


class BodyLimitMiddleware:
    def __init__(self, app: Any, max_bytes: int, upload_bytes: int = 0) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.upload_bytes = upload_bytes  # a whole file, or the text read from one

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        limit = self.max_bytes
        if (
            scope["type"] == "http"
            and scope.get("method") in ("POST", "PUT")
            and _UPLOAD.fullmatch(scope.get("path", ""))
        ):
            limit = max(limit, self.upload_bytes) if limit > 0 else limit
        if scope["type"] != "http" or limit <= 0:
            await self.app(scope, receive, send)
            return
        for key, value in scope.get("headers", []):
            if key == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = 0
                if declared > limit:
                    await self._refuse(send, limit)
                    return
        seen = 0
        started = False

        async def counted() -> Any:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise BodyTooLarge
            return message

        async def tracked(message: Any) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, counted, tracked)
        except BodyTooLarge:
            if not started:
                await self._refuse(send, limit)

    async def _refuse(self, send: Any, limit: int) -> None:
        body = json.dumps({"detail": f"request body over {limit} bytes"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
