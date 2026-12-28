"""Typed settings. The single place environment variables are read.

Variables use the `ONTYRA_` prefix and `__` for nesting, e.g. `ONTYRA_DB__URL`.
"""

from __future__ import annotations

import ipaddress
from typing import Annotated, Any, ClassVar, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ontyra.models import PolicyConfig
from ontyra.models.consolidation import ConsolidationSettings
from ontyra.models.episodes import EpisodeSettings
from ontyra.models.feedback import LearningSettings
from ontyra.models.recall import RecallSettings
from ontyra.models.tasks import TaskSettings


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.casefold() == "localhost"


class DbSettings(BaseModel):
    """SurrealDB connection (`ONTYRA_DB__*`)."""

    url: str = "ws://localhost:8000/rpc"
    username: str = "root"
    password: SecretStr = SecretStr("root")
    namespace: str = "ontyra"
    database: str = "main"
    timeout: float = 30.0
    # Schema migrations at start: `auto` runs the pending ones (after an export into
    # ONTYRA_BACKUP__DIR when backups are on), `manual` refuses to start until
    # `ontyra db upgrade` has run. A database written by a newer version is always refused.
    migrate: Literal["auto", "manual"] = "auto"


class ServerSettings(BaseModel):
    """HTTP daemon (`ONTYRA_SERVER__*`). Public binding needs the documented auth/proxy setup."""

    host: str = "127.0.0.1"
    port: int = 8080
    deployment: Literal["local", "public"] = "local"
    allow_open_non_loopback: bool = False
    # Extra `Host` names served without authentication (loopback names always are)
    allowed_hosts: tuple[str, ...] = ()
    max_body_bytes: Annotated[int, Field(ge=0)] = (
        2_097_152  # request bodies above this get 413; 0 = off
    )


class EmbeddingSettings(BaseModel):
    """Embedding adapter (`ONTYRA_EMBEDDING__*`).

    `hash` is a built-in, dependency-free lexical baseline. `langchain` instantiates any
    LangChain `Embeddings` class: e.g. CLASS_PATH=langchain_openai.OpenAIEmbeddings and
    KWARGS='{"model": "text-embedding-3-small", "base_url": "…"}' (secrets via the
    provider's own environment variables). `dimension` must match the model. Each model
    (name, dimension, document prefix) has its own embedding space, so changing any of them
    switches to another space without losing the old one: `ontyra index prepare` fills it
    beforehand, otherwise it fills in the background after the restart.
    """

    provider: Literal["none", "hash", "langchain"] = "hash"
    dimension: int = 256
    name: str | None = None  # names the embedding space; defaults to kwargs["model"]
    class_path: str | None = None
    kwargs: dict[str, Any] = {}
    # Instruction-tuned embedders (Qwen3-Embedding, e5, bge…) expect a prefix on queries and/or
    # documents. Applied by the `langchain` provider; the stored text is not changed.
    query_prefix: str = ""
    document_prefix: str = ""
    max_context_tokens: int = Field(
        default=4096,
        ge=36,
        description=(
            "Embedding input limit including prefixes and 32 reserved tokens. "
            "UTF-8 bytes bound text tokens."
        ),
    )


