"""Composition root: the only module that wires concrete implementations together."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI

from ontyra import __version__
from ontyra.adapters import build_decider, build_embedder, build_identity_provider, build_reranker
from ontyra.config import Settings, load_settings
from ontyra.models import RecordId
from ontyra.models.auth import Limits, OidcPolicy
from ontyra.models.feedback import GateRequest, RerankExample, TrainingPolicy
from ontyra.ports import Embedder, MessageClassifier, StatementComparer
from ontyra.ports.blobs import BlobStore
from ontyra.services import (
    AccountExport,
    ActorService,
    AnchorService,
    AuditService,
    AuthService,
    Caller,
    ConsolidationService,
    ExplorationService,
    FeedbackReviewService,
    FeedbackService,
    IndexService,
    MemoryService,
    OidcService,
    OntologyChangeService,
    OntologyService,
    PolicyEngine,
    RecallService,
    RecallUsageView,
    RerankTrainingService,
    SourceService,
    TaskService,
)
from ontyra.services.backups import BackupService
from ontyra.services.documents import DocumentService
from ontyra.services.extraction import ExtractionService, ensure_generic_concept
from ontyra.services.ingest_jobs import IngestJobService
from ontyra.services.maintenance import Maintenance
from ontyra.services.ontology_check import OntologyChecker
from ontyra.services.passages import PassageSearch
from ontyra.services.quotas import Quotas
from ontyra.services.recall_fusion import FusionRecallService
from ontyra.services.scorelayer import ScoreLayer
from ontyra.services.spaces import EmbeddingSpaces
from ontyra.storage import Database, SchemaManager, SurrealStore, backup, blob_backup
from ontyra.storage.blobs import open_blob_store
from ontyra.storage.migrations import MigrationError, Migrator, Status
from ontyra.transports.auth import OAuthResource
from ontyra.transports.rest import create_app


def utc_now() -> datetime:
    return datetime.now(UTC)


log = logging.getLogger(__name__)


@dataclass
class Application:
    """The wired object graph a transport serves."""

    settings: Settings
    db: Database
    actors: ActorService
    auth: AuthService
    memory: MemoryService
    ontology: OntologyService
    ontology_changes: OntologyChangeService
    ontology_check: OntologyChecker
    anchors: AnchorService
    indexer: IndexService
    recall: RecallService
    recall_usage: RecallUsageView
    explore: ExplorationService
    feedback: FeedbackService
    feedback_review: FeedbackReviewService
    sources: SourceService
    documents: DocumentService
    ingest_jobs: IngestJobService
    extraction: ExtractionService
    consolidation: ConsolidationService
    tasks: TaskService
    maintenance: Maintenance
    backups: BackupService | None
    reranking: RerankTrainingService
    embedder: Embedder | None
    spaces: EmbeddingSpaces
    audit: AuditService
    quotas: Quotas
    account_export: AccountExport
    oidc: OidcService | None = None
    identity_provider: Any = None

    @classmethod
    def from_database(
        cls,
        db: Database,
        settings: Settings,
        *,
        now: Callable[[], datetime] = utc_now,
    ) -> Application:
        store = SurrealStore(db)
        embedder = build_embedder(settings.embedding)
        reranker = build_reranker(settings.rerank)
        ontology = OntologyService(store, now)
        anchors = AnchorService(store, now, ontology, settings.recall.machine)
        spaces = EmbeddingSpaces(
            store, embedder, now, document_prefix=settings.embedding.document_prefix
        )
        indexer = IndexService(store, embedder, now, spaces)
        lim = settings.limits
        quotas = Quotas(
            store,
            Limits(
                max_memories=lim.cap("max_memories"),
                max_episodes=lim.cap("max_episodes"),
                max_pending_proposals=lim.cap("max_pending_proposals"),
                max_credentials=lim.cap("max_credentials"),
                max_grants=lim.cap("max_grants"),
                max_document_bytes=lim.cap("max_document_bytes"),
                scan_cooldown_seconds=float(lim.scan_cooldown_seconds or 0),
            ),
        )
        audit = AuditService(store, now)
        memory = MemoryService(
            store,
            PolicyEngine(settings.policy),
            now,
            ontology,
            anchors,
            on_commit=indexer.embed,
            episodes=settings.episodes,
            quotas=quotas,
        )
        decider = build_decider(settings.decision)
        if settings.recall.filler_gate and not isinstance(decider, MessageClassifier):
            log.warning(
                "ONTYRA_RECALL__FILLER_GATE is on but no decision model that can classify "
                "messages is configured (ONTYRA_DECISION__*): the gate does nothing"
            )
        feedback = FeedbackService(store, now, settings.rerank.feedback_ttl_days)
        layer: ScoreLayer | None = None
        if settings.learning.enabled:
            if settings.recall.engine != "fusion":
                raise ValueError("ONTYRA_LEARNING__ENABLED needs ONTYRA_RECALL__ENGINE=fusion")
            layer = ScoreLayer(store, feedback.active, settings.learning, now)
            feedback.on_change = layer.invalidate
            feedback.layer = layer
        recall: RecallService
        if settings.recall.engine == "fusion":
            recall = FusionRecallService(
                store,
                ontology,
                anchors,
                settings.recall,
                now,
                embedder=embedder,
                reranker=reranker,
                rerank_top_n=settings.rerank.top_n,
                decider=decider,
                layer=layer,
                spaces=spaces,
            )
        elif decider is not None:
            raise ValueError("a decision model needs ONTYRA_RECALL__ENGINE=fusion")
        else:
            recall = RecallService(
                store,
                ontology,
                anchors,
                settings.recall,
                now,
                embedder=embedder,
                spaces=spaces,
                reranker=reranker,
                rerank_top_n=settings.rerank.top_n,
            )
        comparer = decider if isinstance(decider, StatementComparer) else None
        recall_usage = RecallUsageView(store, now)
        consolidation = ConsolidationService(
            store, embedder, settings.consolidation, comparer, spaces
        )
        tasks = TaskService(
            store,
            now,
            consolidation,
            memory,
            settings.tasks.expiry_warn_days,
            ontology,
            settings.tasks.refine_cap,
        )
        actors = ActorService(store, now, settings.actor_trust)
        token = settings.auth.token
        admin_token = settings.auth.admin_token
        agent_token = settings.auth.agent_token
        reranking = RerankTrainingService(
            store,
            feedback,
            reranker,
            now,
            TrainingPolicy(
                min_examples=settings.rerank.min_examples,
                pool=settings.rerank.pool,
                train_sources=settings.rerank.train_sources,
                source_cap=settings.rerank.source_cap,
                anchor_ratio=settings.rerank.anchor_ratio,
                gate_tolerance=settings.rerank.gate_tolerance,
                live=settings.rerank.live,
                live_min_examples=settings.rerank.live_min_examples,
                live_every_seconds=settings.rerank.live_every_seconds,
                live_max_distance=settings.rerank.live_max_distance,
            ),
            _anchors if settings.rerank.provider == "worker" else None,
        )
        explore = ExplorationService(store, memory, ontology, recall, now)
        explore.passages = PassageSearch(
            store,
            embedder,
            spaces,
            min_cosine=max(settings.recall.vector_floor, settings.recall.abstain_cosine),
        )

        async def prepare_extraction(caller: Caller) -> None:
            await ensure_generic_concept(ontology, caller)

        sources = SourceService(store, now, settings.recall.machine)
        documents = DocumentService(
            store,
            now,
            quotas=quotas,
            max_upload_bytes=settings.blobs.max_upload_bytes,
            prepare_extraction=prepare_extraction,
            flag_citations=sources.missing,
            citing=memory.citing,
        )
        ingest_jobs = IngestJobService(store, now, documents, on_published=indexer.backfill)
        auth = AuthService(
            store,
            actors,
            now,
            multi_user=settings.auth.multi_user,
            token=token.get_secret_value() if token else None,
            admin_token=admin_token.get_secret_value() if admin_token else None,
            single_user_kind=settings.auth.single_user_kind,
            agent_token=agent_token.get_secret_value() if agent_token else None,
            audit=audit,
            max_credentials=lim.cap("max_credentials"),
            credential_max_days=settings.auth.credential_max_days,
        )
        oidc_cfg = settings.auth.oidc
        provider = build_identity_provider(oidc_cfg)
        oidc: OidcService | None = None
        if provider is not None and oidc_cfg.issuer is not None:
            oidc = OidcService(
                provider,
                auth,
                store,
                OidcPolicy(
                    issuer=oidc_cfg.issuer,
                    user_claim=oidc_cfg.user_claim,
                    groups_claim=oidc_cfg.groups_claim,
                    allowed=oidc_cfg.allowed,
                    admins=oidc_cfg.admins,
                    human_clients=oidc_cfg.human_clients,
                    auto_provision=oidc_cfg.auto_provision,
                ),
                now,
                audit,
            )
        for guarded in (consolidation, tasks, explore, memory.sharing):
            guarded.quotas = quotas
        previous = feedback.on_change

        def feedback_changed(owner: RecordId | None) -> None:
            if previous is not None:
                previous(owner)
            reranking.mark_stale()

        feedback.on_change = feedback_changed
        return cls(
            settings=settings,
            db=db,
            actors=actors,
            auth=auth,
            memory=memory,
            ontology=ontology,
            ontology_changes=OntologyChangeService(
                store, ontology, now, settings.ontology.auto_apply
            ),
            ontology_check=OntologyChecker(ontology),
            anchors=anchors,
            indexer=indexer,
            recall=recall,
            recall_usage=recall_usage,
            explore=explore,
            feedback=feedback,
            feedback_review=FeedbackReviewService(store, feedback, now),
            sources=sources,
            documents=documents,
            ingest_jobs=ingest_jobs,
            extraction=ExtractionService(
                store, now, ingest_jobs, actors, memory, ontology, sources
            ),
            consolidation=consolidation,
            tasks=tasks,
            maintenance=Maintenance(
                actors,
                tasks,
                store,
                settings.tasks,
                ontology=ontology,
                indexer=indexer,
                audit=audit,
                audit_retention_days=settings.auth.audit_retention_days,
            ),
            backups=_backups(db, settings, now),
            reranking=reranking,
            embedder=embedder,
            spaces=spaces,
            audit=audit,
            quotas=quotas,
            account_export=AccountExport(store, now),
            oidc=oidc,
            identity_provider=provider,
        )

    def schema(self) -> SchemaManager:
        """The schema manager matching this configuration (vector index dimension)."""
        return SchemaManager(self.db)

    def migrator(self) -> Migrator:
        return Migrator(self.db)

    async def migrate(self, mode: str) -> None:
        """Bring the schema to this version's head (see `ONTYRA_DB__MIGRATE`)."""
        migrator = self.migrator()
        status = await migrator.status()
        if mode == "manual" and status.pending and status.state != "empty":
            raise MigrationError(
                f"the database is at schema revision {status.current or 'none (before 1.0)'}; "
                f"this version needs {status.head}. Take an export, then run `ontyra db upgrade` "
                "(or set ONTYRA_DB__MIGRATE=auto)."
            )
        ran = await migrator.upgrade(version=__version__, before=self._export_before_upgrade)
        if ran:
            log.info(
                "schema migrated to revision %s (%s)",
                migrator.head,
                ", ".join(m.revision for m in ran),
            )

    async def open_files(self) -> None:
        backend = self.settings.blobs.backend
        self.documents.blobs = await open_blob_store(
            self.db,
            backend=backend.get_secret_value() if backend else None,
            directory=self.settings.blobs.dir,
        )
        if self.backups is not None:
            _back_up_files(self.backups, self.db, self.settings, self.documents.blobs)

    async def _export_before_upgrade(self, status: Status) -> None:
        if self.backups is None:
            log.warning(
                "migrating the schema from revision %s to %s without an export first: set "
                "ONTYRA_BACKUP__DIR (server mode) to have one taken automatically",
                status.current or "none",
                status.head,
            )
            return
        backend = self.settings.blobs.backend
        if (
            backend
            and backend.get_secret_value().startswith("file:")
            and "document_version" in (await self.db.info_db()).get("tables", {})
        ):
            await self.open_files()
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        name = f"upgrade-{status.current or 'unversioned'}-to-{status.head}-{stamp}.surql"
        path = await self.backups.export_named(name)
        log.info("exported the database to %s before migrating", path)

    async def close(self) -> None:
        self.reranking.close()
        await self.ingest_jobs.close()
        closer = getattr(self.identity_provider, "close", None)
        if closer is not None:
            await closer()
        await self.db.close()


