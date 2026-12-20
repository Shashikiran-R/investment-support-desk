from __future__ import annotations

from dataclasses import dataclass, field
import logging
import re
import time
from typing import Any
import uuid

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings, load_corpus_manifest
from app.llm.model_router import ModelRouter, ModelRouterError
from app.loops.cross_loop import ExplainerRecord, FAQSpikeSignal
from app.loops.response_loop.rag_agent import (
    AgenticRAGAgent,
    CitationPayload,
    RAGDraftResult,
)
from app.loops.response_loop.reviewer import ReviewerAgent, ReviewVerdict
from app.loops.weekly_loop.clustering import RecurringConfusionSignal
from app.rag.retriever import CitationMetadata, RetrievedChunk
from app.rag.validators import split_sentences
from app.security.log_sanitizer import PIILeakageException
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall
from app.security.url_allowlist import OfficialSourceValidator, get_default_url_validator

logger = logging.getLogger("isd.loops.weekly.explainer_generator")


class ExplainerValidationError(ValueError):
    """Raised when a Canonical Explainer violates bullet cap, distinct official links, or compliance rules."""


class _LLMExplainerOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    topic_title: str = ""
    bullets: list[str] = Field(min_length=1, max_length=6)


@dataclass(slots=True)
class CanonicalExplainerDraftResult:
    """Validated STAGED Canonical Explainer verified by `ReviewerAgent` and code guards."""

    explainer_record: ExplainerRecord
    evidence_quotes: list[str]
    review_verdict: ReviewVerdict
    retry_attempts: int = 0
    telemetry: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.explainer_record.to_dict(),
            "reviewer_verdict": self.review_verdict.verdict,
            "reviewer_flags": list(self.review_verdict.flags),
            "retry_attempts": self.retry_attempts,
            "telemetry": dict(self.telemetry),
        }


_EXPLAINER_SYSTEM_PROMPT = """You are the Official Facts-Only Canonical Explainer Synthesizer for Groww's Investment Support Desk.
Write a crisp 4 to 6 bullet factual explainer clarifying the recurring investor confusion using ONLY `evidence_quotes`.
Mandatory Rules:
1. FACTS-ONLY: Zero buy/sell/invest advice, zero scheme comparisons, zero return/CAGR projections.
2. STRICT NUMERIC ENTAILMENT: Every percentage, Rs. amount, day count, or T+N cycle MUST appear verbatim in `evidence_quotes`.
3. BREVITY: Return 4 to 6 clear single-sentence factual bullets in JSON:
   {"topic_title": "...", "bullets": ["Bullet 1.", "Bullet 2.", ...]}.
"""

# Curated complementary official source pairs per topic key so 2 distinct official corpus URLs are always matched
_TOPIC_COMPLEMENTARY_QUERIES: dict[str, tuple[str, str]] = {
    "general::exit_load_ter_stamp_duty": (
        "AMFI mutual fund exit load stamp duty 0.005% NAV cut-off timings",
        "Groww official pricing zero commission direct mutual fund DP charges",
    ),
    "general::rekyc_verification": (
        "Groww Help Center KYC verification Re-KYC account onboarding",
        "AMFI Know Your Customer KYC Central KYC CKYC KRA requirements",
    ),
    "general::upi_autopay_sip": (
        "Groww Help Center UPI mandate autopay SIP payment troubleshooting",
        "AMFI NAV cut-off timings mutual fund purchase realization",
    ),
    "general::redemption_settlement": (
        "Groww Help Center mutual fund redemption settlement T+1 T+2 wallet withdrawals",
        "SEBI secondary market T+1 rolling settlement guidelines",
    ),
    "general::capital_gains_cas": (
        "Groww Help Center capital gains statements CAS tax proof downloads",
        "AMFI frequently asked questions mutual funds SIPs taxation",
    ),
    "general::onboarding": (
        "Groww Help Center demat mutual fund account opening guide",
        "Groww Help Center KYC verification onboarding",
    ),
    "general::equity_execution_t1": (
        "Groww Help Center equity order execution T+1 delivery IPO UPI mandates",
        "SEBI secondary market T+1 rolling settlement IPO ASBA guidelines",
    ),
}