class RerankSettings(BaseModel):
    """Optional reranker (`ONTYRA_RERANK__*`).

    `http`: a hosted rerank API (`{url}/rerank`; cannot be retrained). `worker`: our reranker
    worker (`ontyra worker`, same API plus admin routes; the only retrainable reranker).
    `langchain`: any LangChain `BaseDocumentCompressor` (not retrainable).

    Retraining (`worker` only; explicit, never automatic): `pool` says whose feedback trains
    (`own`: the caller's, `all`: everyone's, for one trust domain), `train_sources` whether agents'
    verdicts count (`human` only, or `all`, at their lower trust), `source_cap` the largest share
    of the weight one source may have, `anchor_ratio` how many clean benchmark pairs are mixed in
    per feedback pair, and `gate_tolerance` how much a new version may lose on the trusted
    benchmark requests and still be activated. `live` turns on the live head edit (worker only,
    and only with `pool="all"`, since the head is shared): the head is refitted from the
    feedback, at most every `live_every_seconds`, from `live_min_examples` usable pairs, and may
    move at most `live_max_distance` of its own norm.
    """

    provider: Literal["none", "langchain", "http", "worker"] = "none"
    class_path: str | None = None  # langchain
    kwargs: dict[str, Any] = {}  # langchain
    url: str | None = None  # http, worker
    model: str | None = None  # http model name; the worker's name in traces
    api_key: str | None = None  # http, worker
    timeout: float = 10.0  # http, worker: seconds; a slower answer counts as no answer
    train_timeout: float = 3600.0  # worker: seconds a retraining or an activation may take
    top_n: int = 30  # candidates sent to the reranker (legacy engine)
    min_examples: int = 50  # feedback pairs needed before a retrain is allowed
    feedback_ttl_days: int = 365  # feedback expires after this long unless given its own
    pool: Literal["own", "all"] = "own"
    train_sources: Literal["human", "all"] = "all"
    source_cap: float = 0.5
    anchor_ratio: float = 1.0
    gate_tolerance: float = 0.01
    live: bool = False  # a live head edit from feedback (worker; needs pool="all")
    live_min_examples: int = 20
    live_every_seconds: float = 300.0
    live_max_distance: float = 0.25


class WorkerSettings(BaseModel):
    """The reranker worker (`ONTYRA_WORKER__*`), a separate process: `ontyra worker`.

    It owns the GPU and serves a standard `/rerank` API (Jina/Cohere shape), so the daemon
    reaches it like any hosted reranker (`ONTYRA_RERANK__PROVIDER=http`, `ONTYRA_RERANK__URL`).
    Needs the `worker` extra (torch, transformers, safetensors).

    `model` is a Hugging Face id or a local directory of safetensors weights: a Qwen3-style
    reranker (a causal LM scoring "yes"/"no") is converted exactly to a one-logit head; a
    sequence-classification model with one label or a cross-encoder is used as it is.
    `device` and `dtype` default to `auto`. `serve` and `train` say what the operator wants;
    `GET /status` reports what the machine can actually do.
    """

    host: str = "127.0.0.1"
    port: int = 8788
    token: SecretStr | None = None  # when set, requests need `Authorization: Bearer <token>`
    model: str = "Qwen/Qwen3-Reranker-0.6B"
    model_dir: str = "worker"  # versions, manifests and the active pointer live here
    architecture: Literal["auto", "qwen3", "sequence"] = "auto"
    device: str = "auto"  # auto | cpu | cuda | cuda:N | mps | xpu
    dtype: Literal["auto", "fp32", "fp16", "bf16"] = "auto"
    attention: str = "sdpa"
    serve: Literal["auto", "on", "off"] = "auto"

    @field_validator("token", mode="before")
    @classmethod
    def _blank_token(cls, value: Any) -> Any:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _bind_security(self) -> WorkerSettings:
        if self.token is not None and len(self.token.get_secret_value()) < 32:
            raise ValueError("worker token must contain at least 32 characters")
        if not _is_loopback(self.host) and self.token is None:
            raise ValueError("a non-loopback worker listener requires ONTYRA_WORKER__TOKEN")
        return self

    train: Literal["auto", "on", "off"] = "auto"
    live_edit: bool = True  # allow head-only updates from feedback while serving
    max_length: int = 1024  # tokens per query + document pair
    batch_size: int = 16  # pairs per forward pass (halves on out-of-memory)
    batch_wait_ms: int = 5  # how long to wait for more requests to share a batch
    queue_size: int = 64  # waiting requests; more are refused with 503
    load_retries: int = 2  # tries again when the device has no room for the weights
    load_retry_seconds: float = 3.0  # wait between them
    offload_after_seconds: float = 300.0  # idle: weights move to host memory (0 = never)
    free_after_seconds: float = 1800.0  # idle: weights are dropped altogether (0 = never)
    instruction: str = "Given a situation or request, find the stored memory that applies to it"
    prompt_prefix: str | None = None  # Qwen3 template; None uses the model's own
    prompt_suffix: str | None = None
    yes_token: str = "yes"
    no_token: str = "no"


