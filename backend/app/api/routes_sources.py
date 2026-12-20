from __future__ import annotations

from datetime import date
import logging
from typing import Any
import uuid

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import DocumentChunk, ReplyDraft, Source
from app.loops.base import CorpusRefreshedEvent
from app.loops.response_loop.service import ResponseLoopService
from app.rag.ingestion import CorpusSyncSummary, MultiSourceETL, TableAwareSemanticChunker

logger = logging.getLogger("isd.api.sources")

router = APIRouter(prefix="/api/sources", tags=["Official Sources Registry"])


class SourcesRefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fetch_live: bool = False
    force_reindex: bool = False


def _compute_freshness_health(last_checked: date, is_active: bool) -> str:
    if not is_active:
        return "INACTIVE"
    age_days = (date.today() - last_checked).days
    if age_days <= 7:
        return "HEALTHY"
    if age_days <= 30:
        return "AGING"
    return "STALE"


def _acquire_session_from_app(request: Request) -> AsyncSession | None:
    sf = request.app.state.loop_registry.services.session_factory
    if sf is None:
        return None
    try:
        factory = sf() if callable(sf) and not isinstance(sf, async_sessionmaker) else sf
        if callable(factory):
            return factory()
    except Exception:
        return None
    return None


@router.get("")
async def list_official_sources(
    request: Request,
    asset_type: str | None = Query(
        default=None,
        description="Filter by asset_type: MUTUAL_FUND | STOCK | REGULATORY | PLATFORM_SUPPORT",
    ),
    authority_type: str | None = Query(
        default=None,
        description="Filter by authority_type: AMC | GROWW_OFFICIAL | AMFI | SEBI | EXCHANGE",
    ),
    search: str | None = Query(
        default=None,
        max_length=120,
        description="Substring search across title, entity_slug, and URL",
    ),
    active_only: bool = Query(default=False),
) -> dict[str, Any]:
    """
    Official Corpus Registry Inspection (`GET /api/sources`):
      Lists all official allowlisted sources (~30 MFs incl. 5 mandatory HDFC schemes, ~30 Stocks,
      7 SEBI/AMFI Regulatory pages, and 7 Groww Help Center pages) with `last_checked_at`,
      indexed chunk count, cited draft count, and freshness health status.
    """
    storage_mode = "manifest_baseline"
    items: list[dict[str, Any]] = []

    db_session = _acquire_session_from_app(request)
    if db_session is not None:
        try:
            src_rows = (
                await db_session.execute(select(Source).order_by(Source.asset_type, Source.title))
            ).scalars().all()

            if src_rows:
                storage_mode = "postgresql"
                chunk_counts = dict(
                    (
                        await db_session.execute(
                            select(DocumentChunk.source_id, func.count(DocumentChunk.id)).group_by(
                                DocumentChunk.source_id
                            )
                        )
                    ).all()
                )
                draft_counts = dict(
                    (
                        await db_session.execute(
                            select(ReplyDraft.citation_source_id, func.count(ReplyDraft.id))
                            .where(ReplyDraft.citation_source_id.is_not(None))
                            .group_by(ReplyDraft.citation_source_id)
                        )
                    ).all()
                )
                for src in src_rows:
                    items.append(
                        {
                            "source_id": str(src.id),
                            "title": src.title,
                            "url": src.url,
                            "authority_type": src.authority_type,
                            "asset_type": src.asset_type,
                            "entity_slug": src.entity_slug,
                            "last_checked_at": src.last_checked_at.isoformat(),
                            "is_active": bool(src.is_active),
                            "health_status": _compute_freshness_health(
                                src.last_checked_at,
                                bool(src.is_active),
                            ),
                            "chunk_count": int(chunk_counts.get(src.id, 0)),
                            "cited_draft_count": int(draft_counts.get(src.id, 0)),
                            "content_sha256": src.content_sha256,
                        }
                    )
        except Exception as exc:
            logger.debug("PostgreSQL sources query unavailable (%s); serving normalized manifest registry.", exc.__class__.__name__)
        finally:
            await db_session.close()

    if not items:
        deps = request.app.state.loop_registry.services
        etl = MultiSourceETL(
            settings=deps.settings,
            model_router=deps.model_router,
            pii_firewall=deps.pii_firewall,
            url_validator=deps.url_validator,
        )
        chunker = TableAwareSemanticChunker.from_routing_manifest()
        docs = etl.build_manifest_documents(
            checked_date=getattr(request.app.state, "offline_sources_checked_at", None) or date.today()
        )

        # Count in-memory drafts citing each URL when running in offline store mode
        mem_draft_url_counts: dict[str, int] = {}
        resp_svc: ResponseLoopService | None = getattr(request.app.state, "response_loop_service", None)
        if resp_svc is not None:
            for d in resp_svc.memory_store.drafts.values():
                mem_draft_url_counts[d.citation_url] = mem_draft_url_counts.get(d.citation_url, 0) + 1

        for doc in docs:
            chunks = chunker.chunk_document(doc)
            items.append(
                {
                    "source_id": str(doc.source_uuid),
                    "manifest_source_id": doc.manifest_source_id,
                    "title": doc.title,
                    "url": doc.url,
                    "authority_type": doc.authority_type,
                    "asset_type": doc.asset_type,
                    "entity_slug": doc.entity_slug,
                    "last_checked_at": doc.last_checked_at.isoformat(),
                    "is_active": True,
                    "health_status": _compute_freshness_health(doc.last_checked_at, True),
                    "chunk_count": len(chunks),
                    "cited_draft_count": mem_draft_url_counts.get(doc.url, 0),
                    "content_sha256": doc.content_sha256,
                }
            )

    summary_by_asset: dict[str, int] = {}
    summary_by_authority: dict[str, int] = {}
    for entry in items:
        a_type = str(entry["asset_type"])
        auth_type = str(entry["authority_type"])
        summary_by_asset[a_type] = summary_by_asset.get(a_type, 0) + 1
        summary_by_authority[auth_type] = summary_by_authority.get(auth_type, 0) + 1

    filtered = list(items)
    if active_only:
        filtered = [i for i in filtered if i["is_active"]]
    if asset_type:
        target_asset = asset_type.strip().upper()
        filtered = [i for i in filtered if i["asset_type"] == target_asset]
    if authority_type:
        target_auth = authority_type.strip().upper()
        filtered = [i for i in filtered if i["authority_type"] == target_auth]
    if search:
        needle = search.strip().lower()
        filtered = [
            i
            for i in filtered
            if needle in str(i["title"]).lower()
            or needle in str(i.get("entity_slug") or "").lower()
            or needle in str(i["url"]).lower()
        ]

    return {
        "storage_mode": storage_mode,
        "total_sources": len(items),
        "total_filtered": len(filtered),
        "total_chunks": sum(int(i["chunk_count"]) for i in items),
        "by_asset_type": summary_by_asset,
        "by_authority_type": summary_by_authority,
        "sources": filtered,
    }