def _extract_clean_prose_sentences(chunks: list[RetrievedChunk], *, max_bullets: int = 5) -> list[str]:
    """
    Deterministically extracts clean, non-table, non-heading factual sentences directly from
    retrieved official corpus chunks so 100% of numbers and claims are verbatim entailed.
    """
    bullets: list[str] = []
    seen_norm: set[str] = set()

    for ch in chunks:
        for raw_line in ch.chunk_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            # Skip synthetic chunk header prefixes, markdown headings, and pipe tables
            if (
                line.startswith("#")
                or line.startswith("|")
                or " | Section: " in line
                or line.startswith("Document:")
                or line.startswith("Scheme:")
                or line.startswith("Stock:")
            ):
                continue
            cleaned_line = re.sub(r"^[-*•]\s+", "", line)
            cleaned_line = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned_line).strip()

            for sent in split_sentences(cleaned_line):
                s = sent.strip()
                if len(s) < 28 or len(s) > 220:
                    continue
                if s.startswith("|") or "---" in s:
                    continue
                if not s.endswith((".", "!", "?")):
                    s = f"{s}."
                norm = re.sub(r"\s+", " ", s.lower())
                if norm in seen_norm:
                    continue
                seen_norm.add(norm)
                bullets.append(s)
                if len(bullets) >= max_bullets:
                    return bullets

    return bullets