class DecisionSettings(BaseModel):
    """Optional decision model (`ONTYRA_DECISION__*`); needs `ONTYRA_RECALL__ENGINE=fusion`.

    A decision model (System One API) answers in one pass, with probabilities, which of the top
    candidates matter for the situation; recall blends that into its ranking. When `provider` is
    `none` recall is the deterministic fusion ranking (plus the reranker, if configured), and
    a decision model that fails or times out is skipped for that request.

    `systemone`: `POST {url}/systemone` (TypeSafe's Jev API, LocalAI, llama.cpp's server…).
    `langchain`: any `langchain_core.decisions.BaseDecisionModel` class (`class_path`, `kwargs`).
    `format`: `choice` (one question over the candidates plus "none"; best in the benchmark) or
    `noul` (one yes/no question per candidate). A server limits how large a request may be (a
    `choice` over many long memories can be refused): lower `memory_chars` or
    `ONTYRA_RECALL__DECISION_CANDIDATES` to fit, or raise the limit on the server.
    """

    provider: Literal["none", "systemone", "langchain"] = "none"
    url: str | None = None  # systemone, e.g. http://localhost:8083/v1
    model: str | None = None  # systemone
    api_key: str | None = None  # systemone
    class_path: str | None = None  # langchain
    kwargs: dict[str, Any] = {}  # langchain
    name: str | None = None  # reported in traces; defaults to the model or class path
    format: Literal["choice", "noul"] = "choice"
    memory_chars: int = 100  # each candidate is cut to this many characters in the request
    compare_chars: int = 300  # each memory of a duplicate check is cut to this many characters
    timeout: float = 30.0  # seconds; a slower answer counts as no answer


class OntologySettings(BaseModel):
    """Ontology change proposals (`ONTYRA_ONTOLOGY__*`).

    A human's change applies at once; an agent's waits for review unless its op is listed in
    `auto_apply` (ops: define, relate, add_alias, deprecate, merge), e.g. `["add_alias"]`.
    """

    auto_apply: list[str] = []


class McpSettings(BaseModel):
    """MCP server (`ONTYRA_MCP__*`), served by the daemon at `path` (streamable HTTP).

    Needs the `mcp` extra. `lite` is a handful of tools for weak tool-callers; `full` adds
    search, browsing and review. Authentication and caller identity are shared with REST.
    """

    enabled: bool = False
    profile: Literal["lite", "full"] = "lite"
    path: str = "/mcp"


class UiSettings(BaseModel):
    """Operator console (`ONTYRA_UI__*`) served at `/ui` by the daemon.

    In open mode it acts as the configured human `actor`; authenticated modes use a human
    credential. State-changing requests require an allowed browser origin.
    """

    enabled: bool = False
    actor: str = "owner"


