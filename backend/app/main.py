from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
import time
from typing import Any
from urllib.parse import unquote_plus, urlparse
import uuid

import asyncpg
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes_approvals import router as approvals_router
from app.api.routes_chat import router as chat_router
from app.api.routes_evals import router as evals_router
from app.api.routes_explainers import router as explainers_router
from app.api.routes_jobs import router as jobs_router
from app.api.routes_portfolio import router as portfolio_router
from app.api.routes_queue import router as queue_router
from app.api.routes_sources import router as sources_router
from app.api.routes_weekly import router as weekly_router
from app.config import (
    Settings,
    get_settings,
    load_corpus_manifest,
    load_model_routing_manifest,
    validate_manifest_integrity,
)
from app.db.session import (
    get_async_session_factory,
    get_effective_database_url,
    normalize_async_db_url,
)
from app.db.startup_migrator import (
    background_migration_retry_loop,
    get_migration_status,
    try_connect_and_migrate_once,
)
from app.llm.model_router import ModelRouter
from app.loops.base import SharedServices
from app.loops.registry import EventBus, LoopRegistry
from app.loops.response_loop import ResponseLoop, ResponseLoopService
from app.loops.weekly_loop import WeeklyLoop, WeeklyLoopService
from app.mcp import KitePortfolioMCPClient, MCPDispatcher, MCPExecutionGuard
from app.security.log_sanitizer import (
    configure_zero_pii_logging,
    register_sqlalchemy_pii_guard,
)
from app.security.pii_firewall import PII_REFUSAL_TEMPLATE, PIIFirewall
from app.security.url_allowlist import OfficialSourceValidator

logger = logging.getLogger("isd.app")

# Endpoints that accept user text or Play Store CSVs and handle PII mode explicitly
# (REJECT_AND_STUB stubbing for Response Loop; SCRUB_INLINE for CSV upload).
# All other endpoints (e.g. draft edits, approvals, metadata) reject raw PII at the HTTP edge.
_LOOP_MANAGED_PII_PATHS: frozenset[str] = frozenset(
    {
        "/api/chat",
        "/api/questions",
        "/api/weekly/upload-csv",
        "/api/portfolio/facts",
    }
)


async def _probe_postgres_pgvector(database_url: str) -> dict[str, Any]:
    """Non-fatal async probe checking PostgreSQL connectivity and pgvector installation."""
    normalized = normalize_async_db_url(database_url)
    dsn = normalized.replace("postgresql+asyncpg://", "postgresql://", 1)
    parsed = urlparse(dsn)
    host = (parsed.hostname or "").lower()
    connect_kwargs: dict[str, Any] = {"dsn": dsn, "timeout": 2.5}
    if "pooler.supabase.com" in host or "-pooler." in host or parsed.port == 6543:
        connect_kwargs["statement_cache_size"] = 0

    try:
        conn = await asyncpg.connect(**connect_kwargs)
        try:
            pgvector_installed = await conn.fetchval(
                "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector');"
            )
            return {
                "connected": True,
                "pgvector_enabled": bool(pgvector_installed),
            }
        finally:
            await conn.close()
    except Exception as exc:  # pragma: no cover - graceful when DB is offline in unit tests
        return {
            "connected": False,
            "pgvector_enabled": False,
            "detail": exc.__class__.__name__,
        }