class ExplainerGeneratorAgent:
    """
    Weekly Loop Agent — Canonical Factual Explainer Generator (`explainer_generator.py`):
      1. Identifies the top recurring product/fee confusion from Play Store clusters (and FAQ spikes).
      2. Queries Tier-2 Official Corpus via `AgenticRAGAgent.search_official_corpus` to gather
         grounded evidence across **exact 2 distinct allowlisted official corpus sources**.
      3. Synthesizes `<= 6` facts-only bullets (`1 <= len(bullets) <= 6`).
      4. Passes candidate bullets + evidence quotes through `ReviewerAgent` (`temperature=0.0`)
         for SEBI/AMFI compliance and strict numeric entailment verification (max 2 retries).
      5. Produces a `STAGED` `ExplainerRecord` (never promoted to Tier-1 until human approval).
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        rag_agent: AgenticRAGAgent | None = None,
        reviewer: ReviewerAgent | None = None,
        model_router: ModelRouter | None = None,
        pii_firewall: PIIFirewall | None = None,
        url_validator: OfficialSourceValidator | None = None,
        session_factory: async_sessionmaker[AsyncSession] | Any | None = None,
        corpus_manifest: dict[str, Any] | None = None,
        enable_llm_synthesis: bool = True,
    ) -> None:
        self._settings = settings or get_settings()
        self._firewall = pii_firewall or get_default_pii_firewall()
        self._validator = url_validator or get_default_url_validator()
        self._manifest = corpus_manifest if corpus_manifest is not None else load_corpus_manifest()
        self._model_router = model_router
        self._session_factory = session_factory
        self._enable_llm = enable_llm_synthesis

        resolved_sf = (
            session_factory()
            if callable(session_factory) and not isinstance(session_factory, async_sessionmaker)
            else session_factory
        )
        self._rag_agent = rag_agent or AgenticRAGAgent(
            settings=self._settings,
            model_router=model_router,
            pii_firewall=self._firewall,
            url_validator=self._validator,
            session_factory=resolved_sf,
            corpus_manifest=self._manifest,
            enable_llm_synthesis=enable_llm_synthesis,
        )
        self._reviewer = reviewer or ReviewerAgent(
            settings=self._settings,
            model_router=model_router,
            pii_firewall=self._firewall,
            url_validator=self._validator,
            corpus_manifest=self._manifest,
            enable_llm_review=enable_llm_synthesis,
        )
        self._allowed_corpus_urls = self._build_corpus_url_set()

    def _build_corpus_url_set(self) -> set[str]:
        urls: set[str] = set()
        for section in ("mutual_funds", "stocks", "regulatory_docs", "platform_support_docs"):
            for entry in self._manifest.get(section, []):
                u = entry.get("url")
                if u:
                    urls.add(self._validator.validate_citation_url(str(u)).normalized_url)
        return urls

    async def generate_explainer(
        self,
        *,
        confusion: RecurringConfusionSignal,
        weekly_run_id: uuid.UUID | None = None,
        surfaced_faq_spikes: list[FAQSpikeSignal] | None = None,
        session: AsyncSession | None = None,
    ) -> CanonicalExplainerDraftResult:
        start = time.perf_counter()
        max_bullets = min(6, max(1, int(self._settings.max_explainer_bullets)))

        # Step 1: Tier-2 Official Corpus Retrieval across 2 distinct official sources
        selected_chunks, source_1, source_2 = await self._retrieve_two_distinct_official_sources(
            confusion=confusion,
            spikes=surfaced_faq_spikes or [],
            session=session,
        )
        evidence_quotes = [c.chunk_text for c in selected_chunks]

        # Deterministic baseline bullets (100% verbatim-grounded in `selected_chunks`)
        deterministic_bullets = _extract_clean_prose_sentences(
            selected_chunks,
            max_bullets=min(5, max_bullets),
        )
        if not deterministic_bullets:
            raise ExplainerValidationError(
                f"Failed to extract grounded factual bullets from official corpus for '{confusion.topic_key}'."
            )

        topic_title = self._firewall.scrub(confusion.topic_title.strip()).sanitized_text
        candidate_bullets = list(deterministic_bullets)
        prompt_tokens = 0
        completion_tokens = 0
        synth_backend = "deterministic_tier2_rag"

        # Step 2: Optional LLM synthesis + Reviewer Agent SEBI/AMFI compliance loop (max 2 retries)
        primary_cit_payload = CitationPayload(
            source_id=source_1.source_id,
            title=source_1.title,
            url=source_1.url,
            last_checked_at=source_1.last_checked_at,
            authority_type=source_1.authority_type,
        )

        verdict: ReviewVerdict | None = None
        revision_feedback: str | None = None
        retries_used = 0

        for attempt in range(3):
            if self._enable_llm and self._model_router is not None and attempt < 2:
                llm_title, llm_bullets, llm_tel = await self._try_llm_explainer(
                    topic_title=topic_title,
                    confusion=confusion,
                    evidence_quotes=evidence_quotes,
                    max_bullets=max_bullets,
                    revision_feedback=revision_feedback,
                )
                prompt_tokens += int(llm_tel.get("prompt_tokens", 0))
                completion_tokens += int(llm_tel.get("completion_tokens", 0))
                if llm_bullets:
                    candidate_bullets = llm_bullets[:max_bullets]
                    if llm_title:
                        topic_title = llm_title
                    synth_backend = "model_router"
            else:
                # Final deterministic safety fallback on attempt 2 (or offline mode)
                candidate_bullets = list(deterministic_bullets[:max_bullets])
                if attempt == 2:
                    synth_backend = "deterministic_tier2_rag_fallback"

            draft_for_review = RAGDraftResult(
                coverage_status="COVERED_CORPUS",
                retrieval_mode="CORPUS",
                draft_sentences=candidate_bullets,
                primary_citation=primary_cit_payload,
                evidence_quotes=evidence_quotes,
                attempted_docs=[source_1.title, source_2.title],
                retrieval_iterations=1,
                tier2_searches_executed=1,
            )
            verdict = await self._reviewer.review_draft(
                draft=draft_for_review,
                intent="APP_CONFUSION",
                is_policy_refusal=False,
                revision_attempt=0 if attempt < 2 else 1,
            )
            rev_tel = verdict.telemetry or {}
            prompt_tokens += int(rev_tel.get("prompt_tokens", 0))
            completion_tokens += int(rev_tel.get("completion_tokens", 0))

            if verdict.verdict == "APPROVED_FOR_QUEUE":
                retries_used = attempt
                break

            revision_feedback = verdict.revision_instruction or verdict.compliance_notes
            retries_used = attempt + 1

        # Guarantee final compliance pass if LLM attempts failed review
        if verdict is None or verdict.verdict != "APPROVED_FOR_QUEUE":
            candidate_bullets = list(deterministic_bullets[:max_bullets])
            fallback_draft = RAGDraftResult(
                coverage_status="COVERED_CORPUS",
                retrieval_mode="CORPUS",
                draft_sentences=candidate_bullets,
                primary_citation=primary_cit_payload,
                evidence_quotes=evidence_quotes,
                attempted_docs=[source_1.title, source_2.title],
            )
            verdict = await self._reviewer.review_draft(
                draft=fallback_draft,
                intent="APP_CONFUSION",
                is_policy_refusal=False,
                revision_attempt=1,
            )
            if verdict.verdict != "APPROVED_FOR_QUEUE":
                raise ExplainerValidationError(
                    f"Canonical Explainer failed Reviewer compliance check: {verdict.compliance_notes}"
                )

        # Step 3: Code-level hard assertions (`1 <= bullets <= 6`, 2 distinct allowlisted corpus URLs, Zero-PII)
        self._validate_staged_explainer(
            topic_title=topic_title,
            bullets=candidate_bullets,
            source_1=source_1,
            source_2=source_2,
            max_bullets=max_bullets,
        )

        record = ExplainerRecord(
            explainer_id=uuid.uuid4(),
            weekly_run_id=weekly_run_id,
            topic_key=confusion.topic_key,
            topic_title=topic_title,
            bullets=candidate_bullets,
            source_link_1=source_1,
            source_link_2=source_2,
            status="STAGED",
            reuse_count=0,
            embedding=None,
            activated_at=None,
            compliance_notes=verdict.compliance_notes,
        )

        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return CanonicalExplainerDraftResult(
            explainer_record=record,
            evidence_quotes=evidence_quotes,
            review_verdict=verdict,
            retry_attempts=retries_used,
            telemetry={
                "latency_ms": elapsed_ms,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "backend": synth_backend,
                "reviewer_verdict": verdict.verdict,
            },
        )

    async def _retrieve_two_distinct_official_sources(
        self,
        *,
        confusion: RecurringConfusionSignal,
        spikes: list[FAQSpikeSignal],
        session: AsyncSession | None,
    ) -> tuple[list[RetrievedChunk], CitationMetadata, CitationMetadata]:
        is_general_topic = confusion.topic_key.startswith("general::")
        primary_chunks, _ = await self._rag_agent.search_official_corpus(
            confusion.rag_query,
            top_k=6,
            session=session,
        )
        if is_general_topic:
            primary_chunks = [
                c for c in primary_chunks if c.asset_type in ("REGULATORY", "PLATFORM_SUPPORT")
            ]

        # Run complementary regulatory + platform queries to ensure >= 2 distinct official corpus docs
        comp_pair = _TOPIC_COMPLEMENTARY_QUERIES.get(
            confusion.topic_key,
            (
                "AMFI Investor Corner mutual fund exit load expense ratio KYC FAQs",
                "Groww Help Center official pricing KYC SIP redemption troubleshooting",
            ),
        )
        comp_chunks_a, _ = await self._rag_agent.search_official_corpus(
            comp_pair[0],
            asset_type="REGULATORY" if is_general_topic and ("AMFI" in comp_pair[0] or "SEBI" in comp_pair[0]) else None,
            top_k=4,
            session=session,
        )
        comp_chunks_b, _ = await self._rag_agent.search_official_corpus(
            comp_pair[1],
            asset_type="PLATFORM_SUPPORT" if is_general_topic and "Groww" in comp_pair[1] else None,
            top_k=4,
            session=session,
        )

        # Prioritize complementary official docs (e.g. Groww Help + AMFI/SEBI) followed by primary query hits
        ordered_pool: list[RetrievedChunk] = []
        seen_chunk_ids: set[uuid.UUID] = set()
        for ch in [*comp_chunks_a[:2], *comp_chunks_b[:2], *primary_chunks, *comp_chunks_a[2:], *comp_chunks_b[2:]]:
            if ch.chunk_id not in seen_chunk_ids:
                seen_chunk_ids.add(ch.chunk_id)
                ordered_pool.append(ch)

        if not ordered_pool:
            raise ExplainerValidationError("Official corpus returned 0 chunks for explainer synthesis.")

        # Select top 2 distinct official sources verified against allowlist + corpus registry
        distinct_sources: list[CitationMetadata] = []
        seen_urls: set[str] = set()
        seen_source_ids: set[str] = set()

        for ch in ordered_pool:
            norm_url = self._validator.validate_citation_url(ch.source_url).normalized_url
            if self._allowed_corpus_urls and norm_url not in self._allowed_corpus_urls:
                continue
            sid = str(ch.source_id)
            if norm_url in seen_urls or sid in seen_source_ids:
                continue
            seen_urls.add(norm_url)
            seen_source_ids.add(sid)
            distinct_sources.append(
                CitationMetadata(
                    source_id=sid,
                    title=ch.source_title,
                    url=norm_url,
                    last_checked_at=ch.last_checked_at.isoformat(),
                    authority_type=ch.authority_type,
                )
            )
            if len(distinct_sources) == 2:
                break

        if len(distinct_sources) < 2:
            # Fallback scan over Regulatory & Platform Support corpus if narrow query yielded 1 source
            reg_chunks, _ = await self._rag_agent.search_official_corpus(
                "AMFI SEBI investor corner mutual fund rules settlement KYC exit load",
                asset_type="REGULATORY",
                top_k=4,
                session=session,
            )
            for ch in reg_chunks:
                norm_url = self._validator.validate_citation_url(ch.source_url).normalized_url
                sid = str(ch.source_id)
                if norm_url not in seen_urls and sid not in seen_source_ids:
                    distinct_sources.append(
                        CitationMetadata(
                            source_id=sid,
                            title=ch.source_title,
                            url=norm_url,
                            last_checked_at=ch.last_checked_at.isoformat(),
                            authority_type=ch.authority_type,
                        )
                    )
                    ordered_pool.append(ch)
                    if len(distinct_sources) == 2:
                        break

        if len(distinct_sources) < 2:
            raise ExplainerValidationError(
                "Canonical Explainer requires exact 2 distinct official sources; fewer than 2 matched."
            )

        target_urls = {distinct_sources[0].url, distinct_sources[1].url}
        focused_chunks = [c for c in ordered_pool if c.source_url in target_urls][:6]
        return focused_chunks or ordered_pool[:4], distinct_sources[0], distinct_sources[1]

    async def _try_llm_explainer(
        self,
        *,
        topic_title: str,
        confusion: RecurringConfusionSignal,
        evidence_quotes: list[str],
        max_bullets: int,
        revision_feedback: str | None,
    ) -> tuple[str | None, list[str], dict[str, Any]]:
        assert self._model_router is not None
        try:
            rev_note = f"\nReviewer Compliance Correction Required: {revision_feedback}\n" if revision_feedback else ""
            user_prompt = (
                f"Confusion Topic: {topic_title} ({confusion.topic_key})\n"
                f"Max Bullets: {max_bullets}\n"
                f"{rev_note}\n"
                f"Evidence Quotes from Official Sources:\n"
                + "\n---\n".join(evidence_quotes[:5])
            )
            parsed, tel = await self._model_router.complete_structured(
                "explainer_generator",
                [{"role": "user", "content": user_prompt}],
                _LLMExplainerOutput,
                system_prompt=_EXPLAINER_SYSTEM_PROMPT,
            )
            cleaned_bullets: list[str] = []
            for raw_b in parsed.bullets[:max_bullets]:
                txt = re.sub(r"^[-*•\d.)]+\s*", "", str(raw_b).strip())
                txt = self._firewall.scrub(txt).sanitized_text
                if len(txt) >= 15:
                    if not txt.endswith((".", "!", "?")):
                        txt = f"{txt}."
                    cleaned_bullets.append(txt)

            clean_title = (
                self._firewall.scrub(parsed.topic_title.strip()).sanitized_text[:140]
                if parsed.topic_title and len(parsed.topic_title.strip()) >= 10
                else None
            )
            return (
                clean_title,
                cleaned_bullets,
                {
                    "prompt_tokens": tel.prompt_tokens,
                    "completion_tokens": tel.completion_tokens,
                },
            )
        except PIILeakageException:
            raise
        except (ModelRouterError, httpx.HTTPError, ValueError, KeyError, OSError) as exc:
            logger.info(
                "Explainer LLM unavailable (%s); falling back to deterministic Tier-2 corpus extraction.",
                exc.__class__.__name__,
            )
            return None, [], {}

    def _validate_staged_explainer(
        self,
        *,
        topic_title: str,
        bullets: list[str],
        source_1: CitationMetadata,
        source_2: CitationMetadata,
        max_bullets: int,
    ) -> None:
        if not (1 <= len(bullets) <= max_bullets):
            raise ExplainerValidationError(
                f"Canonical Explainer requires 1..{max_bullets} bullets; got {len(bullets)}."
            )
        u1 = self._validator.validate_citation_url(source_1.url).normalized_url
        u2 = self._validator.validate_citation_url(source_2.url).normalized_url
        if u1 == u2 or source_1.source_id == source_2.source_id:
            raise ExplainerValidationError(
                "Canonical Explainer requires exact 2 distinct allowlisted official links."
            )
        if self._allowed_corpus_urls:
            for url_val in (u1, u2):
                if url_val not in self._allowed_corpus_urls:
                    raise ExplainerValidationError(
                        f"Explainer source URL '{url_val}' is not registered in official corpus."
                    )

        for idx, txt in enumerate([topic_title, *bullets]):
            scan = self._firewall.scan(txt)
            if scan.contains_pii:
                raise PIILeakageException(
                    boundary="canonical_explainer_validator",
                    field_name="topic_title" if idx == 0 else f"bullets[{idx - 1}]",
                    categories=scan.detected_categories,
                )
