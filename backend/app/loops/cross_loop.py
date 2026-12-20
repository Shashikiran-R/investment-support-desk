from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import logging
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.config import Settings, get_settings, load_corpus_manifest
from app.db.models import (
    CanonicalExplainer,
    InvestorQuestion,
    QuestionTopicEvent,
    ReplyDraft,
)
from app.llm.model_router import ModelRouter
from app.loops.base import (
    CanonicalExplainerPublishedEvent,
    DomainEvent,
    TopicSpikeEvent,
)
from app.loops.response_loop.service import InMemoryResponseStore
from app.rag.embeddings import (
    compute_deterministic_embedding,
    cosine_similarity,
    embed_texts_resilient,
)
from app.rag.retriever import CanonicalExplainerHit, CitationMetadata
from app.security.log_sanitizer import PIILeakageException, assert_orm_instance_clean
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall
from app.security.url_allowlist import OfficialSourceValidator, get_default_url_validator

logger = logging.getLogger("isd.loops.cross_loop")

NOVEL_TOPIC_COSINE_MERGE_THRESHOLD = 0.88
_EXCLUDED_TOPIC_PREFIXES: tuple[str, ...] = (
    "out_of_scope::",
    "compliance::",
    "security::",
)


class ExplainerNotFoundError(LookupError):
    """Raised when a target `explainer_id` does not exist in DB or memory store."""


@dataclass(slots=True)
class FAQSpikeSignal:
    """
    Direction A (Response Loop -> Weekly Loop) support escalation signal
    representing a canonicalized topic crossing `>= 5x/week` (or `3-4x` emerging radar).
    """

    canonical_topic_key: str
    canonical_topic_label: str
    question_count_7d: int
    sample_question_ids: list[str] = field(default_factory=list)
    sample_questions: list[str] = field(default_factory=list)
    merged_topic_keys: list[str] = field(default_factory=list)
    is_emerging_warning: bool = False
    window_days: int = 7

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_topic_key": self.canonical_topic_key,
            "canonical_topic_label": self.canonical_topic_label,
            "question_count_7d": self.question_count_7d,
            "sample_question_ids": list(self.sample_question_ids),
            "sample_questions": list(self.sample_questions),
            "merged_topic_keys": list(self.merged_topic_keys),
            "is_emerging_warning": self.is_emerging_warning,
            "window_days": self.window_days,
        }


@dataclass(slots=True)
class FAQSpikeEvaluationReport:
    """Aggregated trailing 7-day support topic escalation report."""

    surfaced_spikes: list[FAQSpikeSignal]
    emerging_spikes: list[FAQSpikeSignal]
    threshold: int
    window_days: int
    window_start: str
    window_end: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "surfaced_spikes": [s.to_dict() for s in self.surfaced_spikes],
            "emerging_spikes": [s.to_dict() for s in self.emerging_spikes],
            "threshold": self.threshold,
            "window_days": self.window_days,
            "window_start": self.window_start,
            "window_end": self.window_end,
        }


@dataclass(slots=True)
class ExplainerRecord:
    """Zero-PII representation of a Canonical Explainer across STAGED / ACTIVE / REJECTED / ARCHIVED states."""

    explainer_id: uuid.UUID
    weekly_run_id: uuid.UUID | None
    topic_key: str | None
    topic_title: str
    bullets: list[str]
    source_link_1: CitationMetadata
    source_link_2: CitationMetadata
    status: str = "STAGED"
    reuse_count: int = 0
    embedding: list[float] | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    activated_at: datetime | None = None
    linked_question_ids: list[str] = field(default_factory=list)
    compliance_notes: str = ""

    def to_canonical_hit(self) -> CanonicalExplainerHit:
        return CanonicalExplainerHit(
            explainer_id=self.explainer_id,
            topic_key=self.topic_key,
            topic_title=self.topic_title,
            bullets=list(self.bullets),
            semantic_score=1.0,
            lexical_score=1.0,
            combined_score=1.0,
            primary_source=self.source_link_1,
            secondary_source=self.source_link_2,
            reuse_count=self.reuse_count,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "explainer_id": str(self.explainer_id),
            "weekly_run_id": str(self.weekly_run_id) if self.weekly_run_id else None,
            "topic_key": self.topic_key,
            "topic_title": self.topic_title,
            "bullets": list(self.bullets),
            "bullet_count": len(self.bullets),
            "source_links": [
                self.source_link_1.to_dict(),
                self.source_link_2.to_dict(),
            ],
            "status": self.status,
            "reuse_count": self.reuse_count,
            "linked_question_ids": list(self.linked_question_ids),
            "created_at": self.created_at.isoformat(),
            "activated_at": self.activated_at.isoformat() if self.activated_at else None,
            "compliance_notes": self.compliance_notes,
        }


