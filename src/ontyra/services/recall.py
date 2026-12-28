"""Recall: the shared pipeline behind recall (path B), briefing (C) and check (E).
Deterministic; no model is called except the optional embedder/reranker ports.

Stages: 1 resolve context → 2 candidates (lanes) → 3 visibility → 4 qualifier roles →
5 rank → 6 precedence/conflicts → 7 collapse + ledger → 8 pack → 9 render + trace.
"""

from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from ontyra.models import RecordId, new_id
from ontyra.models.core import Memory, RevState, Usage
from ontyra.models.kinds import DirectiveRev, EventRev, FactRev, ProcedureRev, RevisionBase, TaskRev
from ontyra.models.recall import (
    Caution,
    CheckResult,
    FactResolution,
    Notice,
    RecallContext,
    RecallItem,
    RecallPack,
    RecallRequest,
    RecallSettings,
    Receipt,
)
from ontyra.models.search import Delivery, RecallTrace, SearchDoc
from ontyra.models.sources import SourceCheck, source_check_id
from ontyra.ports import Create, Delete, Embedder, Hit, Reranker, Store, Update, Upsert
from ontyra.services.anchors import AnchorService, Chain
from ontyra.services.context import Caller
from ontyra.services.errors import InvalidRequestError
from ontyra.services.fact_lookup import excerpt_fact, resolve_fact_question
from ontyra.services.indexing import doc_id
from ontyra.services.knowledge import corroboration, read_age_days, source_factor
from ontyra.services.memory_sharing import MemorySharing, merge_ranked
from ontyra.services.ontology import OntologyService
from ontyra.services.qualifiers import Observation, QualifierOutcome, apply_roles
from ontyra.services.reasoner import Ontology
from ontyra.services.recall_pack import build_pack, estimate_tokens, render_pack
from ontyra.services.receipt import (
    REFERENCE_COVERAGE,
    REFERENCE_MIN_WORDS,
    follow_up_receipt,
    is_follow_up,
    reference_receipt,
)
from ontyra.services.spaces import EmbeddingSpaces
from ontyra.services.text import content_tokens, coverage
from ontyra.services.validation import rev_state_id, similarity

DUPLICATE_TEXT = 0.9
RRF_K = 60
_BOOKKEEPING = {
    "id",
    "memory",
    "seq",
    "text",
    "recorded_at",
    "proposed_by",
    "confidence",
    "about",
    "anchors",
    "qualifiers",
}


# ---- stage 1: resolved context ---------------------------------------------------------


log = logging.getLogger(__name__)


def revision_key(value: str) -> str:
    """A record id without its table prefix, so `revision:abc` and `abc` compare equal.

    Clients echo back what they were given, and the renderer shows bare ids; both shapes mean
    the same revision, so the comparison must not depend on which one arrived."""
    table, sep, ident = value.partition(":")
    return ident if sep and table else value


@dataclass
class Resolved:
    chain: Chain
    observations: list[Observation]
    ontology: Ontology
    has_location: bool
    unresolved: list[str] = field(default_factory=lambda: [])


@dataclass
class Assessment:
    """Whether and how a revision applies in a resolved context (stages 3-4)."""

    include: bool
    anchor: str | None = None
    distance: int | None = None
    outcome: QualifierOutcome = field(default_factory=QualifierOutcome)
    flags: list[str] = field(default_factory=lambda: [])
    caveats: list[str] = field(default_factory=lambda: [])
    reasons: list[str] = field(default_factory=lambda: [])


@dataclass
class Candidate:
    rev: RecordId
    lanes: dict[str, float] = field(default_factory=lambda: {})  # lane → score in [0, 1]
    ranks: dict[str, int] = field(default_factory=lambda: {})
    why: list[str] = field(default_factory=lambda: [])
    doc: SearchDoc | None = None
    revision: RevisionBase | None = None
    state: RevState | None = None
    assessment: Assessment | None = None
    source_state: dict[str, str] = field(default_factory=lambda: {})  # cited uri -> check state
    relevance: float = 0.0
    score: float = 0.0


def assess(rev: RevisionBase, ctx: Resolved) -> Assessment:
    """Anchors (where) and qualifiers (when) of one revision against the context."""
    a = Assessment(include=True)
    if rev.anchors:
        matches = [(ctx.chain.match(x), x.uri) for x in rev.anchors]
        found = [(d, uri) for d, uri in matches if d is not None]
        if found:
            a.distance, a.anchor = min(found)
        elif ctx.has_location:
            a.include = False
            a.reasons.append("anchored elsewhere: " + ", ".join(x.uri for x in rev.anchors))
            return a
        else:
            a.flags.append("location_unknown")
            a.caveats.append("applies at " + ", ".join(x.uri for x in rev.anchors))
    a.outcome = apply_roles(rev.qualifiers, ctx.observations, ctx.ontology)
    a.caveats += a.outcome.caveats
    a.reasons += a.outcome.reasons
    if not a.outcome.include:
        a.include = False
    if a.outcome.triggered:
        a.flags.append("triggered")
    return a


def in_scope(rev: RevisionBase, assessment: Assessment, ctx: Resolved, topics: str = "") -> bool:
    """Is there positive evidence that this memory belongs in a briefing or check here?

    `scope: universal` always does. Otherwise it needs a tie to the context: an anchor that
    matched, a qualifier that was satisfied (not merely unknown), or a subject (`about`) that
    the context touches, directly or through the ontology. The context is its signals, the
    concepts of the resources in its anchor chain and, for a check, the concepts mentioned in
    the intent (`topics`). A directive with no tie at all is unscoped and is reached by recall
    of its text only; other kinds without a subject keep the older, permissive behaviour.
    """
    if rev.scope == "reference":
        return False  # looked up on demand, never delivered
    if rev.scope == "universal":
        return True
    if assessment.distance is not None or assessment.outcome.matched:
        return True
    if not rev.about:
        return not isinstance(rev, DirectiveRev)
    onto = ctx.ontology
    seen = [o.concept for o in ctx.observations]
    seen += [m.concept for m in onto.mentions(topics)] if topics else []
    return any(
        onto.entails(concept, about) or onto.entails(about, concept)
        for about in rev.about
        for concept in seen
    )


def _firm(c: Candidate) -> bool:
    """A candidate applies for certain: no unknown necessary qualifier, no unknown location."""
    a = c.assessment
    return a is None or (not a.outcome.demote and "location_unknown" not in a.flags)


def _detail(rev: RevisionBase) -> dict[str, Any]:
    data = rev.model_dump(mode="json", exclude=_BOOKKEEPING)
    out = {k: v for k, v in data.items() if v not in (None, [], "", {})}
    if isinstance(rev, ProcedureRev):
        rate = rev.success_rate
        if rate is None:
            out.pop("successes", None)
            out.pop("failures", None)
        else:
            out["success_rate"] = round(rate, 4)
    return out


