"""Extraction in the worker: the shared engine, reading a job's passages from the daemon and
keeping its notes there, so any worker can carry on where one stopped."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, cast

import httpx
from ontyra_ingest_core.daemon import ApiError, Daemon, Outcome
from ontyra_ingest_core.llm import Llm
from ontyra_ingest_core.options import Options
from ontyra_ingest_core.pipeline import Pipeline, Report, from_passages
from ontyra_ingest_core.state import DocState, Store

from ontyra.config import IngestWorkerSettings
from ontyra.models.documents import JobClaim

MEDIUM = {".pdf": "pdf", ".html": "web", ".htm": "web"}


def _checked(response: httpx.Response) -> httpx.Response:
    if response.status_code >= 400:
        raise ApiError(response.status_code, response.text[:300])
    return response


class JobDaemon(Daemon):
    """The engine's view of the daemon, through one job's routes."""

    def __init__(self, options: Options, client: httpx.AsyncClient, claim: JobClaim) -> None:
        super().__init__(options, client)
        self.base = f"/v1/jobs/{claim.job}"
        self.lease = {"X-Ontyra-Lease": claim.lease}
        self.may_define = claim.may_define

    async def job(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        return await self._call(method, self.base + path, headers=self.lease, **kwargs)

    async def find_concept(self, term: str) -> str | None:
        response = await self.job("GET", "/concepts", params={"term": term})
        if response.status_code == 422:
            return None
        found: list[str] = _checked(response).json()
        return found[0] if len(found) == 1 else None

    async def define_concept(
        self, label: str, is_a: list[str], definition: str | None, aliases: list[str] | None = None
    ) -> str:
        if not self.may_define:
            raise ApiError(403, "a job may not add concepts for an account")
        body: dict[str, Any] = {"label": label, "is_a": is_a, "value_type": "bool"}
        if aliases:
            body["aliases"] = aliases
        if definition:
            body["definition"] = definition
        return str(_checked(await self.job("POST", "/concepts", json=body)).json())

    async def submit(self, ops: list[dict[str, Any]], key: str, note: str) -> Outcome:
        body = {"ops": ops, "idempotency_key": key, "note": note}
        response = await self.job("POST", "/proposals", json=body)
        if response.status_code not in (201, 202, 422):
            return Outcome("failed", detail=response.text[:300])
        data = response.json()
        status = {201: "committed", 202: "held", 422: "rejected"}[response.status_code]
        return Outcome(status, data.get("proposal"), data.get("findings") or [])

    async def memories(self, proposal: str) -> dict[str, str]:
        return {}  # a job does not read memories: restated statements go to review instead

    async def check_source(
        self,
        uri: str,
        state: str,
        content_hash: str | None,
        texts: list[str] | None = None,
        note: str | None = None,
    ) -> int:
        body = {"uri": uri, "state": state, "content_hash": content_hash, "texts": texts,
                "note": note}  # fmt: skip
        return int(_checked(await self.job("POST", "/stale", json=body)).json().get("tasks", 0))


class JobNotes(DocState):
    """A document's notes, held in memory and sent to the daemon by `flush`."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = {"chunks": {}, "claims": {}} | data
        self.changed = False

    def save(self) -> None:
        self.changed = True


class JobStore(Store):
    def __init__(self, root: Path, notes: JobNotes) -> None:
        super().__init__(root)
        self.notes = notes

    def doc(self, uri: str) -> DocState:
        return self.notes


class Extraction:
    """One job's extraction."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        claim: JobClaim,
        settings: IngestWorkerSettings,
        llm: Llm | None = None,
    ) -> None:
        assert settings.llm_model is not None
        self.claim = claim
        self.options = Options(
            llm_url=settings.llm_url,
            llm_model=settings.llm_model,
            llm_key=settings.llm_key,
            llm_timeout=settings.llm_timeout,
            concurrency=settings.concurrency,
        )
        self.llm = llm or Llm(self.options)
        self.daemon = JobDaemon(self.options, client, claim)
        self.notes: JobNotes | None = None

    async def flush(self) -> None:
        notes = self.notes
        if notes is None or not notes.changed:
            return
        notes.changed = False
        body = {"lease": self.claim.lease, "data": notes.data}
        _checked(await self.daemon.job("PUT", "/state", json=body))

    async def run(self) -> str:
        """Propose what the version states; returns a line saying what became of it."""
        claim = self.claim
        passages: list[dict[str, Any]] = _checked(await self.daemon.job("GET", "/passages")).json()
        data = cast(dict[str, Any], _checked(await self.daemon.job("GET", "/state")).json())
        self.notes = JobNotes(data)
        cite = f"ontyra:document/{claim.document}/{claim.version}"
        report = Report(path=claim.filename, uri=f"ontyra:document/{claim.document}")
        with tempfile.TemporaryDirectory(prefix="ontyra-extract-") as directory:
            pipeline = Pipeline(
                self.options, self.llm, self.daemon, JobStore(Path(directory), self.notes)
            )
            try:
                await pipeline.read(
                    from_passages(passages, claim.title),
                    report,
                    title=claim.title,
                    medium=MEDIUM.get(Path(claim.filename).suffix.lower(), "file"),
                    content_hash=claim.digest,
                    cite=cite,
                )
            finally:
                await self.flush()
        if report.errors and not (report.committed or report.held):
            raise ApiError(0, "; ".join(dict.fromkeys(report.errors))[:1500])
        line = report.line().removeprefix(f"{claim.filename}: ")
        if report.errors:
            line += f" ({'; '.join(dict.fromkeys(report.errors))})"
        return line[:2000]
