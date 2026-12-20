from __future__ import annotations

from datetime import date
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import ALL_PHASE1_TABLES, InvestorQuestion
from app.db.session import normalize_sync_db_url
from app.security.log_sanitizer import PIILeakageException, register_sqlalchemy_pii_guard


def _try_connect_sync_postgres():
    settings = get_settings()
    sync_url = normalize_sync_db_url(settings.database_sync_url or settings.database_url)
    engine = create_engine(sync_url, connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return engine
    except Exception as exc:
        engine.dispose()
        pytest.skip(f"PostgreSQL live connection unavailable in current environment ({exc.__class__.__name__})")


def test_postgres_migrated_schema_and_check_constraints() -> None:
    """
    Live PostgreSQL + pgvector verification of Phase 1 Exit Criteria:
      - All 16 tables + vector extension + HNSW & GIN indexes exist after `alembic upgrade head`.
      - Database CHECK constraints deterministically reject:
          * 251-word WeeklyPulse (> 250 cap)
          * 7-bullet CanonicalExplainer (> 6 cap)
          * Duplicate source links on CanonicalExplainer (source_link_1_id == source_link_2_id)
          * Rank 6 WeeklyTheme (outside 1..5)
          * 4-sentence ReplyDraft (outside 1..3)
      - SQLAlchemy `before_flush` guard blocks raw PII before persistence.
    """
    engine = _try_connect_sync_postgres()
    register_sqlalchemy_pii_guard(Session)

    try:
        with engine.connect() as conn:
            # Verify vector extension
            has_vector = conn.execute(
                text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")
            ).scalar_one()
            assert has_vector is True

            # Verify all 16 tables exist in public schema
            existing_tables = {
                row[0]
                for row in conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                ).fetchall()
            }
            assert set(ALL_PHASE1_TABLES).issubset(existing_tables)

            # Verify pgvector HNSW and FTS GIN indexes exist
            existing_indexes = {
                row[0]
                for row in conn.execute(
                    text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
                ).fetchall()
            }
            assert "ix_document_chunks_embedding_hnsw" in existing_indexes
            assert "ix_canonical_explainers_embedding_hnsw" in existing_indexes
            assert "ix_document_chunks_search_tsv_gin" in existing_indexes

            # Close autobegun read transaction before opening isolated test transaction
            conn.rollback()

            # Run constraint rejection checks inside an outer transaction that always rolls back
            trans = conn.begin()
            try:
                run_id = uuid.uuid4()
                src_1 = uuid.uuid4()
                src_2 = uuid.uuid4()
                q_id = uuid.uuid4()

                conn.execute(
                    text(
                        """
                        INSERT INTO weekly_runs (id, week_start, week_end, status, trigger_type)
                        VALUES (:id, :ws, :we, 'RUNNING', 'MANUAL')
                        """
                    ),
                    {"id": run_id, "ws": date(2026, 12, 7), "we": date(2026, 12, 13)},
                )
                for sid, slug in ((src_1, "test-src-1"), (src_2, "test-src-2")):
                    conn.execute(
                        text(
                            """
                            INSERT INTO sources (id, url, title, authority_type, asset_type, entity_slug, last_checked_at)
                            VALUES (:id, :url, :title, 'AMC', 'MUTUAL_FUND', :slug, :dt)
                            """
                        ),
                        {
                            "id": sid,
                            "url": f"https://www.hdfcfund.com/test-phase1-{sid}",
                            "title": f"Test Source {slug}",
                            "slug": slug,
                            "dt": date(2026, 12, 13),
                        },
                    )
                conn.execute(
                    text(
                        """
                        INSERT INTO investor_questions (id, sanitized_text, pii_blocked)
                        VALUES (:id, 'What is the exit load of HDFC Large Cap Fund?', false)
                        """
                    ),
                    {"id": q_id},
                )

                # 1. 251-word pulse MUST violate ck_weekly_pulses_word_count
                sp = conn.begin_nested()
                with pytest.raises(IntegrityError):
                    conn.execute(
                        text(
                            """
                            INSERT INTO weekly_pulses
                                (id, weekly_run_id, pulse_markdown, word_count, verbatim_quotes, action_ideas)
                            VALUES
                                (:id, :run_id, 'overlong pulse', 251, '["q1","q2","q3"]'::jsonb, '["a1","a2","a3"]'::jsonb)
                            """
                        ),
                        {"id": uuid.uuid4(), "run_id": run_id},
                    )
                sp.rollback()

                # 2. 7-bullet explainer MUST violate ck_canonical_explainers_bullets_count
                sp = conn.begin_nested()
                with pytest.raises(IntegrityError):
                    conn.execute(
                        text(
                            """
                            INSERT INTO canonical_explainers
                                (id, weekly_run_id, topic_title, bullets, source_link_1_id, source_link_2_id, status)
                            VALUES
                                (:id, :run_id, '7 Bullets Invalid',
                                 '["b1","b2","b3","b4","b5","b6","b7"]'::jsonb,
                                 :s1, :s2, 'STAGED')
                            """
                        ),
                        {"id": uuid.uuid4(), "run_id": run_id, "s1": src_1, "s2": src_2},
                    )
                sp.rollback()

                # 3. Duplicate source links MUST violate ck_canonical_explainers_distinct_sources
                sp = conn.begin_nested()
                with pytest.raises(IntegrityError):
                    conn.execute(
                        text(
                            """
                            INSERT INTO canonical_explainers
                                (id, weekly_run_id, topic_title, bullets, source_link_1_id, source_link_2_id, status)
                            VALUES
                                (:id, :run_id, 'Duplicate Links Invalid',
                                 '["b1","b2"]'::jsonb,
                                 :s1, :s1, 'STAGED')
                            """
                        ),
                        {"id": uuid.uuid4(), "run_id": run_id, "s1": src_1},
                    )
                sp.rollback()

                # 4. Rank 6 theme MUST violate ck_weekly_themes_rank_order
                sp = conn.begin_nested()
                with pytest.raises(IntegrityError):
                    conn.execute(
                        text(
                            """
                            INSERT INTO weekly_themes
                                (id, weekly_run_id, theme_name, review_count, rank_order, is_top_three, summary)
                            VALUES
                                (:id, :run_id, 'Overflow Theme 6', 5, 6, false, 'Exceeds max 5 themes')
                            """
                        ),
                        {"id": uuid.uuid4(), "run_id": run_id},
                    )
                sp.rollback()

                # 5. 4-sentence reply draft MUST violate ck_reply_drafts_sentence_count
                sp = conn.begin_nested()
                with pytest.raises(IntegrityError):
                    conn.execute(
                        text(
                            """
                            INSERT INTO reply_drafts
                                (id, question_id, draft_text, sentence_count, status, version)
                            VALUES
                                (:id, :qid, 'S1. S2. S3. S4.', 4, 'PENDING_REVIEW', 1)
                            """
                        ),
                        {"id": uuid.uuid4(), "qid": q_id},
                    )
                sp.rollback()

                # 6. SQLAlchemy ORM before_flush Zero-PII hook blocks raw PAN persistence
                with Session(bind=conn, join_transaction_mode="create_savepoint") as orm_session:
                    orm_session.add(
                        InvestorQuestion(
                            sanitized_text="Leaked PAN ABCDE1234F should never flush",
                            pii_blocked=False,
                        )
                    )
                    with pytest.raises(PIILeakageException):
                        orm_session.flush()
                    orm_session.rollback()

                # Confirm zero rows in investor_questions contain the synthetic PAN
                pan_matches = conn.execute(
                    text("SELECT COUNT(*) FROM investor_questions WHERE sanitized_text LIKE '%ABCDE1234F%'")
                ).scalar_one()
                assert pan_matches == 0
            finally:
                trans.rollback()
    finally:
        engine.dispose()