def _anchors() -> tuple[list[RerankExample], list[GateRequest]]:
    """The clean benchmark pairs and the trusted requests a retrained reranker is judged on."""
    from ontyra.calibration import anchors

    return (
        [RerankExample(source="anchor", **e) for e in anchors.anchor_examples()],
        [
            GateRequest.model_validate(
                {"query": r["query"], "candidates": r["candidates"], "group": r["group"]}
            )
            for r in anchors.gate_requests()
        ],
    )


def _backups(db: Database, settings: Settings, now: Callable[[], datetime]) -> BackupService | None:
    """The scheduled export, when a directory is configured and the database is a server."""
    cfg = settings.backup
    if not cfg.dir:
        return None
    if cfg.every_hours <= 0 or not db.capabilities.export_import:
        log.warning(
            "ONTYRA_BACKUP__DIR is set but scheduled exports are off: they need a SurrealDB "
            "server (not an embedded database) and ONTYRA_BACKUP__EVERY_HOURS above 0"
        )
        return None
    db_cfg = settings.db

    async def export() -> str:
        return await backup.export_sql(
            db_cfg.url,
            namespace=db_cfg.namespace,
            database=db_cfg.database,
            username=db_cfg.username,
            password=db_cfg.password.get_secret_value(),
        )

    return BackupService(
        export, Path(cfg.dir), every_hours=cfg.every_hours, keep=max(1, cfg.keep), now=now
    )