def _build_platform_runtime(settings: Settings) -> LoopRegistry:
    allowed_emails = (
        {settings.growth_team_gmail_recipient}
        if settings.growth_team_gmail_recipient
        else set()
    )
    pii_firewall = PIIFirewall(
        enable_presidio=settings.enable_presidio_ner,
        allowed_emails=allowed_emails,
    )
    configure_zero_pii_logging(
        settings.log_level,
        disable_raw_body_logging=settings.disable_raw_body_logging,
        firewall=pii_firewall,
    )
    register_sqlalchemy_pii_guard()

    url_validator = OfficialSourceValidator()
    model_router = ModelRouter(settings=settings, pii_firewall=pii_firewall)
    event_bus = EventBus(pii_firewall=pii_firewall)
    shared_services = SharedServices(
        settings=settings,
        pii_firewall=pii_firewall,
        url_validator=url_validator,
        model_router=model_router,
        event_bus=event_bus,
        session_factory=get_async_session_factory,
    )
    registry = LoopRegistry(shared_services)
    # Register Phase 3 Response Loop Plugin with zero Write-MCP permissions
    registry.register(ResponseLoop(), allow_write_mcp=False)
    # Register Phase 4 Autonomous Weekly Loop Plugin (authorized to stage HITL Approval Gate actions)
    registry.register(WeeklyLoop(), allow_write_mcp=True)
    return registry


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if not hasattr(app.state, "loop_registry"):
        app.state.loop_registry = _build_platform_runtime(settings)
    else:
        configure_zero_pii_logging(
            settings.log_level,
            disable_raw_body_logging=settings.disable_raw_body_logging,
            firewall=app.state.loop_registry.services.pii_firewall,
        )

    manifest_summary = validate_manifest_integrity()
    app.state.manifest_summary = manifest_summary
    logger.info(
        "Bootstrapped %s (%s) | profile=%s | MFs=%d (HDFC M1=%d) | Stocks=%d | VerifiedURLs=%d | Loops=%d",
        settings.app_name,
        settings.app_env,
        manifest_summary["active_routing_profile"],
        manifest_summary["mutual_funds_count"],
        manifest_summary["milestone_1_hdfc_count"],
        manifest_summary["stocks_count"],
        manifest_summary["verified_urls_count"],
        len(app.state.loop_registry.describe_loops()),
    )
    migration_task: asyncio.Task[None] | None = None
    if settings.auto_migrate_on_startup:
        migrated = await asyncio.to_thread(try_connect_and_migrate_once, settings, 3)
        if not migrated:
            migration_task = asyncio.create_task(background_migration_retry_loop(settings))

    local_scheduler = None
    if settings.enable_local_scheduler:
        from app.scheduler.jobs import build_job_runner_from_app_state, start_local_scheduler

        def _runner_provider():
            runner = getattr(app.state, "job_runner", None)
            if runner is None:
                runner = build_job_runner_from_app_state(app.state)
                app.state.job_runner = runner
            return runner

        local_scheduler = start_local_scheduler(_runner_provider)
    app.state.local_scheduler = local_scheduler
    try:
        yield
    finally:
        if migration_task is not None and not migration_task.done():
            migration_task.cancel()
        if local_scheduler is not None:
            local_scheduler.shutdown(wait=False)


