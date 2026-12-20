"""Phase 1 initial 16-table Zero-PII schema, CHECK constraints, and pgvector/GIN indexes

Revision ID: 0001_phase1_initial_schema
Revises: None
Create Date: 2026-12-13 18:30:00
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
from pgvector.sqlalchemy import Vector
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001_phase1_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMBEDDING_DIMENSIONS = 768


def upgrade() -> None:
    # Ensure pgvector extension is active (idempotent on local pg16, Neon, and Supabase)
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # 1. sources
    op.create_table(
        "sources",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("url", sa.Text(), nullable=False, unique=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("authority_type", sa.Text(), nullable=False),
        sa.Column("asset_type", sa.Text(), nullable=False),
        sa.Column("entity_slug", sa.Text(), nullable=True),
        sa.Column("content_sha256", sa.Text(), nullable=True),
        sa.Column("last_checked_at", sa.Date(), nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.CheckConstraint(
            "authority_type IN ('AMC', 'GROWW_OFFICIAL', 'AMFI', 'SEBI', 'REGULATORY', 'EXCHANGE', 'CANONICAL_EXPLAINER')",
            name="ck_sources_authority_type",
        ),
        sa.CheckConstraint(
            "asset_type IN ('MUTUAL_FUND', 'STOCK', 'PLATFORM_SUPPORT', 'REGULATORY')",
            name="ck_sources_asset_type",
        ),
    )
    op.create_index("ix_sources_entity_slug", "sources", ["entity_slug"])

    # 2. document_chunks
    op.create_table(
        "document_chunks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "source_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "chunk_index",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("chunk_text", sa.Text(), nullable=False),
        sa.Column("fact_category", sa.Text(), nullable=True),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("embedding", Vector(EMBEDDING_DIMENSIONS), nullable=True),
        sa.Column("search_tsv", postgresql.TSVECTOR(), nullable=True),
    )
    op.create_index(
        "ix_document_chunks_source_fact",
        "document_chunks",
        ["source_id", "fact_category"],
    )
    op.create_index(
        "ix_document_chunks_search_tsv_gin",
        "document_chunks",
        ["search_tsv"],
        postgresql_using="gin",
    )
    op.create_index(
        "ix_document_chunks_embedding_hnsw",
        "document_chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    # 3. live_quote_cache
    op.create_table(
        "live_quote_cache",
        sa.Column("entity_slug", sa.Text(), primary_key=True, nullable=False),
        sa.Column("asset_type", sa.Text(), nullable=False),
        sa.Column("latest_price_or_nav", sa.Numeric(18, 4), nullable=False),
        sa.Column("as_of_timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("source_title", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "asset_type IN ('MUTUAL_FUND', 'STOCK')",
            name="ck_live_quote_cache_asset_type",
        ),
        sa.CheckConstraint(
            "latest_price_or_nav >= 0",
            name="ck_live_quote_cache_non_negative_price",
        ),
    )

    # 4. play_store_reviews (Zero PII: no reviewer_name, email, phone, or unredacted text)
    op.create_table(
        "play_store_reviews",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("external_review_hash", sa.Text(), nullable=False, unique=True),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("review_date", sa.Date(), nullable=False),
        sa.Column("app_version", sa.Text(), nullable=True),
        sa.Column("text_scrubbed", sa.Text(), nullable=False),
        sa.Column(
            "pii_was_redacted",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "ingested_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("rating BETWEEN 1 AND 5", name="ck_play_store_reviews_rating"),
    )
    op.create_index("ix_play_store_reviews_review_date", "play_store_reviews", ["review_date"])

    # 5. weekly_runs
    op.create_table(
        "weekly_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("week_end", sa.Date(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("trigger_type", sa.Text(), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('RUNNING', 'AWAITING_APPROVAL', 'COMPLETED', 'FAILED')",
            name="ck_weekly_runs_status",
        ),
        sa.CheckConstraint(
            "trigger_type IN ('MANUAL', 'SCHEDULED', 'WEBHOOK')",
            name="ck_weekly_runs_trigger_type",
        ),
        sa.CheckConstraint("week_end >= week_start", name="ck_weekly_runs_date_order"),
    )

    # 6. weekly_themes
    op.create_table(
        "weekly_themes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "weekly_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("weekly_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("theme_name", sa.Text(), nullable=False),
        sa.Column("review_count", sa.Integer(), nullable=False),
        sa.Column("pct_of_total", sa.Numeric(5, 2), nullable=True),
        sa.Column("avg_rating", sa.Numeric(3, 2), nullable=True),
        sa.Column("rank_order", sa.Integer(), nullable=False),
        sa.Column(
            "is_top_three",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.CheckConstraint("rank_order BETWEEN 1 AND 5", name="ck_weekly_themes_rank_order"),
        sa.CheckConstraint("review_count >= 0", name="ck_weekly_themes_review_count"),
        sa.UniqueConstraint("weekly_run_id", "rank_order", name="uq_weekly_themes_run_rank"),
    )

    # 7. theme_review_links
    op.create_table(
        "theme_review_links",
        sa.Column(
            "theme_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("weekly_themes.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column(
            "review_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("play_store_reviews.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
    )

    # 8. weekly_pulses
    op.create_table(
        "weekly_pulses",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "weekly_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("weekly_runs.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("pulse_markdown", sa.Text(), nullable=False),
        sa.Column("word_count", sa.Integer(), nullable=False),
        sa.Column("verbatim_quotes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("action_ideas", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "surfaced_faq_spikes",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.CheckConstraint(
            "word_count >= 0 AND word_count <= 250",
            name="ck_weekly_pulses_word_count",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(verbatim_quotes) = 'array' AND jsonb_array_length(verbatim_quotes) = 3",
            name="ck_weekly_pulses_quotes_count",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(action_ideas) = 'array' AND jsonb_array_length(action_ideas) = 3",
            name="ck_weekly_pulses_actions_count",
        ),
    )

    # 9. canonical_explainers
    op.create_table(
        "canonical_explainers",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "weekly_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("weekly_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("topic_key", sa.Text(), nullable=True),
        sa.Column("topic_title", sa.Text(), nullable=False),
        sa.Column("bullets", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "source_link_1_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sources.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "source_link_2_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sources.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'STAGED'"),
        ),
        sa.Column(
            "reuse_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("embedding", Vector(EMBEDDING_DIMENSIONS), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "jsonb_typeof(bullets) = 'array' AND jsonb_array_length(bullets) >= 1 AND jsonb_array_length(bullets) <= 6",
            name="ck_canonical_explainers_bullets_count",
        ),
        sa.CheckConstraint(
            "source_link_1_id <> source_link_2_id",
            name="ck_canonical_explainers_distinct_sources",
        ),
        sa.CheckConstraint(
            "status IN ('STAGED', 'ACTIVE', 'REJECTED', 'ARCHIVED')",
            name="ck_canonical_explainers_status",
        ),
        sa.CheckConstraint("reuse_count >= 0", name="ck_canonical_explainers_reuse_count"),
    )
    op.create_index("ix_canonical_explainers_status", "canonical_explainers", ["status"])
    op.create_index(
        "ix_canonical_explainers_embedding_hnsw",
        "canonical_explainers",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    # 10. investor_questions (Zero PII: no email, phone, name, or unredacted text)
    op.create_table(
        "investor_questions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("sanitized_text", sa.Text(), nullable=False),
        sa.Column(
            "pii_blocked",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("canonical_topic_key", sa.Text(), nullable=True),
        sa.Column("intent", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_investor_questions_created_at", "investor_questions", ["created_at"])

    # 11. question_topic_events
    op.create_table(
        "question_topic_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "question_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("investor_questions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("canonical_topic_key", sa.Text(), nullable=False),
        sa.Column("canonical_topic_label", sa.Text(), nullable=True),
        sa.Column("topic_embedding", Vector(EMBEDDING_DIMENSIONS), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_question_topic_events_key_created",
        "question_topic_events",
        ["canonical_topic_key", "created_at"],
    )

    # 12. reply_drafts
    op.create_table(
        "reply_drafts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "question_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("investor_questions.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("draft_text", sa.Text(), nullable=False),
        sa.Column(
            "sentence_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "citation_source_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sources.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("citation_url", sa.Text(), nullable=True),
        sa.Column("source_last_updated", sa.Date(), nullable=True),
        sa.Column("internal_routing_note", sa.Text(), nullable=True),
        sa.Column("retrieval_mode", sa.Text(), nullable=True),
        sa.Column(
            "reused_explainer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("canonical_explainers.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "tier2_searches_executed",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "reviewer_flags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "attempted_docs",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'PENDING_REVIEW'"),
        ),
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "status IN ('PENDING_REVIEW', 'APPROVED', 'REJECTED')",
            name="ck_reply_drafts_status",
        ),
        sa.CheckConstraint(
            "sentence_count BETWEEN 1 AND 3",
            name="ck_reply_drafts_sentence_count",
        ),
        sa.CheckConstraint("version >= 1", name="ck_reply_drafts_version"),
        sa.CheckConstraint(
            "retrieval_mode IS NULL OR retrieval_mode IN "
            "('CANONICAL_REUSE', 'CORPUS', 'LIVE_FETCH', 'HYBRID', 'REFUSAL', 'FALLBACK', 'PII_BLOCKED')",
            name="ck_reply_drafts_retrieval_mode",
        ),
    )
    op.create_index("ix_reply_drafts_status", "reply_drafts", ["status"])

    # 13. draft_revisions
    op.create_table(
        "draft_revisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "draft_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("reply_drafts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("previous_text", sa.Text(), nullable=False),
        sa.Column("new_text", sa.Text(), nullable=False),
        sa.Column("editor_id", sa.Text(), nullable=False),
        sa.Column(
            "edited_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_draft_revisions_draft_id", "draft_revisions", ["draft_id"])

    # 14. pending_mcp_actions
    op.create_table(
        "pending_mcp_actions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "weekly_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("weekly_runs.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("action_type", sa.Text(), nullable=False),
        sa.Column("target_destination", sa.Text(), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("payload_sha256", sa.Text(), nullable=False),
        sa.Column("approved_payload_sha256", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'STAGED'"),
        ),
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("external_resource_id", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('STAGED', 'EDITED', 'APPROVED', 'REJECTED', 'EXECUTING', 'EXECUTED', 'FAILED')",
            name="ck_pending_mcp_actions_status",
        ),
        sa.CheckConstraint(
            "action_type IN ('APPEND_PULSE_GDOC', 'DRAFT_PULSE_GMAIL', 'APPEND_EXPLAINER_GDOC', 'PUBLISH_CANONICAL_EXPLAINER')",
            name="ck_pending_mcp_actions_action_type",
        ),
        sa.CheckConstraint("version >= 1", name="ck_pending_mcp_actions_version"),
    )
    op.create_index("ix_pending_mcp_actions_status", "pending_mcp_actions", ["status"])

    # 15. approval_audit_log
    op.create_table(
        "approval_audit_log",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "action_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("pending_mcp_actions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("payload_sha256", sa.Text(), nullable=False),
        sa.Column("external_ref", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "event_type IN ('STAGED', 'EDITED', 'APPROVED', 'REJECTED', 'EXECUTING', 'EXECUTED', 'FAILED', 'TAMPER_BLOCKED', 'REPLAY_BLOCKED')",
            name="ck_approval_audit_log_event_type",
        ),
    )
    op.create_index("ix_approval_audit_log_action_id", "approval_audit_log", ["action_id"])

    # 16. scheduled_job_runs
    op.create_table(
        "scheduled_job_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("job_name", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False, unique=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "summary_metrics",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('RUNNING', 'SUCCEEDED', 'FAILED', 'SKIPPED_IDEMPOTENT')",
            name="ck_scheduled_job_runs_status",
        ),
    )
    op.create_index("ix_scheduled_job_runs_job_name", "scheduled_job_runs", ["job_name"])


def downgrade() -> None:
    op.drop_table("scheduled_job_runs")
    op.drop_table("approval_audit_log")
    op.drop_table("pending_mcp_actions")
    op.drop_table("draft_revisions")
    op.drop_table("reply_drafts")
    op.drop_table("question_topic_events")
    op.drop_table("investor_questions")
    op.drop_table("canonical_explainers")
    op.drop_table("weekly_pulses")
    op.drop_table("theme_review_links")
    op.drop_table("weekly_themes")
    op.drop_table("weekly_runs")
    op.drop_table("play_store_reviews")
    op.drop_table("live_quote_cache")
    op.drop_table("document_chunks")
    op.drop_table("sources")
