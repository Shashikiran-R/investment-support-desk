from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
import logging
from typing import Any
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.config import load_corpus_manifest
from app.db.models import (
    CanonicalExplainer,
    DraftRevision,
    InvestorQuestion,
    QuestionTopicEvent,
    ReplyDraft,
    Source,
)
from app.loops.base import TopicSpikeEvent
from app.loops.registry import LoopRegistry
from app.rag.embeddings import compute_deterministic_embedding, cosine_similarity
from app.rag.retriever import (
    CanonicalExplainerHit,
    CitationMetadata,
    _extract_meaningful_query_terms,
)
from app.rag.validators import (
    CitationValidationError,
    OutputValidationError,
    SentenceBudgetError,
    get_supported_data_categories,
    validate_and_format_reply,
)
from app.security.log_sanitizer import assert_orm_instance_clean

logger = logging.getLogger("isd.loops.response.service")


class DraftNotFoundError(LookupError):
    """Raised when a target `draft_id` does not exist."""


class DraftVersionConflictError(RuntimeError):
    """Raised when `expected_version` does not match current `ReplyDraft.version`."""

    def __init__(self, *, draft_id: uuid.UUID, expected_version: int, actual_version: int) -> None:
        super().__init__(
            f"Optimistic concurrency conflict on draft '{draft_id}': "
            f"expected_version={expected_version}, current_version={actual_version}."
        )
        self.draft_id = draft_id
        self.expected_version = expected_version
        self.actual_version = actual_version


@dataclass(slots=True)
class _MemQuestion:
    id: uuid.UUID
    sanitized_text: str
    pii_blocked: bool
    canonical_topic_key: str | None
    canonical_topic_label: str | None
    intent: str | None
    created_at: datetime


@dataclass(slots=True)
class _MemTopicEvent:
    id: uuid.UUID
    question_id: uuid.UUID
    canonical_topic_key: str
    canonical_topic_label: str | None
    topic_embedding: list[float]
    created_at: datetime


@dataclass(slots=True)
class _MemDraft:
    id: uuid.UUID
    question_id: uuid.UUID
    draft_text: str
    sentence_count: int
    citation_source_id: uuid.UUID | None
    citation_url: str
    citation_title: str
    source_last_updated: date
    internal_routing_note: str | None
    retrieval_mode: str
    reused_explainer_id: uuid.UUID | None
    tier2_searches_executed: int
    reviewer_flags: list[str]
    attempted_docs: list[str]
    status: str = "PENDING_REVIEW"
    version: int = 1
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(slots=True)
class _MemRevision:
    id: uuid.UUID
    draft_id: uuid.UUID
    version: int
    previous_text: str
    new_text: str
    editor_id: str
    edited_at: datetime


class InMemoryResponseStore:
    """
    ACID-equivalent single-row isolated store used automatically when PostgreSQL is offline
    (e.g., network-isolated CI sandboxes) or explicitly injected in unit tests.
    """

    def __init__(self) -> None:
        self.questions: dict[uuid.UUID, _MemQuestion] = {}
        self.topic_events: list[_MemTopicEvent] = []
        self.drafts: dict[uuid.UUID, _MemDraft] = {}
        self.revisions: list[_MemRevision] = []
        self.active_explainers: dict[uuid.UUID, CanonicalExplainerHit] = {}

    def register_active_explainer(self, hit: CanonicalExplainerHit) -> None:
        self.active_explainers[hit.explainer_id] = hit

    async def search_active_explainers(
        self,
        *,
        query: str,
        top_k: int = 3,
        entity_slug: str | None = None,
    ) -> list[CanonicalExplainerHit]:
        if not self.active_explainers:
            return []
        q_vec = compute_deterministic_embedding(query)
        q_terms = _extract_meaningful_query_terms(query)
        scored: list[CanonicalExplainerHit] = []
        for exp in self.active_explainers.values():
            blob = f"{exp.topic_key or ''} {exp.topic_title} {' '.join(exp.bullets)}"
            exp_vec = compute_deterministic_embedding(blob)
            title_vec = compute_deterministic_embedding(f"{exp.topic_key or ''} {exp.topic_title}")
            bullet_cos = max(
                (cosine_similarity(q_vec, compute_deterministic_embedding(b)) for b in exp.bullets),
                default=0.0,
            )
            raw_cos = max(
                cosine_similarity(q_vec, exp_vec),
                cosine_similarity(q_vec, title_vec),
                bullet_cos,
            )
            e_terms = _extract_meaningful_query_terms(blob)
            overlap = len(q_terms & e_terms) / max(1, len(q_terms))
            sem = max(raw_cos, 0.65 * raw_cos + 0.35 * overlap)
            if entity_slug and exp.topic_key and exp.topic_key.startswith(f"{entity_slug}::"):
                sem = min(1.0, sem + 0.12)
            elif overlap >= 0.70 and raw_cos >= 0.40:
                sem = max(sem, 0.85 + (0.10 * overlap))
            scored.append(
                CanonicalExplainerHit(
                    explainer_id=exp.explainer_id,
                    topic_key=exp.topic_key,
                    topic_title=exp.topic_title,
                    bullets=list(exp.bullets),
                    semantic_score=round(float(sem), 4),
                    lexical_score=round(float(overlap), 4),
                    combined_score=round(float(sem), 4),
                    primary_source=exp.primary_source,
                    secondary_source=exp.secondary_source,
                    reuse_count=exp.reuse_count,
                )
            )
        scored.sort(key=lambda h: h.combined_score, reverse=True)
        return scored[:top_k]

    async def increment_explainer_reuse(self, explainer_id: uuid.UUID) -> None:
        if explainer_id in self.active_explainers:
            self.active_explainers[explainer_id].reuse_count += 1

    async def record_topic_event(
        self,
        *,
        question_id: uuid.UUID,
        canonical_topic_key: str,
        canonical_topic_label: str | None,
        topic_embedding: list[float],
        created_at: datetime,
    ) -> tuple[int, list[uuid.UUID]]:
        self.topic_events.append(
            _MemTopicEvent(
                id=uuid.uuid4(),
                question_id=question_id,
                canonical_topic_key=canonical_topic_key,
                canonical_topic_label=canonical_topic_label,
                topic_embedding=topic_embedding,
                created_at=created_at,
            )
        )
        cutoff = created_at - timedelta(days=7)
        matching_qids: list[uuid.UUID] = []
        for ev in reversed(self.topic_events):
            if ev.canonical_topic_key == canonical_topic_key and ev.created_at >= cutoff:
                if ev.question_id not in matching_qids:
                    matching_qids.append(ev.question_id)
        return len(matching_qids), matching_qids

    def rolling_7d_counts(self, now_utc: datetime | None = None) -> dict[str, int]:
        cutoff = (now_utc or datetime.now(UTC)) - timedelta(days=7)
        by_topic: dict[str, set[uuid.UUID]] = {}
        for ev in self.topic_events:
            if ev.created_at >= cutoff:
                by_topic.setdefault(ev.canonical_topic_key, set()).add(ev.question_id)
        return {k: len(v) for k, v in by_topic.items()}


