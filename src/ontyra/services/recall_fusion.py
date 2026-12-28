"""The `fusion` recall engine: over-retrieve, filter by applicability first, one fused
score, a relative cut-off, an optional reranker.

1. Each lane (BM25, dense cosine, concept) is over-fetched (`overfetch`).
2. Lifecycle, anchors and qualifiers are applied *before* any ranking.
3. One score per memory: `alpha * lexical + (1 - alpha) * dense`, where lexical is BM25 relative
   to the best applicable hit times query coverage, and dense is the cosine rescaled between
   the mean (or minimum) cosine of the candidates and the best one. No lane maximum, no RRF.
4. If a reranker is configured it rescores the top `rerank_candidates`; its probability is
   blended in with weight `rerank_weight`. It may add candidates to the deterministic fused cut,
   but does not remove candidates that already passed that cut.
5. Silence when the best cosine is below `abstain_cosine` (calibrated per embedder).
6. If a decision model is configured (`ONTYRA_DECISION__*`) it is asked, in one request, which of
   the top `decision_candidates` matter for the situation; its probability is blended in with
   weight `decision_weight`. It is a signal, not an authority: when it fails or times out the
   deterministic result is used.
7. Keep candidates within the margin of the best score (`fusion_margin`, or `decision_margin`
   when the decision model answered).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ontyra.models.base import RecordId
from ontyra.models.decision import Judgement
from ontyra.models.recall import RecallPack, RecallRequest, RecallSettings
from ontyra.ports import Decider, DecisionError, Embedder, MessageClassifier, Reranker, Store
from ontyra.services.anchors import AnchorService
from ontyra.services.context import Caller
from ontyra.services.ontology import OntologyService
from ontyra.services.recall import Candidate, RecallService, Resolved
from ontyra.services.scorelayer import FEATURES, ScoreLayer
from ontyra.services.spaces import EmbeddingSpaces
from ontyra.services.text import coverage

log = logging.getLogger(__name__)


@dataclass
class Scored:
    """Per-candidate numbers behind a fused score (also what the benchmark probe records)."""

    lexical: float = 0.0
    dense: float = 0.0
    cosine: float | None = None
    bm25: float | None = None
    concept: float = 0.0
    fused: float = 0.0
    rerank: float | None = None
    decision: float | None = None  # the decision model's probability, when it answered
    final: float = 0.0
    base: float | None = None  # the final score before the score layer, when it changed it


@dataclass
class FusionResult:
    ranked: list[Candidate]
    scores: dict[RecordId, Scored]
    abstained: bool = False
    dropped: list[dict[str, Any]] = field(default_factory=lambda: [])
    decided: bool = False  # the decision model answered for this request
    none: float | None = None  # its probability that none of the candidates applies
    order: list[Candidate] = field(default_factory=lambda: [])  # every candidate, best first
    # a lane matched something before applicability filtering (lexical hit, cosine above the
    # vector floor): an empty result is then "does not apply here", not "nothing matches"
    matched: bool = False
    # a lane *did* match, but only candidates that do not apply here: the silence reason
    inapplicable: bool = False


def _probability(score: float) -> float:
    """Rerankers return probabilities or raw logits; map logits into (0, 1)."""
    return score if 0.0 <= score <= 1.0 else 1.0 / (1.0 + math.exp(-score))


def _passes_cut(
    *, standing: float, best: float, margin: float, final: float, protected: bool
) -> bool:
    """Whether selection keeps a candidate. `protected` is the deterministic fused cut that an
    optional reranker may extend but not erase."""
    return final > 0 and (standing >= best - margin or protected)


def situation_text(request: RecallRequest, text: str) -> str:
    """The situation as a decision model reads it: where, under which conditions, what is asked."""
    lines: list[str] = []
    if request.context.uris:
        lines.append("Working at: " + ", ".join(request.context.uris))
    facts: list[str] = []
    for signal in request.context.signals:
        value = ""
        if signal.value not in (None, True):
            unit = f" {signal.unit}" if signal.unit else ""
            value = f" = {signal.value}{unit}"
        facts.append(f"{signal.concept}{value}")
    if facts:
        lines.append("Known conditions: " + ", ".join(facts))
    lines.append(f"Request from the user: {text}")
    return "\n".join(lines)


class FusionRecallService(RecallService):
    def __init__(
        self,
        store: Store,
        ontology: OntologyService,
        anchors: AnchorService,
        settings: RecallSettings,
        now: Callable[[], datetime],
        *,
        embedder: Embedder | None = None,
        reranker: Reranker | None = None,
        rerank_top_n: int = 30,
        decider: Decider | None = None,
        layer: ScoreLayer | None = None,
        spaces: EmbeddingSpaces | None = None,
    ) -> None:
        super().__init__(
            store,
            ontology,
            anchors,
            settings,
            now,
            embedder=embedder,
            reranker=reranker,
            rerank_top_n=rerank_top_n,
            spaces=spaces,
        )
        self.decider = decider
        self.layer = layer

    async def fuse(
        self,
        caller: Caller,
        text: str,
        ctx: Resolved,
        kinds: Sequence[str] = (),
        *,
        cut: bool = True,
        situation: str | None = None,
    ) -> FusionResult:
        """Rank (and, with `cut`, select) the candidates for `text`. `situation` is what the
        decision model is shown; without it, or without a decision model, none is asked."""
        owners = caller.visible_owners()
        cfg = self.cfg
        n = cfg.overfetch
        raw: dict[RecordId, Scored] = {}
        cands: dict[RecordId, Candidate] = {}

        def entry(rev: RecordId) -> Scored:
            cands.setdefault(rev, Candidate(rev))
            return raw.setdefault(rev, Scored())

        for hit in await self.store.search_text(
            text, owners, kinds=kinds, reference=False, limit=n
        ):
            entry(hit.rev).bm25 = hit.score
        space = await self.spaces.active() if self.spaces is not None else None
        embedded = False
        if self.embedder is not None and space is not None:
            try:
                vector = await self.embedder.embed_query(text)
            except Exception as exc:  # unreachable or refusing: fused ranking over lexical lanes
                log.warning("embedder unavailable, recall uses the lexical lanes: %s", exc)
            else:
                embedded = True
                for hit in await self.store.search_vector(
                    vector, owners, space=space, kinds=kinds, reference=False, limit=n
                ):
                    entry(hit.rev).cosine = hit.score
        for w, doc, why in await self.concept_lane(text, ctx, owners, kinds, n):
            entry(doc.rev).concept = w
            cands[doc.rev].doc = doc
            cands[doc.rev].why.append(why)

        def matched_one(r: RecordId) -> bool:
            return bool(raw[r].bm25 or (raw[r].cosine or 0.0) > cfg.vector_floor or raw[r].concept)

        inapplicable: list[Candidate] = []
        visible = await self.hydrate(
            cands, ctx, owners=owners, topics=text, inapplicable=inapplicable
        )  # applicability before ranking
        raw = {c.rev: raw[c.rev] for c in [*visible, *inapplicable]}
        near_miss = any(matched_one(c.rev) for c in inapplicable)
        matched = near_miss or any(matched_one(c.rev) for c in visible)
        pool = {c.rev: c for c in visible}
        top_bm25 = max((raw[r].bm25 or 0.0 for r in pool), default=0.0)
        cosines: list[float] = [c for r in pool if (c := raw[r].cosine) is not None]
        base = top_cos = 0.0
        if cosines:
            top_cos = max(cosines)
            base = sum(cosines) / len(cosines) if cfg.fusion_baseline == "mean" else min(cosines)
        span: float = (top_cos - base) or 1.0
        alpha = cfg.fusion_alpha if embedded else 1.0
        for rev, c in pool.items():
            s = raw[rev]
            assert c.doc is not None
            if s.bm25 is not None and top_bm25 > 0:
                s.lexical = s.bm25 / top_bm25 * coverage(text, c.doc.text)
            if s.cosine is not None:
                # equal cosines (or a single candidate) carry no spread: the best one is fully
                # dense rather than zero, or a lone paraphrase hit would be dropped
                s.dense = 1.0 if top_cos - base < 1e-9 else max(0.0, (s.cosine - base) / span)
            s.fused = alpha * s.lexical + (1 - alpha) * s.dense + cfg.concept_boost * s.concept
            s.final = s.fused
        ranked = sorted(pool.values(), key=lambda c: (-raw[c.rev].fused, str(c.rev)))
        reranker_keep: set[RecordId] = set()
        if self.reranker is not None and ranked:
            fused_best = raw[ranked[0].rev].fused
            reranker_keep = {
                c.rev
                for c in ranked
                if raw[c.rev].fused > 0 and raw[c.rev].fused >= fused_best - cfg.fusion_margin
            }
            await self._blend_reranker(text, ranked, raw)
            ranked.sort(key=lambda c: (-raw[c.rev].final, str(c.rev)))
        if not cut:
            self._describe(ranked, raw)
            return FusionResult(ranked, raw, order=ranked, matched=matched, inapplicable=near_miss)
        if cosines and top_cos < cfg.abstain_cosine:
            self._describe(ranked, raw)
            dropped = [
                {"rev": str(c.rev), "reason": "below threshold: best cosine below abstain"}
                for c in ranked
            ]
            return FusionResult(
                [], raw, True, dropped, order=ranked, matched=matched, inapplicable=near_miss
            )
        judgement = None
        if self.decider is not None and situation is not None and ranked:
            judgement = await self._decide(situation, ranked, raw)
            if judgement is not None:
                ranked.sort(key=lambda c: (-raw[c.rev].final, str(c.rev)))
        learned = await self._learn(caller, ranked, raw)
        if learned:
            ranked.sort(key=lambda c: (-raw[c.rev].final, str(c.rev)))
        factors = self._weigh_sources(ranked, raw)
        if factors:
            ranked.sort(key=lambda c: (-raw[c.rev].final, str(c.rev)))
        self._describe(ranked, raw)
        margin = cfg.decision_margin if judgement is not None else cfg.fusion_margin
        # a source can lower a memory's standing enough to drop it, but a good one never raises
        # the bar the others must clear
        standing = {c.rev: raw[c.rev].final / max(factors.get(c.rev, 1.0), 1.0) for c in ranked}
        best = max(standing.values(), default=0.0)
        keep: list[Candidate] = []
        dropped: list[dict[str, Any]] = []
        for c in ranked:
            # A reranker is an extra selection signal, not authority to erase a candidate that
            # passed deterministic fusion. A decision model, learned owner layer, or a source
            # demotion is allowed to make that stronger decision later in the pipeline.
            protected = (
                c.rev in reranker_keep
                and judgement is None
                and not learned
                and factors.get(c.rev, 1.0) >= 1.0
            )
            if _passes_cut(
                standing=standing[c.rev],
                best=best,
                margin=margin,
                final=raw[c.rev].final,
                protected=protected,
            ):
                keep.append(c)
            else:
                dropped.append(
                    {"rev": str(c.rev), "reason": f"below margin ({raw[c.rev].final:.2f})"}
                )
        return FusionResult(
            keep,
            raw,
            False,
            dropped,
            judgement is not None,
            judgement.none if judgement else None,
            ranked,
            matched,
            near_miss,
        )

    def _weigh_sources(
        self, ranked: list[Candidate], raw: dict[RecordId, Scored]
    ) -> dict[RecordId, float]:
        """Scale the final score by the standing of the cited sources (tier, corroboration);
        returns the factor of each memory it changed."""
        factors: dict[RecordId, float] = {}
        for c in ranked:
            if c.revision is None or not c.revision.sources:
                continue
            factor = self._source_factor(c.revision)
            if not math.isclose(factor, 1.0):
                raw[c.rev].final *= factor
                factors[c.rev] = factor
        return factors

    async def _learn(
        self, caller: Caller, ranked: list[Candidate], raw: dict[RecordId, Scored]
    ) -> bool:
        """Apply the owner's score layer (their own feedback) to the final scores.
        True when it changed them."""
        if self.layer is None or not ranked:
            return False
        items = [
            (str(c.doc.memory) if c.doc else "", self._features(raw[c.rev]), raw[c.rev].final)
            for c in ranked
        ]
        adjusted = await self.layer.rescore(caller.owner, items)
        if adjusted is None:
            return False
        for c, score in zip(ranked, adjusted, strict=True):
            raw[c.rev].base = raw[c.rev].final
            raw[c.rev].final = score
        return True

    @staticmethod
    def _features(s: Scored) -> tuple[float, ...]:
        return tuple(float(getattr(s, name) or 0.0) for name in FEATURES)

    @staticmethod
    def _describe(ranked: list[Candidate], raw: dict[RecordId, Scored]) -> None:
        """Set each candidate's relevance and score to its final score, and say how it came."""
        for c in ranked:
            s = raw[c.rev]
            c.relevance = c.score = s.final
            c.why.append(
                f"fused {s.final:.2f} (lexical {s.lexical:.2f}, dense {s.dense:.2f}"
                + (f", cosine {s.cosine:.2f}" if s.cosine is not None else "")
                + (f", rerank {s.rerank:.2f}" if s.rerank is not None else "")
                + (f", decision {s.decision:.2f}" if s.decision is not None else "")
                + ")"
            )

    async def _decide(
        self, situation: str, ranked: list[Candidate], raw: dict[RecordId, Scored]
    ) -> Judgement | None:
        """Blend the decision model's probabilities into the final scores of the top
        candidates; None (and nothing changed) when it cannot answer."""
        assert self.decider is not None
        cfg = self.cfg
        top = ranked[: cfg.decision_candidates]
        try:
            judgement = await self.decider.judge(
                situation, [c.doc.text for c in top if c.doc is not None]
            )
        except DecisionError as exc:
            log.warning("decision model skipped: %s", exc)
            return None
        w = cfg.decision_weight
        for c, p in zip(top, judgement.scores, strict=False):
            raw[c.rev].decision = p
            raw[c.rev].final = (1 - w) * raw[c.rev].final + w * (p or 0.0)
        for c in ranked[len(top) :]:  # never ranked above a candidate the model scored
            raw[c.rev].final = (1 - w) * raw[c.rev].final
        return judgement

    async def _blend_reranker(
        self, text: str, ranked: list[Candidate], raw: dict[RecordId, Scored]
    ) -> None:
        assert self.reranker is not None
        top = ranked[: self.cfg.rerank_candidates]
        try:
            scores = await self.reranker.rerank(text, [c.doc.text for c in top if c.doc])
        except Exception as exc:  # busy, slow, unreachable or refusing: the fused ranking stands
            log.warning("reranker unavailable, recall uses the fused ranking: %s", exc)
            return
        w = self.cfg.rerank_weight
        for c, s in zip(top, scores, strict=False):
            p = _probability(s)
            raw[c.rev].rerank = p
            raw[c.rev].final = (1 - w) * raw[c.rev].fused + w * p
        for c in ranked[len(top) :]:  # never ranked above a reranked candidate by accident
            raw[c.rev].final = (1 - w) * raw[c.rev].fused

    async def recall(self, caller: Caller, request: RecallRequest) -> RecallPack:
        if request.fact_lookup is not None or request.infer_facts or request.subject_tracking:
            return await self._lookup_facts(caller, request)
        if request.shared_only:
            return await self.recall_shared(caller, request)
        ctx = await self.resolve_context(request.context)
        text = " ".join([request.query or "", *request.hints]).strip()
        if not text:
            return await self._finish(caller, request, "recall", [], [], ctx, [])
        situation = situation_text(request, text) if request.decide else None
        if request.decide and request.gate and await self._is_filler(text):
            # nothing was asked, so no lookup; a satisfied trigger is still delivered
            triggered = await self.triggered_extras(caller, request, [])
            return await self._finish(
                caller,
                request,
                "recall",
                triggered,
                [],
                ctx,
                [{"reason": "filler message: nothing asked, no lookup"}],
                {"engine": "fusion", "filler": True},
            )
        result = await self.fuse(caller, text, ctx, request.kinds, situation=situation)
        return await self._finish(
            caller,
            request,
            "recall",
            [*result.ranked, *await self.triggered_extras(caller, request, result.ranked)],
            [],
            ctx,
            result.dropped,
            self._scoring(result),
            saw_candidates=result.matched,
            inapplicable=result.inapplicable,
        )

    async def _is_filler(self, text: str) -> bool:
        """Is this message a pure pleasantry (thanks, ok, lol)? Only asked when the gate is on,
        a decision model that can say so is configured, and the message is short; any failure
        means "no": recall is never skipped on a guess."""
        cfg = self.cfg
        if (
            not cfg.filler_gate
            or not isinstance(self.decider, MessageClassifier)
            or len(text.split()) > cfg.filler_max_words
        ):
            return False
        try:
            return await self.decider.filler(text) >= cfg.filler_threshold
        except DecisionError as exc:
            log.warning("filler gate skipped: %s", exc)
            return False

    def _scoring(self, result: FusionResult) -> dict[str, Any]:
        """The features of this request for the trace: lane scores of the best candidates in
        fused order, plus what decided the cut. Calibration replays the cut from them."""
        limit = self.cfg.trace_candidates
        if limit <= 0:
            return {}
        rows: list[dict[str, Any]] = []
        kept = {candidate.rev for candidate in result.ranked}
        for rank, c in enumerate(result.order[:limit], 1):
            s = result.scores[c.rev]
            rows.append(
                {
                    "rev": str(c.rev),
                    "memory": str(c.doc.memory) if c.doc else None,
                    "passed_cut": c.rev in kept,
                    "rank": rank,
                    "cosine": s.cosine,
                    "bm25": s.bm25,
                    "lexical": round(s.lexical, 4),
                    "dense": round(s.dense, 4),
                    "concept": s.concept,
                    "fused": round(s.fused, 4),
                    "rerank": s.rerank,
                    "decision": s.decision,
                    "final": round(s.final, 4),
                    "base": round(s.base if s.base is not None else s.final, 4),
                }
            )
        return {
            "engine": "fusion",
            "abstained": result.abstained,
            "decided": result.decided,
            "none": result.none,
            "pool": len(result.scores),
            "best_cosine": max(
                (s.cosine for s in result.scores.values() if s.cosine is not None), default=None
            ),
            "candidates": rows,
        }
