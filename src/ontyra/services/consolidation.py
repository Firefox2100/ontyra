"""Duplicate detection: a read-only scan that reports clusters of memories saying the same
thing, and restatements with a changed value (updates).

Candidates come from the vectors the index already holds: live memories of the same kind and
owner, close in cosine, and applicable in a common place. A pair that differs only in a value is
an update, not a duplicate (`dedupe`). Otherwise an optional decision model is asked, in both
orders, whether the two say the same thing; without one (or when it cannot answer) the cosine
rule decides. The scan changes nothing: a duplicate is resolved by an ordinary proposal.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Sequence
from datetime import UTC, datetime

from ontyra.models import RecordId
from ontyra.models.consolidation import (
    ConsolidationSettings,
    CorroborationCandidate,
    DuplicateCluster,
    Member,
    PairScore,
    PairVerdict,
    ScanReport,
    ScanRequest,
    UpdateCandidate,
    pair_verdict_id,
)
from ontyra.models.kinds import RevisionBase
from ontyra.models.search import SearchDoc
from ontyra.ports import DecisionError, Embedder, StatementComparer, Store
from ontyra.ports.writes import Delete, Upsert
from ontyra.services.context import Caller
from ontyra.services.dedupe import (
    anchors_compatible,
    claim_values,
    is_update,
    lexical_pairs,
    one_document,
    same_subject,
)
from ontyra.services.quotas import Quotas
from ontyra.services.spaces import EmbeddingSpaces

log = logging.getLogger(__name__)


class ConsolidationService:
    quotas: Quotas | None = None  # set by the composition root (per-account limits)

    def __init__(
        self,
        store: Store,
        embedder: Embedder | None,
        settings: ConsolidationSettings,
        comparer: StatementComparer | None = None,
        spaces: EmbeddingSpaces | None = None,
    ) -> None:
        self.store = store
        self.embedder = embedder
        self.settings = settings
        self.comparer = comparer
        self.spaces = spaces

    async def scan(
        self, caller: Caller, request: ScanRequest, *, throttle: bool = True
    ) -> ScanReport:
        if throttle and self.quotas is not None:
            self.quotas.cooldown(caller, "scan")
        cfg = self.settings
        docs = await self._all_docs(caller, request.kinds)
        report = ScanReport(
            scanned=len(docs),
            unembedded=len(docs),
            decision_model=self.comparer.name if self.comparer else None,
        )
        if self.embedder is None:
            report.note = "no embedder is configured: duplicates are found by similarity"
            return report
        by_rev = {d.rev: d for d in docs}
        space = await self.spaces.active() if self.spaces is not None else None
        if space is None:
            report.note = "no embedding space is active: nothing to compare"
            return report
        report.unembedded = len(docs) - await self.store.count_vectors(space)

        found, cross = await self._candidates(docs, by_rev, space)
        texts = await self._texts({r for pair in (*found, *cross) for r in pair})
        duplicates: list[tuple[PairScore, SearchDoc, SearchDoc]] = []
        to_judge: list[tuple[float, RecordId, RecordId, float]] = []
        for (a_rev, b_rev), (cosine, lexical) in found.items():
            a, b = by_rev[a_rev], by_rev[b_rev]
            ta, tb = texts.get(a_rev, a.text), texts.get(b_rev, b.text)
            if is_update(ta, tb):
                if one_document(a.sources, b.sources):
                    continue  # sibling rows of one document, not a changed value
                if request.updates:
                    old, new = sorted((a, b), key=lambda d: d.created_at)
                    report.updates.append(
                        UpdateCandidate(
                            older=_member(old, texts), newer=_member(new, texts), cosine=cosine
                        )
                    )
                continue
            to_judge.append((cosine + lexical, a_rev, b_rev, cosine))
        for (a_rev, b_rev), (cosine, _) in cross.items():
            a, b = by_rev[a_rev], by_rev[b_rev]
            ta, tb = texts.get(a_rev, a.text), texts.get(b_rev, b.text)
            # the same claim, the same values, about different things that are related
            va, vb = claim_values(ta, a.about), claim_values(tb, b.about)
            if va and va == vb and not one_document(a.sources, b.sources):
                old, new = sorted((a, b), key=lambda d: d.created_at)
                report.corroborations.append(
                    CorroborationCandidate(
                        a=_member(old, texts), b=_member(new, texts), cosine=cosine
                    )
                )
        report.corroborations.sort(key=lambda c: -c.cosine)
        to_judge.sort(key=lambda t: -t[0])
        model = self.comparer.name if self.comparer is not None else None
        known = await self._known(to_judge, model)
        pending: list[tuple[SearchDoc, SearchDoc, float]] = []
        for _, a_rev, b_rev, cosine in to_judge:
            a, b = by_rev[a_rev], by_rev[b_rev]
            same = known.get(pair_verdict_id(a_rev, b_rev, model or ""))
            if same is not None:
                report.cached += 1
                score = self._verdict(a, b, cosine, same, report)
                if score is not None:
                    duplicates.append((score, a, b))
            elif self.comparer is not None and len(pending) >= cfg.max_judged:
                report.unjudged += 1
            else:
                pending.append((a, b, cosine))
        # asked a few at a time, and stored as they come in: a scan that is cut short (a client
        # timeout, a restart) keeps what the model already said
        step = max(1, cfg.parallel)
        for start in range(0, len(pending), step):
            group = pending[start : start + step]
            results = await asyncio.gather(
                *(
                    self._judge(
                        a, b, texts.get(a.rev, a.text), texts.get(b.rev, b.text), cosine, report
                    )
                    for a, b, cosine in group
                )
            )
            answered: list[tuple[SearchDoc, SearchDoc, float]] = []
            for (a, b, _), (score, same) in zip(group, results, strict=True):
                if score is not None:
                    duplicates.append((score, a, b))
                if same is not None:
                    answered.append((a, b, same))
            if model is not None and answered:
                await self._remember(answered, model)
        if model is not None:
            await self._forget(by_rev, model, caller)
        report.duplicates = _clusters(duplicates, texts)
        report.updates.sort(key=lambda u: -u.cosine)
        return report

    async def _all_docs(self, caller: Caller, kinds: Sequence[str]) -> list[SearchDoc]:
        """Every live memory the caller sees, read a batch at a time (at most `max_memories`)."""
        cfg = self.settings
        docs: list[SearchDoc] = []
        while len(docs) < cfg.max_memories:
            page = await self.store.docs(
                caller.visible_owners(),
                kinds=kinds,
                limit=min(cfg.batch, cfg.max_memories - len(docs)),
                offset=len(docs),
            )
            docs += page
            if len(page) < cfg.batch:
                break
        return docs

    async def _candidates(
        self, docs: Sequence[SearchDoc], by_rev: dict[RecordId, SearchDoc], space: str
    ) -> tuple[
        dict[tuple[RecordId, RecordId], tuple[float, float]],
        dict[tuple[RecordId, RecordId], tuple[float, float]],
    ]:
        """Close pairs of the same kind and owner that are about the same thing and apply in a
        common place, each once, as `(cosine, lexical overlap)`.

        The second dict holds the pairs about different things (no shared concept): they are never
        duplicates or updates, but the scan reads them for agreement.

        Two sources: the nearest neighbours in the embedding index (the same idea), and memories
        that share rare words (the same subject). The cosine of a pair only the second source
        found is computed from the stored vectors."""
        cfg = self.settings
        pairs: dict[tuple[str, str], tuple[RecordId, RecordId, float | None, float]] = {}
        apart: dict[tuple[str, str], tuple[RecordId, RecordId, float | None, float]] = {}

        def add(a: RecordId, b: RecordId, cosine: float | None, lexical: float) -> None:
            x, y = by_rev[a], by_rev[b]
            if (
                a == b
                or x.kind != y.kind
                or x.owner != y.owner
                or not anchors_compatible(x.anchors, y.anchors)
            ):
                return
            # about different things: never a duplicate or an update, but kept to see agreement
            target = pairs if same_subject(x.about, y.about) else apart
            key = tuple(sorted((str(a), str(b))))
            old = target.get((key[0], key[1]))
            if old is not None:
                cosine = cosine if cosine is not None else old[2]
                lexical = max(lexical, old[3])
            target[(key[0], key[1])] = (a, b, cosine, lexical)

        for start in range(0, len(docs), cfg.batch):
            chunk = docs[start : start + cfg.batch]
            vectors = await self.store.vectors(space, [d.rev for d in chunk])
            for doc in chunk:
                vector = vectors.get(doc.rev)
                if vector is None:
                    continue
                hits = await self.store.search_vector(
                    vector,
                    [doc.owner],
                    space=space,
                    kinds=[doc.kind],
                    reference=None,
                    limit=cfg.neighbours + 1,
                )
                for hit in hits:
                    if hit.rev in by_rev and hit.score >= cfg.candidate_cosine:
                        add(doc.rev, hit.rev, hit.score, 0.0)
        for a, b, overlap in lexical_pairs(
            [(d.rev, d.text) for d in docs],
            neighbours=cfg.lexical_neighbours,
            floor=cfg.lexical_floor,
            common=cfg.common_word,
        ):
            add(a, b, None, overlap)

        # a pair found by words alone still has to be close in meaning
        vectors: dict[RecordId, list[float]] = {}
        wanted = [(x, y) for x, y, c, _ in (*pairs.values(), *apart.values()) if c is None]
        for start in range(0, len(wanted), cfg.batch):
            revs = {r for pair in wanted[start : start + cfg.batch] for r in pair}
            vectors.update(await self.store.vectors(space, list(revs - set(vectors))))

        def close(
            found: dict[tuple[str, str], tuple[RecordId, RecordId, float | None, float]],
        ) -> dict[tuple[RecordId, RecordId], tuple[float, float]]:
            out: dict[tuple[RecordId, RecordId], tuple[float, float]] = {}
            for x, y, cosine, lexical in found.values():
                if cosine is None:
                    vx, vy = vectors.get(x), vectors.get(y)
                    if vx is None or vy is None:
                        continue
                    cosine = _cosine(vx, vy)
                    if cosine < cfg.candidate_cosine:
                        continue
                out[(x, y)] = (cosine, lexical)
            return out

        return close(pairs), close(apart)

    async def _texts(self, revs: set[RecordId]) -> dict[RecordId, str]:
        """The statement of each revision (its `text`, not the longer indexed text)."""
        found = await self.store.get_many(list(revs))
        return {r: rec.text for r, rec in found.items() if isinstance(rec, RevisionBase)}

    async def _known(
        self, to_judge: Sequence[tuple[float, RecordId, RecordId, float]], model: str | None
    ) -> dict[RecordId, float]:
        """The answers an earlier scan stored for these pairs, by the decision model now in use."""
        if model is None or not to_judge:
            return {}
        ids = [pair_verdict_id(a, b, model) for _, a, b, _ in to_judge]
        found: dict[RecordId, float] = {}
        for start in range(0, len(ids), self.settings.batch):
            rows = await self.store.get_many(ids[start : start + self.settings.batch])
            found.update({k: v.same for k, v in rows.items() if isinstance(v, PairVerdict)})
        return found

    async def _remember(
        self, asked: Sequence[tuple[SearchDoc, SearchDoc, float]], model: str
    ) -> None:
        """Store what the model said, so the next scan does not ask again."""
        now = datetime.now(UTC)
        for start in range(0, len(asked), self.settings.batch):
            await self.store.apply(
                [
                    Upsert.of(
                        pair_verdict_id(a.rev, b.rev, model),
                        PairVerdict(
                            owner=a.owner,
                            a=min(str(a.rev), str(b.rev)),
                            b=max(str(a.rev), str(b.rev)),
                            model=model,
                            same=same,
                            judged_at=now,
                        ),
                    )
                    for a, b, same in asked[start : start + self.settings.batch]
                ]
            )

    async def _forget(self, by_rev: dict[RecordId, SearchDoc], model: str, caller: Caller) -> None:
        """Drop answers that can no longer be used: by another model, about a revision that is
        not live any more (a revision never returns), or under an id this derivation no longer
        produces (a row's id is a fingerprint of its fields, and the derivation may change)."""
        rows = await self.store.select(
            "pair_verdict", where_in={"owner": caller.visible_owners()}, limit=100000
        )
        stale: list[RecordId] = []
        for r in rows:
            if not isinstance(r, PairVerdict) or r.id is None:
                continue
            a, b = RecordId.parse(r.a), RecordId.parse(r.b)
            if (
                r.model != model
                or a not in by_rev
                or b not in by_rev
                or r.id != pair_verdict_id(a, b, r.model)
            ):
                stale.append(r.id)
        for start in range(0, len(stale), self.settings.batch):
            await self.store.apply([Delete(i) for i in stale[start : start + self.settings.batch]])

    def _verdict(
        self, a: SearchDoc, b: SearchDoc, cosine: float, same: float, report: ScanReport
    ) -> PairScore | None:
        if same < self.settings.confirm:
            report.rejected += 1
            return None
        return PairScore(a=a.memory, b=b.memory, cosine=cosine, same=same, judged_by="model")

    async def _ask(self, ta: str, tb: str) -> tuple[float, float]:
        """Both orders, one request at a time (a server with a small admission queue refuses the
        second of two at once), each retried after a short wait when the model errors."""
        assert self.comparer is not None
        out: list[float] = []
        for first, second in ((ta, tb), (tb, ta)):
            for attempt in range(self.settings.retries + 1):
                try:
                    out.append(await self.comparer.same(first, second))
                    break
                except DecisionError:
                    if attempt >= self.settings.retries:
                        raise
                    await asyncio.sleep(self.settings.retry_wait * (attempt + 1))
        return out[0], out[1]

    async def _judge(
        self, a: SearchDoc, b: SearchDoc, ta: str, tb: str, cosine: float, report: ScanReport
    ) -> tuple[PairScore | None, float | None]:
        """A `PairScore` when the pair is a duplicate, `None` when it is not, and the model's
        answer when it gave one (to be stored)."""
        cfg = self.settings
        if self.comparer is not None:
            try:
                ab, ba = await self._ask(ta, tb)
            except DecisionError as exc:
                log.warning("decision model could not compare a pair: %s", exc)
                report.model_errors += 1
            else:
                same = min(ab, ba)
                return self._verdict(a, b, cosine, same, report), same
        if cosine >= cfg.duplicate_cosine:
            return (
                PairScore(a=a.memory, b=b.memory, cosine=cosine, judged_by="cosine"),
                None,
            )
        return None, None


def _member(doc: SearchDoc, texts: dict[RecordId, str]) -> Member:
    return Member(
        owner=doc.owner,
        memory=doc.memory,
        revision=doc.rev,
        kind=doc.kind,
        text=texts.get(doc.rev, doc.text),
        created_at=doc.created_at,
    )


def _clusters(
    found: Sequence[tuple[PairScore, SearchDoc, SearchDoc]], texts: dict[RecordId, str]
) -> list[DuplicateCluster]:
    """Connected components of the duplicate pairs, largest first."""
    parent: dict[RecordId, RecordId] = {}

    def find(x: RecordId) -> RecordId:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    docs: dict[RecordId, SearchDoc] = {}
    for _, a, b in found:
        docs[a.memory], docs[b.memory] = a, b
        parent[find(a.memory)] = find(b.memory)
    groups: dict[RecordId, list[SearchDoc]] = {}
    pairs: dict[RecordId, list[PairScore]] = {}
    for memory, doc in docs.items():
        groups.setdefault(find(memory), []).append(doc)
    for score, a, _ in found:
        pairs.setdefault(find(a.memory), []).append(score)
    out: list[DuplicateCluster] = []
    for root, members in groups.items():
        members.sort(key=lambda d: d.created_at)
        out.append(
            DuplicateCluster(
                members=[_member(d, texts) for d in members],
                pairs=sorted(pairs[root], key=lambda p: -p.cosine),
                keep=members[0].memory,
            )
        )
    return sorted(out, key=lambda c: (-len(c.members), -c.pairs[0].cosine))


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0
