"""Record every lane's score for every memory of the pool, for one request.

The pass/fail pipeline only shows what was returned. A probe runs the same lanes with the
candidate limit raised to the whole pool and records, per memory: raw BM25, raw cosine, concept
weight, query coverage, whether the memory applies in the context, and the pipeline's own
relevance and score. Nothing is written to the database: it calls read-only service stages.
"""

from __future__ import annotations

import copy
import logging
from typing import Any

from ontyra.app import Application
from ontyra.calibration.models import Step
from ontyra.models.search import SearchDoc
from ontyra.services import Caller
from ontyra.services.recall import Candidate
from ontyra.services.recall_fusion import FusionRecallService
from ontyra.services.text import coverage

log = logging.getLogger(__name__)

# The graph lane is a probe-only measurement: the recall pipeline does not expand links yet, so
# this records what a link-expansion lane would score. Seeds are the text/vector/concept lanes;
# a neighbour takes a fraction of the seed's score, two hops at most.
_GRAPH_EDGES = ("refines", "corroborates", "promoted_to", "supersedes")
_GRAPH_HOPS = 2
_GRAPH_DECAY = 0.5


class Probe:
    def __init__(self, app: Application, caller: Caller, keys: dict[str, str]) -> None:
        self.app = app
        self.caller = caller
        self.keys = keys  # memory id -> world key
        self.docs: list[SearchDoc] = []

    async def prepare(self) -> None:
        owners = self.caller.visible_owners()
        self.docs = await self.app.recall.store.docs(owners, limit=5000)
        service = copy.copy(self.app.recall)
        service.cfg = self.app.recall.cfg.model_copy(
            update={"candidates": max(len(self.docs), 50), "overfetch": max(len(self.docs), 50)}
        )
        self.service = service

    async def rows(self, step: Step, session: str | None) -> list[list[Any]] | None:
        """Per-memory scores for a request with text; None for a briefing (no lanes)."""
        text = " ".join([step.query or "", *step.hints]).strip()
        if not text:
            return None
        store = self.app.recall.store
        owners = self.caller.visible_owners()
        context = step.context.model_copy(update={"session": session or step.context.session})
        resolved = await self.service.resolve_context(context)
        pool = len(self.docs)
        bm25 = {h.rev: h.score for h in await store.search_text(text, owners, limit=pool)}
        cos: dict[Any, float] = {}
        vector: list[float] | None = None
        space = await self.app.spaces.active()
        if self.app.embedder is not None and space is not None:
            try:
                vector = list(await self.app.embedder.embed_query(text))
            except Exception as exc:  # an unreachable model leaves the dense lane empty
                log.warning("probe embedder unavailable: %s", exc)
            else:
                cos = {
                    h.rev: h.score
                    for h in await store.search_vector(vector, owners, space=space, limit=pool)
                }
        retrieved = await self._retrieved(text, resolved, vector, space)
        cands = await self.service.query_candidates(self.caller, text, resolved, [])
        for doc in self.docs:
            cands.setdefault(doc.rev, Candidate(doc.rev, doc=doc))
        seeds = {
            doc.memory: max(cands[doc.rev].lanes.values(), default=0.0)
            for doc in self.docs
            if cands[doc.rev].lanes
        }
        graph = await self._graph_lane(seeds)
        hydrated = {
            c.rev: c
            for c in await self.service.hydrate(
                cands, resolved, owners=owners, only_applicable=False, query=text
            )
        }
        await self.service.rank(list(hydrated.values()), query=text, ranked_by_text=True)
        fused: dict[Any, Any] = {}
        if isinstance(self.service, FusionRecallService):
            result = await self.service.fuse(self.caller, text, resolved, [], cut=False)
            applicable = {c.rev for c in result.ranked}
            fused = {rev: s for rev, s in result.scores.items() if rev in applicable}
        out: list[list[Any]] = []
        for doc in self.docs:
            key = self.keys.get(str(doc.memory))
            if key is None:
                continue
            cand = hydrated.get(doc.rev)
            applies = bool(cand and cand.assessment and cand.assessment.include)
            lanes = cands[doc.rev].lanes
            out.append(
                [
                    key,
                    _r(bm25.get(doc.rev)),
                    _r(cos.get(doc.rev)),
                    _r(lanes.get("concept")),
                    _r(coverage(text, doc.text)),
                    int(applies),
                    _r(cand.relevance) if cand else None,
                    _r(cand.score) if cand else None,
                    _r(fused[doc.rev].fused) if doc.rev in fused else None,
                    _r(fused[doc.rev].rerank) if doc.rev in fused else None,
                    _r(fused[doc.rev].final) if doc.rev in fused else None,
                    int(doc.rev in retrieved),
                    _r(graph.get(doc.memory)),
                ]
            )
        return out

    async def _graph_lane(self, seeds: dict[Any, float]) -> dict[Any, float]:
        """The seed lanes plus the memory links they reach (two hops, half the weight per hop)."""
        scores = {mem: score for mem, score in seeds.items() if score > 0.0}
        frontier = dict(scores)
        for _ in range(_GRAPH_HOPS):
            if not frontier:
                break
            rows: list[dict[str, Any]] = []
            for edge in _GRAPH_EDGES:
                rows += await self.app.recall.store.memory_edges(edge, list(frontier))
            nxt: dict[Any, float] = {}
            for row in rows:
                a, b = row.get("in_memory"), row.get("out_memory")
                if a is None or b is None:
                    continue
                for here, other in ((a, b), (b, a)):
                    weight = frontier.get(here, 0.0) * _GRAPH_DECAY
                    if weight > nxt.get(other, 0.0):
                        nxt[other] = weight
            for mem, weight in nxt.items():
                if weight > scores.get(mem, 0.0):
                    scores[mem] = weight
            frontier = nxt
        return scores

    async def _retrieved(
        self, text: str, resolved: Any, vector: list[float] | None, space: Any
    ) -> set[Any]:
        """What the configured engine's lanes find at its *own* candidate limits (the probe's
        lanes are widened to the whole pool): the "retrieved" stage of `failures.py`."""
        engine = self.app.recall
        fusion = isinstance(engine, FusionRecallService)
        n = engine.cfg.overfetch if fusion else engine.cfg.candidates
        owners = self.caller.visible_owners()
        out = {
            h.rev for h in await engine.store.search_text(text, owners, reference=False, limit=n)
        }
        if vector is not None and space is not None:
            floor = 0.0 if fusion else engine.cfg.vector_floor  # legacy drops cosines at the floor
            out |= {
                h.rev
                for h in await engine.store.search_vector(
                    vector, owners, space=space, reference=False, limit=n
                )
                if h.score > floor
            }
        concept = await engine.concept_lane(text, resolved, owners, [], n if fusion else n * 2)
        return out | {doc.rev for _, doc, _ in concept}


def _r(value: float | None) -> float | None:
    return None if value is None else round(float(value), 4)
