"""What an extraction job may do, on behalf of the document's owner: read that version's
passages, keep its notes, and propose facts that cite it. Proposals are an agent's, under the
normal review policy. The worker learns nothing else about the account.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from ontyra.models import RecordId
from ontyra.models.documents import (
    GENERIC_CONCEPT,
    ExtractionState,
    IngestJob,
    Passage,
    PassageView,
    document_uri,
    passage_locator,
)
from ontyra.models.ontology import ConceptDefinition
from ontyra.models.proposals import AddMemory, Finding, ProposalRequest, ProposalResult
from ontyra.models.sources import SourceCheckRequest, SourceCheckResult
from ontyra.ports import Store, Upsert
from ontyra.services import errors
from ontyra.services.actors import ActorService
from ontyra.services.context import Caller
from ontyra.services.ingest_jobs import IngestJobService
from ontyra.services.memory import MemoryService
from ontyra.services.ontology import OntologyService
from ontyra.services.sources import SourceService

_FIELDS = {"text", "subject", "predicate", "object", "about", "scope"}
_SCOPES = {None, "reference", "topical"}


async def ensure_generic_concept(ontology: OntologyService, caller: Caller) -> None:
    """The one concept extraction can always use. It says nothing about any document."""
    if await ontology.lookup(caller, GENERIC_CONCEPT):
        return
    try:
        await ontology.define(caller, ConceptDefinition(label=GENERIC_CONCEPT))
    except (errors.ConflictError, errors.InvalidRequestError):
        if not await ontology.lookup(caller, GENERIC_CONCEPT):
            raise


class ExtractionService:
    def __init__(
        self,
        store: Store,
        now: Callable[[], datetime],
        jobs: IngestJobService,
        actors: ActorService,
        memory: MemoryService,
        ontology: OntologyService,
        sources: SourceService,
    ) -> None:
        self.store = store
        self.now = now
        self.jobs = jobs
        self.actors = actors
        self.memory = memory
        self.ontology = ontology
        self.sources = sources

    async def _job(self, job: str, lease: str) -> IngestJob:
        return await self.jobs.leased(job, lease, stage="extract")

    async def _caller(self, job: IngestJob) -> Caller:
        return await self.actors.caller(
            kind="agent", name="ingest-worker", harness="ingest-worker", owner=job.owner
        )

    async def passages(self, job: str, lease: str) -> list[PassageView]:
        row = await self._job(job, lease)
        rows = await self.store.select(
            "passage", {"document": row.document, "version": row.version}, limit=None
        )
        return [
            PassageView(
                ordinal=p.ordinal,
                text=p.text,
                page=p.page,
                section=p.section,
                table=p.table,
                parsed_by=p.parsed_by,
                locator=passage_locator(p.page, p.section),
            )
            for p in sorted((r for r in rows if isinstance(r, Passage)), key=lambda p: p.ordinal)
        ]

    async def state(self, job: str, lease: str) -> dict[str, Any]:
        row = await self._job(job, lease)
        found = await self.store.get(RecordId("extraction_state", row.document.id))
        return found.data if isinstance(found, ExtractionState) else {}

    async def keep_state(self, job: str, lease: str, data: dict[str, Any]) -> None:
        owner = (await self._job(job, lease)).owner
        async with self.jobs.documents.lock(owner):
            row = await self._job(job, lease)  # not after the document was erased
            ident = RecordId("extraction_state", row.document.id)
            await self.store.apply(
                [
                    Upsert.of(
                        ident,
                        ExtractionState(id=ident, owner=owner, data=data, updated_at=self.now()),
                    )
                ]
            )

    async def concept(self, job: str, lease: str, term: str) -> list[str]:
        row = await self._job(job, lease)
        found = await self.ontology.lookup(await self._caller(row), term)
        return [str(c.id) for c in found]

    async def define_concept(self, job: str, lease: str, request: ConceptDefinition) -> str:
        row = await self._job(job, lease)
        # the ontology is shared: names taken from a private document must not enter it
        if row.owner != await self.actors.ensure_owner():
            raise errors.PermissionDeniedError("a job may not add concepts for an account")
        view = await self.ontology.define(await self._caller(row), request)
        return str(view.id)

    async def propose(self, job: str, lease: str, request: ProposalRequest) -> ProposalResult:
        row = await self._job(job, lease)
        cite = document_uri(row.document, row.version)
        for op in request.ops:
            if not (
                isinstance(op, AddMemory)
                and op.kind == "fact"
                and not op.derived_from
                and set(op.fields) <= _FIELDS
                and op.fields.get("scope") in _SCOPES
                and op.evidence
                and all(e.source is not None and e.source.uri == cite for e in op.evidence)
            ):
                raise errors.PermissionDeniedError(
                    "a job may only add facts that cite its own document version"
                )
        key = f"{row.document.id}:{request.idempotency_key}" if request.idempotency_key else None
        request = request.model_copy(
            update={"space": "own", "redaction": "auto", "idempotency_key": key}
        )
        result = await self.memory.submit(await self._caller(row), request)
        # findings compare with the owner's other memories and quote them: codes only
        findings = [
            Finding(severity=f.severity, code=f.code, message=f.code, op=f.op)
            for f in result.findings
        ]
        return result.model_copy(update={"findings": findings})

    async def stale(self, job: str, lease: str, request: SourceCheckRequest) -> SourceCheckResult:
        """Statements an earlier version made that this one no longer does."""
        row = await self._job(job, lease)
        if not request.uri.startswith(f"ontyra:document/{row.document.id}/"):
            raise errors.PermissionDeniedError("a job may only report its own document")
        request = request.model_copy(update={"space": "own", "state": "changed"})
        return await self.sources.check(await self._caller(row), request)