class ResponseLoopService:
    """
    Application service coordinating Zero-PII ingress, `ResponseLoop` graph execution,
    and strictly isolated single-row Queue/Draft persistence in PostgreSQL (with automatic
    offline fallback to `InMemoryResponseStore` when PostgreSQL is unreachable).
    """

    def __init__(
        self,
        registry: LoopRegistry,
        *,
        memory_store: InMemoryResponseStore | None = None,
    ) -> None:
        self._registry = registry
        self._deps = registry.services
        self._memory_store = memory_store or InMemoryResponseStore()
        self._corpus_title_by_url: dict[str, str] = self._build_url_title_map()

    @property
    def memory_store(self) -> InMemoryResponseStore:
        return self._memory_store

    @staticmethod
    def _build_url_title_map() -> dict[str, str]:
        manifest = load_corpus_manifest()
        mapping: dict[str, str] = {}
        for section in ("mutual_funds", "stocks", "regulatory_docs", "platform_support_docs"):
            for item in manifest.get(section, []):
                for key in ("url", "secondary_url", "exchange_url"):
                    u = item.get(key)
                    if u:
                        mapping[str(u).strip()] = str(item.get("title", "Official Source"))
        for feed in manifest.get("live_feeds", {}).values():
            for key in ("url", "fallback_url"):
                u = feed.get(key)
                if u:
                    mapping[str(u).strip()] = str(feed.get("title", "Official Live Market Feed"))
        return mapping

    # --------------------------------------------------------------------------
    # End-to-End Question Execution (Chat & Queue Ingestion)
    # --------------------------------------------------------------------------
    async def process_investor_question(
        self,
        raw_question: str,
        *,
        persist_to_queue: bool = True,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        """
        1. Runs Layer 1/2 Zero-PII Firewall (`REJECT_AND_STUB`), discarding raw PII immediately.
        2. Executes the `response_loop` StateGraph wrapped in Layer 4 `_ZeroPIIGuardedGraph`.
        3. Optionally persists `InvestorQuestion` -> `QuestionTopicEvent` -> `ReplyDraft` in FK order.
        """
        question_id = uuid.uuid4()
        now_utc = datetime.now(UTC)

        # Step 1: Zero-PII Firewall at ingress BEFORE building graph state
        pii_scan = self._deps.pii_firewall.reject_or_pass(raw_question)

        # Defer DB topic logging inside graph so we can insert `investor_questions` FIRST (FK safety!)
        compiled_graph = self._registry.build_graph("response_loop")
        graph_state = await compiled_graph.ainvoke(
            {
                "question_id": str(question_id),
                "sanitized_text": pii_scan.sanitized_text,
                "pii_blocked": pii_scan.blocked,
                "pii_categories": [c.value for c in pii_scan.detected_categories],
                "log_topic_event": False,
            },
            config={
                "configurable": {
                    "session": session,
                    "explainer_store": self._memory_store if self._memory_store.active_explainers else None,
                }
            },
        )

        draft_id: uuid.UUID | None = None
        topic_count_7d = int(graph_state.get("topic_question_count_7d") or 0)

        if persist_to_queue:
            draft_id, topic_count_7d = await self._persist_question_and_draft(
                question_id=question_id,
                now_utc=now_utc,
                pii_blocked=pii_scan.blocked,
                sanitized_text=pii_scan.sanitized_text,
                graph_state=graph_state,
                session=session,
            )

        decision = graph_state.get("orchestrator_decision", {})
        verdict = graph_state.get("review_verdict", {})
        supported_cats = graph_state.get("supported_categories") or []
        if not supported_cats and graph_state.get("retrieval_mode") == "FALLBACK":
            supported_cats = get_supported_data_categories()

        threshold = int(self._deps.settings.faq_spike_weekly_threshold)
        return {
            "question_id": str(question_id),
            "draft_id": str(draft_id) if draft_id is not None else None,
            "sanitized_question": pii_scan.sanitized_text,
            "pii_blocked": pii_scan.blocked,
            "detected_pii_categories": [c.value for c in pii_scan.detected_categories],
            "answer": graph_state["draft_text"],
            "formatted_reply": graph_state["formatted_reply"],
            "sentences": graph_state["sentences"],
            "sentence_count": graph_state["sentence_count"],
            "citation": {
                "source_id": graph_state.get("citation_source_id"),
                "title": graph_state["citation_title"],
                "url": graph_state["citation_url"],
                "last_updated": graph_state["last_updated_date"],
                "last_updated_footer": graph_state["last_updated_footer"],
            },
            "fact_card": graph_state.get("fact_card"),
            "attempted_docs": graph_state.get("attempted_docs", []),
            "supported_categories": supported_cats,
            "retrieval_provenance": {
                "retrieval_mode": graph_state["retrieval_mode"],
                "coverage_status": graph_state["coverage_status"],
                "intent": "PII_BLOCKED" if pii_scan.blocked else decision.get("intent"),
                "classification_stage": decision.get("classification_stage"),
                "retrieval_strategy": decision.get("retrieval_strategy"),
                "canonical_topic_key": decision.get("canonical_topic_key"),
                "canonical_topic_label": decision.get("canonical_topic_label"),
                "topic_question_count_7d": topic_count_7d,
                "is_faq_spike": topic_count_7d >= threshold,
                "is_emerging_spike": max(3, threshold - 2) <= topic_count_7d < threshold,
                "reused_explainer_id": graph_state.get("reused_explainer_id"),
                "reused_explainer_title": graph_state.get("reused_explainer_title"),
                "tier2_searches_executed": graph_state.get("tier2_searches_executed", 0),
                "live_calls_executed": graph_state.get("live_calls_executed", 0),
                "retrieval_iterations": graph_state.get("retrieval_iterations", 0),
                "routing_queue": graph_state.get("routing_queue"),
                "internal_routing_note": graph_state.get("internal_routing_note"),
                "reviewer_verdict": verdict.get("verdict"),
                "reviewer_passed": verdict.get("verdict") == "APPROVED_FOR_QUEUE",
                "reviewer_flags": graph_state.get("reviewer_flags", []),
                "tool_calls": graph_state.get("tool_calls", []),
                "telemetry": graph_state.get("telemetry", {}),
            },
            "status": "PENDING_REVIEW" if draft_id is not None else "EPHEMERAL",
            "version": 1 if draft_id is not None else None,
            "created_at": now_utc.isoformat(),
        }

    # --------------------------------------------------------------------------
    # Persistence (PostgreSQL Primary + Automatic Offline Memory Fallback)
    # --------------------------------------------------------------------------
    async def _persist_question_and_draft(
        self,
        *,
        question_id: uuid.UUID,
        now_utc: datetime,
        pii_blocked: bool,
        sanitized_text: str,
        graph_state: dict[str, Any],
        session: AsyncSession | None,
    ) -> tuple[uuid.UUID, int]:
        draft_id = uuid.uuid4()
        decision = graph_state.get("orchestrator_decision", {})
        topic_key = str(decision.get("canonical_topic_key") or "general::general_facts")
        topic_label = str(decision.get("canonical_topic_label") or topic_key)
        intent_val = "PII_BLOCKED" if pii_blocked else str(decision.get("intent") or "FUND_FACT")
        last_updated_dt = date.fromisoformat(str(graph_state["last_updated_date"]))

        reused_exp_uuid: uuid.UUID | None = None
        if graph_state.get("reused_explainer_id"):
            try:
                reused_exp_uuid = uuid.UUID(str(graph_state["reused_explainer_id"]))
            except ValueError:
                reused_exp_uuid = None

        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None:
            try:
                # 1. Insert InvestorQuestion FIRST (satisfies FK on question_topic_events & reply_drafts)
                q_row = InvestorQuestion(
                    id=question_id,
                    sanitized_text=sanitized_text,
                    pii_blocked=pii_blocked,
                    canonical_topic_key=topic_key,
                    intent=intent_val,
                    created_at=now_utc,
                )
                assert_orm_instance_clean(q_row, firewall=self._deps.pii_firewall)
                active_session.add(q_row)
                await active_session.flush()

                # 2. Insert QuestionTopicEvent (only for non-PII questions) & compute rolling 7-day count
                topic_count_7d = 0
                sample_ids: list[uuid.UUID] = []
                if not pii_blocked:
                    topic_vec = compute_deterministic_embedding(f"{topic_key} {topic_label}")
                    ev_row = QuestionTopicEvent(
                        id=uuid.uuid4(),
                        question_id=question_id,
                        canonical_topic_key=topic_key,
                        canonical_topic_label=topic_label,
                        topic_embedding=topic_vec,
                        created_at=now_utc,
                    )
                    assert_orm_instance_clean(ev_row, firewall=self._deps.pii_firewall)
                    active_session.add(ev_row)
                    await active_session.flush()

                    cutoff = now_utc - timedelta(days=7)
                    topic_count_7d = int(
                        (
                            await active_session.execute(
                                select(func.count(func.distinct(QuestionTopicEvent.question_id))).where(
                                    QuestionTopicEvent.canonical_topic_key == topic_key,
                                    QuestionTopicEvent.created_at >= cutoff,
                                )
                            )
                        ).scalar_one()
                        or 1
                    )
                    raw_qids = (
                        await active_session.execute(
                            select(QuestionTopicEvent.question_id)
                            .where(
                                QuestionTopicEvent.canonical_topic_key == topic_key,
                                QuestionTopicEvent.created_at >= cutoff,
                            )
                            .order_by(QuestionTopicEvent.created_at.desc())
                            .limit(10)
                        )
                    ).scalars().all()
                    for rqid in raw_qids:
                        if rqid not in sample_ids:
                            sample_ids.append(rqid)

                # 3. Resolve existing `sources.id` by `citation_url` so FK never fails on unseeded/live URLs
                cit_url = str(graph_state["citation_url"])
                src_row = (
                    await active_session.execute(select(Source).where(Source.url == cit_url))
                ).scalar_one_or_none()

                # Verify reused_explainer_id exists in DB before setting FK
                verified_exp_id: uuid.UUID | None = None
                if reused_exp_uuid is not None:
                    exp_exists = (
                        await active_session.execute(
                            select(CanonicalExplainer.id).where(CanonicalExplainer.id == reused_exp_uuid)
                        )
                    ).scalar_one_or_none()
                    verified_exp_id = exp_exists

                d_row = ReplyDraft(
                    id=draft_id,
                    question_id=question_id,
                    draft_text=str(graph_state["draft_text"]),
                    sentence_count=int(graph_state["sentence_count"]),
                    citation_source_id=src_row.id if src_row is not None else None,
                    citation_url=cit_url,
                    source_last_updated=src_row.last_checked_at if src_row is not None else last_updated_dt,
                    internal_routing_note=str(graph_state.get("internal_routing_note") or ""),
                    retrieval_mode=str(graph_state["retrieval_mode"]),
                    reused_explainer_id=verified_exp_id,
                    tier2_searches_executed=int(graph_state.get("tier2_searches_executed") or 0),
                    reviewer_flags=list(graph_state.get("reviewer_flags") or []),
                    attempted_docs=list(graph_state.get("attempted_docs") or []),
                    status="PENDING_REVIEW",
                    version=1,
                    updated_at=now_utc,
                )
                assert_orm_instance_clean(d_row, firewall=self._deps.pii_firewall)
                active_session.add(d_row)

                if owns_session:
                    await active_session.commit()
                else:
                    await active_session.flush()

                await self._maybe_publish_spike(
                    topic_key=topic_key,
                    topic_label=topic_label,
                    count_7d=topic_count_7d,
                    sample_ids=sample_ids,
                )
                return draft_id, topic_count_7d
            except Exception as exc:
                if owns_session:
                    try:
                        await active_session.rollback()
                    except Exception:
                        pass
                logger.info(
                    "PostgreSQL persistence unavailable (%s); storing queue item in isolated InMemoryResponseStore.",
                    exc.__class__.__name__,
                )
            finally:
                if owns_session:
                    await active_session.close()

        # Offline InMemoryResponseStore persistence
        self._memory_store.questions[question_id] = _MemQuestion(
            id=question_id,
            sanitized_text=sanitized_text,
            pii_blocked=pii_blocked,
            canonical_topic_key=topic_key,
            canonical_topic_label=topic_label,
            intent=intent_val,
            created_at=now_utc,
        )
        topic_count_7d = 0
        sample_ids = []
        if not pii_blocked:
            topic_vec = compute_deterministic_embedding(f"{topic_key} {topic_label}")
            topic_count_7d, sample_ids = await self._memory_store.record_topic_event(
                question_id=question_id,
                canonical_topic_key=topic_key,
                canonical_topic_label=topic_label,
                topic_embedding=topic_vec,
                created_at=now_utc,
            )

        self._memory_store.drafts[draft_id] = _MemDraft(
            id=draft_id,
            question_id=question_id,
            draft_text=str(graph_state["draft_text"]),
            sentence_count=int(graph_state["sentence_count"]),
            citation_source_id=(
                uuid.UUID(str(graph_state["citation_source_id"]))
                if graph_state.get("citation_source_id")
                else None
            ),
            citation_url=str(graph_state["citation_url"]),
            citation_title=str(graph_state["citation_title"]),
            source_last_updated=last_updated_dt,
            internal_routing_note=str(graph_state.get("internal_routing_note") or ""),
            retrieval_mode=str(graph_state["retrieval_mode"]),
            reused_explainer_id=reused_exp_uuid,
            tier2_searches_executed=int(graph_state.get("tier2_searches_executed") or 0),
            reviewer_flags=list(graph_state.get("reviewer_flags") or []),
            attempted_docs=list(graph_state.get("attempted_docs") or []),
            status="PENDING_REVIEW",
            version=1,
            updated_at=now_utc,
        )
        await self._maybe_publish_spike(
            topic_key=topic_key,
            topic_label=topic_label,
            count_7d=topic_count_7d,
            sample_ids=sample_ids,
        )
        return draft_id, topic_count_7d

    async def _maybe_publish_spike(
        self,
        *,
        topic_key: str,
        topic_label: str,
        count_7d: int,
        sample_ids: list[uuid.UUID],
    ) -> None:
        if self._deps.event_bus is None:
            return
        if topic_key.startswith(("out_of_scope::", "compliance::", "security::")):
            return
        threshold = int(self._deps.settings.faq_spike_weekly_threshold)
        if count_7d >= threshold:
            await self._deps.event_bus.publish(
                TopicSpikeEvent(
                    source_loop_id="response_loop",
                    canonical_topic_key=topic_key,
                    canonical_topic_label=topic_label,
                    question_count_7d=count_7d,
                    sample_question_ids=tuple(sample_ids[:5]),
                    is_emerging_warning=False,
                )
            )
        elif count_7d == max(3, threshold - 2):
            await self._deps.event_bus.publish(
                TopicSpikeEvent(
                    source_loop_id="response_loop",
                    canonical_topic_key=topic_key,
                    canonical_topic_label=topic_label,
                    question_count_7d=count_7d,
                    sample_question_ids=tuple(sample_ids[:5]),
                    is_emerging_warning=True,
                )
            )

    # --------------------------------------------------------------------------
    # Queue Listing & Rolling 7-Day Topic Badges
    # --------------------------------------------------------------------------
    async def list_queue(
        self,
        *,
        preset_filter: str | None = None,
        status: str | None = None,
        retrieval_mode: str | None = None,
        flagged_only: bool = False,
        limit: int = 50,
        offset: int = 0,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        all_items = await self._load_all_queue_items(session=session)

        counts = {
            "total": len(all_items),
            "pending": sum(1 for i in all_items if i["status"] == "PENDING_REVIEW"),
            "flagged": sum(1 for i in all_items if len(i["reviewer_flags"]) > 0),
            "canonical_reuse": sum(1 for i in all_items if i["retrieval_mode"] == "CANONICAL_REUSE"),
            "live_fetch": sum(1 for i in all_items if i["retrieval_mode"] in ("LIVE_FETCH", "HYBRID")),
            "approved": sum(1 for i in all_items if i["status"] == "APPROVED"),
            "rejected": sum(1 for i in all_items if i["status"] == "REJECTED"),
        }

        filtered = list(all_items)
        if preset_filter:
            pf = preset_filter.strip().lower()
            if pf == "pending":
                filtered = [i for i in filtered if i["status"] == "PENDING_REVIEW"]
            elif pf == "flagged":
                filtered = [i for i in filtered if len(i["reviewer_flags"]) > 0]
            elif pf == "canonical_reuse":
                filtered = [i for i in filtered if i["retrieval_mode"] == "CANONICAL_REUSE"]
            elif pf == "live_fetch":
                filtered = [i for i in filtered if i["retrieval_mode"] in ("LIVE_FETCH", "HYBRID")]
            elif pf == "approved":
                filtered = [i for i in filtered if i["status"] == "APPROVED"]
            elif pf == "rejected":
                filtered = [i for i in filtered if i["status"] == "REJECTED"]

        if status:
            st = status.strip().upper()
            filtered = [i for i in filtered if i["status"] == st]
        if retrieval_mode:
            rm = retrieval_mode.strip().upper()
            filtered = [i for i in filtered if i["retrieval_mode"] == rm]
        if flagged_only:
            filtered = [i for i in filtered if len(i["reviewer_flags"]) > 0]

        paginated = filtered[offset : offset + limit]
        return {
            "items": paginated,
            "total_filtered": len(filtered),
            "counts": counts,
            "limit": limit,
            "offset": offset,
        }

    async def get_draft_detail(
        self,
        draft_id: uuid.UUID,
        *,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None:
            try:
                stmt = (
                    select(ReplyDraft)
                    .options(
                        selectinload(ReplyDraft.question),
                        selectinload(ReplyDraft.citation_source),
                        selectinload(ReplyDraft.reused_explainer),
                        selectinload(ReplyDraft.revisions),
                    )
                    .where(ReplyDraft.id == draft_id)
                )
                row = (await active_session.execute(stmt)).scalar_one_or_none()
                if row is not None:
                    counts_map = await self._db_rolling_7d_counts(active_session)
                    item = self._serialize_db_draft(row, counts_map)
                    item["revisions"] = [
                        {
                            "revision_id": str(rev.id),
                            "version": rev.version,
                            "previous_text": rev.previous_text,
                            "new_text": rev.new_text,
                            "editor_id": rev.editor_id,
                            "edited_at": rev.edited_at.isoformat(),
                        }
                        for rev in sorted(row.revisions, key=lambda r: r.version)
                    ]
                    return item
            except Exception:
                pass
            finally:
                if owns_session:
                    await active_session.close()

        if draft_id not in self._memory_store.drafts:
            raise DraftNotFoundError(f"Draft '{draft_id}' not found.")
        mem_draft = self._memory_store.drafts[draft_id]
        mem_q = self._memory_store.questions[mem_draft.question_id]
        counts_map = self._memory_store.rolling_7d_counts()
        item = self._serialize_mem_draft(mem_draft, mem_q, counts_map)
        item["revisions"] = [
            {
                "revision_id": str(rev.id),
                "version": rev.version,
                "previous_text": rev.previous_text,
                "new_text": rev.new_text,
                "editor_id": rev.editor_id,
                "edited_at": rev.edited_at.isoformat(),
            }
            for rev in self._memory_store.revisions
            if rev.draft_id == draft_id
        ]
        return item

    # --------------------------------------------------------------------------
    # Strictly Isolated Single-Row Draft Mutations (Edit, Approve, Reject)
    # --------------------------------------------------------------------------
    async def edit_draft_isolated(
        self,
        draft_id: uuid.UUID,
        *,
        new_draft_text: str,
        expected_version: int,
        editor_id: str = "support_operator",
        new_citation_url: str | None = None,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        """
        Mutates ONLY `reply_drafts` where `id == draft_id` under optimistic concurrency locking,
        enforcing `1 <= sentences <= 3` (`auto_compress=False`), 1 allowlisted URL, and Zero-PII,
        and appending 1 diff record into `draft_revisions`.
        """
        now_utc = datetime.now(UTC)

        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None and draft_id not in self._memory_store.drafts:
            try:
                stmt = (
                    select(ReplyDraft)
                    .options(
                        selectinload(ReplyDraft.question),
                        selectinload(ReplyDraft.citation_source),
                        selectinload(ReplyDraft.reused_explainer),
                    )
                    .where(ReplyDraft.id == draft_id)
                    .with_for_update()
                )
                row = (await active_session.execute(stmt)).scalar_one_or_none()
                if row is None:
                    raise DraftNotFoundError(f"Draft '{draft_id}' not found.")

                if row.version != expected_version:
                    raise DraftVersionConflictError(
                        draft_id=draft_id,
                        expected_version=expected_version,
                        actual_version=row.version,
                    )

                target_url = (new_citation_url or row.citation_url or "").strip()
                target_title = (
                    row.citation_source.title
                    if row.citation_source is not None
                    else self._corpus_title_by_url.get(target_url, "Official Corpus Source")
                )
                checked_dt = row.source_last_updated or date.today()

                validated = validate_and_format_reply(
                    new_draft_text,
                    citation_url=target_url,
                    citation_title=target_title,
                    source_last_checked_at=checked_dt,
                    max_sentences=self._deps.settings.max_reply_sentences,
                    auto_compress=False,
                    existing_flags=row.reviewer_flags,
                    url_validator=self._deps.url_validator,
                    pii_firewall=self._deps.pii_firewall,
                )

                previous_text = row.draft_text
                next_version = row.version + 1

                if new_citation_url:
                    src_match = (
                        await active_session.execute(
                            select(Source).where(Source.url == validated.citation_url)
                        )
                    ).scalar_one_or_none()
                    row.citation_source_id = src_match.id if src_match is not None else None
                    if src_match is not None:
                        row.source_last_updated = src_match.last_checked_at

                row.draft_text = validated.draft_text
                row.sentence_count = validated.sentence_count
                row.citation_url = validated.citation_url
                row.version = next_version
                row.updated_at = now_utc
                assert_orm_instance_clean(row, firewall=self._deps.pii_firewall)

                rev_row = DraftRevision(
                    id=uuid.uuid4(),
                    draft_id=row.id,
                    version=next_version,
                    previous_text=previous_text,
                    new_text=validated.draft_text,
                    editor_id=editor_id,
                    edited_at=now_utc,
                )
                assert_orm_instance_clean(rev_row, firewall=self._deps.pii_firewall)
                active_session.add(rev_row)

                if owns_session:
                    await active_session.commit()
                else:
                    await active_session.flush()

                counts_map = await self._db_rolling_7d_counts(active_session)
                return self._serialize_db_draft(row, counts_map)
            except (
                DraftNotFoundError,
                DraftVersionConflictError,
                SentenceBudgetError,
                CitationValidationError,
                OutputValidationError,
            ):
                if owns_session:
                    await active_session.rollback()
                raise
            except Exception as exc:
                if owns_session:
                    try:
                        await active_session.rollback()
                    except Exception:
                        pass
                if draft_id not in self._memory_store.drafts:
                    logger.debug("DB edit fallback check (%s)", exc.__class__.__name__)
                    raise DraftNotFoundError(f"Draft '{draft_id}' not found.") from exc
            finally:
                if owns_session:
                    await active_session.close()

        # In-memory single-row edit path
        mem_draft = self._memory_store.drafts.get(draft_id)
        if mem_draft is None:
            raise DraftNotFoundError(f"Draft '{draft_id}' not found.")
        if mem_draft.version != expected_version:
            raise DraftVersionConflictError(
                draft_id=draft_id,
                expected_version=expected_version,
                actual_version=mem_draft.version,
            )

        target_url = (new_citation_url or mem_draft.citation_url).strip()
        target_title = self._corpus_title_by_url.get(target_url, mem_draft.citation_title)
        validated = validate_and_format_reply(
            new_draft_text,
            citation_url=target_url,
            citation_title=target_title,
            source_last_checked_at=mem_draft.source_last_updated,
            max_sentences=self._deps.settings.max_reply_sentences,
            auto_compress=False,
            existing_flags=mem_draft.reviewer_flags,
            url_validator=self._deps.url_validator,
            pii_firewall=self._deps.pii_firewall,
        )

        prev_text = mem_draft.draft_text
        next_version = mem_draft.version + 1
        mem_draft.draft_text = validated.draft_text
        mem_draft.sentence_count = validated.sentence_count
        mem_draft.citation_url = validated.citation_url
        mem_draft.citation_title = validated.citation_title
        mem_draft.version = next_version
        mem_draft.updated_at = now_utc

        self._memory_store.revisions.append(
            _MemRevision(
                id=uuid.uuid4(),
                draft_id=draft_id,
                version=next_version,
                previous_text=prev_text,
                new_text=validated.draft_text,
                editor_id=editor_id,
                edited_at=now_utc,
            )
        )
        mem_q = self._memory_store.questions[mem_draft.question_id]
        return self._serialize_mem_draft(mem_draft, mem_q, self._memory_store.rolling_7d_counts())

    async def set_draft_status_isolated(
        self,
        draft_id: uuid.UUID,
        *,
        new_status: str,
        expected_version: int | None = None,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        """
        Strictly single-row status transition (`APPROVED` or `REJECTED`) on `draft_id` ONLY,
        with zero side effects on any other queue row or pending MCP action.
        """
        if new_status not in ("APPROVED", "REJECTED"):
            raise ValueError(f"Unsupported target draft status '{new_status}'.")

        now_utc = datetime.now(UTC)
        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None and draft_id not in self._memory_store.drafts:
            try:
                stmt = (
                    select(ReplyDraft)
                    .options(
                        selectinload(ReplyDraft.question),
                        selectinload(ReplyDraft.citation_source),
                        selectinload(ReplyDraft.reused_explainer),
                    )
                    .where(ReplyDraft.id == draft_id)
                    .with_for_update()
                )
                row = (await active_session.execute(stmt)).scalar_one_or_none()
                if row is None:
                    raise DraftNotFoundError(f"Draft '{draft_id}' not found.")

                if expected_version is not None and row.version != expected_version:
                    raise DraftVersionConflictError(
                        draft_id=draft_id,
                        expected_version=expected_version,
                        actual_version=row.version,
                    )

                row.status = new_status
                row.version = row.version + 1
                row.updated_at = now_utc

                if owns_session:
                    await active_session.commit()
                else:
                    await active_session.flush()

                counts_map = await self._db_rolling_7d_counts(active_session)
                return self._serialize_db_draft(row, counts_map)
            except (DraftNotFoundError, DraftVersionConflictError):
                if owns_session:
                    await active_session.rollback()
                raise
            except Exception as exc:
                if owns_session:
                    try:
                        await active_session.rollback()
                    except Exception:
                        pass
                if draft_id not in self._memory_store.drafts:
                    raise DraftNotFoundError(f"Draft '{draft_id}' not found.") from exc
            finally:
                if owns_session:
                    await active_session.close()

        mem_draft = self._memory_store.drafts.get(draft_id)
        if mem_draft is None:
            raise DraftNotFoundError(f"Draft '{draft_id}' not found.")
        if expected_version is not None and mem_draft.version != expected_version:
            raise DraftVersionConflictError(
                draft_id=draft_id,
                expected_version=expected_version,
                actual_version=mem_draft.version,
            )

        mem_draft.status = new_status
        mem_draft.version += 1
        mem_draft.updated_at = now_utc
        mem_q = self._memory_store.questions[mem_draft.question_id]
        return self._serialize_mem_draft(mem_draft, mem_q, self._memory_store.rolling_7d_counts())

    # --------------------------------------------------------------------------
    # Internal Loaders & Serializers
    # --------------------------------------------------------------------------
    async def _load_all_queue_items(self, *, session: AsyncSession | None) -> list[dict[str, Any]]:
        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None:
            try:
                stmt = (
                    select(ReplyDraft)
                    .options(
                        selectinload(ReplyDraft.question),
                        selectinload(ReplyDraft.citation_source),
                        selectinload(ReplyDraft.reused_explainer),
                    )
                    .order_by(ReplyDraft.updated_at.desc())
                )
                rows = (await active_session.execute(stmt)).scalars().all()
                counts_map = await self._db_rolling_7d_counts(active_session)
                db_items = [self._serialize_db_draft(r, counts_map) for r in rows]
                if db_items or not self._memory_store.drafts:
                    return db_items
            except Exception:
                pass
            finally:
                if owns_session:
                    await active_session.close()

        counts_map = self._memory_store.rolling_7d_counts()
        ordered_mem = sorted(
            self._memory_store.drafts.values(),
            key=lambda d: d.updated_at,
            reverse=True,
        )
        return [
            self._serialize_mem_draft(d, self._memory_store.questions[d.question_id], counts_map)
            for d in ordered_mem
        ]

    async def _db_rolling_7d_counts(self, session: AsyncSession) -> dict[str, int]:
        cutoff = datetime.now(UTC) - timedelta(days=7)
        rows = (
            await session.execute(
                select(
                    QuestionTopicEvent.canonical_topic_key,
                    func.count(func.distinct(QuestionTopicEvent.question_id)),
                )
                .where(QuestionTopicEvent.created_at >= cutoff)
                .group_by(QuestionTopicEvent.canonical_topic_key)
            )
        ).all()
        return {str(r[0]): int(r[1]) for r in rows}

    def _serialize_db_draft(
        self,
        draft: ReplyDraft,
        counts_map: dict[str, int],
    ) -> dict[str, Any]:
        q = draft.question
        topic_key = q.canonical_topic_key if q else None
        count_7d = counts_map.get(topic_key or "", 0) if (q and not q.pii_blocked) else 0
        threshold = int(self._deps.settings.faq_spike_weekly_threshold)

        cit_url = draft.citation_url or ""
        cit_title = (
            draft.citation_source.title
            if draft.citation_source is not None
            else self._corpus_title_by_url.get(cit_url, "Official Corpus Source")
        )
        last_upd = (draft.source_last_updated or date.today()).isoformat()
        formatted = f"{draft.draft_text}\n\nSource: {cit_title} ({cit_url})\nLast updated: {last_upd}"

        return {
            "draft_id": str(draft.id),
            "question_id": str(draft.question_id),
            "sanitized_question": q.sanitized_text if q else "",
            "pii_blocked": bool(q.pii_blocked) if q else False,
            "intent": q.intent if q else None,
            "canonical_topic_key": topic_key,
            "topic_question_count_7d": count_7d,
            "is_faq_spike": count_7d >= threshold,
            "is_emerging_spike": max(3, threshold - 2) <= count_7d < threshold,
            "draft_text": draft.draft_text,
            "formatted_reply": formatted,
            "sentence_count": draft.sentence_count,
            "citation_source_id": str(draft.citation_source_id) if draft.citation_source_id else None,
            "citation_url": cit_url,
            "citation_title": cit_title,
            "last_updated": last_upd,
            "last_updated_footer": f"Last updated: {last_upd}",
            "internal_routing_note": draft.internal_routing_note,
            "retrieval_mode": draft.retrieval_mode,
            "reused_explainer_id": str(draft.reused_explainer_id) if draft.reused_explainer_id else None,
            "reused_explainer_title": (
                draft.reused_explainer.topic_title if draft.reused_explainer is not None else None
            ),
            "tier2_searches_executed": draft.tier2_searches_executed,
            "reviewer_flags": list(draft.reviewer_flags or []),
            "attempted_docs": list(draft.attempted_docs or []),
            "status": draft.status,
            "version": draft.version,
            "created_at": q.created_at.isoformat() if q else draft.updated_at.isoformat(),
            "updated_at": draft.updated_at.isoformat(),
        }

    def _serialize_mem_draft(
        self,
        draft: _MemDraft,
        q: _MemQuestion,
        counts_map: dict[str, int],
    ) -> dict[str, Any]:
        topic_key = q.canonical_topic_key
        count_7d = counts_map.get(topic_key or "", 0) if not q.pii_blocked else 0
        threshold = int(self._deps.settings.faq_spike_weekly_threshold)
        last_upd = draft.source_last_updated.isoformat()
        formatted = (
            f"{draft.draft_text}\n\nSource: {draft.citation_title} ({draft.citation_url})\n"
            f"Last updated: {last_upd}"
        )
        exp_hit = (
            self._memory_store.active_explainers.get(draft.reused_explainer_id)
            if draft.reused_explainer_id
            else None
        )
        return {
            "draft_id": str(draft.id),
            "question_id": str(draft.question_id),
            "sanitized_question": q.sanitized_text,
            "pii_blocked": q.pii_blocked,
            "intent": q.intent,
            "canonical_topic_key": topic_key,
            "canonical_topic_label": q.canonical_topic_label,
            "topic_question_count_7d": count_7d,
            "is_faq_spike": count_7d >= threshold,
            "is_emerging_spike": max(3, threshold - 2) <= count_7d < threshold,
            "draft_text": draft.draft_text,
            "formatted_reply": formatted,
            "sentence_count": draft.sentence_count,
            "citation_source_id": str(draft.citation_source_id) if draft.citation_source_id else None,
            "citation_url": draft.citation_url,
            "citation_title": draft.citation_title,
            "last_updated": last_upd,
            "last_updated_footer": f"Last updated: {last_upd}",
            "internal_routing_note": draft.internal_routing_note,
            "retrieval_mode": draft.retrieval_mode,
            "reused_explainer_id": str(draft.reused_explainer_id) if draft.reused_explainer_id else None,
            "reused_explainer_title": exp_hit.topic_title if exp_hit is not None else None,
            "tier2_searches_executed": draft.tier2_searches_executed,
            "reviewer_flags": list(draft.reviewer_flags),
            "attempted_docs": list(draft.attempted_docs),
            "status": draft.status,
            "version": draft.version,
            "created_at": q.created_at.isoformat(),
            "updated_at": draft.updated_at.isoformat(),
        }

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