def _mean_vec(vectors: list[list[float]]) -> list[float]:
    if not vectors:
        return []
    dim = len(vectors[0])
    acc = [0.0] * dim
    for v in vectors:
        for i, val in enumerate(v):
            acc[i] += float(val)
    n = float(len(vectors))
    return [val / n for val in acc]


class CrossLoopBridge:
    """
    Bidirectional Cross-Loop Intelligence Bridge (`backend/app/loops/cross_loop.py`):
      - Direction A (`Response Loop -> Weekly Loop`):
          Aggregates `question_topic_events` over a rolling 7-day window (`COUNT(DISTINCT question_id) >= 5`),
          clusters semantically equivalent novel topics (`cosine >= 0.88`), emits `TopicSpikeEvent`,
          and feeds verified spikes into `PulseGeneratorAgent`.
      - Direction B (`Weekly Loop / Approval Gate -> Response Loop`):
          Handles `CanonicalExplainerPublishedEvent` upon human approval of `PUBLISH_CANONICAL_EXPLAINER`,
          sets `canonical_explainers.status = 'ACTIVE'`, computes/upserts the 768-d Tier-1 embedding,
          synchronizes the Tier-1 fast-path store, and exposes live `reuse_count` + linked `question_id`s.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        model_router: ModelRouter | None = None,
        pii_firewall: PIIFirewall | None = None,
        url_validator: OfficialSourceValidator | None = None,
        event_bus: Any = None,
        session_factory: async_sessionmaker[AsyncSession] | Any | None = None,
        response_memory_store: InMemoryResponseStore | None = None,
        explainer_memory_registry: dict[uuid.UUID, ExplainerRecord] | None = None,
        subscribe_events: bool = True,
    ) -> None:
        self._settings = settings or get_settings()
        self._model_router = model_router
        self._firewall = pii_firewall or get_default_pii_firewall()
        self._validator = url_validator or get_default_url_validator()
        self._event_bus = event_bus
        self._session_factory = session_factory
        self._response_memory_store = response_memory_store
        self._explainer_memory: dict[uuid.UUID, ExplainerRecord] = (
            explainer_memory_registry if explainer_memory_registry is not None else {}
        )
        self._known_entity_slugs = self._load_known_entity_slugs()

        if subscribe_events and self._event_bus is not None:
            self._event_bus.subscribe(
                CanonicalExplainerPublishedEvent,
                self._on_explainer_published_event,
            )

    @staticmethod
    def _load_known_entity_slugs() -> frozenset[str]:
        manifest = load_corpus_manifest()
        slugs: set[str] = set()
        for sec in ("mutual_funds", "stocks"):
            for item in manifest.get(sec, []):
                if item.get("entity_slug"):
                    slugs.add(str(item["entity_slug"]).strip().lower())
        return frozenset(slugs)

    def bind_stores(
        self,
        *,
        response_memory_store: InMemoryResponseStore | None = None,
        explainer_memory_registry: dict[uuid.UUID, ExplainerRecord] | None = None,
    ) -> None:
        if response_memory_store is not None:
            self._response_memory_store = response_memory_store
        if explainer_memory_registry is not None:
            self._explainer_memory = explainer_memory_registry

    # ==========================================================================
    # Direction A: Response Loop -> Weekly Loop (`>= 5x/week` Escalation)
    # ==========================================================================
    async def evaluate_faq_spikes(
        self,
        *,
        reference_time: datetime | None = None,
        window_days: int = 7,
        threshold: int | None = None,
        novel_cosine_threshold: float = NOVEL_TOPIC_COSINE_MERGE_THRESHOLD,
        emit_events: bool = True,
        session: AsyncSession | None = None,
    ) -> FAQSpikeEvaluationReport:
        """
        Queries trailing `window_days` of `question_topic_events`, merges semantically equivalent
        novel topics (`cosine >= 0.88`), identifies `>= threshold` (default 5) FAQ spikes and
        `3..threshold-1` emerging radar warnings, and optionally publishes `TopicSpikeEvent`s.
        """
        now_utc = reference_time or datetime.now(UTC)
        cutoff = now_utc - timedelta(days=max(1, window_days))
        effective_threshold = max(1, int(threshold or self._settings.faq_spike_weekly_threshold))
        emerging_floor = max(3, effective_threshold - 2)

        raw_events = await self._fetch_window_topic_events(cutoff=cutoff, session=session)

        # 1. Exact key aggregation (deduplicating distinct question_ids)
        groups: dict[str, dict[str, Any]] = {}
        for ev in raw_events:
            key = str(ev["canonical_topic_key"] or "").strip()
            if not key or key.startswith(_EXCLUDED_TOPIC_PREFIXES):
                continue
            qid: uuid.UUID = ev["question_id"]
            label = str(ev.get("canonical_topic_label") or key).strip()
            vec = ev.get("topic_embedding") or compute_deterministic_embedding(f"{key} {label}")
            q_text = str(ev.get("sanitized_text") or "").strip()
            created_at: datetime = ev["created_at"]

            grp = groups.get(key)
            if grp is None:
                groups[key] = {
                    "canonical_topic_key": key,
                    "canonical_topic_label": label,
                    "merged_keys": [key],
                    "question_map": {qid: (created_at, q_text)},
                    "vectors": [list(vec)],
                }
            else:
                if qid not in grp["question_map"] or created_at > grp["question_map"][qid][0]:
                    grp["question_map"][qid] = (created_at, q_text)
                if label and len(label) > len(grp["canonical_topic_label"]):
                    grp["canonical_topic_label"] = label
                grp["vectors"].append(list(vec))

        cluster_list = list(groups.values())
        for c in cluster_list:
            c["centroid"] = _mean_vec(c["vectors"])

        # 2. Semantic equivalence clustering (`cosine >= 0.88`) for novel / synonymous topic keys
        #    Safeguard: never merge two distinct tracked MF/Stock scheme slugs into each other.
        cluster_list.sort(key=lambda c: (-len(c["question_map"]), c["canonical_topic_key"]))
        merged_clusters: list[dict[str, Any]] = []

        for candidate in cluster_list:
            cand_prefix = self._extract_entity_prefix(candidate["canonical_topic_key"])
            matched_target: dict[str, Any] | None = None
            best_cos = -1.0

            for existing in merged_clusters:
                ex_prefix = self._extract_entity_prefix(existing["canonical_topic_key"])
                if not self._can_semantically_merge_prefixes(cand_prefix, ex_prefix):
                    continue
                cos = cosine_similarity(candidate["centroid"], existing["centroid"])
                if cos >= novel_cosine_threshold and cos > best_cos:
                    best_cos = cos
                    matched_target = existing

            if matched_target is not None:
                for qid, meta in candidate["question_map"].items():
                    if qid not in matched_target["question_map"]:
                        matched_target["question_map"][qid] = meta
                for mk in candidate["merged_keys"]:
                    if mk not in matched_target["merged_keys"]:
                        matched_target["merged_keys"].append(mk)
                matched_target["vectors"].extend(candidate["vectors"])
                matched_target["centroid"] = _mean_vec(matched_target["vectors"])
            else:
                merged_clusters.append(candidate)

        # 3. Partition into surfaced (`>= threshold`) and emerging (`emerging_floor .. threshold - 1`)
        surfaced: list[FAQSpikeSignal] = []
        emerging: list[FAQSpikeSignal] = []

        merged_clusters.sort(key=lambda c: (-len(c["question_map"]), c["canonical_topic_key"]))
        for cluster in merged_clusters:
            q_items = sorted(
                cluster["question_map"].items(),
                key=lambda kv: kv[1][0],
                reverse=True,
            )
            distinct_count = len(q_items)
            if distinct_count < emerging_floor:
                continue

            sample_ids = [str(qid) for qid, _ in q_items[:10]]
            sample_texts: list[str] = []
            for _, (_, txt) in q_items:
                if txt and txt != "[PII_BLOCKED_STUB]":
                    clean_txt = self._firewall.scrub(txt).sanitized_text
                    if clean_txt not in sample_texts:
                        sample_texts.append(clean_txt)
                if len(sample_texts) >= 3:
                    break

            is_emerging = distinct_count < effective_threshold
            clean_label = self._firewall.scrub(cluster["canonical_topic_label"]).sanitized_text
            signal = FAQSpikeSignal(
                canonical_topic_key=cluster["canonical_topic_key"],
                canonical_topic_label=clean_label,
                question_count_7d=distinct_count,
                sample_question_ids=sample_ids,
                sample_questions=sample_texts,
                merged_topic_keys=list(cluster["merged_keys"]),
                is_emerging_warning=is_emerging,
                window_days=window_days,
            )
            if is_emerging:
                emerging.append(signal)
            else:
                surfaced.append(signal)

        if emit_events and self._event_bus is not None:
            for sig in surfaced:
                await self._event_bus.publish(
                    TopicSpikeEvent(
                        source_loop_id="cross_loop_bridge",
                        canonical_topic_key=sig.canonical_topic_key,
                        canonical_topic_label=sig.canonical_topic_label,
                        question_count_7d=sig.question_count_7d,
                        sample_question_ids=tuple(uuid.UUID(qid) for qid in sig.sample_question_ids[:5]),
                        is_emerging_warning=False,
                        window_days=window_days,
                    )
                )

        return FAQSpikeEvaluationReport(
            surfaced_spikes=surfaced,
            emerging_spikes=emerging,
            threshold=effective_threshold,
            window_days=window_days,
            window_start=cutoff.isoformat(),
            window_end=now_utc.isoformat(),
        )

    def _extract_entity_prefix(self, topic_key: str) -> str:
        if "::" not in topic_key:
            return "general"
        return topic_key.split("::", 1)[0].strip().lower() or "general"

    def _can_semantically_merge_prefixes(self, prefix_a: str, prefix_b: str) -> bool:
        if prefix_a == prefix_b:
            return True
        # Never collapse two different known MF/Stock entities (e.g., hdfc-mid-cap vs hdfc-small-cap)
        a_known = prefix_a in self._known_entity_slugs
        b_known = prefix_b in self._known_entity_slugs
        if a_known or b_known:
            return False
        return True

    async def _fetch_window_topic_events(
        self,
        *,
        cutoff: datetime,
        session: AsyncSession | None,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        seen_event_q_pairs: set[tuple[uuid.UUID, str]] = set()

        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None:
            try:
                stmt = (
                    select(QuestionTopicEvent, InvestorQuestion.sanitized_text, InvestorQuestion.pii_blocked)
                    .join(InvestorQuestion, QuestionTopicEvent.question_id == InvestorQuestion.id)
                    .where(
                        QuestionTopicEvent.created_at >= cutoff,
                        InvestorQuestion.pii_blocked.is_(False),
                    )
                    .order_by(QuestionTopicEvent.created_at.desc())
                )
                rows = (await active_session.execute(stmt)).all()
                for ev_row, sanitized_q, _ in rows:
                    vec = (
                        [float(x) for x in ev_row.topic_embedding]
                        if ev_row.topic_embedding is not None
                        else None
                    )
                    events.append(
                        {
                            "question_id": ev_row.question_id,
                            "canonical_topic_key": ev_row.canonical_topic_key,
                            "canonical_topic_label": ev_row.canonical_topic_label,
                            "topic_embedding": vec,
                            "sanitized_text": sanitized_q,
                            "created_at": ev_row.created_at,
                        }
                    )
                    seen_event_q_pairs.add((ev_row.question_id, ev_row.canonical_topic_key))
            except Exception as exc:
                logger.debug(
                    "PostgreSQL question_topic_events query unavailable (%s); reading in-memory topic events.",
                    exc.__class__.__name__,
                )
            finally:
                if owns_session:
                    await active_session.close()

        # Merge any in-memory Response Loop events (powers offline test sandboxes seamlessly)
        if self._response_memory_store is not None:
            for mem_ev in self._response_memory_store.topic_events:
                if mem_ev.created_at < cutoff:
                    continue
                pair = (mem_ev.question_id, mem_ev.canonical_topic_key)
                if pair in seen_event_q_pairs:
                    continue
                mem_q = self._response_memory_store.questions.get(mem_ev.question_id)
                if mem_q is not None and mem_q.pii_blocked:
                    continue
                events.append(
                    {
                        "question_id": mem_ev.question_id,
                        "canonical_topic_key": mem_ev.canonical_topic_key,
                        "canonical_topic_label": mem_ev.canonical_topic_label,
                        "topic_embedding": list(mem_ev.topic_embedding),
                        "sanitized_text": mem_q.sanitized_text if mem_q is not None else "",
                        "created_at": mem_ev.created_at,
                    }
                )
                seen_event_q_pairs.add(pair)

        return events

    # ==========================================================================
    # Direction B: Weekly Loop / Approval Gate -> Response Loop (Tier-1 Reuse)
    # ==========================================================================
    async def _on_explainer_published_event(self, event: DomainEvent) -> None:
        if not isinstance(event, CanonicalExplainerPublishedEvent):
            return
        await self.activate_canonical_explainer(
            event.explainer_id,
            activated_by=event.activated_by,
            emit_event=False,
        )

    async def activate_canonical_explainer(
        self,
        explainer_id: uuid.UUID,
        *,
        activated_by: str = "human_approver",
        emit_event: bool = False,
        session: AsyncSession | None = None,
    ) -> ExplainerRecord:
        """
        Promotes a staged `CanonicalExplainer` to `status = 'ACTIVE'`, computes/upserts its
        768-d Tier-1 vector embedding in PostgreSQL (and `InMemoryResponseStore` when active),
        and optionally emits `CanonicalExplainerPublishedEvent`.
        """
        now_utc = datetime.now(UTC)
        activated_record: ExplainerRecord | None = None

        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None:
            try:
                stmt = (
                    select(CanonicalExplainer)
                    .options(
                        selectinload(CanonicalExplainer.source_link_1),
                        selectinload(CanonicalExplainer.source_link_2),
                    )
                    .where(CanonicalExplainer.id == explainer_id)
                    .with_for_update()
                )
                row = (await active_session.execute(stmt)).scalar_one_or_none()
                if row is not None:
                    self._validate_explainer_integrity(
                        topic_title=row.topic_title,
                        bullets=list(row.bullets),
                        url_1=row.source_link_1.url,
                        url_2=row.source_link_2.url,
                    )
                    embed_text = f"{row.topic_key or ''} {row.topic_title} {' '.join(row.bullets)}"
                    emb_res = await embed_texts_resilient(
                        [embed_text],
                        model_router=self._model_router,
                        pii_firewall=self._firewall,
                    )
                    vec = emb_res.embeddings[0]

                    row.status = "ACTIVE"
                    row.activated_at = now_utc
                    row.embedding = vec
                    assert_orm_instance_clean(row, firewall=self._firewall)

                    if owns_session:
                        await active_session.commit()
                    else:
                        await active_session.flush()

                    src1 = row.source_link_1
                    src2 = row.source_link_2
                    activated_record = ExplainerRecord(
                        explainer_id=row.id,
                        weekly_run_id=row.weekly_run_id,
                        topic_key=row.topic_key,
                        topic_title=row.topic_title,
                        bullets=list(row.bullets),
                        source_link_1=CitationMetadata(
                            source_id=str(src1.id),
                            title=src1.title,
                            url=src1.url,
                            last_checked_at=src1.last_checked_at.isoformat(),
                            authority_type=src1.authority_type,
                        ),
                        source_link_2=CitationMetadata(
                            source_id=str(src2.id),
                            title=src2.title,
                            url=src2.url,
                            last_checked_at=src2.last_checked_at.isoformat(),
                            authority_type=src2.authority_type,
                        ),
                        status="ACTIVE",
                        reuse_count=int(row.reuse_count),
                        embedding=vec,
                        created_at=row.created_at,
                        activated_at=now_utc,
                    )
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
                logger.debug(
                    "PostgreSQL explainer activation unavailable (%s); checking in-memory explainer registry.",
                    exc.__class__.__name__,
                )
            finally:
                if owns_session:
                    await active_session.close()

        # Also update / activate in-memory explainer record if present (offline or mirrored mode)
        mem_rec = self._explainer_memory.get(explainer_id)
        if activated_record is None:
            if mem_rec is None:
                raise ExplainerNotFoundError(f"CanonicalExplainer '{explainer_id}' not found.")
            self._validate_explainer_integrity(
                topic_title=mem_rec.topic_title,
                bullets=mem_rec.bullets,
                url_1=mem_rec.source_link_1.url,
                url_2=mem_rec.source_link_2.url,
            )
            embed_text = f"{mem_rec.topic_key or ''} {mem_rec.topic_title} {' '.join(mem_rec.bullets)}"
            emb_res = await embed_texts_resilient(
                [embed_text],
                model_router=self._model_router,
                pii_firewall=self._firewall,
            )
            mem_rec.status = "ACTIVE"
            mem_rec.activated_at = now_utc
            mem_rec.embedding = emb_res.embeddings[0]
            activated_record = mem_rec
        elif mem_rec is not None:
            mem_rec.status = "ACTIVE"
            mem_rec.activated_at = now_utc
            mem_rec.embedding = activated_record.embedding

        # Synchronize into Response Loop's Tier-1 fast-path memory store when bound
        if self._response_memory_store is not None:
            self._response_memory_store.register_active_explainer(activated_record.to_canonical_hit())

        if emit_event and self._event_bus is not None:
            await self._event_bus.publish(
                CanonicalExplainerPublishedEvent(
                    source_loop_id="weekly_loop",
                    explainer_id=activated_record.explainer_id,
                    topic_title=activated_record.topic_title,
                    topic_key=activated_record.topic_key,
                    weekly_run_id=activated_record.weekly_run_id,
                    activated_by=activated_by,
                )
            )

        logger.info(
            "canonical_explainer_activated explainer_id=%s topic_key=%s activated_by=%s",
            activated_record.explainer_id,
            activated_record.topic_key,
            activated_by,
        )
        return activated_record

    # ==========================================================================
    # Explainer Gallery & Reuse Tracking (`reuse_count` + `linked_question_ids`)
    # ==========================================================================
    async def list_explainers(
        self,
        *,
        status_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        """
        Lists active, staged, rejected, and archived canonical explainers along with their
        2 official links, live `reuse_count`, and linked `question_id`s from `reply_drafts`.
        """
        records: dict[uuid.UUID, ExplainerRecord] = {}
        linked_qids_by_exp: dict[uuid.UUID, list[str]] = {}
        storage_mode = "in_memory"

        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None:
            try:
                stmt = (
                    select(CanonicalExplainer)
                    .options(
                        selectinload(CanonicalExplainer.source_link_1),
                        selectinload(CanonicalExplainer.source_link_2),
                    )
                    .order_by(CanonicalExplainer.created_at.desc())
                )
                rows = (await active_session.execute(stmt)).scalars().all()
                if rows or not self._explainer_memory:
                    storage_mode = "postgresql"

                draft_links = (
                    await active_session.execute(
                        select(ReplyDraft.reused_explainer_id, ReplyDraft.question_id)
                        .where(ReplyDraft.reused_explainer_id.is_not(None))
                        .order_by(ReplyDraft.updated_at.desc())
                    )
                ).all()
                for exp_id, q_id in draft_links:
                    if exp_id is not None and q_id is not None:
                        q_str = str(q_id)
                        bucket = linked_qids_by_exp.setdefault(exp_id, [])
                        if q_str not in bucket:
                            bucket.append(q_str)

                for row in rows:
                    src1 = row.source_link_1
                    src2 = row.source_link_2
                    q_list = linked_qids_by_exp.get(row.id, [])
                    records[row.id] = ExplainerRecord(
                        explainer_id=row.id,
                        weekly_run_id=row.weekly_run_id,
                        topic_key=row.topic_key,
                        topic_title=row.topic_title,
                        bullets=list(row.bullets),
                        source_link_1=CitationMetadata(
                            source_id=str(src1.id),
                            title=src1.title,
                            url=src1.url,
                            last_checked_at=src1.last_checked_at.isoformat(),
                            authority_type=src1.authority_type,
                        ),
                        source_link_2=CitationMetadata(
                            source_id=str(src2.id),
                            title=src2.title,
                            url=src2.url,
                            last_checked_at=src2.last_checked_at.isoformat(),
                            authority_type=src2.authority_type,
                        ),
                        status=row.status,
                        reuse_count=max(int(row.reuse_count), len(q_list)),
                        created_at=row.created_at,
                        activated_at=row.activated_at,
                        linked_question_ids=q_list,
                    )
            except Exception as exc:
                logger.debug(
                    "PostgreSQL canonical_explainers query unavailable (%s); serving in-memory registry.",
                    exc.__class__.__name__,
                )
            finally:
                if owns_session:
                    await active_session.close()

        # Merge in-memory explainers & in-memory draft reuse links
        mem_qids_by_exp: dict[uuid.UUID, list[str]] = {}
        mem_reuse_counts: dict[uuid.UUID, int] = {}
        if self._response_memory_store is not None:
            for exp_id, hit in self._response_memory_store.active_explainers.items():
                mem_reuse_counts[exp_id] = int(hit.reuse_count)
            for draft in sorted(
                self._response_memory_store.drafts.values(),
                key=lambda d: d.updated_at,
                reverse=True,
            ):
                if draft.reused_explainer_id is not None:
                    q_str = str(draft.question_id)
                    bucket = mem_qids_by_exp.setdefault(draft.reused_explainer_id, [])
                    if q_str not in bucket:
                        bucket.append(q_str)

        for exp_id, mem_exp in self._explainer_memory.items():
            combined_qids = list(linked_qids_by_exp.get(exp_id, []))
            for q_str in mem_qids_by_exp.get(exp_id, []):
                if q_str not in combined_qids:
                    combined_qids.append(q_str)
            live_reuse = max(
                int(mem_exp.reuse_count),
                mem_reuse_counts.get(exp_id, 0),
                len(combined_qids),
            )
            mem_exp.reuse_count = live_reuse
            mem_exp.linked_question_ids = combined_qids

            if exp_id in records:
                db_rec = records[exp_id]
                for q_str in combined_qids:
                    if q_str not in db_rec.linked_question_ids:
                        db_rec.linked_question_ids.append(q_str)
                db_rec.reuse_count = max(db_rec.reuse_count, live_reuse, len(db_rec.linked_question_ids))
            else:
                records[exp_id] = mem_exp

        all_items = sorted(
            records.values(),
            key=lambda r: (
                0 if r.status == "ACTIVE" else 1 if r.status == "STAGED" else 2,
                -r.created_at.timestamp(),
            ),
        )

        counts = {
            "total": len(all_items),
            "active": sum(1 for r in all_items if r.status == "ACTIVE"),
            "staged": sum(1 for r in all_items if r.status == "STAGED"),
            "rejected": sum(1 for r in all_items if r.status == "REJECTED"),
            "archived": sum(1 for r in all_items if r.status == "ARCHIVED"),
            "total_reuses": sum(r.reuse_count for r in all_items),
        }

        filtered = all_items
        if status_filter:
            target_st = status_filter.strip().upper()
            filtered = [r for r in filtered if r.status == target_st]

        paginated = [r.to_dict() for r in filtered[offset : offset + limit]]
        return {
            "storage_mode": storage_mode,
            "items": paginated,
            "total_filtered": len(filtered),
            "counts": counts,
            "limit": limit,
            "offset": offset,
        }

    def _validate_explainer_integrity(
        self,
        *,
        topic_title: str,
        bullets: list[str],
        url_1: str,
        url_2: str,
    ) -> None:
        if not (1 <= len(bullets) <= self._settings.max_explainer_bullets):
            raise ValueError(
                f"CanonicalExplainer requires 1..{self._settings.max_explainer_bullets} bullets; got {len(bullets)}."
            )
        norm_u1 = self._validator.validate_citation_url(url_1).normalized_url
        norm_u2 = self._validator.validate_citation_url(url_2).normalized_url
        if norm_u1 == norm_u2:
            raise ValueError("CanonicalExplainer requires 2 distinct allowlisted official URLs.")

        for field_name, txt in [("topic_title", topic_title), *(("bullets", b) for b in bullets)]:
            scan = self._firewall.scan(txt)
            if scan.contains_pii:
                raise PIILeakageException(
                    boundary="canonical_explainer_activation",
                    field_name=field_name,
                    categories=scan.detected_categories,
                )

    def _acquire_db_session(
        self,
        explicit_session: AsyncSession | None,
    ) -> tuple[AsyncSession | None, bool]:
        if explicit_session is not None:
            return explicit_session, False
        sf = self._session_factory
        if sf is None:
            return None, False
        try:
            factory = sf() if callable(sf) and not isinstance(sf, async_sessionmaker) else sf
            if callable(factory):
                return factory(), True
        except Exception:
            return None, False
        return None, False
