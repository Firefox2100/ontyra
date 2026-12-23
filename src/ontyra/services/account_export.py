"""Everything an account owns, as one JSON-ready document: what a person may take with them.

Revisions are immutable and the history is kept (plans/33), so retiring an account does not erase
its memories; this export is the portable copy. Token hashes are never included. Large accounts
are cut at `LIMIT` records per table and say so under `truncated`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from ontyra.models.auth import CredentialView, IdentityView
from ontyra.models.core import Credential, Identity, Memory, User
from ontyra.ports import Store

LIMIT = 50_000
OWNED_TABLES = (
    "proposal",
    "episode",
    "feedback",
    "source_check",
    "task",
    "document",
    "document_version",
)


class AccountExport:
    def __init__(self, store: Store, now: Callable[[], datetime]) -> None:
        self.store = store
        self.now = now

    async def export(self, user: User) -> dict[str, Any]:
        assert user.id is not None
        truncated: list[str] = []

        async def rows(table: str, where: dict[str, Any]) -> list[Any]:
            found = await self.store.select(table, where, limit=LIMIT + 1)
            if len(found) > LIMIT:
                truncated.append(table)
            return found[:LIMIT]

        memories: list[dict[str, Any]] = []
        for record in await rows("memory", {"owner": user.owner}):
            if isinstance(record, Memory):
                revisions = await self.store.revisions(record.id) if record.id else []
                memories.append(
                    {
                        "memory": record.model_dump(mode="json"),
                        "revisions": [r.model_dump(mode="json") for r in revisions],
                    }
                )
        creds = [
            c for c in await rows("credential", {"user": user.id}) if isinstance(c, Credential)
        ]
        identities = [
            i for i in await rows("identity", {"user": user.id}) if isinstance(i, Identity)
        ]
        document: dict[str, Any] = {
            "exported_at": self.now().isoformat(),
            "account": {
                "name": user.name,
                "owner": str(user.owner),
                "permissions": list(user.permissions),
                "disabled": user.disabled,
                "created_at": user.created_at.isoformat(),
            },
            "credentials": [CredentialView.of(c).model_dump(mode="json") for c in creds],
            "identities": [IdentityView.of(i).model_dump(mode="json") for i in identities],
            "memories": memories,
        }
        for table in OWNED_TABLES:
            document[table + "s"] = [
                r.model_dump(mode="json") for r in await rows(table, {"owner": user.owner})
            ]
        for name, side in (("shares_issued", "owner"), ("shares_received", "grantee")):
            document[name] = [
                r.model_dump(mode="json")
                for r in await rows("memory_read_grant", {side: user.owner})
            ]
        document["truncated"] = truncated
        return document