def _back_up_files(
    backups: BackupService, db: Database, settings: Settings, blobs: BlobStore | None
) -> None:
    """Copy a folder bucket's files with each export. Object storage is backed up where it is."""
    backend = settings.blobs.backend
    if blobs is None or backend is None or not backend.get_secret_value().startswith("file:"):
        return
    directory = backups.directory

    async def copy() -> None:
        await blob_backup.copy_out(db, blobs, directory)

    async def prune() -> None:
        await asyncio.to_thread(blob_backup.prune, directory)

    async def verify(text: str) -> None:
        await blob_backup.verify_export(text, directory)

    backups.copy_files = copy
    backups.verify_files = verify
    backups.prune_files = prune


async def create_application(
    settings: Settings, *, apply_schema: bool = True, now: Callable[[], datetime] = utc_now
) -> Application:
    """Connect, make sure the schema and the global owner exist, and wire the services."""
    db = await Database.connect(
        settings.db.url,
        namespace=settings.db.namespace,
        database=settings.db.database,
        username=settings.db.username,
        password=settings.db.password.get_secret_value(),
        timeout=settings.db.timeout,
    )
    app = Application.from_database(db, settings, now=now)
    try:
        if apply_schema:
            await app.migrate(settings.db.migrate)
        if app.documents.blobs is None:
            await app.open_files()
        await app.actors.ensure_owner()
        await app.auth.bootstrap()
    except BaseException:
        await app.close()
        raise
    return app


