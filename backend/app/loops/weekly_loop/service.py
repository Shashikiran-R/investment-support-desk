from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import logging
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.config import load_corpus_manifest
from app.db.models import (
    ApprovalAuditLog,
    CanonicalExplainer,
    PendingMCPAction,
    PlayStoreReview,
    Source,
    ThemeReviewLink,
    WeeklyPulse,
    WeeklyRun,
    WeeklyTheme,
)
from app.loops.cross_loop import CrossLoopBridge, ExplainerRecord
from app.loops.registry import LoopRegistry
from app.loops.response_loop.service import InMemoryResponseStore
from app.loops.weekly_loop.graph import StagedMCPActionManifest
from app.loops.weekly_loop.ingestion import (
    ReviewIngestionService,
    ScrubbedPlayStoreReview,
    build_default_sample_play_store_csv,
)
from app.rag.ingestion import deterministic_source_uuid
from app.rag.retriever import CitationMetadata
from app.security.log_sanitizer import PIILeakageException, assert_orm_instance_clean
from app.security.pii_firewall import PIIFirewall

logger = logging.getLogger("isd.loops.weekly.service")


class WeeklyRunNotFoundError(LookupError):
    """Raised when no Weekly Run / Weekly Pulse exists yet."""


class ThemeNotFoundError(LookupError):
    """Raised when a target `theme_id` does not exist."""


class NoReviewsAvailableError(ValueError):
    """Raised when Weekly Loop is triggered with zero Play Store reviews and sample fallback disabled."""


@dataclass(slots=True)
class InMemoryWeeklyStore:
    """
    Isolated ACID-equivalent in-memory store for Weekly Loop runs, scrubbed Play Store reviews,
    traced themes, staged canonical explainers, and staged pending MCP actions (used automatically
    when PostgreSQL is offline or in unit tests).
    """

    reviews: dict[uuid.UUID, ScrubbedPlayStoreReview] = field(default_factory=dict)
    runs: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    run_order: list[uuid.UUID] = field(default_factory=list)
    themes: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    theme_review_ids: dict[uuid.UUID, list[uuid.UUID]] = field(default_factory=dict)
    explainers: dict[uuid.UUID, ExplainerRecord] = field(default_factory=dict)
    staged_actions: dict[uuid.UUID, StagedMCPActionManifest] = field(default_factory=dict)
    audit_logs: list[dict[str, Any]] = field(default_factory=list)