class RecallService:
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
        spaces: EmbeddingSpaces | None = None,
    ) -> None:
        self.store = store
        self.ontology = ontology
        self.anchors = anchors
        self.cfg = settings
        self.now = now
        self.sharing = MemorySharing(store, lambda: self.now())
        self.embedder = embedder
        # the space whose vectors recall searches (the embedder's own)
        self.spaces = spaces or (EmbeddingSpaces(store, embedder, now) if embedder else None)
        self.reranker = reranker
        self.rerank_top_n = rerank_top_n
        self._last_prune: datetime | None = None

    def calibration_note(self) -> str | None:
        """A sentence for the operator when the fusion thresholds were tuned for another embedder
        (or none), else None. The thresholds are set by `ontyra calibrate`."""
        if self.embedder is None or self.cfg.engine != "fusion":
            return None
        name = self.embedder.name
        if self.cfg.calibrated_for == name or name.startswith("hash-"):
            return None
        if self.cfg.calibrated_for is None:
            return (
                f"Recall thresholds are not marked as calibrated for {name}:"
                " run `ontyra calibrate`."
            )
        return (
            f"Recall thresholds were calibrated for {self.cfg.calibrated_for}, but {name} is"
            " running: run `ontyra calibrate`."
        )

    # ---- stage 1 ---------------------------------------------------------------------

    async def resolve_context(self, ctx: RecallContext) -> Resolved:
        onto = await self.ontology.ontology()
        chain = await self.anchors.resolve(ctx.uris)
        observations: list[Observation] = [Observation(concept=c) for c in chain.concepts]
        unresolved: list[str] = []
        for s in ctx.signals:
            try:
                cid = await self.ontology.resolve(s.concept)
            except Exception:  # unknown or ambiguous label: keep it as an unresolved signal
                unresolved.append(s.concept)
                continue
            observations.append(Observation(concept=cid, value=s.value, unit=s.unit))
        return Resolved(chain, observations, onto, bool(ctx.uris), unresolved)

    # ---- stage 2: candidate lanes ----------------------------------------------------

    def _vector_score(self, cosine: float) -> float:
        floor = self.cfg.vector_floor
        return max(0.0, (cosine - floor) / (1.0 - floor))

    def _add(
        self,
        cands: dict[RecordId, Candidate],
        hits: Sequence[Hit],
        lane: str,
        norm: Callable[[float], float],
    ) -> None:
        for rank, hit in enumerate(hits, start=1):
            score = norm(hit.score)
            if score <= 0:
                continue
            c = cands.setdefault(hit.rev, Candidate(hit.rev))
            c.lanes[lane] = max(c.lanes.get(lane, 0.0), score)
            c.ranks[lane] = min(c.ranks.get(lane, rank), rank)

    async def concept_lane(
        self,
        text: str,
        ctx: Resolved,
        owners: Sequence[RecordId],
        kinds: Sequence[str],
        limit: int,
        reference: bool | None = False,
    ) -> list[tuple[float, SearchDoc, str]]:
        """Concept lane: mentions, ontology expansion, memories about those concepts
        (best weight first, as `(weight, doc, why)`)."""
        weights: dict[RecordId, tuple[float, str]] = {}
        for m in ctx.ontology.mentions(text):
            for cid, (w, why) in ctx.ontology.expand(m.concept).items():
                if cid not in weights or weights[cid][0] < w:
                    weights[cid] = (
                        w,
                        f"about {ctx.ontology.concepts[cid].label} ({why})"
                        if cid in ctx.ontology.concepts
                        else why,
                    )
        if not weights:
            return []
        # Best weight first, tier by tier, so a flood of memories about a weakly related concept
        # (fetched newest first) can never push out one about the concept that was mentioned.
        ranked: list[tuple[float, SearchDoc, str]] = []
        seen: set[RecordId] = set()
        for tier in sorted({w for w, _ in weights.values()}, reverse=True):
            about = [c for c, (w, _) in weights.items() if w == tier]
            for d in await self.store.docs(
                owners, kinds=kinds, about=about, reference=reference, limit=limit
            ):
                if d.rev in seen:
                    continue
                seen.add(d.rev)
                best = max((weights[c] for c in d.about if c in weights), key=lambda t: t[0])
                ranked.append((best[0], d, best[1]))
            if len(ranked) >= limit:
                break
        ranked.sort(key=lambda t: -t[0])
        return ranked[:limit]

    async def query_candidates(
        self,
        caller: Caller,
        text: str,
        ctx: Resolved,
        kinds: Sequence[str],
        reference: bool | None = False,
        pool: int | None = None,
    ) -> dict[RecordId, Candidate]:
        owners = caller.visible_owners()
        n = pool or self.cfg.candidates
        cands: dict[RecordId, Candidate] = {}
        # BM25 magnitudes depend on corpus statistics, so the lane keeps only the *relative*
        # score here; `hydrate` scales it by how much of the query the text actually covers.
        lexical = await self.store.search_text(
            text, owners, kinds=kinds, reference=reference, limit=n
        )
        top = max((h.score for h in lexical), default=0.0)
        self._add(cands, lexical, "lexical", lambda s: s / top if top > 0 else 0.0)
        space = await self.spaces.active() if self.spaces is not None else None
        if self.embedder is not None and space is not None:
            try:
                vec = await self.embedder.embed_query(text)
            except Exception as exc:  # unreachable or refusing: text and concept lanes still run
                log.warning("embedder unavailable, recall uses the lexical lanes: %s", exc)
            else:
                self._add(
                    cands,
                    await self.store.search_vector(
                        vec, owners, space=space, kinds=kinds, reference=reference, limit=n
                    ),
                    "vector",
                    self._vector_score,
                )
        for rank, (w, d, why) in enumerate(
            await self.concept_lane(text, ctx, owners, kinds, n * 2, reference), start=1
        ):
            c = cands.setdefault(d.rev, Candidate(d.rev))
            c.doc = d
            c.lanes["concept"] = max(c.lanes.get("concept", 0.0), w)
            c.ranks["concept"] = min(c.ranks.get("concept", rank), rank)
            if why not in c.why:
                c.why.append(why)
        return cands

    # ---- stages 3-4: hydrate, visibility, qualifiers ----------------------------------------

    async def hydrate(
        self,
        cands: dict[RecordId, Candidate],
        ctx: Resolved,
        *,
        owners: Sequence[RecordId],
        only_applicable: bool = True,
        query: str | None = None,
        topics: str = "",
        inapplicable: list[Candidate] | None = None,
    ) -> list[Candidate]:
        revs = await self.store.get_many(list(cands))
        states = await self.store.get_many([rev_state_id(r) for r in cands])
        docs = await self.store.get_many([doc_id(r) for r in cands])
        memory_ids = {rev.memory for rev in revs.values() if isinstance(rev, RevisionBase)}
        memories = await self.store.get_many(list(memory_ids)) if memory_ids else {}
        eligible: dict[RecordId, SearchDoc] = {}
        source_ids: set[RecordId] = set()
        for rid, candidate in cands.items():
            revision = revs.get(rid)
            document = candidate.doc or docs.get(doc_id(rid))
            if not isinstance(revision, RevisionBase) or not isinstance(document, SearchDoc):
                continue
            memory = memories.get(revision.memory)
            # The search projection can select candidates, but authority comes from the memory.
            if (
                not isinstance(memory, Memory)
                or memory.owner not in owners
                or document.owner != memory.owner
                or document.memory != revision.memory
                or document.rev != rid
            ):
                continue
            eligible[rid] = document
            source_ids.update(source_check_id(document.owner, s.uri) for s in revision.sources)
        source_rows = await self.store.get_many(list(source_ids)) if source_ids else {}
        checks = {k: v for k, v in source_rows.items() if isinstance(v, SourceCheck)}
        now = self.now()
        out: list[Candidate] = []
        for rid, document in eligible.items():
            c = cands[rid]
            rev, state = revs.get(rid), states.get(rev_state_id(rid))
            if not isinstance(rev, RevisionBase) or not isinstance(state, RevState):
                continue
            if state.state != "committed" or state.lifecycle != "active":
                continue
            if state.vetting == "auto" and self.cfg.min_vetting == "vetted":
                continue
            if state.valid_from > now or (state.valid_to is not None and state.valid_to <= now):
                continue
            if rev.expires_at is not None and rev.expires_at <= now:
                continue
            c.doc = document
            if query and "lexical" in c.lanes:
                c.lanes["lexical"] *= coverage(query, document.text)
            c.revision, c.state = rev, state
            c.source_state = {
                s.uri: checks[source_check_id(document.owner, s.uri)].state
                for s in rev.sources
                if source_check_id(document.owner, s.uri) in checks
            }
            c.assessment = assess(rev, ctx)
            if only_applicable and (
                rev.scope == "reference"
                or (rev.scope == "topical" and not in_scope(rev, c.assessment, ctx, topics))
            ):
                if inapplicable is not None:
                    inapplicable.append(c)
                continue
            if c.assessment.include or not only_applicable:
                out.append(c)
            elif inapplicable is not None:
                inapplicable.append(c)
        return out

    # ---- stage 5: ranking -------------------------------------------------------------------

    def _source_factor(self, rev: RevisionBase) -> float:
        return source_factor(rev.sources, self.cfg.source_tiers, self.cfg.corroboration_boost)[0]

    def _usage_factor(self, usage: Usage | None) -> float:
        return 1.0 + (0.05 * math.log1p(usage.recalls) if usage else 0.0)

    async def rank(
        self, cands: list[Candidate], *, query: str | None, ranked_by_text: bool
    ) -> list[Candidate]:
        mems = [c.revision.memory for c in cands if c.revision is not None]
        usages = await self.store.get_many([RecordId("usage", m.id) for m in mems])
        lanes_used = {lane for c in cands for lane in c.lanes} or {"none"}
        norm = len(lanes_used) / (RRF_K + 1)
        now = self.now()
        for c in cands:
            assert c.revision is not None and c.assessment is not None and c.doc is not None
            weights = self.cfg.lane_weights
            c.relevance = min(
                1.0, max((weights.get(lane, 1.0) * s for lane, s in c.lanes.items()), default=0.0)
            )
            rrf = sum(1.0 / (RRF_K + r) for r in c.ranks.values()) / norm if c.ranks else 0.0
            base = 0.6 * c.relevance + 0.4 * min(1.0, rrf) if ranked_by_text else 0.5
            a = c.assessment
            mult = self.cfg.kind_weights.get(c.doc.kind, 1.0) * c.revision.confidence
            if a.distance is not None:
                mult *= 1.0 + self.cfg.anchor_bonus / (1 + a.distance)
            if a.outcome.boost:
                mult *= self.cfg.sufficient_boost
            if a.outcome.demote:
                mult *= self.cfg.demote_factor
            mult *= 1.0 + 0.05 * min(a.outcome.matched, 4)
            if isinstance(c.revision, EventRev):
                age = max(0.0, (now - c.revision.occurred_at).total_seconds() / 86400)
                mult *= max(0.2, 0.5 ** (age / self.cfg.event_half_life_days))
            usage = usages.get(RecordId("usage", c.revision.memory.id))
            mult *= self._usage_factor(usage if isinstance(usage, Usage) else None)
            mult *= self._source_factor(c.revision)
            c.score = base * mult
        if self.reranker is not None and query and ranked_by_text and cands:
            await self._rerank(cands, query)
        return sorted(cands, key=lambda c: (-c.score, str(c.rev)))

    async def _rerank(self, cands: list[Candidate], query: str) -> None:
        assert self.reranker is not None
        top = sorted(cands, key=lambda c: -c.score)[: self.rerank_top_n]
        try:
            scores = await self.reranker.rerank(query, [c.doc.text for c in top if c.doc])
        except Exception as exc:  # busy, slow, unreachable or refusing: the ranking stands
            log.warning("reranker unavailable, recall uses the deterministic ranking: %s", exc)
            return
        for c, s in zip(top, scores, strict=False):
            sig = s if 0.0 <= s <= 1.0 else 1.0 / (1.0 + math.exp(-s))
            c.relevance = 0.5 * c.relevance + 0.5 * sig
            c.score = c.score * (0.5 + sig)
            c.why.append(f"reranked {sig:.2f}")

    # ---- stage 6: precedence and conflicts ---------------------------------------------------

    async def precedence(
        self, ranked: list[Candidate]
    ) -> tuple[list[Candidate], list[Caution], list[dict[str, Any]]]:
        mems = [c.revision.memory for c in ranked if c.revision is not None]
        by_memory = {c.revision.memory: c for c in ranked if c.revision is not None}
        dropped: list[dict[str, Any]] = []
        cautions: list[Caution] = []
        overridden: dict[RecordId, RecordId] = {}  # candidate rev -> memory that overrides it
        for e in await self.store.memory_edges("overrides", mems):
            if e["in_memory"] in by_memory and e["out_memory"] in by_memory:
                if not _firm(by_memory[e["in_memory"]]):
                    continue  # an overrider whose own conditions are unknown does not win yet
                overridden[by_memory[e["out_memory"]].rev] = e["in_memory"]
        seen: set[frozenset[RecordId]] = set()
        for e in await self.store.memory_edges("contradicts", mems):
            a_mem, b_mem = e["in_memory"], e["out_memory"]
            pair = frozenset((a_mem, b_mem))
            if a_mem in by_memory and b_mem in by_memory and pair not in seen:
                seen.add(pair)
                cautions.append(
                    Caution(
                        memory=a_mem,
                        message=f"contradiction unresolved between {a_mem} and "
                        f"{b_mem}: {e.get('reason') or 'both are shown'}",
                    )
                )
        kept: list[Candidate] = []
        for c in ranked:
            if c.rev in overridden:
                dropped.append({"rev": str(c.rev), "reason": f"overridden by {overridden[c.rev]}"})
            else:
                kept.append(c)
        return kept, cautions, dropped

    # ---- stage 7: collapse and ledger ---------------------------------------------------------

    def collapse(self, ranked: list[Candidate]) -> tuple[list[Candidate], list[dict[str, Any]]]:
        kept: list[Candidate] = []
        dropped: list[dict[str, Any]] = []
        for c in ranked:  # already best first
            assert c.revision is not None
            twin = next(
                (
                    k
                    for k in kept
                    if k.revision is not None
                    and k.revision.text != ""
                    and similarity(k.revision.text, c.revision.text) >= DUPLICATE_TEXT
                ),
                None,
            )
            if twin is None:
                kept.append(c)
            else:
                dropped.append({"rev": str(c.rev), "reason": f"near-duplicate of {twin.rev}"})
        return kept, dropped

    async def _ledger(
        self,
        caller: Caller,
        session: str | None,
        kept: list[Candidate],
        *,
        redeliver: bool,
        seen: Sequence[str] = (),
        workspace: str | None = None,
        window: int = 0,
        preview: bool = False,
    ) -> tuple[list[Candidate], list[Notice], list[dict[str, Any]]]:
        """Drop what this session was already shown, and what the caller says it has shown its
        own model (`seen`). Both are skipped unless the caller asked to redeliver.

        A workspace shares its recent deliveries with the other harnesses in it: opening the same
        repository twice at once should not hand the second one the whole briefing again. The
        window is what keeps that from meaning "never again" — a session a day later is a new
        reader."""
        deliveries: list[Delivery] = []
        if session:
            rows = await self.store.select(
                "delivery", {"owner": caller.owner, "session": session}, limit=5000
            )
            deliveries = [d for d in rows if isinstance(d, Delivery)]
        if workspace and window > 0:
            cutoff = self.now() - timedelta(seconds=window)
            rows = await self.store.select(
                "delivery", {"owner": caller.owner, "workspace": workspace}, limit=5000
            )
            deliveries.extend(
                d
                for d in rows
                if isinstance(d, Delivery) and d.session != session and d.delivered_at >= cutoff
            )
        delivered_revs = {d.rev for d in deliveries}
        # A preview shows the corrections a real recall would carry, but must not consume them:
        # the note is one-time per delivery, and the session still needs it on the next real call.
        notices = await self._notices(deliveries, mark=not preview) if deliveries else []
        dropped: list[dict[str, Any]] = []
        if not redeliver:
            # A client echoes the ids it was given; accept them with or without the table prefix.
            already_seen = {revision_key(value) for value in seen}
            fresh: list[Candidate] = []
            for c in kept:
                if c.rev in delivered_revs:
                    dropped.append({"rev": str(c.rev), "reason": "already delivered this session"})
                elif revision_key(str(c.rev)) in already_seen:
                    dropped.append({"rev": str(c.rev), "reason": "the caller had already seen it"})
                else:
                    fresh.append(c)
            kept = fresh
        return kept, notices, dropped

    async def _notices(self, deliveries: list[Delivery], *, mark: bool = True) -> list[Notice]:
        """The one-time corrections owed for earlier deliveries, newest state of each memory.

        `mark=False` reports them without spending them, which is what a preview does: the
        person is looking at what the next real recall would say."""
        pending = [d for d in deliveries if not d.notified]
        if not pending:
            return []
        mems = await self.store.get_many(list({d.memory for d in pending}))
        notices: list[Notice] = []
        writes: list[Update] = []
        for d in pending:
            m = mems.get(d.memory)
            if not isinstance(m, Memory) or d.id is None:
                continue
            if m.current != d.rev or m.status != "active":
                if m.status == "retracted":
                    notices.append(
                        Notice(
                            kind="retracted",
                            memory=d.memory,
                            message=f"{d.memory} (delivered earlier) was retracted: do not use it",
                        )
                    )
                else:
                    notices.append(
                        Notice(
                            kind="superseded",
                            memory=d.memory,
                            replaced_by=m.current if m.current != d.rev else None,
                            message=f"{d.memory} (delivered earlier) has changed: re-check it",
                        )
                    )
                writes.append(Update(d.id, {"notified": True}))
        if writes and mark:
            await self.store.apply(writes)
        return notices

    # ---- item building, delivery bookkeeping -----------------------------------------------------

    def _item(self, c: Candidate, *, with_lane_why: bool) -> RecallItem:
        rev, a = c.revision, c.assessment
        assert rev is not None and a is not None and c.doc is not None and c.state is not None
        why = list(c.why)
        if with_lane_why:
            why += [f"{lane} {score:.2f}" for lane, score in sorted(c.lanes.items())]
        if a.anchor:
            why.append(f"anchored at {a.anchor}" + (f" (+{a.distance})" if a.distance else ""))
        flags = list(a.flags)
        if c.state.stale:
            flags.append("stale")
        if rev.confidence < 0.6:
            flags.append("low_confidence")
        caveats = list(a.caveats)
        if rev.sources:
            _, tier = source_factor(rev.sources, self.cfg.source_tiers, 0.0)
            if tier:
                why.append(f"source tier {tier}")
            if (n := corroboration(rev.sources)) > 1:
                why.append(f"{n} independent sources")
            age = read_age_days(rev.sources, self.now())
            if self.cfg.source_stale_days and age is not None and age > self.cfg.source_stale_days:
                caveats.append(f"its source was last read {age} days ago")
        for uri, found in c.source_state.items():
            if found != "ok":
                flags.append(f"source_{found}")
                caveats.append(f"its source was reported {found}: {uri}")
        return RecallItem(
            memory=rev.memory,
            revision=c.rev,
            kind=c.doc.kind,
            text=rev.text,
            strength=rev.strength if isinstance(rev, DirectiveRev) else None,
            polarity=rev.polarity if isinstance(rev, DirectiveRev) else None,
            score=round(c.score, 4),
            relevance=round(c.relevance, 4),
            anchor=a.anchor,
            anchor_distance=a.distance,
            why=why,
            caveats=caveats,
            checks=list(a.outcome.checks),
            flags=flags,
            confidence=rev.confidence,
            valid_from=c.state.valid_from,
            detail={**_detail(rev), "seq": rev.seq},
            sources=list(rev.sources),
            vetting=c.state.vetting,
        )

    async def _record(
        self,
        caller: Caller,
        pack: RecallPack,
        request: RecallRequest,
        path: str,
        dropped: list[dict[str, Any]],
        ctx: Resolved,
        scoring: dict[str, Any] | None = None,
    ) -> None:
        now = self.now()
        items = pack.items()
        if scoring and scoring.get("candidates"):
            shown = {str(i.revision) for i in items}
            for row in scoring["candidates"]:
                row["shown"] = row["rev"] in shown
        trace_id = RecordId("recall_trace", new_id())
        writes: list[Any] = [
            Create.of(
                trace_id,
                RecallTrace(
                    owner=caller.owner,
                    actor=caller.actor_id,
                    path=path,
                    session=request.context.session,
                    via=caller.via or None,
                    abstain=pack.abstain,
                    request=(
                        {"include_shared": True, "preview": True}
                        if request.preview
                        else {"include_shared": True}
                    )
                    if request.include_shared
                    else request.model_dump(mode="json"),
                    items=[i.model_dump(mode="json", exclude={"detail"}) for i in items],
                    dropped=dropped,
                    scoring=scoring or None,
                    created_at=now,
                ),
            )
        ]
        usages = await self.store.get_many([RecordId("usage", i.memory.id) for i in items])
        for i in items:
            # A preview is a question: counting it as a use, or writing it into the session's
            # delivery ledger, would make the next real recall stay silent about what the person
            # was only looking at.
            if request.preview or request.include_shared:
                continue
            uid = RecordId("usage", i.memory.id)
            prev = usages.get(uid)
            recalls = (prev.recalls if isinstance(prev, Usage) else 0) + 1
            writes.append(
                Upsert.of(
                    uid,
                    Usage(
                        memory=i.memory,
                        recalls=recalls,
                        last_recalled_at=now,
                        helpful=prev.helpful if isinstance(prev, Usage) else 0,
                        unhelpful=prev.unhelpful if isinstance(prev, Usage) else 0,
                    ),
                )
            )
            if request.context.session:
                workspace = request.context.workspace
                key = f"{caller.owner}|{request.context.session}|{i.revision}"
                writes.append(
                    Upsert.of(
                        RecordId("delivery", hashlib.sha256(key.encode()).hexdigest()),
                        Delivery(
                            owner=caller.owner,
                            session=request.context.session,
                            workspace=workspace,
                            memory=i.memory,
                            rev=i.revision,
                            delivered_at=now,
                        ),
                    )
                )
        await self.store.apply(writes)
        pack.trace = trace_id
        await self._prune_traces()

    async def _prune_traces(self) -> None:
        """Delete traces older than the retention that no feedback cites; at most once an hour.
        A failure costs nothing."""
        days = self.cfg.trace_retention_days
        now = self.now()
        if days <= 0 or (self._last_prune and now - self._last_prune < timedelta(hours=1)):
            return
        self._last_prune = now
        try:
            stale = await self.store.uncited_traces(now - timedelta(days=days), limit=1000)
            if stale:
                await self.store.apply([Delete(rid) for rid in stale])
        except Exception:
            log.warning("recall trace retention sweep failed", exc_info=True)

    async def _receipt(
        self, caller: Caller, request: RecallRequest, pack: RecallPack, ctx: Resolved
    ) -> Receipt | None:
        """A pointer to the next step, only when the outcome calls for one (services/receipt.py)."""
        text = (request.query or "").strip()
        if not text:
            return None
        if is_follow_up(text):
            # what came back must rest on the message's own words: for "yes, do it" a large store
            # still returns its nearest memories, and none of them answers anything
            words = content_tokens(text)
            if not any(words & content_tokens(i.text) for i in pack.items()):
                return follow_up_receipt()
        if await self._reference_covers(caller, text, ctx):
            return reference_receipt()
        return None

    async def _reference_covers(self, caller: Caller, text: str, ctx: Resolved) -> bool:
        """Does one reference entry (cited material recall never delivers) contain most of the
        question's content words? Use lexical search and the same checks as delivered candidates."""
        if len(content_tokens(text)) < REFERENCE_MIN_WORDS:
            return False
        owners = caller.visible_owners()
        hits = await self.store.search_text(text, owners, reference=True, limit=5)
        if not hits:
            return False
        visible = await self.hydrate(
            {h.rev: Candidate(h.rev) for h in hits}, ctx, owners=owners, only_applicable=False
        )
        return any(
            c.doc is not None and coverage(text, c.doc.text) >= REFERENCE_COVERAGE for c in visible
        )

    def _affordances(self, pack: RecallPack) -> list[str]:
        out: list[str] = []
        for m in pack.more:
            out.append(f"{m.count} more {m.section.replace('_', ' ')} did not fit: {m.hint}")
        revised = [i for i in pack.items() if i.detail.get("seq", 1) > 1]
        if revised:
            out.append(f"{len(revised)} item(s) have earlier revisions: ask supersession_chain")
        checks = sorted({c for i in pack.items() for c in i.checks})
        if checks:
            out.append("verify before acting: " + "; ".join(checks))
        if any("shared" not in item.flags for item in pack.items()):
            out.append("get(<memory id>, expand=...) shows evidence, links and history")
        return out

    async def _previous_subject(self, caller: Caller, request: RecallRequest) -> RecordId | None:
        """Use only the latest actual turn. Never search past an intervening topic."""
        if request.subject_tracking != "continue" or not self.cfg.subject_window_seconds:
            return None
        assert request.context.session
        recent = await self.store.recent_turns(
            caller.owner, caller.actor_id, request.context.session
        )
        if not recent:
            return None
        last = recent[0]
        if (
            (len(recent) > 1 and recent[1].created_at == last.created_at)
            or not timedelta(0)
            <= self.now() - last.created_at
            <= timedelta(seconds=self.cfg.subject_window_seconds)
            or last.request.get("context", {}).get("workspace") != request.context.workspace
        ):
            return None
        subject = (last.scoring or {}).get("fact_subject")
        if not isinstance(subject, str) or not subject.startswith("concept:"):
            return None
        return RecordId.parse(subject)

    async def _lookup_facts(self, caller: Caller, request: RecallRequest) -> RecallPack:
        lookup = request.fact_lookup
        if request.subject_tracking and (
            not (request.context.session or "").strip() or not (lookup or request.infer_facts)
        ):
            raise InvalidRequestError("subject_tracking requires a session and a fact request")
        if lookup and request.infer_facts:
            raise InvalidRequestError("choose fact_lookup or infer_facts")
        if (
            request.shared_only
            or request.include_shared
            or (request.kinds and set(request.kinds) != {"fact"})
        ):
            raise InvalidRequestError("fact_lookup requires owned or global facts only")
        ctx = await self.resolve_context(request.context)
        owners = caller.visible_owners()
        previous = await self._previous_subject(caller, request)
        continued = False
        partial: FactResolution | None = None
        if lookup is None:
            query = request.query or ""
            mentions = ctx.ontology.mentions(query)
            if len({m.concept for m in mentions}) > 20:
                raise InvalidRequestError("too many concepts for fact lookup")
            subjects: dict[RecordId, set[str]] = {}
            named = list(dict.fromkeys(m.concept for m in mentions))
            candidates_to_check = named.copy()
            if previous and previous not in named:
                concept = ctx.ontology.concepts.get(previous)
                if concept and concept.status == "active":
                    candidates_to_check.append(previous)
            for subject in candidates_to_check:
                if subject not in named:
                    if subjects:
                        break
                    continued = True
                docs = await self.store.docs(
                    owners, fact_subject=subject, reference=False, limit=self.cfg.overfetch + 1
                )
                if continued and len(docs) > self.cfg.overfetch:
                    break
                if len(docs) > self.cfg.overfetch:
                    raise InvalidRequestError("too many facts for inference, specify fact_lookup")
                candidates = await self.hydrate(
                    {d.rev: Candidate(d.rev, doc=d) for d in docs}, ctx, owners=owners, topics=query
                )
                fields = {
                    c.revision.predicate
                    for c in candidates
                    if isinstance(c.revision, FactRev) and c.revision.subject == subject
                }
                if fields:
                    subjects[subject] = fields
            resolved = resolve_fact_question(
                query,
                ctx.ontology,
                mentions,
                subjects,
                continued=continued,
                excerpt=request.infer_facts == "excerpt",
            )
            if isinstance(resolved, FactResolution):
                return await self._finish(
                    caller,
                    request,
                    "recall",
                    [],
                    [Caution(message=resolved.question or "Clarify this lookup.")],
                    ctx,
                    [],
                    guidance=resolved,
                    previous_subject=previous,
                    continued=continued,
                )
            lookup, partial = resolved
            request = request.model_copy(update={"fact_lookup": lookup, "infer_facts": None})
        predicates = list(dict.fromkeys(lookup.predicates))
        docs = await self.store.docs(
            owners,
            fact_subject=lookup.subject,
            fact_predicates=predicates,
            reference=False,
            limit=self.cfg.overfetch + 1,
        )
        if len(docs) > self.cfg.overfetch:
            raise InvalidRequestError("too many facts for this lookup, narrow the predicates")
        visible = await self.hydrate(
            {d.rev: Candidate(d.rev, doc=d) for d in docs},
            ctx,
            owners=owners,
            topics=request.query or "",
        )
        groups: dict[str, list[Candidate]] = {p: [] for p in predicates}
        for candidate in visible:
            rev = candidate.revision
            if (
                isinstance(rev, FactRev)
                and rev.subject == lookup.subject
                and rev.predicate in groups
            ):
                candidate.why.append("exact subject and predicate")
                candidate.relevance = candidate.score = 1.0
                groups[rev.predicate].append(candidate)
        # Give each requested field a turn before filling with alternate records.
        ordered = [
            group[i] for i in range(len(visible)) for group in groups.values() if i < len(group)
        ]
        return await self._finish(
            caller,
            request,
            "recall",
            ordered,
            [],
            ctx,
            [],
            saw_candidates=bool(docs),
            guidance=partial,
            previous_subject=previous,
            continued=continued,
        )

    # ---- public operations -----------------------------------------------------------------

    async def recall(self, caller: Caller, request: RecallRequest) -> RecallPack:
        """Path B: what is relevant to this message, in this context. Silent when nothing
        clears the relevance threshold."""
        if request.fact_lookup is not None or request.infer_facts or request.subject_tracking:
            return await self._lookup_facts(caller, request)
        if request.shared_only:
            return await self.recall_shared(caller, request)
        ctx = await self.resolve_context(request.context)
        text = " ".join([request.query or "", *request.hints]).strip()
        dropped: list[dict[str, Any]] = []
        if not text:
            return await self._finish(caller, request, "recall", [], [], ctx, dropped)
        cands = await self.query_candidates(caller, text, ctx, request.kinds)
        inapplicable: list[Candidate] = []
        visible = await self.hydrate(
            cands,
            ctx,
            owners=caller.visible_owners(),
            query=text,
            topics=text,
            inapplicable=inapplicable,
        )
        ranked = await self.rank(visible, query=text, ranked_by_text=True)
        relevant: list[Candidate] = []
        for c in ranked:
            if c.relevance >= self.cfg.relevance_threshold or (
                c.assessment is not None and c.assessment.outcome.triggered
            ):
                relevant.append(c)
            else:
                dropped.append(
                    {"rev": str(c.rev), "reason": f"below threshold ({c.relevance:.2f})"}
                )
        relevant += await self.triggered_extras(caller, request, relevant)
        weights = self.cfg.lane_weights
        near_miss = any(
            min(
                1.0,
                max(
                    (weights.get(lane, 1.0) * score for lane, score in c.lanes.items()),
                    default=0.0,
                ),
            )
            >= self.cfg.relevance_threshold
            or (c.assessment is not None and c.assessment.outcome.triggered)
            for c in inapplicable
        )
        return await self._finish(
            caller,
            request,
            "recall",
            relevant,
            [],
            ctx,
            dropped,
            saw_candidates=bool(visible or inapplicable),
            inapplicable=near_miss,
        )

    async def _shared_items(
        self, caller: Caller, request: RecallRequest
    ) -> tuple[list[RecallItem], bool]:
        query = " ".join([request.query or "", *request.hints])
        ranked = await self.sharing.rank(caller, query, request.kinds)
        seen: set[str] = set() if request.preview or request.redeliver else set(request.seen)
        items = [
            RecallItem(
                memory=item.memory,
                revision=item.revision,
                kind=item.kind,
                text=item.text,
                caveats=["shared evidence"],
                flags=["shared"],
                score=score,
                relevance=score,
            )
            for item, score in ranked
            if str(item.revision) not in seen
        ]
        return items, bool(ranked)

    async def recall_shared(self, caller: Caller, request: RecallRequest) -> RecallPack:
        if request.include_shared:
            raise InvalidRequestError("choose either shared_only or include_shared")
        session = request.context.session
        if session and not request.preview and self.cfg.subject_window_seconds:
            recent = await self.store.recent_turns(caller.owner, caller.actor_id, session)
            if recent and (recent[0].scoring or {}).get("fact_subject"):
                # End an active conversation without logging the query or any grant data.
                marker = RecallTrace(
                    owner=caller.owner,
                    actor=caller.actor_id,
                    session=session,
                    path="recall",
                    request={"shared_only": True},
                    items=[],
                    created_at=self.now(),
                )
                await self.store.apply([Create.of(RecordId("recall_trace", new_id()), marker)])
        items, matched = await self._shared_items(caller, request)
        pack = build_pack(
            "recall",
            items,
            budget_tokens=request.budget_tokens or self.cfg.default_budget_tokens,
            profile=request.profile,
            skip_oversized_evidence=True,
        )
        pack.preview = True
        pack.delivered = [item.revision for item in pack.items()]
        if pack.silent:
            pack.abstain = "already_delivered" if matched and not items else "no_match"
        if pack.delivered:
            pack.affordances = ["get_shared(<memory id>) to read the shared revision"]
        return pack

    async def triggered_extras(
        self, caller: Caller, request: RecallRequest, have: list[Candidate]
    ) -> list[Candidate]:
        """The trigger lane of input-driven recall: memories whose `trigger` qualifier is
        satisfied by the conditions in `request.context` are delivered whatever the message says
        (a briefing already does this). Needs signals: a trigger is a condition on observed
        state."""
        if not request.context.signals:
            return []
        _, keep = await self.briefing_candidates(caller, request)
        known = {c.rev for c in have}
        extra = [
            c
            for c in keep
            if c.assessment is not None and c.assessment.outcome.triggered and c.rev not in known
        ]
        return await self.rank(extra, query=None, ranked_by_text=False) if extra else []

    async def briefing_candidates(
        self, caller: Caller, request: RecallRequest, topics: str = ""
    ) -> tuple[Resolved, list[Candidate]]:
        """The memories a briefing would carry before ranking and packing (see `in_scope`)."""
        ctx = await self.resolve_context(request.context)
        owners = caller.visible_owners()
        docs = await self.store.docs(
            owners,
            kinds=request.kinds,
            anchors=list(ctx.chain.distance),
            unanchored=True,
            reference=False,
            limit=5000,
        )
        cands = {d.rev: Candidate(d.rev, doc=d) for d in docs}
        visible = await self.hydrate(cands, ctx, owners=owners)
        keep: list[Candidate] = []
        for c in visible:
            assert c.doc is not None and c.revision is not None and c.assessment is not None
            a = c.assessment
            anchored_here = a.distance is not None
            if not in_scope(c.revision, a, ctx, topics):
                continue
            if (
                c.doc.kind == "directive"
                or c.revision.scope == "topical"  # in scope: the work is about its subject
                or a.outcome.triggered
                or (
                    anchored_here
                    and not (isinstance(c.revision, TaskRev) and c.revision.state != "open")
                )
                or (
                    isinstance(c.revision, TaskRev)
                    and c.revision.state == "open"
                    and (c.revision.due is not None and c.revision.due <= self.now())
                )
            ):
                keep.append(c)
        return ctx, keep

    async def briefing(
        self, caller: Caller, request: RecallRequest, topics: str = ""
    ) -> RecallPack:
        """Path C: what applies here, with no question. Complete for directives that are in
        scope: unanchored ones that are about something else are left out."""
        if request.fact_lookup is not None or request.infer_facts or request.subject_tracking:
            raise InvalidRequestError("fact_lookup is only supported on recall")
        if request.shared_only or request.include_shared:
            raise InvalidRequestError("shared retrieval is supported on recall and search")
        ctx, keep = await self.briefing_candidates(caller, request, topics)
        ranked = await self.rank(keep, query=None, ranked_by_text=False)
        return await self._finish(
            caller, request, "briefing", ranked, [], ctx, [], saw_candidates=True
        )

    async def check(self, caller: Caller, intent: str, context: RecallContext) -> CheckResult:
        """Path E: about to do something with side effects. Applicable directives,
        prerequisites and lessons for this intent, plus every applicable `must`."""
        request = RecallRequest(
            context=context,
            query=intent,
            kinds=["directive", "lesson", "procedure", "decision"],
            profile="compact",
            redeliver=True,  # an explicit check always answers in full, whatever the ledger says
            gate=False,  # an action is never a pleasantry
        )
        pack = await self.recall(caller, request)
        briefing = await self.briefing(
            caller,
            RecallRequest(context=context, kinds=["directive"], profile="compact", redeliver=True),
            topics=intent,
        )
        relevant = pack.items()  # what the intent itself matched, before the standing musts
        has_checks = any(i.checks for i in relevant)
        known = {x.memory for x in relevant}
        musts = [i for i in briefing.must_follow if i.memory not in known]
        pack.must_follow = [*pack.must_follow, *musts]
        pack.path = "check"
        # A correction owed for an earlier delivery is something this check has to say, so it is
        # not silent: `check` answers questions about the action, and a stale answer is one.
        pack.silent = not pack.items() and not pack.notices
        pack.delivered = [i.revision for i in pack.items()]
        # Nothing was written about this action.
        pack.abstain = "no_match" if pack.silent else None
        pack.rendered = render_pack(pack, request.profile, event_dates=self.cfg.render_event_dates)
        pack.tokens = estimate_tokens(pack.rendered) if pack.rendered else 0
        pack.affordances = self._affordances(pack)
        # the verdict reflects what matches this intent; standing musts are listed, not judged
        verdict: Literal["clear", "caution"] = "caution" if relevant or has_checks else "clear"
        summary = (
            f"{len(relevant)} item(s) match this action; review them before acting"
            if relevant
            else "nothing in memory is specific to this action here"
            + (f" ({len(musts)} standing must-follow rule(s) listed)" if musts else "")
        )
        return CheckResult(verdict=verdict, summary=summary, pack=pack)

    async def _finish(
        self,
        caller: Caller,
        request: RecallRequest,
        path: Literal["recall", "briefing", "check"],
        ranked: list[Candidate],
        extra_cautions: list[Caution],
        ctx: Resolved,
        dropped: list[dict[str, Any]],
        scoring: dict[str, Any] | None = None,
        *,
        saw_candidates: bool = False,
        inapplicable: bool = False,
        guidance: FactResolution | None = None,
        previous_subject: RecordId | None = None,
        continued: bool = False,
    ) -> RecallPack:
        kept, cautions, d1 = await self.precedence(ranked)
        conflicts: set[str] = set()
        available: set[str] = (
            {c.revision.predicate for c in kept if isinstance(c.revision, FactRev)}
            if request.fact_lookup
            else set()
        )
        d2: list[dict[str, Any]] = []
        if request.fact_lookup is None:
            kept, d2 = self.collapse(kept)
        elif request.fact_lookup.single_value:
            values: dict[str, set[str | RecordId]] = {}
            for candidate in kept:
                if isinstance(candidate.revision, FactRev):
                    fact = candidate.revision
                    values.setdefault(fact.predicate, set()).add(fact.object)
            conflicts = {field for field, objects in values.items() if len(objects) > 1}
            if conflicts:
                kept = [
                    c
                    for c in kept
                    if isinstance(c.revision, FactRev) and c.revision.predicate not in conflicts
                ]
                for predicate in sorted(conflicts):
                    extra_cautions.append(
                        Caution(
                            message=f"Conflicting values for {predicate}. "
                            "Leave this field unresolved."
                        )
                    )
        kept, notices, d3 = await self._ledger(
            caller,
            request.context.session,
            kept,
            # A preview asks what a fresh session would get: neither the ledger nor `seen` may
            # hide anything, or the answer would describe this session rather than the query.
            redeliver=request.redeliver or request.preview,
            seen=() if request.preview else request.seen,
            workspace=request.context.workspace,
            window=self.cfg.workspace_window,
            preview=request.preview,
        )
        budget = request.budget_tokens or (
            self.cfg.briefing_budget_tokens
            if path == "briefing"
            else self.cfg.default_budget_tokens
        )
        items = [self._item(c, with_lane_why=path != "briefing") for c in kept]
        if request.fact_lookup and request.fact_lookup.excerpt:
            for item in items:
                excerpt_fact(item)
        shown = {i.memory for i in items}
        cautions = [c for c in cautions if c.memory in shown or c.memory is None]
        cautions += extra_cautions
        cautions += [
            Caution(
                memory=i.memory,
                message=f"{i.memory} is stale: what it was derived from changed or was retracted",
            )
            for i in items
            if "stale" in i.flags
        ]

        def assemble(ranked_items: list[RecallItem]) -> RecallPack:
            result = build_pack(
                path,
                ranked_items,
                budget_tokens=budget,
                profile=request.profile,
                cautions=cautions,
                knowledge_budget_tokens=0
                if request.fact_lookup
                else self.cfg.knowledge_budget_tokens,
                skip_oversized_evidence=self.cfg.skip_oversized_evidence,
                selective_evidence_backfill=self.cfg.selective_evidence_backfill,
                event_dates=self.cfg.render_event_dates,
                session_first=path == "recall" and request.session_first,
            )
            result.notices = notices
            result.unresolved = ctx.unresolved
            result.silent = not result.items() and not notices
            result.delivered = [i.revision for i in result.items()]
            result.preview = request.preview or request.include_shared
            return result

        pack = assemble(items)
        pack.fact_resolution = guidance
        if lookup := request.fact_lookup:
            predicates = list(dict.fromkeys(lookup.predicates))
            shown_fields: dict[str, list[RecordId]] = {}
            for item in pack.items():
                field = item.detail.get("predicate")
                if isinstance(field, str) and field in predicates:
                    shown_fields.setdefault(field, []).append(item.revision)
            resolution = FactResolution(
                action="clarify_fields" if guidance else "use_evidence",
                unmatched=guidance.unmatched if guidance else [],
                available_predicates=guidance.available_predicates if guidance else [],
                question=guidance.question if guidance else None,
                subject=lookup.subject,
                predicates=predicates,
                evidence=shown_fields,
                conflicts=[p for p in predicates if p in conflicts],
                missing=[p for p in predicates if p not in available],
                omitted=[
                    p for p in predicates if p in available - conflicts and p not in shown_fields
                ],
            )
            if conflicts:
                resolution.action = "resolve_conflict"
                resolution.question = (
                    "Which source or current value should I use for the disputed fields?"
                )
            elif resolution.omitted:
                resolution.action = "retry"
            elif not shown_fields:
                resolution.action = "no_match"
            pack.fact_resolution = resolution
        if request.subject_tracking and (info := pack.fact_resolution):
            if info.subject is None or info.action == "no_match" or info.subject.table != "concept":
                info.subject_source = "cleared"
            else:
                info.subject_source = (
                    "continued"
                    if continued
                    else "switched"
                    if previous_subject and previous_subject != info.subject
                    else "explicit"
                )
                if not request.preview:
                    scoring = {"fact_subject": str(info.subject)}
        if pack.silent:
            # Name the silence, so a client can tell "nothing matches" from "nothing applies
            # here" from "you already have it" — the third is not a failure, the first two are.
            reasons = [str(d.get("reason", "")) for d in [*dropped, *d1, *d2, *d3]]
            # One candidate dropped below threshold must not hide the reason the relevant
            # ones are absent: the reader has already been shown them.
            only_seen = any("already delivered" in r or "had already seen" in r for r in reasons)
            below = any(r.startswith("below threshold") for r in reasons)
            if inapplicable:
                pack.abstain = "not_applicable_here"
            elif only_seen:
                pack.abstain = "already_delivered"
            elif below or not saw_candidates:
                pack.abstain = "no_match"
            else:
                pack.abstain = "not_applicable_here"
        if path == "recall" and request.fact_lookup is None and not request.infer_facts:
            pack.receipt = await self._receipt(caller, request, pack, ctx)
        pack.affordances = self._affordances(pack)
        pack.rendered = render_pack(pack, request.profile, event_dates=self.cfg.render_event_dates)
        pack.tokens = estimate_tokens(pack.rendered) if pack.rendered else 0
        await self._record(caller, pack, request, path, [*dropped, *d1, *d2, *d3], ctx, scoring)
        if not request.include_shared:
            return pack

        # Resolve grants after the final owner-only model and trace work. Rendering and
        # delivery after the grant check are synchronous.
        shared, _ = await self._shared_items(caller, request)
        if not shared:
            return pack
        merged = assemble(
            [
                item.model_copy(update={"score": 1 / rank, "relevance": 1 / rank})
                for rank, item in enumerate(merge_ranked(items, shared), start=1)
            ]
        )
        merged.trace = pack.trace
        merged.abstain = "no_match" if merged.silent else None
        merged.affordances = self._affordances(merged)
        if any("shared" in item.flags for item in merged.items()):
            merged.affordances.append("get_shared(<memory id>) to read the shared revision")
        merged.rendered = render_pack(
            merged, request.profile, event_dates=self.cfg.render_event_dates
        )
        merged.tokens = estimate_tokens(merged.rendered) if merged.rendered else 0
        return merged


__all__ = ["RecallService", "assess", "estimate_tokens"]
