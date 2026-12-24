"""One router per module; this package is the single place that lists them."""

from fastapi import APIRouter

from ontyra.transports.rest.routers import (
    account,
    admin,
    concepts,
    consolidation,
    deliveries,
    documents,
    episodes,
    explore,
    feedback,
    health,
    jobs,
    memories,
    oauth,
    ontology_changes,
    proposals,
    recall,
    reranker,
    resources,
    shares,
    sources,
    tasks,
    vetting,
)

# (router, mounted under /v1?) -- health stays at the root for probes
VERSIONED: list[APIRouter] = [
    episodes.router,
    proposals.router,
    memories.router,
    recall.router,
    deliveries.router,
    explore.router,
    consolidation.router,
    tasks.router,
    concepts.router,
    ontology_changes.router,
    resources.router,
    feedback.router,
    reranker.router,
    sources.router,
    vetting.router,
    admin.router,
    shares.router,
    documents.router,
    jobs.router,
    account.router,
]
UNVERSIONED: list[APIRouter] = [health.router, oauth.router]

__all__ = ["UNVERSIONED", "VERSIONED"]