@router.post("/refresh")
async def refresh_official_sources(
    request: Request,
    payload: SourcesRefreshRequest | None = None,
) -> dict[str, Any]:
    """
    On-Demand Official Corpus Freshness Refresh (`POST /api/sources/refresh`):
      Re-validates all allowlisted URLs, normalizes changed documents, re-chunks & embeds
      modified pages, updates `last_checked_at`, and publishes `CorpusRefreshedEvent`.
    """
    req = payload or SourcesRefreshRequest()
    deps = request.app.state.loop_registry.services
    etl = MultiSourceETL(
        settings=deps.settings,
        model_router=deps.model_router,
        pii_firewall=deps.pii_firewall,
        url_validator=deps.url_validator,
    )

    sf = deps.session_factory
    resolved_factory = sf() if callable(sf) and not isinstance(sf, async_sessionmaker) else sf

    try:
        summary = await etl.sync_to_database(
            session_factory=resolved_factory,
            fetch_live=req.fetch_live,
            force_reindex=req.force_reindex,
            checked_date=date.today(),
            event_bus=deps.event_bus,
        )
        return {
            "storage_mode": "postgresql",
            **summary.to_dict(),
        }
    except Exception as exc:
        logger.info(
            "PostgreSQL unavailable during POST /api/sources/refresh (%s); executing verified manifest refresh.",
            exc.__class__.__name__,
        )
        today = date.today()
        docs = etl.build_manifest_documents(checked_date=today)
        chunker = TableAwareSemanticChunker.from_routing_manifest()
        chunk_total = sum(len(chunker.chunk_document(d)) for d in docs)
        request.app.state.offline_sources_checked_at = today

        offline_summary = CorpusSyncSummary(
            total_manifest_sources=len(docs),
            inserted_sources=0,
            updated_sources=len(docs) if req.force_reindex else 0,
            unchanged_sources=0 if req.force_reindex else len(docs),
            total_chunks_written=chunk_total if req.force_reindex else 0,
            last_checked_at=today.isoformat(),
            updated_source_ids=[str(d.source_uuid) for d in docs] if req.force_reindex else [],
        )
        if deps.event_bus is not None:
            await deps.event_bus.publish(
                CorpusRefreshedEvent(
                    source_loop_id="rag_ingestion",
                    updated_source_ids=tuple(uuid.UUID(sid) for sid in offline_summary.updated_source_ids),
                    unchanged_count=offline_summary.unchanged_sources,
                    failed_urls=(),
                )
            )
        return {
            "storage_mode": "manifest_baseline",
            **offline_summary.to_dict(),
        }
