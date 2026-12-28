"""Request and response vocabulary of recall and exploration."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import Field

from ontyra.models.anchors import Scalar
from ontyra.models.base import MemoryRef, Model, RecordId, RevRef, SubjectRef
from ontyra.models.documents import PassageHit
from ontyra.models.kinds import KindName
from ontyra.models.sources import SourceRef


class SourceTier(Model):
    """How far a kind of source is trusted: URIs starting with `match` (canonical form, e.g.
    `https://arxiv.org/` or `file://host/docs/`) are of this tier, scored by `weight`."""

    match: str = Field(min_length=3)
    tier: str = Field(min_length=1, max_length=40)
    weight: float = Field(default=1.0, ge=0.0, le=2.0)


class RecallSettings(Model):
    """Recall tuning (`ONTYRA_RECALL__*`). Defaults are hand-set starting points; the benchmark
    suite is where they get tuned."""

    # which recall engine serves `recall`. `auto` (default): `fusion` with a real embedding model
    # (ONTYRA_EMBEDDING__PROVIDER=langchain), where it was benchmarked best; `legacy` with the
    # built-in hash embedder or none, where `legacy` scores better (179 vs 144 of 362 cases)
    engine: Literal["auto", "legacy", "fusion"] = "auto"
    machine: str = "localhost"  # host id for `file:` URIs without one
    candidates: int = 40  # per lane (legacy engine)
    # --- fusion engine ---
    overfetch: int = 150  # per lane, before applicability filtering
    fusion_alpha: float = 0.2  # weight of the lexical score; 1 - alpha goes to the dense score
    fusion_baseline: Literal["mean", "min"] = "mean"  # dense score = (cos - base) / (top - base)
    fusion_margin: float = 0.1  # keep candidates within this of the best score (a reranker may add)
    calibrated_for: str | None = None  # the embedder the thresholds were tuned for (calibrate)
    abstain_cosine: float = 0.0  # stay silent when the best cosine is below this (per embedder)
    concept_boost: float = 0.0  # added to the fused score, times the concept lane weight
    rerank_candidates: int = 30  # how many top candidates the reranker sees
    rerank_weight: float = 0.5  # share of the reranker probability in the final score
    # which vetting levels recall may use: `auto` (default: what policy committed without a human
    # looking is used, marked "unvetted") or `vetted` (only what a human wrote or approved)
    min_vetting: Literal["auto", "vetted"] = "auto"
    # --- decision model (optional; ONTYRA_DECISION__* selects it) ---
    decision_candidates: int = 8  # top candidates the decision model is asked about
    decision_weight: float = 0.5  # share of its probability in the final score
    decision_margin: float = 0.15  # keep candidates within this of the best blended score
    trace_candidates: int = 30  # candidates whose lane scores a recall trace keeps (0: none)
    trace_retention_days: int = 180  # traces older than this are deleted unless feedback cites them
    subject_window_seconds: int = Field(
        default=1800,
        ge=0,
        description="Maximum idle time for opt-in fact subject tracking. Zero disables carryover.",
    )
    # How long a workspace shares its ledger with another harness in it. Two agents opening the
    # same repository at once should not each be handed the whole briefing; a session a day later
    # should be. 0 turns the sharing off.
    workspace_window: int = Field(default=1800, ge=0)
    # Skip the lookup for a pure pleasantry (needs the decision model): off until enabled.
    filler_gate: bool = False
    # p(filler) at or above this skips recall (no real request was skipped at 0.7 in the benchmark)
    filler_threshold: float = Field(default=0.7, ge=0.0, le=1.0)
    filler_max_words: int = Field(default=8, ge=1)  # only messages this short are asked about
    relevance_threshold: float = 0.25  # input-driven recall stays silent below this
    vector_floor: float = 0.3  # cosine at or below this counts as no similarity
    lane_weights: dict[str, float] = {"lexical": 1.0, "vector": 1.0, "concept": 0.9}
    kind_weights: dict[str, float] = {
        "directive": 1.2,
        "fact": 1.0,
        "decision": 1.0,
        "lesson": 1.0,
        "procedure": 0.9,
        "task": 0.8,
        "event": 0.6,
    }
    anchor_bonus: float = 0.25  # anchored items: 1 + bonus / (1 + distance)
    sufficient_boost: float = 1.15
    demote_factor: float = 0.8
    event_half_life_days: float = 30.0
    # --- knowledge from sources ---
    # tokens for memories that cite a source, on top of the main budget (they do not crowd out
    # directives); 0 gives them no room of their own
    knowledge_budget_tokens: int = 600
    # deployment's judgement of sources, first prefix match wins: `weight` multiplies the score
    source_tiers: list[SourceTier] = []
    corroboration_boost: float = 0.05  # per extra distinct source (up to 3)
    source_stale_days: int = 365  # a caveat when the source was last read longer ago (0: never)
    default_budget_tokens: int = 1200
    skip_oversized_evidence: bool = False  # continue past context/knowledge items that do not fit
    selective_evidence_backfill: bool = False  # after overflow, prefer relevant, distinct evidence
    render_event_dates: bool = False  # include event dates in rendered evidence and its budget
    briefing_budget_tokens: int = 2000


Section = Literal["must_follow", "applicable", "context", "knowledge", "how_to", "open_tasks"]


class Signal(Model):
    """An observation about the environment, by concept id or label ("python", 3.12)."""

    concept: str
    value: Scalar | None = None
    unit: str | None = None


class RecallContext(Model):
    """Where and in what circumstances the agent is working. All parts are optional."""

    uris: list[str] = []  # cwd, repo root, files touched, `user@host`, harness id…
    signals: list[Signal] = []  # os, shell, language and version, tools present…
    session: str | None = None  # enables the no-repeat ledger and correction notices
    # Which working copy this is (the repo root, say). Two harnesses in one workspace are one
    # reader: a rule the first one already saw does not need delivering to the second, briefly.
    # Without it, only the session id shares a ledger.
    workspace: str | None = None


class FactLookup(Model):
    """Exact lookup of visible facts by subject ID and ordered predicate names."""

    subject: SubjectRef
    predicates: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=200)]],
        Field(min_length=1, max_length=20),
    ]
    single_value: bool = Field(
        default=False, description="Withhold predicates with multiple distinct applicable values."
    )
    excerpt: bool = Field(
        default=False, description="Show matching lines with revision offsets when unambiguous."
    )


class RecallRequest(Model):
    subject_tracking: Literal["continue", "reset"] | None = Field(
        default=None,
        description="On fact recall with context.session, continue or reset the subject.",
    )
    infer_facts: Literal["full", "excerpt"] | None = Field(
        default=None,
        description="Resolve a named concept and single-valued predicates from a question.",
    )
    fact_lookup: FactLookup | None = Field(
        default=None,
        description="Retrieve only these owned or global facts without model ranking. "
        "Incompatible with shared retrieval and briefing.",
    )
    context: RecallContext = RecallContext()
    query: Annotated[str | None, Field(max_length=20_000)] = None  # the user message / task text
    hints: Annotated[
        list[Annotated[str, Field(max_length=200)]], Field(max_length=50)
    ] = []  # keywords the host agent already inferred
    kinds: list[KindName] = []  # restrict to these kinds (default: all)
    budget_tokens: Annotated[int | None, Field(ge=1, le=100_000)] = None
    profile: Literal["compact", "rich"] = "rich"
    shared_only: bool = Field(
        default=False,
        description="Retrieve explicitly shared revision text as evidence using local ranking.",
    )
    include_shared: bool = Field(
        default=False,
        description="Merge owned and global recall with a locally ranked shared evidence list.",
    )
    session_first: bool = Field(
        default=False,
        description="Pack the highest-ranked event from each cited session before repeats.",
    )
    redeliver: bool = False  # ignore the ledger (e.g. after context compaction)
    decide: bool = True  # False: skip the decision model for this request even if configured
    gate: bool = True  # False: look up even a pleasantry (skips the filler gate)
    # Revisions the caller already put in front of its model (`RecallPack.delivered` from an
    # earlier answer). The daemon skips them even when the session id is new or missing, so a
    # client never has to keep a ledger of its own and cannot lose one silently.
    seen: list[str] = []
    # A question, not a delivery: answer as if the session had seen nothing, and record neither
    # the delivery nor the usage, so asking "what would come back" cannot consume the memory a
    # later real recall would have shown. A trace is still written, so `explain` works on it.
    preview: bool = False


class RecallItem(Model):
    memory: RecordId
    revision: RecordId
    kind: KindName
    text: str
    strength: str | None = None  # directives: must / should / prefer
    polarity: str | None = None  # directives: do / avoid
    score: float
    relevance: float
    anchor: str | None = None  # the anchor that matched, if any
    anchor_distance: int | None = None
    why: list[str] = []
    caveats: list[str] = []  # "only if linux", "verify prerequisite: conda"
    checks: list[str] = []  # prerequisites the agent should verify
    flags: list[str] = []  # stale, low_confidence, location_unknown, triggered…
    confidence: float = 1.0
    valid_from: datetime | None = None
    detail: dict[str, Any] = {}  # the kind's own fields worth showing (rule, steps, due…)
    sources: list[SourceRef] = []  # external sources it cites (read them yourself to check)
    vetting: Literal["vetted", "auto"] = "vetted"  # `auto`: committed without a human looking


class More(Model):
    section: str
    count: int
    hint: str


class Notice(Model):
    kind: Literal["superseded", "retracted"]
    memory: RecordId
    message: str
    replaced_by: RecordId | None = None


class Caution(Model):
    memory: RecordId | None = None
    message: str


class Receipt(Model):
    """Why a recall's outcome should change the agent's next step; set only then, never to narrate
    a normal success. `note` is one line a harness shows the agent."""

    reason: Literal["follow_up", "reference_available"]
    next: Literal["standalone_recall", "consult"]
    note: str


class FactResolution(Model):
    """Agent guidance for a fact request, including when the evidence pack is silent."""

    action: Literal[
        "use_evidence", "clarify_subject", "clarify_fields", "resolve_conflict", "retry", "no_match"
    ]
    subject_source: Literal["explicit", "continued", "switched", "cleared"] | None = None
    subject: SubjectRef | None = None
    predicates: list[str] = Field(
        default_factory=list,
        description="Recognised fields only. Check coverage against the original question.",
    )
    unmatched: list[str] = Field(
        default_factory=list,
        description="Unmatched parts of a compound question. Preserve other supported fields.",
    )
    available_predicates: list[str] = Field(
        default_factory=list, description="Visible field names for a clarification or exact retry."
    )
    evidence: dict[str, list[RecordId]] = Field(
        default_factory=dict,
        description="Delivered revisions by predicate. Keep values with their sources and caveats.",
    )
    conflicts: list[str] = []
    missing: list[str] = []
    omitted: list[str] = Field(
        default_factory=list, description="Applicable fields absent after ledger or budget checks."
    )
    question: str | None = None


class RecallPack(Model):
    fact_resolution: FactResolution | None = None
    path: Literal["recall", "briefing", "check"]
    must_follow: list[RecallItem] = []
    applicable: list[RecallItem] = []
    context: list[RecallItem] = []
    knowledge: list[RecallItem] = []  # what cites a source (own token budget)
    how_to: list[RecallItem] = []
    open_tasks: list[RecallItem] = []
    cautions: list[Caution] = []
    more: list[More] = []
    notices: list[Notice] = []
    unresolved: list[str] = []  # context signals no concept could be found for
    affordances: list[str] = []
    silent: bool = True  # nothing cleared the threshold: inject nothing
    # Why nothing was delivered: `no_match` (nothing cleared the relevance threshold),
    # `not_applicable_here` (candidates existed but none applies in this context, and none was
    # ranked well enough), `already_delivered` (the ledger or `seen` had them all). None when the
    # pack carries something. A client that stays silent should still show this in its log.
    abstain: Literal["no_match", "not_applicable_here", "already_delivered"] | None = None
    delivered: list[RecordId] = []  # revisions in this pack: echo them back as `seen` next time
    # This pack changed nothing: it was a preview, so the same query will still deliver it.
    preview: bool = False
    receipt: Receipt | None = None  # set only when the outcome changes what to do next
    tokens: int = 0
    rendered: str = ""
    trace: RecordId | None = None

    def items(self) -> list[RecallItem]:
        return [
            *self.must_follow,
            *self.applicable,
            *self.context,
            *self.knowledge,
            *self.how_to,
            *self.open_tasks,
        ]


class DeliveryView(Model):
    """One owner-scoped entry in the no-repeat delivery ledger."""

    id: RecordId
    session: str
    workspace: str | None = None
    memory: RecordId
    revision: RecordId
    delivered_at: datetime
    notified: bool


class DeliveryLedger(Model):
    deliveries: list[DeliveryView]
    count: int


class RecallUsageRow(Model):
    """Calls of one operation over one transport: how many were answered, and how many were not
    worth making. Only recorded traces count; old ones are pruned."""

    path: str  # recall | briefing | check
    # how the call came in: `hook` (a harness pushed it), `tool` (the agent called a native
    # tool), `rest` (any other REST client), `mcp`, `console`, or `unknown` (recorded earlier)
    via: str
    calls: int
    silent: int  # nothing delivered
    no_match: int
    not_applicable: int
    already_delivered: int  # silent because the session already had it
    repeated: int  # the same query again in the same session
    without_session: int  # the ledger cannot deduplicate these
    used: int = 0  # calls whose delivered memory was later marked `applied` or `helpful`


class RecallUsage(Model):
    days: int
    since: datetime
    rows: list[RecallUsageRow]


class SessionItem(Model):
    memory: MemoryRef
    revision: RevRef
    kind: str
    text: str
    feedback: str | None = (
        None  # what was reported about it for this call (`applied`, `helpful`, ...)
    )


class SessionCall(Model):
    """One recall, briefing or check as the agent received it."""

    trace: RecordId
    at: datetime
    path: str
    via: str | None  # rest (a hook's push), mcp (the agent's own call), console
    query: str | None
    abstain: str | None  # why nothing came back
    items: list[SessionItem]


class SessionView(Model):
    """What one session was shown, oldest first: the answer to "what did the agent see"."""

    session: str
    calls: list[SessionCall]


class ClearDeliveriesResult(Model):
    cleared: int


class CheckResult(Model):
    verdict: Literal["clear", "caution"]
    summary: str
    pack: RecallPack


# ---- exploration ------------------------------------------------------------------------


class SearchRequest(Model):
    query: Annotated[str, Field(max_length=2000)]
    context: RecallContext = RecallContext()
    kinds: list[KindName] = []
    concept: str | None = None  # filter: about this concept (or anything it expands to)
    limit: Annotated[int, Field(ge=1, le=200)] = 20
    shared_only: bool = Field(
        default=False, description="Search revisions explicitly shared with your account."
    )
    include_shared: bool = Field(
        default=False, description="Merge owned and global search with locally ranked grants."
    )


class SearchHit(Model):
    memory: RecordId
    revision: RecordId
    kind: KindName
    text: str
    score: float
    why: list[str] = []
    applies: Literal["yes", "no", "unknown"] = "unknown"


class SearchResult(Model):
    query: str
    hits: list[SearchHit]
    facets: dict[str, dict[str, int]]  # facet name → value → count
    passages: list[PassageHit] = []  # matching passages of your documents
    affordances: list[str] = []


class ConsultRequest(Model):
    """Look something up in the reference material (documentation and notes taken from sources),
    which recall never delivers by itself."""

    query: Annotated[str, Field(max_length=2000)]
    # a hint: a concept (label, alias or id), ignored if unknown; else what the context ties to
    topic: str | None = None
    context: RecallContext = RecallContext()
    limit: Annotated[int, Field(ge=1, le=50)] = 8


class ConsultSource(Model):
    uri: str
    locator: str | None = None
    quote: str | None = None
    title: str | None = None


class ConsultHit(Model):
    memory: RecordId
    text: str
    score: float
    about: list[str] = []  # concept labels
    sources: list[ConsultSource] = []
    caveats: list[str] = []


class ConsultResult(Model):
    query: str
    topics: list[str]  # the concepts the lookup was limited to; empty: all reference material
    hits: list[ConsultHit]
    passages: list[PassageHit] = []  # matching passages of your documents, whatever the topic
    affordances: list[str] = []


class AskRequest(Model):
    question: Literal[
        "applies_here",
        "supersession_chain",
        "absence",
        "conflicts",
        "changes_since",
        "as_of",
        "prerequisites_of",
        "explain",
    ]
    memory: RecordId | None = None
    topic: Annotated[str | None, Field(max_length=500)] = None
    since: datetime | None = None
    at: datetime | None = None  # as_of: valid time in the world, not record/transaction time
    trace: RecordId | None = None
    context: RecallContext = RecallContext()


class AskResult(Model):
    question: str
    answer: dict[str, Any]
    summary: str
    affordances: list[str] = []


class Overview(Model):
    counts: dict[str, int]
    concepts: list[str]
    anchor_chain: list[str]
    qualifiers_observed: list[str]
    recent: list[str]
    verbs: list[str]