class OidcSettings(BaseModel):
    """External identity (`ONTYRA_AUTH__OIDC__*`). Needs multi-user mode.

    The daemon is an OIDC relying party for the console (`client_id`, `client_secret`,
    `public_url`) and an OAuth resource server for the API and MCP (`audience`; a JWT access token
    from `issuer`, checked against its JWKS). It never issues tokens. Admission is by `allowed`
    rules; permissions never come from token claims (`admins` is the operator's own list).

    Rule syntax (`allowed`, `admins`): `sub:<subject>`, `email:<address>`, `domain:<example.com>`
    (verified e-mail only), `group:<name>` (from `groups_claim`). `allowed` empty refuses everyone.
    """

    issuer: str | None = None
    client_id: str | None = None
    client_secret: SecretStr | None = None
    public_url: str | None = None  # this daemon's external origin: the console redirect URI base
    audience: str | None = None  # `aud` an API access token must carry; turns on bearer JWTs
    resource_url: str | None = None  # the MCP resource as clients see it (RFC 9728 metadata)
    scopes: list[str] = ["openid", "email", "profile"]
    user_claim: Literal["sub", "email", "preferred_username"] = "preferred_username"
    groups_claim: str = "groups"
    allowed: list[str] = []
    admins: list[str] = []
    auto_provision: bool = True  # an allowed subject without an account gets one (no permissions)
    human_clients: list[str] = []  # `azp` / `client_id` values whose access tokens act as human
    algorithms: list[str] = ["RS256", "RS384", "RS512", "PS256", "ES256", "ES384", "EdDSA"]
    jwks_ttl_seconds: int = Field(default=3600, ge=60)
    leeway_seconds: int = Field(default=30, ge=0, le=300)
    timeout: float = Field(default=10.0, gt=0)

    @field_validator("client_secret", mode="before")
    @classmethod
    def _blank_secret(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("issuer", "client_id", "public_url", "audience", "resource_url", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("allowed", "admins")
    @classmethod
    def _rules(cls, values: list[str]) -> list[str]:
        for value in values:
            kind, _, rest = value.partition(":")
            if kind not in {"sub", "email", "domain", "group"} or not rest.strip():
                raise ValueError(
                    f"invalid OIDC rule {value!r}: use sub:, email:, domain: or group:"
                )
        return [v.strip() for v in values]

    @field_validator("algorithms")
    @classmethod
    def _algorithms(cls, values: list[str]) -> list[str]:
        bad = [a for a in values if a.upper().startswith("HS") or a.lower() == "none"]
        if bad or not values:
            raise ValueError("OIDC algorithms must be asymmetric (no none, no HS*)")
        return values

    @field_validator("issuer", "public_url", "resource_url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlparse(value)
        secure = parsed.scheme == "https" or (
            parsed.scheme == "http" and _is_loopback(parsed.hostname or "")
        )
        if not secure or not parsed.netloc or parsed.fragment or parsed.username is not None:
            raise ValueError(f"{value!r} must be an https URL (http only on loopback)")
        return value.rstrip("/")

    @property
    def enabled(self) -> bool:
        return self.issuer is not None

    @property
    def console(self) -> bool:
        return self.enabled and bool(self.client_id and self.client_secret and self.public_url)

    @property
    def bearer(self) -> bool:
        return self.enabled and bool(self.audience)

    @model_validator(mode="after")
    def _check(self) -> OidcSettings:
        if not self.enabled:
            if any([self.client_id, self.audience, self.allowed, self.admins]):
                raise ValueError("OIDC settings are set but auth.oidc.issuer is not")
            return self
        if self.client_id and not (self.client_secret and self.public_url):
            raise ValueError("OIDC console login needs client_secret and public_url too")
        if not (self.console or self.bearer):
            raise ValueError("OIDC needs a console client (client_id...) or an audience")
        if self.resource_url and not self.bearer:
            raise ValueError("auth.oidc.resource_url needs auth.oidc.audience")
        return self


class LimitsSettings(BaseModel):
    """Per-account resource limits (`ONTYRA_LIMITS__*`). `None` = the deployment's default:
    unlimited locally, the values below for `ONTYRA_SERVER__DEPLOYMENT=public`; `0` = unlimited."""

    max_memories: int | None = Field(default=None, ge=0)  # per owner, any status
    max_episodes: int | None = Field(default=None, ge=0)  # per owner
    max_pending_proposals: int | None = Field(default=None, ge=0)  # per owner, waiting
    max_credentials: int | None = Field(default=None, ge=0)  # active per account
    max_grants: int | None = Field(default=None, ge=0)  # memories shared out, per owner
    max_document_bytes: int | None = Field(default=None, ge=0)  # all versions, per owner
    scan_cooldown_seconds: float | None = Field(default=None, ge=0)  # per owner, heavy scans

    PUBLIC_DEFAULTS: ClassVar[dict[str, float]] = {
        "max_memories": 20_000,
        "max_episodes": 50_000,
        "max_pending_proposals": 500,
        "max_credentials": 20,
        "max_grants": 1_000,
        "max_document_bytes": 1024**3,
        "scan_cooldown_seconds": 30,
    }

    def resolved(self, public: bool) -> LimitsSettings:
        values: dict[str, Any] = {}
        for name in type(self).model_fields:
            value = getattr(self, name)
            if value is None and public:
                value = self.PUBLIC_DEFAULTS[name]
            values[name] = value
        return LimitsSettings(**values)

    def cap(self, name: str) -> int:
        """The limit as a number; 0 means none."""
        return int(getattr(self, name) or 0)


class AuthSettings(BaseModel):
    """Authentication. Off by default (loopback use).

    Single-user mode (`multi_user` false): everything belongs to the global owner. Set `token`
    to require `Authorization: Bearer <token>` on every request; leave it unset for none. Set
    `agent_token` too to tell harnesses from the person: a request with it is an agent's (writes
    go through the agent policy, feedback weighs as an agent's) whatever its headers say, and it
    cannot sign in to the console. Give it to the plugins and keep `token` for yourself.
    Multi-user mode: every request needs a credential issued to a user (see `/v1/admin`);
    `admin_token` is the bootstrap credential of the built-in `admin` account.
    """

    multi_user: bool = False
    token: SecretStr | None = None
    admin_token: SecretStr | None = None
    single_user_kind: Literal["human", "agent"] = "human"
    agent_token: SecretStr | None = None
    # the ingestion worker's: opens the job routes and nothing else (`ontyra ingest-worker`)
    worker_token: SecretStr | None = None
    ui_session_hours: int = 12
    ui_cookie_secure: bool | None = None
    ui_allowed_origins: list[str] = []
    oidc: OidcSettings = OidcSettings()
    credential_max_days: int = Field(default=0, ge=0)  # 0: credentials may be issued without expiry
    audit_retention_days: int = Field(default=365, ge=1)
    docs: bool | None = None  # serve /docs, /redoc, /openapi.json (default: not when public)

    @field_validator("token", "admin_token", "agent_token", "worker_token", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        return None if value == "" else value  # an empty variable in a compose file

    @field_validator("ui_allowed_origins")
    @classmethod
    def _origins(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for value in values:
            parsed = urlparse(value)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.username is not None
                or parsed.path not in {"", "/"}
                or parsed.params
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(f"auth.ui_allowed_origins contains an invalid origin: {value!r}")
            out.append(f"{parsed.scheme.lower()}://{parsed.netloc.lower()}")
        return out

    @model_validator(mode="after")
    def _check(self) -> AuthSettings:
        if self.oidc.enabled and not self.multi_user:
            raise ValueError("OIDC needs multi-user mode (ONTYRA_AUTH__MULTI_USER)")
        if (
            self.multi_user
            and self.admin_token is None
            and not (self.oidc.enabled and self.oidc.admins)
        ):
            raise ValueError(
                "multi-user mode needs ONTYRA_AUTH__ADMIN_TOKEN (the bootstrap admin), or OIDC "
                "with ONTYRA_AUTH__OIDC__ADMINS naming who administers"
            )
        if self.agent_token is not None:
            if self.multi_user:
                raise ValueError(
                    "auth.agent_token is for single-user mode; in multi-user mode issue an agent "
                    "credential instead"
                )
            if self.token is None:
                raise ValueError("auth.agent_token needs auth.token (the person's own token)")
            if self.agent_token.get_secret_value() == self.token.get_secret_value():
                raise ValueError("auth.agent_token must differ from auth.token")
        for name, secret in (
            ("token", self.token),
            ("admin_token", self.admin_token),
            ("agent_token", self.agent_token),
            ("worker_token", self.worker_token),
        ):
            if secret is not None and len(secret.get_secret_value()) < 32:
                raise ValueError(f"auth.{name} must be at least 32 characters")
        if self.worker_token is not None:
            others = (self.token, self.admin_token, self.agent_token)
            if any(
                o is not None and o.get_secret_value() == self.worker_token.get_secret_value()
                for o in others
            ):
                raise ValueError("auth.worker_token must differ from every other token")
        return self


class BackupSettings(BaseModel):
    """Scheduled exports of the whole database (`ONTYRA_BACKUP__*`). Off until `dir` is set.

    The daemon writes `ontyra-YYYYmmdd-HHMMSS.surql` (schema and every record, readable by its
    owner only) into `dir` every `every_hours` and keeps the newest `keep`. Needs a SurrealDB
    server, not an embedded database. The files hold all memories: keep them as private as the
    database. Restore with `ontyra db import`.
    """

    dir: str | None = None
    every_hours: float = Field(default=24.0, ge=0.0, allow_inf_nan=False)  # 0: off
    keep: int = Field(default=14, ge=1)


class IngestWorkerSettings(BaseModel):
    """The ingestion worker (`ONTYRA_INGEST_WORKER__*`), a separate process: `ontyra
    ingest-worker`. It reads uploaded files into passages and talks to the daemon over its API.
    Needs the `ingest` extra.
    """

    url: str = "http://127.0.0.1:8787"  # the daemon
    token: SecretStr | None = None  # the daemon's ONTYRA_AUTH__WORKER_TOKEN
    name: str = "ingest-worker"  # recorded on the jobs it takes
    poll_seconds: float = Field(default=5.0, gt=0.0, allow_inf_nan=False)
    passage_chars: int = Field(default=1500, ge=200, le=8000)  # the largest passage
    parser: str = "auto"  # auto | builtin | mineru | grobid | an installed plugin's name
    mineru_url: str | None = None
    mineru_tier: str | None = None
    mineru_timeout: float = 900.0
    grobid_url: str | None = None
    grobid_timeout: float = 300.0
    # Extraction: facts proposed from a document by a chat model (any OpenAI-compatible API).
    # Off until a model is named; uploads then only become searchable.
    llm_url: str = "http://127.0.0.1:8081/v1"
    llm_model: str | None = None
    llm_key: SecretStr | None = None
    llm_timeout: float = Field(default=600.0, gt=0.0, allow_inf_nan=False)
    concurrency: int = Field(default=1, ge=1, le=32)

    @field_validator("token", "llm_key", "llm_model", mode="before")
    @classmethod
    def _blank_token(cls, value: object) -> object:
        return None if value == "" else value


class BlobSettings(BaseModel):
    """Where uploaded files are kept (`ONTYRA_BLOBS__*`).

    With a SurrealDB server, set `backend` to a bucket: `file:/path` on the database host (listed
    in the server's `SURREAL_BUCKET_FOLDER_ALLOWLIST`) or S3-compatible object storage, such as
    `s3+http://seaweedfs:8333/ontyra` (give the server the `AWS_*` credentials, so they stay out
    of the schema). Unset, no files are stored. The database export does not include them: back
    them up where they are kept.

    With an embedded database, files go into `dir`, by default the database path plus `.blobs`.
    """

    backend: SecretStr | None = None
    dir: str | None = None
    # one file; a server cannot take more than 120 MiB in one write
    max_upload_bytes: int = Field(default=50 * 1024 * 1024, ge=1, le=120 * 1024 * 1024)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ONTYRA_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    db: DbSettings = DbSettings()
    server: ServerSettings = ServerSettings()
    # Commit policy; the safe default sends every proposal to review. For solo dev use
    # e.g. ONTYRA_POLICY__DEFAULT=auto_commit, or rules via ONTYRA_POLICY__RULES='[…]'.
    policy: PolicyConfig = PolicyConfig()
    # Trust per actor kind, overriding the built-in defaults (ONTYRA_ACTOR_TRUST__AGENT=0.9).
    actor_trust: dict[str, float] = {}
    embedding: EmbeddingSettings = EmbeddingSettings()
    rerank: RerankSettings = RerankSettings()
    worker: WorkerSettings = WorkerSettings()
    ingest_worker: IngestWorkerSettings = IngestWorkerSettings()
    learning: LearningSettings = LearningSettings()
    decision: DecisionSettings = DecisionSettings()
    consolidation: ConsolidationSettings = ConsolidationSettings()
    tasks: TaskSettings = TaskSettings()
    episodes: EpisodeSettings = EpisodeSettings()
    recall: RecallSettings = RecallSettings()
    ontology: OntologySettings = OntologySettings()
    mcp: McpSettings = McpSettings()
    ui: UiSettings = UiSettings()
    blobs: BlobSettings = BlobSettings()
    auth: AuthSettings = AuthSettings()
    limits: LimitsSettings = LimitsSettings()
    backup: BackupSettings = BackupSettings()
    log_level: str = "INFO"

    @model_validator(mode="after")
    def _resolve_engine(self) -> Settings:
        """`ONTYRA_RECALL__ENGINE=auto` becomes the engine benchmarked best for the embedder."""
        if self.recall.engine == "auto":
            engine = "fusion" if self.embedding.provider == "langchain" else "legacy"
            self.recall = self.recall.model_copy(update={"engine": engine})
        return self

    @model_validator(mode="after")
    def _deployment_security(self) -> Settings:
        loopback = _is_loopback(self.server.host)
        auth_required = self.auth.multi_user or self.auth.token is not None
        if (
            self.server.deployment == "local"
            and not loopback
            and not auth_required
            and not self.server.allow_open_non_loopback
        ):
            raise ValueError(
                "an open non-loopback listener needs ONTYRA_SERVER__ALLOW_OPEN_NON_LOOPBACK=true"
            )
        if self.server.deployment == "public":
            if not self.auth.multi_user:
                raise ValueError("public deployment requires multi-user authentication")
            if self.ui.enabled and not self.auth.ui_allowed_origins:
                raise ValueError("a public UI requires ONTYRA_AUTH__UI_ALLOWED_ORIGINS")
            if self.ui.enabled and self.auth.ui_cookie_secure is False:
                raise ValueError("a public UI cannot disable secure session cookies")
            if self.rerank.pool == "all" or self.rerank.live:
                raise ValueError(
                    "a public deployment cannot train the reranker on everyone's feedback "
                    "(ONTYRA_RERANK__POOL=all / ONTYRA_RERANK__LIVE): one account could poison "
                    "or leak into another's ranking"
                )
            admin = self.auth.admin_token
            if admin is not None and len(set(admin.get_secret_value())) < 12:
                raise ValueError(
                    "ONTYRA_AUTH__ADMIN_TOKEN is too regular for a public deployment: use "
                    "random characters (for example `openssl rand -base64 36`)"
                )
        return self

    @model_validator(mode="after")
    def _resolve_limits(self) -> Settings:
        self.limits = self.limits.resolved(self.server.deployment == "public")
        return self

    @property
    def serve_docs(self) -> bool:
        if self.auth.docs is not None:
            return self.auth.docs
        return self.server.deployment != "public"

    @property
    def ui_cookie_secure(self) -> bool:
        if self.auth.ui_cookie_secure is not None:
            return self.auth.ui_cookie_secure
        return self.server.deployment == "public"

    def for_bind(self, host: str, port: int) -> Settings:
        """Revalidate command-line bind overrides against the deployment security policy."""
        values = self.model_dump(mode="python")
        values["server"] = {**values["server"], "host": host, "port": port}
        return Settings.model_validate(values)

    def for_worker_bind(self, host: str, port: int) -> Settings:
        """Revalidate worker command-line bind overrides before opening the listener."""
        values = self.model_dump(mode="python")
        values["worker"] = {**values["worker"], "host": host, "port": port}
        return Settings.model_validate(values)


def load_settings(env_file: str | None = ".env") -> Settings:
    """Build settings from the environment (and an optional dotenv file)."""
    return Settings(_env_file=env_file)  # pyright: ignore[reportCallIssue]