class WeeklyLoopService:
    """
    Application service orchestrating Play Store CSV uploads, autonomous `WeeklyLoop` execution
    up to the HITL Approval Gate (`AWAITING_APPROVAL`), theme-to-review traceability queries,
    and bidirectional Cross-Loop synchronization.
    """

    def __init__(
        self,
        registry: LoopRegistry,
        *,
        memory_store: InMemoryWeeklyStore | None = None,
        response_memory_store: InMemoryResponseStore | None = None,
        cross_loop_bridge: CrossLoopBridge | None = None,
    ) -> None:
        self._registry = registry
        self._deps = registry.services
        self._memory_store = memory_store or InMemoryWeeklyStore()
        self._response_memory_store = response_memory_store

        # Ensure configured internal team recipient email is allowlisted on firewall
        if self._deps.settings.growth_team_gmail_recipient:
            self._deps.pii_firewall._allowed_emails.add(
                self._deps.settings.growth_team_gmail_recipient.strip().lower()
            )

        self._ingestion_service = ReviewIngestionService(
            pii_firewall=self._deps.pii_firewall,
            session_factory=self._deps.session_factory,
        )
        self._cross_loop_bridge = cross_loop_bridge or CrossLoopBridge(
            settings=self._deps.settings,
            model_router=self._deps.model_router,
            pii_firewall=self._deps.pii_firewall,
            url_validator=self._deps.url_validator,
            event_bus=self._deps.event_bus,
            session_factory=self._deps.session_factory,
            response_memory_store=response_memory_store,
            explainer_memory_registry=self._memory_store.explainers,
        )
        self._cross_loop_bridge.bind_stores(
            response_memory_store=response_memory_store,
            explainer_memory_registry=self._memory_store.explainers,
        )
        self._manifest_source_by_url = self._build_manifest_source_lookup()

    @property
    def memory_store(self) -> InMemoryWeeklyStore:
        return self._memory_store

    @property
    def cross_loop_bridge(self) -> CrossLoopBridge:
        return self._cross_loop_bridge

    @staticmethod
    def _build_manifest_source_lookup() -> dict[str, dict[str, Any]]:
        manifest = load_corpus_manifest()
        lookup: dict[str, dict[str, Any]] = {}
        for section, default_asset in (
            ("mutual_funds", "MUTUAL_FUND"),
            ("stocks", "STOCK"),
            ("regulatory_docs", "REGULATORY"),
            ("platform_support_docs", "PLATFORM_SUPPORT"),
        ):
            for entry in manifest.get(section, []):
                url = str(entry.get("url") or "").strip()
                if url:
                    lookup[url] = {
                        "url": url,
                        "title": str(entry.get("title") or "Official Source"),
                        "authority_type": str(entry.get("authority_type") or "GROWW_OFFICIAL"),
                        "asset_type": str(entry.get("asset_type") or default_asset),
                        "entity_slug": entry.get("entity_slug"),
                    }
        return lookup

    # --------------------------------------------------------------------------
    # 1. Play Store CSV Upload & Scrubbing
    # --------------------------------------------------------------------------
    async def upload_reviews_csv(
        self,
        csv_content: str | bytes,
        *,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        _, summary = await self._ingestion_service.ingest_csv(
            csv_content,
            session=session,
            memory_reviews=self._memory_store.reviews,
        )
        return summary.to_dict()

    # --------------------------------------------------------------------------
    # 2. Autonomous End-to-End Weekly Loop Execution (Stops at AWAITING_APPROVAL)
    # --------------------------------------------------------------------------
    async def run_weekly_loop(
        self,
        *,
        week_start: date | None = None,
        week_end: date | None = None,
        window_days: int = 7,
        trigger_type: str = "MANUAL",
        allow_sample_fallback: bool = True,
        reference_time: datetime | None = None,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        if not self._registry.can_stage_write_mcp("weekly_loop"):
            raise PermissionError("Loop 'weekly_loop' does not hold write-MCP staging permission.")

        normalized_trigger = trigger_type.strip().upper()
        if normalized_trigger not in ("MANUAL", "SCHEDULED", "WEBHOOK"):
            raise ValueError(f"Invalid trigger_type '{trigger_type}'.")

        started_at = datetime.now(UTC)
        all_reviews = await self._load_all_scrubbed_reviews(session=session)

        if not all_reviews:
            if not allow_sample_fallback:
                raise NoReviewsAvailableError(
                    "No scrubbed Play Store reviews found in database. Upload a CSV via POST /api/weekly/upload-csv first."
                )
            sample_csv = build_default_sample_play_store_csv(reference_date=week_end or date.today())
            all_reviews, _ = await self._ingestion_service.ingest_csv(
                sample_csv,
                session=session,
                memory_reviews=self._memory_store.reviews,
            )

        resolved_start, resolved_end, window_reviews = self._resolve_reporting_window(
            all_reviews,
            week_start=week_start,
            week_end=week_end,
            window_days=window_days,
        )
        if not window_reviews:
            raise NoReviewsAvailableError(
                f"No Play Store reviews matched target window {resolved_start.isoformat()}..{resolved_end.isoformat()}."
            )

        weekly_run_id = uuid.uuid4()
        compiled_graph = self._registry.build_graph("weekly_loop")
        graph_state = await compiled_graph.ainvoke(
            {
                "weekly_run_id": str(weekly_run_id),
                "week_start": resolved_start.isoformat(),
                "week_end": resolved_end.isoformat(),
                "trigger_type": normalized_trigger,
                "reviews_in_window": [r.to_dict() for r in window_reviews],
            },
            config={
                "configurable": {
                    "session": session,
                    "cross_loop_bridge": self._cross_loop_bridge,
                    "reference_time": reference_time,
                    "spike_window_days": max(7, window_days),
                }
            },
        )

        completed_at = datetime.now(UTC)
        run_payload = await self._persist_weekly_run_artifacts(
            weekly_run_id=weekly_run_id,
            week_start=resolved_start,
            week_end=resolved_end,
            trigger_type=normalized_trigger,
            started_at=started_at,
            completed_at=completed_at,
            window_reviews=window_reviews,
            graph_state=graph_state,
            session=session,
        )
        return run_payload

    # --------------------------------------------------------------------------
    # 3. Read Latest Weekly Pulse & Theme Traceability
    # --------------------------------------------------------------------------
    async def get_latest_pulse(
        self,
        *,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None:
            try:
                stmt = (
                    select(WeeklyRun)
                    .options(
                        selectinload(WeeklyRun.themes).selectinload(WeeklyTheme.review_links),
                        selectinload(WeeklyRun.pulse),
                        selectinload(WeeklyRun.explainers).selectinload(CanonicalExplainer.source_link_1),
                        selectinload(WeeklyRun.explainers).selectinload(CanonicalExplainer.source_link_2),
                        selectinload(WeeklyRun.staged_actions),
                    )
                    .order_by(WeeklyRun.started_at.desc())
                    .limit(1)
                )
                row = (await active_session.execute(stmt)).scalar_one_or_none()
                if row is not None and row.pulse is not None:
                    return self._serialize_db_weekly_run(row)
            except Exception as exc:
                logger.debug(
                    "PostgreSQL latest pulse query unavailable (%s); checking in-memory store.",
                    exc.__class__.__name__,
                )
            finally:
                if owns_session:
                    await active_session.close()

        if not self._memory_store.run_order:
            raise WeeklyRunNotFoundError(
                "No Weekly Pulse has been generated yet. Trigger POST /api/weekly/run first."
            )
        latest_id = self._memory_store.run_order[-1]
        return self._serialize_mem_weekly_run(latest_id)

    async def get_theme_reviews(
        self,
        theme_id: uuid.UUID,
        *,
        limit: int = 50,
        offset: int = 0,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None and theme_id not in self._memory_store.themes:
            try:
                theme_row = (
                    await active_session.execute(
                        select(WeeklyTheme).where(WeeklyTheme.id == theme_id)
                    )
                ).scalar_one_or_none()
                if theme_row is not None:
                    rev_stmt = (
                        select(PlayStoreReview)
                        .join(ThemeReviewLink, ThemeReviewLink.review_id == PlayStoreReview.id)
                        .where(ThemeReviewLink.theme_id == theme_id)
                        .order_by(PlayStoreReview.rating.asc(), PlayStoreReview.review_date.desc())
                    )
                    all_revs = (await active_session.execute(rev_stmt)).scalars().all()
                    sliced = all_revs[offset : offset + limit]
                    return {
                        "theme": {
                            "theme_id": str(theme_row.id),
                            "weekly_run_id": str(theme_row.weekly_run_id),
                            "theme_name": theme_row.theme_name,
                            "review_count": int(theme_row.review_count),
                            "pct_of_total": float(theme_row.pct_of_total or 0.0),
                            "avg_rating": float(theme_row.avg_rating or 0.0),
                            "rank_order": int(theme_row.rank_order),
                            "is_top_three": bool(theme_row.is_top_three),
                            "summary": theme_row.summary,
                        },
                        "total_reviews": len(all_revs),
                        "limit": limit,
                        "offset": offset,
                        "reviews": [
                            {
                                "review_id": str(r.id),
                                "external_review_hash": r.external_review_hash,
                                "rating": int(r.rating),
                                "review_date": r.review_date.isoformat(),
                                "app_version": r.app_version,
                                "text_scrubbed": r.text_scrubbed,
                                "pii_was_redacted": bool(r.pii_was_redacted),
                            }
                            for r in sliced
                        ],
                    }
            except Exception:
                pass
            finally:
                if owns_session:
                    await active_session.close()

        if theme_id not in self._memory_store.themes:
            raise ThemeNotFoundError(f"Weekly theme '{theme_id}' not found.")

        theme_meta = self._memory_store.themes[theme_id]
        rev_ids = self._memory_store.theme_review_ids.get(theme_id, [])
        traced_reviews = [
            self._memory_store.reviews[rid].to_dict()
            for rid in rev_ids
            if rid in self._memory_store.reviews
        ]
        return {
            "theme": dict(theme_meta),
            "total_reviews": len(traced_reviews),
            "limit": limit,
            "offset": offset,
            "reviews": traced_reviews[offset : offset + limit],
        }

    # --------------------------------------------------------------------------
    # Internal Persistence & Window Helpers
    # --------------------------------------------------------------------------
    async def _load_all_scrubbed_reviews(
        self,
        *,
        session: AsyncSession | None,
    ) -> list[ScrubbedPlayStoreReview]:
        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None:
            try:
                rows = (
                    await active_session.execute(
                        select(PlayStoreReview).order_by(PlayStoreReview.review_date.desc())
                    )
                ).scalars().all()
                if rows:
                    loaded: list[ScrubbedPlayStoreReview] = []
                    for r in rows:
                        sr = ScrubbedPlayStoreReview(
                            id=r.id,
                            external_review_hash=r.external_review_hash,
                            rating=int(r.rating),
                            review_date=r.review_date,
                            app_version=r.app_version,
                            text_scrubbed=r.text_scrubbed,
                            pii_was_redacted=bool(r.pii_was_redacted),
                            ingested_at=r.ingested_at,
                        )
                        loaded.append(sr)
                        self._memory_store.reviews.setdefault(sr.id, sr)
                    return loaded
            except Exception as exc:
                logger.debug(
                    "PostgreSQL play_store_reviews read unavailable (%s); reading in-memory review store.",
                    exc.__class__.__name__,
                )
            finally:
                if owns_session:
                    await active_session.close()

        return sorted(
            self._memory_store.reviews.values(),
            key=lambda r: r.review_date,
            reverse=True,
        )

    @staticmethod
    def _resolve_reporting_window(
        reviews: list[ScrubbedPlayStoreReview],
        *,
        week_start: date | None,
        week_end: date | None,
        window_days: int,
    ) -> tuple[date, date, list[ScrubbedPlayStoreReview]]:
        span = max(1, int(window_days))
        if week_start is not None and week_end is not None:
            if week_end < week_start:
                raise ValueError("week_end must be >= week_start.")
            matched = [r for r in reviews if week_start <= r.review_date <= week_end]
            return week_start, week_end, matched

        if week_end is not None:
            start_dt = week_end - timedelta(days=span - 1)
            matched = [r for r in reviews if start_dt <= r.review_date <= week_end]
            return start_dt, week_end, matched

        if week_start is not None:
            end_dt = week_start + timedelta(days=span - 1)
            matched = [r for r in reviews if week_start <= r.review_date <= end_dt]
            return week_start, end_dt, matched

        # Default trailing 7-day window from today; if historical CSV dataset was uploaded,
        # anchor automatically to the latest review date present in `play_store_reviews`.
        today = date.today()
        trailing_start = today - timedelta(days=span - 1)
        recent = [r for r in reviews if trailing_start <= r.review_date <= today]
        if recent:
            return trailing_start, today, recent

        latest_date = max(r.review_date for r in reviews)
        hist_start = latest_date - timedelta(days=span - 1)
        hist_matched = [r for r in reviews if hist_start <= r.review_date <= latest_date]
        return hist_start, latest_date, hist_matched

    async def _persist_weekly_run_artifacts(
        self,
        *,
        weekly_run_id: uuid.UUID,
        week_start: date,
        week_end: date,
        trigger_type: str,
        started_at: datetime,
        completed_at: datetime,
        window_reviews: list[ScrubbedPlayStoreReview],
        graph_state: dict[str, Any],
        session: AsyncSession | None,
    ) -> dict[str, Any]:
        fw = self._build_action_firewall()
        themes_data: list[dict[str, Any]] = list(graph_state["themes"])
        pulse_data: dict[str, Any] = dict(graph_state["pulse"])
        exp_data: dict[str, Any] = dict(graph_state["staged_explainer"])
        actions_data: list[dict[str, Any]] = list(graph_state["staged_actions"])
        storage_mode = "in_memory"

        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None:
            try:
                # 1. WeeklyRun (AWAITING_APPROVAL)
                run_row = WeeklyRun(
                    id=weekly_run_id,
                    week_start=week_start,
                    week_end=week_end,
                    status="AWAITING_APPROVAL",
                    trigger_type=trigger_type,
                    started_at=started_at,
                    completed_at=completed_at,
                )
                assert_orm_instance_clean(run_row, firewall=fw)
                active_session.add(run_row)
                await active_session.flush()

                # Ensure PlayStoreReview rows exist in DB if reviews came from memory fallback earlier
                existing_rev_ids = set(
                    (
                        await active_session.execute(
                            select(PlayStoreReview.id).where(
                                PlayStoreReview.id.in_([r.id for r in window_reviews])
                            )
                        )
                    ).scalars().all()
                )
                for wr in window_reviews:
                    if wr.id not in existing_rev_ids:
                        pr_row = PlayStoreReview(
                            id=wr.id,
                            external_review_hash=wr.external_review_hash,
                            rating=wr.rating,
                            review_date=wr.review_date,
                            app_version=wr.app_version,
                            text_scrubbed=wr.text_scrubbed,
                            pii_was_redacted=wr.pii_was_redacted,
                            ingested_at=wr.ingested_at,
                        )
                        assert_orm_instance_clean(pr_row, firewall=fw)
                        active_session.add(pr_row)
                await active_session.flush()

                # 2. WeeklyThemes + ThemeReviewLinks (100% review traceability)
                for th in themes_data:
                    th_uuid = uuid.UUID(str(th["theme_id"]))
                    theme_row = WeeklyTheme(
                        id=th_uuid,
                        weekly_run_id=weekly_run_id,
                        theme_name=str(th["theme_name"]),
                        review_count=int(th["review_count"]),
                        pct_of_total=Decimal(str(th["pct_of_total"])),
                        avg_rating=Decimal(str(th["avg_rating"])),
                        rank_order=int(th["rank_order"]),
                        is_top_three=bool(th["is_top_three"]),
                        summary=str(th["summary"]),
                    )
                    assert_orm_instance_clean(theme_row, firewall=fw)
                    active_session.add(theme_row)
                    await active_session.flush()

                    for rev_id_str in th["linked_review_ids"]:
                        link_row = ThemeReviewLink(
                            theme_id=th_uuid,
                            review_id=uuid.UUID(str(rev_id_str)),
                        )
                        active_session.add(link_row)

                # 3. WeeklyPulse (word_count <= 250, 3 quotes, 3 actions)
                pulse_row = WeeklyPulse(
                    id=uuid.uuid4(),
                    weekly_run_id=weekly_run_id,
                    pulse_markdown=str(pulse_data["pulse_markdown"]),
                    word_count=int(pulse_data["word_count"]),
                    verbatim_quotes=list(pulse_data["verbatim_quotes"]),
                    action_ideas=list(pulse_data["action_ideas"]),
                    surfaced_faq_spikes=list(pulse_data["surfaced_faq_spikes"]),
                )
                assert_orm_instance_clean(pulse_row, firewall=fw)
                active_session.add(pulse_row)

                # 4. CanonicalExplainer (`status = 'STAGED'`, 2 distinct official Source FKs)
                s_links = exp_data["source_links"]
                src1_row = await self._resolve_or_seed_source(active_session, s_links[0], fw)
                src2_row = await self._resolve_or_seed_source(active_session, s_links[1], fw)

                exp_uuid = uuid.UUID(str(exp_data["explainer_id"]))
                exp_row = CanonicalExplainer(
                    id=exp_uuid,
                    weekly_run_id=weekly_run_id,
                    topic_key=exp_data.get("topic_key"),
                    topic_title=str(exp_data["topic_title"]),
                    bullets=list(exp_data["bullets"]),
                    source_link_1_id=src1_row.id,
                    source_link_2_id=src2_row.id,
                    status="STAGED",
                    reuse_count=0,
                    embedding=None,
                    created_at=completed_at,
                    activated_at=None,
                )
                assert_orm_instance_clean(exp_row, firewall=fw)
                active_session.add(exp_row)
                await active_session.flush()

                # 5. 4 Independent STAGED PendingMCPActions + STAGED ApprovalAuditLogs
                for act in actions_data:
                    act_uuid = uuid.UUID(str(act["action_id"]))
                    act_row = PendingMCPAction(
                        id=act_uuid,
                        weekly_run_id=weekly_run_id,
                        action_type=str(act["action_type"]),
                        target_destination=str(act["target_destination"]),
                        payload_json=dict(act["payload_json"]),
                        payload_sha256=str(act["payload_sha256"]),
                        approved_payload_sha256=None,
                        status="STAGED",
                        version=1,
                        external_resource_id=None,
                        created_at=completed_at,
                        approved_at=None,
                        consumed_at=None,
                    )
                    assert_orm_instance_clean(act_row, firewall=fw)
                    active_session.add(act_row)
                    await active_session.flush()

                    audit_row = ApprovalAuditLog(
                        id=uuid.uuid4(),
                        action_id=act_uuid,
                        event_type="STAGED",
                        actor_id="weekly_loop",
                        payload_sha256=str(act["payload_sha256"]),
                        external_ref=None,
                        created_at=completed_at,
                    )
                    assert_orm_instance_clean(audit_row, firewall=fw)
                    active_session.add(audit_row)

                if owns_session:
                    await active_session.commit()
                else:
                    await active_session.flush()
                storage_mode = "postgresql"
            except PIILeakageException:
                if owns_session:
                    await active_session.rollback()
                raise
            except Exception as exc:
                if owns_session:
                    try:
                        await active_session.rollback()
                    except Exception:
                        pass
                logger.info(
                    "PostgreSQL weekly_runs persistence unavailable (%s); storing weekly run in InMemoryWeeklyStore.",
                    exc.__class__.__name__,
                )
            finally:
                if owns_session:
                    await active_session.close()

        # Mirror into InMemoryWeeklyStore (powers offline execution & fast lookups consistently)
        for wr in window_reviews:
            self._memory_store.reviews[wr.id] = wr

        for th in themes_data:
            th_uuid = uuid.UUID(str(th["theme_id"]))
            self._memory_store.themes[th_uuid] = {
                "theme_id": str(th_uuid),
                "weekly_run_id": str(weekly_run_id),
                "theme_name": th["theme_name"],
                "review_count": th["review_count"],
                "pct_of_total": th["pct_of_total"],
                "avg_rating": th["avg_rating"],
                "rank_order": th["rank_order"],
                "is_top_three": th["is_top_three"],
                "summary": th["summary"],
            }
            self._memory_store.theme_review_ids[th_uuid] = [
                uuid.UUID(str(rid)) for rid in th["linked_review_ids"]
            ]

        s_links = exp_data["source_links"]
        exp_uuid = uuid.UUID(str(exp_data["explainer_id"]))
        exp_record = ExplainerRecord(
            explainer_id=exp_uuid,
            weekly_run_id=weekly_run_id,
            topic_key=exp_data.get("topic_key"),
            topic_title=str(exp_data["topic_title"]),
            bullets=list(exp_data["bullets"]),
            source_link_1=CitationMetadata(
                source_id=str(s_links[0]["source_id"]),
                title=str(s_links[0]["title"]),
                url=str(s_links[0]["url"]),
                last_checked_at=str(s_links[0]["last_checked_at"]),
                authority_type=str(s_links[0].get("authority_type", "GROWW_OFFICIAL")),
            ),
            source_link_2=CitationMetadata(
                source_id=str(s_links[1]["source_id"]),
                title=str(s_links[1]["title"]),
                url=str(s_links[1]["url"]),
                last_checked_at=str(s_links[1]["last_checked_at"]),
                authority_type=str(s_links[1].get("authority_type", "AMFI")),
            ),
            status="STAGED",
            reuse_count=0,
            embedding=None,
            created_at=completed_at,
            activated_at=None,
            compliance_notes=str(exp_data.get("compliance_notes") or ""),
        )
        self._memory_store.explainers[exp_uuid] = exp_record

        action_ids: list[uuid.UUID] = []
        for act in actions_data:
            act_uuid = uuid.UUID(str(act["action_id"]))
            action_ids.append(act_uuid)
            manifest = StagedMCPActionManifest(
                action_id=act_uuid,
                weekly_run_id=weekly_run_id,
                action_type=str(act["action_type"]),
                target_destination=str(act["target_destination"]),
                payload_json=dict(act["payload_json"]),
                payload_sha256=str(act["payload_sha256"]),
                status="STAGED",
                version=1,
                created_at=completed_at,
            )
            self._memory_store.staged_actions[act_uuid] = manifest
            self._memory_store.audit_logs.append(
                {
                    "audit_id": str(uuid.uuid4()),
                    "action_id": str(act_uuid),
                    "event_type": "STAGED",
                    "actor_id": "weekly_loop",
                    "payload_sha256": manifest.payload_sha256,
                    "external_ref": None,
                    "created_at": completed_at.isoformat(),
                }
            )

        run_summary = {
            "weekly_run_id": str(weekly_run_id),
            "storage_mode": storage_mode,
            "week_start": week_start.isoformat(),
            "week_end": week_end.isoformat(),
            "status": "AWAITING_APPROVAL",
            "trigger_type": trigger_type,
            "started_at": started_at.isoformat(),
            "completed_at": completed_at.isoformat(),
            "total_reviews_analyzed": len(window_reviews),
            "themes": themes_data,
            "top_themes": [t for t in themes_data if t["is_top_three"]],
            "pulse": pulse_data,
            "staged_explainer_id": str(exp_uuid),
            "staged_action_ids": [str(aid) for aid in action_ids],
            "telemetry": graph_state.get("telemetry", {}),
        }
        self._memory_store.runs[weekly_run_id] = run_summary
        if weekly_run_id not in self._memory_store.run_order:
            self._memory_store.run_order.append(weekly_run_id)

        return self._serialize_mem_weekly_run(weekly_run_id, storage_mode_override=storage_mode)

    async def _resolve_or_seed_source(
        self,
        session: AsyncSession,
        link_dict: dict[str, Any],
        firewall: PIIFirewall,
    ) -> Source:
        norm_url = self._deps.url_validator.validate_citation_url(str(link_dict["url"])).normalized_url
        existing = (
            await session.execute(select(Source).where(Source.url == norm_url))
        ).scalar_one_or_none()
        if existing is not None:
            return existing

        meta = self._manifest_source_by_url.get(norm_url, {})
        checked_dt = date.fromisoformat(str(link_dict.get("last_checked_at") or date.today().isoformat())[:10])
        src_row = Source(
            id=deterministic_source_uuid(norm_url),
            url=norm_url,
            title=str(meta.get("title") or link_dict.get("title") or "Official Source"),
            authority_type=str(
                meta.get("authority_type") or link_dict.get("authority_type") or "GROWW_OFFICIAL"
            ),
            asset_type=str(meta.get("asset_type") or "PLATFORM_SUPPORT"),
            entity_slug=meta.get("entity_slug"),
            content_sha256=None,
            last_checked_at=checked_dt,
            is_active=True,
        )
        assert_orm_instance_clean(src_row, firewall=firewall)
        session.add(src_row)
        await session.flush()
        return src_row

    def _serialize_db_weekly_run(self, row: WeeklyRun) -> dict[str, Any]:
        sorted_themes = sorted(row.themes, key=lambda t: t.rank_order)
        themes_out = [
            {
                "theme_id": str(t.id),
                "theme_name": t.theme_name,
                "review_count": int(t.review_count),
                "pct_of_total": float(t.pct_of_total or 0.0),
                "avg_rating": float(t.avg_rating or 0.0),
                "rank_order": int(t.rank_order),
                "is_top_three": bool(t.is_top_three),
                "summary": t.summary,
                "linked_review_ids": [str(lnk.review_id) for lnk in t.review_links],
            }
            for t in sorted_themes
        ]
        pulse_row = row.pulse
        assert pulse_row is not None

        exp_out: dict[str, Any] | None = None
        if row.explainers:
            exp = sorted(row.explainers, key=lambda e: e.created_at, reverse=True)[0]
            exp_out = {
                "explainer_id": str(exp.id),
                "weekly_run_id": str(exp.weekly_run_id) if exp.weekly_run_id else None,
                "topic_key": exp.topic_key,
                "topic_title": exp.topic_title,
                "bullets": list(exp.bullets),
                "bullet_count": len(exp.bullets),
                "source_links": [
                    {
                        "source_id": str(exp.source_link_1.id),
                        "title": exp.source_link_1.title,
                        "url": exp.source_link_1.url,
                        "last_checked_at": exp.source_link_1.last_checked_at.isoformat(),
                        "authority_type": exp.source_link_1.authority_type,
                    },
                    {
                        "source_id": str(exp.source_link_2.id),
                        "title": exp.source_link_2.title,
                        "url": exp.source_link_2.url,
                        "last_checked_at": exp.source_link_2.last_checked_at.isoformat(),
                        "authority_type": exp.source_link_2.authority_type,
                    },
                ],
                "status": exp.status,
                "reuse_count": int(exp.reuse_count),
                "created_at": exp.created_at.isoformat(),
                "activated_at": exp.activated_at.isoformat() if exp.activated_at else None,
            }

        actions_out = [
            {
                "action_id": str(a.id),
                "weekly_run_id": str(a.weekly_run_id) if a.weekly_run_id else None,
                "action_type": a.action_type,
                "target_destination": a.target_destination,
                "payload_json": dict(a.payload_json),
                "payload_sha256": a.payload_sha256,
                "approved_payload_sha256": a.approved_payload_sha256,
                "status": a.status,
                "version": int(a.version),
                "external_resource_id": a.external_resource_id,
                "created_at": a.created_at.isoformat(),
                "approved_at": a.approved_at.isoformat() if a.approved_at else None,
                "consumed_at": a.consumed_at.isoformat() if a.consumed_at else None,
            }
            for a in sorted(row.staged_actions, key=lambda x: x.created_at)
        ]

        return {
            "weekly_run_id": str(row.id),
            "storage_mode": "postgresql",
            "week_start": row.week_start.isoformat(),
            "week_end": row.week_end.isoformat(),
            "status": row.status,
            "trigger_type": row.trigger_type,
            "started_at": row.started_at.isoformat(),
            "completed_at": row.completed_at.isoformat() if row.completed_at else None,
            "total_reviews_analyzed": sum(int(t.review_count) for t in sorted_themes),
            "themes": themes_out,
            "top_themes": [t for t in themes_out if t["is_top_three"]],
            "pulse": {
                "pulse_id": str(pulse_row.id),
                "pulse_markdown": pulse_row.pulse_markdown,
                "word_count": int(pulse_row.word_count),
                "max_words": int(self._deps.settings.max_weekly_pulse_words),
                "verbatim_quotes": list(pulse_row.verbatim_quotes),
                "action_ideas": list(pulse_row.action_ideas),
                "surfaced_faq_spikes": list(pulse_row.surfaced_faq_spikes),
            },
            "staged_explainer": exp_out,
            "staged_actions": actions_out,
        }

    def _serialize_mem_weekly_run(
        self,
        weekly_run_id: uuid.UUID,
        *,
        storage_mode_override: str | None = None,
    ) -> dict[str, Any]:
        run = self._memory_store.runs[weekly_run_id]
        exp_id = uuid.UUID(str(run["staged_explainer_id"]))
        exp_rec = self._memory_store.explainers.get(exp_id)
        actions = [
            self._memory_store.staged_actions[uuid.UUID(aid)].to_dict()
            for aid in run["staged_action_ids"]
            if uuid.UUID(aid) in self._memory_store.staged_actions
        ]
        return {
            "weekly_run_id": run["weekly_run_id"],
            "storage_mode": storage_mode_override or run["storage_mode"],
            "week_start": run["week_start"],
            "week_end": run["week_end"],
            "status": run["status"],
            "trigger_type": run["trigger_type"],
            "started_at": run["started_at"],
            "completed_at": run["completed_at"],
            "total_reviews_analyzed": run["total_reviews_analyzed"],
            "themes": run["themes"],
            "top_themes": run["top_themes"],
            "pulse": run["pulse"],
            "staged_explainer": exp_rec.to_dict() if exp_rec is not None else None,
            "staged_actions": actions,
            "telemetry": run.get("telemetry", {}),
        }

    def _build_action_firewall(self) -> PIIFirewall:
        allowed = (
            {self._deps.settings.growth_team_gmail_recipient}
            if self._deps.settings.growth_team_gmail_recipient
            else set()
        )
        return PIIFirewall(
            enable_presidio=self._deps.settings.enable_presidio_ner,
            allowed_emails=allowed,
        )

    def _acquire_db_session(
        self,
        explicit_session: AsyncSession | None,
    ) -> tuple[AsyncSession | None, bool]:
        if explicit_session is not None:
            return explicit_session, False
        sf = self._deps.session_factory
        if sf is None:
            return None, False
        try:
            factory = sf() if callable(sf) and not isinstance(sf, async_sessionmaker) else sf
            if callable(factory):
                return factory(), True
        except Exception:
            return None, False
        return None, False
