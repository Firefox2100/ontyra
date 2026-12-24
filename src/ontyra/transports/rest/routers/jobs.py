"""The ingestion worker's routes. The worker's own credential opens these and nothing else
(see `transports.auth`); a claimed job's lease opens one version of one document."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Response

from ontyra.models.documents import (
    JobClaim,
    JobClaimRequest,
    JobDone,
    JobFailure,
    JobLease,
    JobPassages,
    JobStatePut,
    PassageView,
)
from ontyra.models.ontology import ConceptDefinition
from ontyra.models.proposals import ProposalRequest, ProposalResult
from ontyra.models.sources import SourceCheckRequest, SourceCheckResult
from ontyra.transports.rest.deps import ExtractionServiceDep, IngestJobServiceDep

router = APIRouter(prefix="/jobs", tags=["ingestion jobs"])

Lease = Annotated[str, Header(alias="X-Ontyra-Lease", max_length=100)]


@router.post(
    "/claim",
    summary="Take the oldest waiting job",
    response_model=JobClaim,
    responses={204: {"description": "Nothing is waiting"}},
)
async def claim(request: JobClaimRequest, jobs: IngestJobServiceDep) -> JobClaim | Response:
    return await jobs.claim(request.worker, extract=request.extract) or Response(status_code=204)


@router.get(
    "/{job_id}/content",
    summary="The file of a claimed job",
    response_class=Response,
    responses={200: {"content": {"application/octet-stream": {}}}},
)
async def content(job_id: str, lease: Lease, jobs: IngestJobServiceDep) -> Response:
    return Response(
        await jobs.content(job_id, lease),
        media_type="application/octet-stream",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )


@router.post("/{job_id}/renew", status_code=204, summary="Keep a claimed job for longer")
async def renew(job_id: str, request: JobLease, jobs: IngestJobServiceDep) -> None:
    await jobs.renew(job_id, request.lease)


@router.post("/{job_id}/passages", status_code=204, summary="Deliver a job's passages")
async def passages(job_id: str, request: JobPassages, jobs: IngestJobServiceDep) -> None:
    await jobs.publish(job_id, request.lease, request.config, request.passages)


@router.post("/{job_id}/fail", status_code=204, summary="Give up on a job, or retry it later")
async def fail(job_id: str, request: JobFailure, jobs: IngestJobServiceDep) -> None:
    await jobs.fail(job_id, request.lease, request.error, retry=request.retry)


# ---- extraction: reading the passages and proposing from them --------------------------------


@router.post("/{job_id}/done", status_code=204, summary="Extraction finished")
async def done(job_id: str, request: JobDone, jobs: IngestJobServiceDep) -> None:
    await jobs.done(job_id, request.lease, request.result)


@router.get("/{job_id}/passages", summary="The passages of a claimed extraction job")
async def read_passages(
    job_id: str, lease: Lease, extraction: ExtractionServiceDep
) -> list[PassageView]:
    return await extraction.passages(job_id, lease)


@router.get("/{job_id}/state", summary="The notes kept for this document")
async def state(job_id: str, lease: Lease, extraction: ExtractionServiceDep) -> dict[str, Any]:
    return await extraction.state(job_id, lease)


@router.put("/{job_id}/state", status_code=204, summary="Keep notes for this document")
async def keep_state(job_id: str, request: JobStatePut, extraction: ExtractionServiceDep) -> None:
    await extraction.keep_state(job_id, request.lease, request.data)


@router.get("/{job_id}/concepts", summary="Ids of the concepts a term names")
async def concept(
    job_id: str,
    lease: Lease,
    extraction: ExtractionServiceDep,
    term: Annotated[str, Query(min_length=1, max_length=300)],
) -> list[str]:
    return await extraction.concept(job_id, lease, term)


@router.post("/{job_id}/concepts", status_code=201, summary="Add a concept (single user only)")
async def define_concept(
    job_id: str, request: ConceptDefinition, lease: Lease, extraction: ExtractionServiceDep
) -> str:
    return await extraction.define_concept(job_id, lease, request)


@router.post("/{job_id}/proposals", summary="Propose facts from the job's document")
async def propose(
    job_id: str,
    request: ProposalRequest,
    lease: Lease,
    response: Response,
    extraction: ExtractionServiceDep,
) -> ProposalResult:
    result = await extraction.propose(job_id, lease, request)
    response.status_code = {"committed": 201, "rejected": 422}.get(result.status, 202)
    return result


@router.post("/{job_id}/stale", summary="Statements this version no longer makes")
async def stale(
    job_id: str, request: SourceCheckRequest, lease: Lease, extraction: ExtractionServiceDep
) -> SourceCheckResult:
    return await extraction.stale(job_id, lease, request)