async def _retry_document_cleanup(documents: DocumentService) -> None:
    while True:
        try:
            await documents.retry_blob_cleanup()
        except Exception:
            log.warning("document cleanup scan failed", exc_info=True)
        await asyncio.sleep(300)


@asynccontextmanager
async def open_application(settings: Settings) -> AsyncGenerator[Application]:
    application = await create_application(settings)
    scheduled: list[asyncio.Task[Any]] = []
    if application.documents.blobs is not None:
        scheduled.append(asyncio.create_task(_retry_document_cleanup(application.documents)))
    if application.embedder is not None:  # a new embedding space fills while serving
        scheduled.append(asyncio.create_task(application.indexer.catch_up()))
    if settings.tasks.detect_every_hours > 0:
        scheduled.append(asyncio.create_task(application.maintenance.run_forever()))
    if application.backups is not None:
        scheduled.append(asyncio.create_task(application.backups.run_forever()))
    try:
        yield application
    finally:
        for task in scheduled:
            task.cancel()
        await asyncio.gather(*scheduled, return_exceptions=True)
        await application.close()


def create_rest_app(settings: Settings | None = None) -> FastAPI:
    """The REST daemon as an ASGI app (`uvicorn ontyra.app:create_rest_app --factory`)."""
    cfg = settings or load_settings()
    holder: dict[str, Any] = {}
    mounts: dict[str, Any] = {}
    if cfg.mcp.enabled:
        from ontyra.transports.mcp import create_mcp_app

        mounts[cfg.mcp.path] = create_mcp_app(
            lambda: holder["app"].state.services, profile=cfg.mcp.profile
        )
    routers: list[APIRouter] = []
    if cfg.ui.enabled:
        from ontyra.transports.web import ROUTERS

        routers = ROUTERS
    oidc_cfg = cfg.auth.oidc
    oauth: OAuthResource | None = None
    if oidc_cfg.bearer and oidc_cfg.issuer:
        base = oidc_cfg.public_url or oidc_cfg.resource_url
        resource = oidc_cfg.resource_url or (f"{base}{cfg.mcp.path}" if base else None)
        if resource:
            oauth = OAuthResource(resource, (oidc_cfg.issuer,), tuple(oidc_cfg.scopes))
    # An open daemon answers only to names it knows (DNS rebinding). An operator who opened a
    # non-loopback listener on purpose is reached by names we cannot guess, so lists them or not.
    hosts: set[str] | None = {
        *cfg.server.allowed_hosts,
        *(name for o in cfg.auth.ui_allowed_origins if (name := urlsplit(o).hostname)),
    }
    if cfg.server.allow_open_non_loopback and not cfg.server.allowed_hosts:
        hosts = None
    app = create_app(
        open_services=lambda: open_application(cfg),
        mounts=mounts,
        extra_routers=routers,
        ui_actor=cfg.ui.actor,
        ui_session_hours=cfg.auth.ui_session_hours,
        ui_cookie_secure=cfg.ui_cookie_secure,
        ui_allowed_origins=cfg.auth.ui_allowed_origins,
        max_body_bytes=cfg.server.max_body_bytes,
        max_upload_bytes=cfg.blobs.max_upload_bytes,
        worker_token=cfg.auth.worker_token.get_secret_value() if cfg.auth.worker_token else None,
        oauth=oauth,
        ui_oidc_url=oidc_cfg.public_url if oidc_cfg.console else None,
        docs=cfg.serve_docs,
        allowed_hosts=hosts,
    )
    if cfg.ui.enabled:
        from ontyra.transports.web.i18n import LanguageMiddleware

        app.add_middleware(LanguageMiddleware)
    holder["app"] = app
    return app
