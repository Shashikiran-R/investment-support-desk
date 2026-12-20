from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

EMBEDDING_DIMENSIONS = 768


class Base(DeclarativeBase):
    """Declarative base for all 16 Zero-PII Investment Support Desk tables."""


# ==============================================================================
# 1. SOURCES
# ==============================================================================
class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (
        CheckConstraint(
            "authority_type IN ('AMC', 'GROWW_OFFICIAL', 'AMFI', 'SEBI', 'REGULATORY', 'EXCHANGE', 'CANONICAL_EXPLAINER')",
            name="ck_sources_authority_type",
        ),
        CheckConstraint(
            "asset_type IN ('MUTUAL_FUND', 'STOCK', 'PLATFORM_SUPPORT', 'REGULATORY')",
            name="ck_sources_asset_type",
        ),
        Index("ix_sources_entity_slug", "entity_slug"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    url: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    authority_type: Mapped[str] = mapped_column(Text, nullable=False)
    asset_type: Mapped[str] = mapped_column(Text, nullable=False)
    entity_slug: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_checked_at: Mapped[date] = mapped_column(Date, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )

    chunks: Mapped[list[DocumentChunk]] = relationship(
        back_populates="source",
        cascade="all, delete-orphan",
    )


# ==============================================================================
# 2. DOCUMENT_CHUNKS
# ==============================================================================
class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        Index(
            "ix_document_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index(
            "ix_document_chunks_search_tsv_gin",
            "search_tsv",
            postgresql_using="gin",
        ),
        Index("ix_document_chunks_source_fact", "source_id", "fact_category"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sources.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_index: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    chunk_text: Mapped[str] = mapped_column(Text, nullable=False)
    fact_category: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS), nullable=True)
    search_tsv: Mapped[Any | None] = mapped_column(TSVECTOR, nullable=True)

    source: Mapped[Source] = relationship(back_populates="chunks")


# ==============================================================================
# 3. LIVE_QUOTE_CACHE
# ==============================================================================
class LiveQuoteCache(Base):
    __tablename__ = "live_quote_cache"
    __table_args__ = (
        CheckConstraint(
            "asset_type IN ('MUTUAL_FUND', 'STOCK')",
            name="ck_live_quote_cache_asset_type",
        ),
        CheckConstraint(
            "latest_price_or_nav >= 0",
            name="ck_live_quote_cache_non_negative_price",
        ),
    )

    entity_slug: Mapped[str] = mapped_column(Text, primary_key=True)
    asset_type: Mapped[str] = mapped_column(Text, nullable=False)
    latest_price_or_nav: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    as_of_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    source_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# ==============================================================================
# 4. PLAY_STORE_REVIEWS (Zero PII: no reviewer_name, email, phone, or raw text)
# ==============================================================================
class PlayStoreReview(Base):
    __tablename__ = "play_store_reviews"
    __table_args__ = (
        CheckConstraint("rating BETWEEN 1 AND 5", name="ck_play_store_reviews_rating"),
        Index("ix_play_store_reviews_review_date", "review_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_review_hash: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    review_date: Mapped[date] = mapped_column(Date, nullable=False)
    app_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    text_scrubbed: Mapped[str] = mapped_column(Text, nullable=False)
    pii_was_redacted: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    theme_links: Mapped[list[ThemeReviewLink]] = relationship(
        back_populates="review",
        cascade="all, delete-orphan",
    )


# ==============================================================================
# 5. WEEKLY_RUNS
# ==============================================================================
class WeeklyRun(Base):
    __tablename__ = "weekly_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('RUNNING', 'AWAITING_APPROVAL', 'COMPLETED', 'FAILED')",
            name="ck_weekly_runs_status",
        ),
        CheckConstraint(
            "trigger_type IN ('MANUAL', 'SCHEDULED', 'WEBHOOK')",
            name="ck_weekly_runs_trigger_type",
        ),
        CheckConstraint("week_end >= week_start", name="ck_weekly_runs_date_order"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    week_start: Mapped[date] = mapped_column(Date, nullable=False)
    week_end: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    trigger_type: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    themes: Mapped[list[WeeklyTheme]] = relationship(
        back_populates="weekly_run",
        cascade="all, delete-orphan",
    )
    pulse: Mapped[WeeklyPulse | None] = relationship(
        back_populates="weekly_run",
        uselist=False,
        cascade="all, delete-orphan",
    )
    explainers: Mapped[list[CanonicalExplainer]] = relationship(back_populates="weekly_run")
    staged_actions: Mapped[list[PendingMCPAction]] = relationship(back_populates="weekly_run")


# ==============================================================================
# 6. WEEKLY_THEMES (Constrained <= 5 themes per run)
# ==============================================================================
class WeeklyTheme(Base):
    __tablename__ = "weekly_themes"
    __table_args__ = (
        CheckConstraint("rank_order BETWEEN 1 AND 5", name="ck_weekly_themes_rank_order"),
        CheckConstraint("review_count >= 0", name="ck_weekly_themes_review_count"),
        UniqueConstraint("weekly_run_id", "rank_order", name="uq_weekly_themes_run_rank"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    weekly_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("weekly_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    theme_name: Mapped[str] = mapped_column(Text, nullable=False)
    review_count: Mapped[int] = mapped_column(Integer, nullable=False)
    pct_of_total: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    avg_rating: Mapped[Decimal | None] = mapped_column(Numeric(3, 2), nullable=True)
    rank_order: Mapped[int] = mapped_column(Integer, nullable=False)
    is_top_three: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False)

    weekly_run: Mapped[WeeklyRun] = relationship(back_populates="themes")
    review_links: Mapped[list[ThemeReviewLink]] = relationship(
        back_populates="theme",
        cascade="all, delete-orphan",
    )


# ==============================================================================
# 7. THEME_REVIEW_LINKS (100% theme -> scrubbed review traceability)
# ==============================================================================
class ThemeReviewLink(Base):
    __tablename__ = "theme_review_links"

    theme_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("weekly_themes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    review_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("play_store_reviews.id", ondelete="CASCADE"),
        primary_key=True,
    )

    theme: Mapped[WeeklyTheme] = relationship(back_populates="review_links")
    review: Mapped[PlayStoreReview] = relationship(back_populates="theme_links")


# ==============================================================================
# 8. WEEKLY_PULSES (Hard <= 250 word cap + exact 3 quotes & 3 action ideas)
# ==============================================================================
class WeeklyPulse(Base):
    __tablename__ = "weekly_pulses"
    __table_args__ = (
        CheckConstraint("word_count >= 0 AND word_count <= 250", name="ck_weekly_pulses_word_count"),
        CheckConstraint(
            "jsonb_typeof(verbatim_quotes) = 'array' AND jsonb_array_length(verbatim_quotes) = 3",
            name="ck_weekly_pulses_quotes_count",
        ),
        CheckConstraint(
            "jsonb_typeof(action_ideas) = 'array' AND jsonb_array_length(action_ideas) = 3",
            name="ck_weekly_pulses_actions_count",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    weekly_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("weekly_runs.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    pulse_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    word_count: Mapped[int] = mapped_column(Integer, nullable=False)
    verbatim_quotes: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    action_ideas: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    surfaced_faq_spikes: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )

    weekly_run: Mapped[WeeklyRun] = relationship(back_populates="pulse")


# ==============================================================================
# 9. CANONICAL_EXPLAINERS (Tier-1 RAG Priority: <= 6 bullets, 2 distinct links)
# ==============================================================================
class CanonicalExplainer(Base):
    __tablename__ = "canonical_explainers"
    __table_args__ = (
        CheckConstraint(
            "jsonb_typeof(bullets) = 'array' AND jsonb_array_length(bullets) >= 1 AND jsonb_array_length(bullets) <= 6",
            name="ck_canonical_explainers_bullets_count",
        ),
        CheckConstraint(
            "source_link_1_id <> source_link_2_id",
            name="ck_canonical_explainers_distinct_sources",
        ),
        CheckConstraint(
            "status IN ('STAGED', 'ACTIVE', 'REJECTED', 'ARCHIVED')",
            name="ck_canonical_explainers_status",
        ),
        CheckConstraint("reuse_count >= 0", name="ck_canonical_explainers_reuse_count"),
        Index(
            "ix_canonical_explainers_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_canonical_explainers_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    weekly_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("weekly_runs.id", ondelete="SET NULL"),
        nullable=True,
    )
    topic_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    topic_title: Mapped[str] = mapped_column(Text, nullable=False)
    bullets: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    source_link_1_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sources.id", ondelete="RESTRICT"),
        nullable=False,
    )
    source_link_2_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sources.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="STAGED",
        server_default=text("'STAGED'"),
    )
    reuse_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    weekly_run: Mapped[WeeklyRun | None] = relationship(back_populates="explainers")
    source_link_1: Mapped[Source] = relationship(foreign_keys=[source_link_1_id])
    source_link_2: Mapped[Source] = relationship(foreign_keys=[source_link_2_id])


# ==============================================================================
# 10. INVESTOR_QUESTIONS (Zero PII: sanitized_text or [PII_BLOCKED_STUB] only)
# ==============================================================================
class InvestorQuestion(Base):
    __tablename__ = "investor_questions"
    __table_args__ = (Index("ix_investor_questions_created_at", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sanitized_text: Mapped[str] = mapped_column(Text, nullable=False)
    pii_blocked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    canonical_topic_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    intent: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    draft: Mapped[ReplyDraft | None] = relationship(
        back_populates="question",
        uselist=False,
        cascade="all, delete-orphan",
    )
    topic_events: Mapped[list[QuestionTopicEvent]] = relationship(
        back_populates="question",
        cascade="all, delete-orphan",
    )


# ==============================================================================
# 11. QUESTION_TOPIC_EVENTS (Drives >= 5x / rolling 7-day escalation signal)
# ==============================================================================
class QuestionTopicEvent(Base):
    __tablename__ = "question_topic_events"
    __table_args__ = (
        Index("ix_question_topic_events_key_created", "canonical_topic_key", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    question_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("investor_questions.id", ondelete="CASCADE"),
        nullable=False,
    )
    canonical_topic_key: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_topic_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    topic_embedding: Mapped[list[float] | None] = mapped_column(
        Vector(EMBEDDING_DIMENSIONS),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    question: Mapped[InvestorQuestion] = relationship(back_populates="topic_events")


# ==============================================================================
# 12. REPLY_DRAFTS (<= 3 sentences, 1 citation, isolated single-row edits)
# ==============================================================================
class ReplyDraft(Base):
    __tablename__ = "reply_drafts"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING_REVIEW', 'APPROVED', 'REJECTED')",
            name="ck_reply_drafts_status",
        ),
        CheckConstraint(
            "sentence_count BETWEEN 1 AND 3",
            name="ck_reply_drafts_sentence_count",
        ),
        CheckConstraint("version >= 1", name="ck_reply_drafts_version"),
        CheckConstraint(
            "retrieval_mode IS NULL OR retrieval_mode IN "
            "('CANONICAL_REUSE', 'CORPUS', 'LIVE_FETCH', 'HYBRID', 'REFUSAL', 'FALLBACK', 'PII_BLOCKED')",
            name="ck_reply_drafts_retrieval_mode",
        ),
        Index("ix_reply_drafts_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    question_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("investor_questions.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    draft_text: Mapped[str] = mapped_column(Text, nullable=False)
    sentence_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    citation_source_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sources.id", ondelete="SET NULL"),
        nullable=True,
    )
    citation_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_last_updated: Mapped[date | None] = mapped_column(Date, nullable=True)
    internal_routing_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    retrieval_mode: Mapped[str | None] = mapped_column(Text, nullable=True)
    reused_explainer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("canonical_explainers.id", ondelete="SET NULL"),
        nullable=True,
    )
    tier2_searches_executed: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    reviewer_flags: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    attempted_docs: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="PENDING_REVIEW",
        server_default=text("'PENDING_REVIEW'"),
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    question: Mapped[InvestorQuestion] = relationship(back_populates="draft")
    citation_source: Mapped[Source | None] = relationship(foreign_keys=[citation_source_id])
    reused_explainer: Mapped[CanonicalExplainer | None] = relationship(
        foreign_keys=[reused_explainer_id]
    )
    revisions: Mapped[list[DraftRevision]] = relationship(
        back_populates="draft",
        cascade="all, delete-orphan",
    )


# ==============================================================================
# 13. DRAFT_REVISIONS (Immutable isolated edit audit log)
# ==============================================================================
class DraftRevision(Base):
    __tablename__ = "draft_revisions"
    __table_args__ = (Index("ix_draft_revisions_draft_id", "draft_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    draft_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("reply_drafts.id", ondelete="CASCADE"),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_text: Mapped[str] = mapped_column(Text, nullable=False)
    new_text: Mapped[str] = mapped_column(Text, nullable=False)
    editor_id: Mapped[str] = mapped_column(Text, nullable=False)
    edited_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    draft: Mapped[ReplyDraft] = relationship(back_populates="revisions")


# ==============================================================================
# 14. PENDING_MCP_ACTIONS (Atomic single-action SHA-256 HITL approval gate)
# ==============================================================================
class PendingMCPAction(Base):
    __tablename__ = "pending_mcp_actions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('STAGED', 'EDITED', 'APPROVED', 'REJECTED', 'EXECUTING', 'EXECUTED', 'FAILED')",
            name="ck_pending_mcp_actions_status",
        ),
        CheckConstraint(
            "action_type IN ('APPEND_PULSE_GDOC', 'DRAFT_PULSE_GMAIL', 'APPEND_EXPLAINER_GDOC', 'PUBLISH_CANONICAL_EXPLAINER')",
            name="ck_pending_mcp_actions_action_type",
        ),
        CheckConstraint("version >= 1", name="ck_pending_mcp_actions_version"),
        Index("ix_pending_mcp_actions_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    weekly_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("weekly_runs.id", ondelete="CASCADE"),
        nullable=True,
    )
    action_type: Mapped[str] = mapped_column(Text, nullable=False)
    target_destination: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    approved_payload_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="STAGED",
        server_default=text("'STAGED'"),
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    external_resource_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    weekly_run: Mapped[WeeklyRun | None] = relationship(back_populates="staged_actions")
    audit_logs: Mapped[list[ApprovalAuditLog]] = relationship(
        back_populates="action",
        cascade="all, delete-orphan",
    )


# ==============================================================================
# 15. APPROVAL_AUDIT_LOG
# ==============================================================================
class ApprovalAuditLog(Base):
    __tablename__ = "approval_audit_log"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('STAGED', 'EDITED', 'APPROVED', 'REJECTED', 'EXECUTING', 'EXECUTED', 'FAILED', 'TAMPER_BLOCKED', 'REPLAY_BLOCKED')",
            name="ck_approval_audit_log_event_type",
        ),
        Index("ix_approval_audit_log_action_id", "action_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    action_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("pending_mcp_actions.id", ondelete="CASCADE"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str] = mapped_column(Text, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    external_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    action: Mapped[PendingMCPAction] = relationship(back_populates="audit_logs")


# ==============================================================================
# 16. SCHEDULED_JOB_RUNS (Idempotency & observability across all 5 cron jobs)
# ==============================================================================
class ScheduledJobRun(Base):
    __tablename__ = "scheduled_job_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('RUNNING', 'SUCCEEDED', 'FAILED', 'SKIPPED_IDEMPOTENT')",
            name="ck_scheduled_job_runs_status",
        ),
        Index("ix_scheduled_job_runs_job_name", "job_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_name: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    summary_metrics: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


ALL_PHASE1_TABLES: tuple[str, ...] = (
    "sources",
    "document_chunks",
    "live_quote_cache",
    "play_store_reviews",
    "weekly_runs",
    "weekly_themes",
    "theme_review_links",
    "weekly_pulses",
    "canonical_explainers",
    "investor_questions",
    "question_topic_events",
    "reply_drafts",
    "draft_revisions",
    "pending_mcp_actions",
    "approval_audit_log",
    "scheduled_job_runs",
)