def create_app() -> FastAPI:
    settings = get_settings()
    loop_registry = _build_platform_runtime(settings)

    app = FastAPI(
        title=settings.app_name,
        version="0.5.0",
        description=(
            "Modular Dual-Loop Multi-Agent System with Tool-Routed Agentic RAG, "
            "Zero-PII Code Guardrails, and Approval-Gated MCP Execution."
        ),
        lifespan=lifespan,
    )
    app.state.loop_registry = loop_registry
    app.state.shared_services = loop_registry.services
    app.state.response_loop_service = ResponseLoopService(loop_registry)
    app.state.weekly_loop_service = WeeklyLoopService(
        loop_registry,
        response_memory_store=app.state.response_loop_service.memory_store,
    )
    app.state.cross_loop_bridge = app.state.weekly_loop_service.cross_loop_bridge
    app.state.approval_guard = MCPExecutionGuard(
        settings=settings,
        pii_firewall=loop_registry.services.pii_firewall,
        url_validator=loop_registry.services.url_validator,
        session_factory=loop_registry.services.session_factory,
        weekly_memory_store=app.state.weekly_loop_service.memory_store,
    )
    app.state.mcp_dispatcher = MCPDispatcher(
        approval_guard=app.state.approval_guard,
        event_bus=loop_registry.services.event_bus,
        settings=settings,
        cross_loop_bridge=app.state.cross_loop_bridge,
        weekly_memory_store=app.state.weekly_loop_service.memory_store,
        pii_firewall=loop_registry.services.pii_firewall,
        session_factory=loop_registry.services.session_factory,
    )
    app.state.kite_portfolio_client = KitePortfolioMCPClient(
        settings=settings,
        pii_firewall=loop_registry.services.pii_firewall,
    )

    app.include_router(chat_router)
    app.include_router(queue_router)
    app.include_router(sources_router)
    app.include_router(weekly_router)
    app.include_router(explainers_router)
    app.include_router(approvals_router)
    app.include_router(portfolio_router)
    app.include_router(jobs_router)
    app.include_router(evals_router)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_origin_regex=(settings.cors_allow_origin_regex or "").strip() or None,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def zero_pii_ingress_and_telemetry_middleware(
        request: Request,
        call_next,
    ) -> Response:
        """
        Phase 1 Zero-PII Ingress Firewall & Telemetry Middleware:
          1. Never logs raw request bodies or query strings.
          2. Blocks any PII injected into URL query parameters across all routes.
          3. Blocks raw PII in JSON payloads on non-loop-managed endpoints (e.g., draft edits,
             approval edits) before reaching handlers.
        """
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        start = time.perf_counter()
        firewall: PIIFirewall = app.state.loop_registry.services.pii_firewall
        path = request.url.path

        # 1. Inspect URL query parameters for accidental or adversarial PII leakage
        raw_query = request.url.query
        if raw_query:
            decoded_query = unquote_plus(raw_query)
            query_scan = firewall.reject_or_pass(decoded_query)
            if query_scan.contains_pii:
                elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
                logger.warning(
                    "pii_ingress_blocked surface=query_params request_id=%s method=%s path=%s categories=%s latency_ms=%.2f",
                    request_id,
                    request.method,
                    path,
                    [c.value for c in query_scan.detected_categories],
                    elapsed_ms,
                )
                return JSONResponse(
                    status_code=422,
                    headers={
                        "X-Request-ID": request_id,
                        "X-Latency-Ms": str(elapsed_ms),
                    },
                    content={
                        "detail": PII_REFUSAL_TEMPLATE,
                        "pii_blocked": True,
                        "detected_categories": [c.value for c in query_scan.detected_categories],
                    },
                )

        # 2. Inspect JSON request bodies on non-loop-managed endpoints (e.g. operator edits)
        content_type = (request.headers.get("content-type") or "").lower()
        if (
            request.method in ("POST", "PUT", "PATCH")
            and "application/json" in content_type
            and path not in _LOOP_MANAGED_PII_PATHS
        ):
            body_bytes = await request.body()
            if body_bytes:
                body_text = body_bytes.decode("utf-8", errors="replace")
                body_scan = firewall.reject_or_pass(body_text)
                if body_scan.contains_pii:
                    elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
                    logger.warning(
                        "pii_ingress_blocked surface=json_body request_id=%s method=%s path=%s categories=%s latency_ms=%.2f",
                        request_id,
                        request.method,
                        path,
                        [c.value for c in body_scan.detected_categories],
                        elapsed_ms,
                    )
                    return JSONResponse(
                        status_code=422,
                        headers={
                            "X-Request-ID": request_id,
                            "X-Latency-Ms": str(elapsed_ms),
                        },
                        content={
                            "detail": PII_REFUSAL_TEMPLATE,
                            "pii_blocked": True,
                            "detected_categories": [c.value for c in body_scan.detected_categories],
                        },
                    )

        response = await call_next(request)
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Latency-Ms"] = str(elapsed_ms)
        logger.info(
            "request_id=%s method=%s path=%s status=%d latency_ms=%.2f",
            request_id,
            request.method,
            path,
            response.status_code,
            elapsed_ms,
        )
        return response

    @app.get("/health", tags=["System"])
    async def health_check() -> dict[str, Any]:
        manifest_summary = getattr(app.state, "manifest_summary", None) or validate_manifest_integrity()
        db_status = await _probe_postgres_pgvector(get_effective_database_url(settings))
        if settings.auto_migrate_on_startup:
            db_status["migration"] = get_migration_status()
        registry: LoopRegistry = app.state.loop_registry
        return {
            "status": "ok",
            "service": "investment-support-desk-backend",
            "version": "0.5.0",
            "environment": settings.app_env,
            "database": db_status,
            "manifests": manifest_summary,
            "registered_loops": registry.describe_loops(),
            "governance_caps": {
                "max_reply_sentences": settings.max_reply_sentences,
                "max_weekly_pulse_words": settings.max_weekly_pulse_words,
                "max_explainer_bullets": settings.max_explainer_bullets,
                "max_weekly_themes": settings.max_weekly_themes,
                "faq_spike_weekly_threshold": settings.faq_spike_weekly_threshold,
            },
        }

    @app.get("/api/meta/capabilities", tags=["System"])
    async def get_system_capabilities() -> dict[str, Any]:
        corpus = load_corpus_manifest()
        routing = load_model_routing_manifest()
        active_profile = settings.model_routing_profile
        registry: LoopRegistry = app.state.loop_registry
        return {
            "platform_context": "Groww - Stocks, Mutual Funds, IPOs",
            "supported_data_categories": corpus.get("supported_data_categories", []),
            "corpus_counts": {
                "mutual_funds": len(corpus.get("mutual_funds", [])),
                "milestone_1_hdfc_schemes": sum(
                    1 for m in corpus.get("mutual_funds", []) if m.get("milestone_1_mandatory")
                ),
                "stocks": len(corpus.get("stocks", [])),
                "regulatory_docs": len(corpus.get("regulatory_docs", [])),
                "platform_support_docs": len(corpus.get("platform_support_docs", [])),
            },
            "model_routing": {
                "active_profile": active_profile,
                "chunking_defaults": routing.get("chunking_defaults", {}),
                "agents": routing.get("profiles", {}).get(active_profile, {}).get("agents", {}),
            },
            "registered_loops": registry.describe_loops(),
        }

    return app


app = create_app()
