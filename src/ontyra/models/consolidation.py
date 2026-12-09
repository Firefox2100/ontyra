"""Duplicate and update candidates found by a consolidation scan (a report, never a change)."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from ontyra.models.base import Indexed, MemoryRef, Model, OwnerRef, Record, RecordId, RevRef
from ontyra.models.kinds import KindName
from ontyra.models.registry import registry


class ScanRequest(Model):
    kinds: list[KindName] = []  # empty: every kind
    updates: bool = True  # also report restatements with a changed value


class Member(Model):
    owner: OwnerRef
    memory: MemoryRef
    revision: RevRef
    kind: KindName
    text: str
    created_at: datetime


class PairScore(Model):
    a: MemoryRef
    b: MemoryRef
    cosine: float
    # the decision model's probability that the two say the same thing (the lower of its two
    # answers, A,B and B,A); None when it was not asked or could not answer
    same: Annotated[float, Field(ge=0.0, le=1.0)] | None = None
    judged_by: Literal["model", "cosine"]


class DuplicateCluster(Model):
    """Memories that say the same thing. `keep` is the oldest; the rest can be superseded by it
    (or the other way round) with an ordinary proposal; a human or agent decides."""

    members: list[Member]  # oldest first
    pairs: list[PairScore]
    keep: MemoryRef


class UpdateCandidate(Model):
    """The same statement with a changed value (a version, an amount, a date): `newer` probably
    supersedes `older`. Not a duplicate: merging would lose the update."""

    older: Member
    newer: Member
    cosine: float


class CorroborationCandidate(Model):
    """Two memories about different things that make the same claim with the same values."""

    a: Member
    b: Member
    cosine: float


def pair_verdict_id(a: RecordId, b: RecordId, model: str) -> RecordId:
    """The row for a pair of revisions as one decision model judged them (order is irrelevant).

    A truncated SHA-256 fingerprint of the fields, not a security hash: it only has to name the
    row, and a collision would at worst reuse the verdict of a different pair."""
    first, second = sorted((str(a), str(b)))
    key = f"{first}|{second}|{model}"
    return RecordId("pair_verdict", hashlib.sha256(key.encode()).hexdigest()[:24])


@registry.table("pair_verdict")
class PairVerdict(Record):
    """What a decision model said about a pair of revisions: the lower of its two answers (the
    probability that they say the same thing). Revisions never change, so an answer stays true for
    that model; a scan reads it back instead of asking again, which makes a repeat scan cost only
    what is new. A different model, or a pair that left the live set, makes a row useless (a scan
    removes those). Derived data: deleting rows is safe, the next scan asks again."""

    owner: Annotated[OwnerRef, Indexed()]
    a: str  # a revision id, `table:id`; the smaller of the two as text
    b: str
    model: Annotated[str, Indexed()]  # the comparer's name
    same: Annotated[float, Field(ge=0.0, le=1.0)]
    judged_at: datetime


class ScanReport(Model):
    scanned: int  # live memories looked at
    unembedded: int  # of those, without a vector under the current model (skipped)
    duplicates: list[DuplicateCluster] = []
    updates: list[UpdateCandidate] = []
    rejected: int = 0  # candidate pairs the decision model said are different things
    decision_model: str | None = None  # None: judged by cosine alone
    model_errors: int = 0  # pairs the model could not answer (judged by cosine instead)
    corroborations: list[CorroborationCandidate] = []
    unjudged: int = 0  # candidate pairs left for the next scan: the model budget ran out
    cached: int = 0  # pairs answered from an earlier scan's verdicts (no model call)
    note: str | None = None


class ConsolidationSettings(BaseModel):
    """Duplicate detection (`ONTYRA_CONSOLIDATION__*`; the scan is `POST /v1/consolidation/scan`).

    Candidates are live memories of the same kind whose embeddings have a cosine of at least
    `candidate_cosine`. With a decision model configured (`ONTYRA_DECISION__*`) it is asked, in
    both orders, whether the two say the same thing, and a pair is a duplicate when both answers
    reach `confirm`; a pair it cannot judge falls back to the cosine rule. Without one, a pair
    is a duplicate when its cosine reaches `duplicate_cosine`. Calibrate the cosines per
    embedder (the defaults suit qwen3-embedding-8b). Nothing is merged: the scan only reports.
    """

    candidate_cosine: float = 0.70
    duplicate_cosine: float = 0.85
    confirm: float = 0.85
    neighbours: int = 8  # nearest memories examined per memory
    max_memories: int = 20000  # a scan looks at this many live memories at most
    batch: int = 250  # memories read, and looked up in the index, at a time
    # An optional second way to find candidates besides the embedding index: memories that share
    # words that are rare in the store (an IDF-weighted overlap), meant to reach a paraphrase
    # hidden behind a crowd of near-identical siblings (the rows of a table). Off by default:
    # on a copy of the deployed store (1,131 memories, decision model kev-9b) it found no
    # duplicate the embedding index had missed and added two wrong ones (two datasets with the
    # same table values), and the benchmark gives identical results without it. Words in more than
    # `common_word` of the memories carry no signal and are ignored.
    lexical_neighbours: int = 0
    lexical_floor: float = 0.5
    common_word: float = 0.05
    # The decision model is asked about at most this many pairs per scan, the most alike first;
    # the report says how many were left (`unjudged`). Updates and cosine verdicts cost no call.
    retries: int = 2  # tries again after a refused or failed request, waiting longer each time
    retry_wait: float = 2.0  # seconds
    parallel: int = 1  # pairs put to the decision model at once (each is two requests)
    max_judged: int = 300  # new questions only: a pair answered by an earlier scan costs nothing
