from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
import logging
import re
import time
from typing import Any, Literal
import uuid

from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.config import (
    Settings,
    get_settings,
    load_corpus_manifest,
    load_model_routing_manifest,
)
from app.db.models import CanonicalExplainer, DocumentChunk, Source
from app.db.session import get_async_session_factory
from app.llm.model_router import ModelRouter
from app.rag.embeddings import cosine_similarity, embed_texts_resilient
from app.rag.ingestion import estimate_token_count
from app.rag.live_market import (
    LiveMarketDataService,
    LiveQuoteResult,
    UnknownMarketEntityError,
    get_default_live_market_service,
)
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall
from app.security.url_allowlist import (
    OfficialSourceValidator,
    get_default_url_validator,
)

logger = logging.getLogger("isd.rag.retriever")

RetrievalStrategy = Literal["STATIC_RAG", "LIVE_SCRAPE", "HYBRID"]
CoverageStatus = Literal[
    "COVERED_CANONICAL",
    "COVERED_CORPUS",
    "COVERED_LIVE_FETCH",
    "COVERED_HYBRID",
    "NOT_COVERED",
]
RetrievalMode = Literal[
    "CANONICAL_REUSE",
    "CORPUS",
    "LIVE_FETCH",
    "HYBRID",
    "FALLBACK",
]

# Acronym dictionary for Iteration-2 Bounded Self-Correction query expansion
_ACRONYM_EXPANSIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bTER\b", re.IGNORECASE), "TER (Total Expense Ratio)"),
    (re.compile(r"\bNAV\b", re.IGNORECASE), "NAV (Net Asset Value)"),
    (re.compile(r"\bSIP\b", re.IGNORECASE), "SIP (Systematic Investment Plan)"),
    (re.compile(r"\bELSS\b", re.IGNORECASE), "ELSS (Equity Linked Savings Scheme Section 80C 3-year lock-in)"),
    (re.compile(r"\bCAS\b", re.IGNORECASE), "CAS (Consolidated Account Statement)"),
    (re.compile(r"\bASBA\b", re.IGNORECASE), "ASBA (Application Supported by Blocked Amount)"),
    (re.compile(r"\bDP\b", re.IGNORECASE), "DP (Depository Participant CDSL)"),
    (re.compile(r"\bCDSL\b", re.IGNORECASE), "CDSL (Central Depository Services Limited Demat)"),
    (re.compile(r"\bCKYC\b", re.IGNORECASE), "CKYC (Central Know Your Customer KRA)"),
    (re.compile(r"\bKRA\b", re.IGNORECASE), "KRA (KYC Registration Agency)"),
    (re.compile(r"\bBAF\b", re.IGNORECASE), "BAF (Balanced Advantage Fund)"),
    (re.compile(r"\bLTCG\b", re.IGNORECASE), "LTCG (Long-Term Capital Gains)"),
    (re.compile(r"\bSTCG\b", re.IGNORECASE), "STCG (Short-Term Capital Gains)"),
    (re.compile(r"\bISIN\b", re.IGNORECASE), "ISIN (International Securities Identification Number)"),
    (re.compile(r"\bAMC\b", re.IGNORECASE), "AMC (Asset Management Company / Annual Maintenance Charge)"),
)

_LIVE_PRICE_PATTERN = re.compile(
    r"\b(?:current\s+nav|latest\s+(?:amfi\s+)?nav|today'?s\s+(?:latest\s+)?nav|"
    r"live\s+(?:market\s+|share\s+|stock\s+)?(?:price|quote|nav)|"
    r"current\s+(?:share|stock|market)\s+price|share\s+price\s+(?:of|right\s+now|today)|"
    r"stock\s+price\s+(?:of|right\s+now|today)|right\s+now|last\s+trade|rupee\s+quote)\b",
    re.IGNORECASE,
)

_STATIC_FACT_PATTERN = re.compile(
    r"\b(?:exit\s+load|expense\s+ratio|\bter\b|minimum\s+sip|min\s+sip|lock[\s-]?in|"
    r"benchmark|riskometer|stamp\s+duty|cut[\s-]?off|afternoon\s+deadline|"
    r"\bisin\b|sector|industry\s+vertical|bse\s+code|nse\s+(?:ticker|symbol|exchange)|"
    r"kyc|re[\s-]?kyc|autopay|upi\s+mandate|redemption|withdrawal|capital\s+gains|"
    r"statement|\bcas\b|dp\s+charges?|brokerage|video\s+kyc|account\s+activation|"
    r"t\+1|t\+2|cdsl|order\s+in\s+progress|penalty)\b",
    re.IGNORECASE,
)

_WORD_RE = re.compile(r"[a-z0-9]+(?:\+[0-9]+)?")

# Non-discriminative words ignored when checking factual domain overlap during sufficiency grading
_GENERIC_QUERY_WORDS: frozenset[str] = frozenset(
    {
        "a",
        "about",
        "after",
        "all",
        "amount",
        "an",
        "and",
        "any",
        "app",
        "apply",
        "are",
        "as",
        "at",
        "before",
        "between",
        "by",
        "can",
        "code",
        "current",
        "day",
        "days",
        "details",
        "did",
        "do",
        "does",
        "for",
        "from",
        "get",
        "give",
        "groww",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "india",
        "indian",
        "inr",
        "into",
        "is",
        "it",
        "its",
        "latest",
        "long",
        "many",
        "market",
        "me",
        "money",
        "month",
        "monthly",
        "much",
        "must",
        "my",
        "new",
        "now",
        "number",
        "of",
        "offered",
        "on",
        "open",
        "opening",
        "or",
        "per",
        "plan",
        "please",
        "price",
        "rate",
        "right",
        "rs",
        "rupee",
        "show",
        "still",
        "tell",
        "that",
        "the",
        "their",
        "there",
        "they",
        "this",
        "time",
        "to",
        "today",
        "under",
        "up",
        "using",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "window",
        "with",
        "within",
        "year",
        "years",
        "yesterday",
        "yet",
    }
)


@dataclass(frozen=True, slots=True)
class CitationMetadata:
    source_id: str
    title: str
    url: str
    last_checked_at: str
    authority_type: str = "GROWW_OFFICIAL"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CanonicalExplainerHit:
    explainer_id: uuid.UUID
    topic_key: str | None
    topic_title: str
    bullets: list[str]
    semantic_score: float
    lexical_score: float
    combined_score: float
    primary_source: CitationMetadata
    secondary_source: CitationMetadata
    reuse_count: int

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["explainer_id"] = str(self.explainer_id)
        return payload


@dataclass(slots=True)
class RetrievedChunk:
    chunk_id: uuid.UUID
    source_id: uuid.UUID
    source_title: str
    source_url: str
    authority_type: str
    asset_type: str
    entity_slug: str | None
    fact_category: str | None
    last_checked_at: date
    chunk_text: str
    token_count: int
    rrf_score: float
    dense_similarity: float = 0.0
    lexical_score: float = 0.0
    dense_rank: int | None = None
    lexical_rank: int | None = None
    metadata_json: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": str(self.chunk_id),
            "source_id": str(self.source_id),
            "source_title": self.source_title,
            "source_url": self.source_url,
            "authority_type": self.authority_type,
            "asset_type": self.asset_type,
            "entity_slug": self.entity_slug,
            "fact_category": self.fact_category,
            "last_checked_at": self.last_checked_at.isoformat(),
            "chunk_text": self.chunk_text,
            "token_count": self.token_count,
            "rrf_score": round(self.rrf_score, 6),
            "dense_similarity": round(self.dense_similarity, 4),
            "lexical_score": round(self.lexical_score, 4),
            "dense_rank": self.dense_rank,
            "lexical_rank": self.lexical_rank,
        }


@dataclass(slots=True)
class RetrievalResult:
    query: str
    executed_strategy: RetrievalStrategy
    coverage_status: CoverageStatus
    retrieval_mode: RetrievalMode
    chunks: list[RetrievedChunk] = field(default_factory=list)
    canonical_hit: CanonicalExplainerHit | None = None
    live_quote: LiveQuoteResult | None = None
    primary_citation: CitationMetadata | None = None
    evidence_quotes: list[str] = field(default_factory=list)
    attempted_docs: list[str] = field(default_factory=list)
    supported_categories: list[dict[str, Any]] = field(default_factory=list)
    reused_explainer_id: uuid.UUID | None = None
    tier1_checked: bool = False
    tier2_searches_executed: int = 0
    live_calls_executed: int = 0
    retrieval_iterations: int = 1
    reformulated_query: str | None = None
    total_context_tokens: int = 0
    latency_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "executed_strategy": self.executed_strategy,
            "coverage_status": self.coverage_status,
            "retrieval_mode": self.retrieval_mode,
            "chunks": [c.to_dict() for c in self.chunks],
            "canonical_hit": self.canonical_hit.to_dict() if self.canonical_hit else None,
            "live_quote": dict(self.live_quote) if self.live_quote is not None else None,
            "primary_citation": self.primary_citation.to_dict() if self.primary_citation else None,
            "evidence_quotes": self.evidence_quotes,
            "attempted_docs": self.attempted_docs,
            "supported_categories": self.supported_categories,
            "reused_explainer_id": str(self.reused_explainer_id) if self.reused_explainer_id else None,
            "tier1_checked": self.tier1_checked,
            "tier2_searches_executed": self.tier2_searches_executed,
            "live_calls_executed": self.live_calls_executed,
            "retrieval_iterations": self.retrieval_iterations,
            "reformulated_query": self.reformulated_query,
            "total_context_tokens": self.total_context_tokens,
            "latency_ms": self.latency_ms,
        }


def expand_financial_acronyms(query: str) -> str:
    """Expands Indian mutual fund & equity market acronyms for Iteration-2 self-correction."""
    expanded = query
    for pattern, replacement in _ACRONYM_EXPANSIONS:
        if pattern.search(expanded) and replacement.lower() not in expanded.lower():
            expanded = pattern.sub(replacement, expanded, count=1)
    return expanded


def reciprocal_rank_fusion(
    ranked_id_lists: list[list[uuid.UUID]],
    *,
    rrf_k: int = 60,
) -> dict[uuid.UUID, float]:
    """
    Merges multiple ranked document/chunk ID lists using Reciprocal Rank Fusion:
      `RRF(d) = sum_{L} 1 / (k + rank_L(d))` (1-indexed ranks).
    """
    fused: dict[uuid.UUID, float] = {}
    for id_list in ranked_id_lists:
        for idx, item_id in enumerate(id_list):
            rank = idx + 1
            fused[item_id] = fused.get(item_id, 0.0) + (1.0 / (rrf_k + rank))
    return fused


def _extract_meaningful_query_terms(query: str) -> set[str]:
    tokens = _WORD_RE.findall(query.lower())
    return {t for t in tokens if len(t) >= 2 and t not in _GENERIC_QUERY_WORDS}


def _build_safe_tsquery_string(query: str) -> str:
    """Builds an OR-joined PostgreSQL plain lexical token string resilient to punctuation."""
    terms = _extract_meaningful_query_terms(query)
    if not terms:
        raw = [t for t in _WORD_RE.findall(query.lower()) if len(t) >= 2]
        terms = set(raw[:8])
    clean_terms = [re.sub(r"[^a-z0-9]", "", t) for t in sorted(terms)]
    clean_terms = [t for t in clean_terms if len(t) >= 2][:14]
    return " or ".join(clean_terms) if clean_terms else "mutual or fund"


class ManifestEntityResolver:
    """
    Deterministic zero-token entity & strategy analyzer over `config/corpus_manifest.yaml`
    used when `TwoTierAgenticRetriever` is called without pre-classified Orchestrator hints.
    """

    def __init__(self, corpus_manifest: dict[str, Any] | None = None) -> None:
        manifest = corpus_manifest if corpus_manifest is not None else load_corpus_manifest()
        self._supported_categories: list[dict[str, Any]] = list(
            manifest.get("supported_data_categories", [])
        )
        # Build (phrase_lower, asset_type, entity_slug) sorted longest-phrase-first
        candidates: list[tuple[str, str, str]] = []
        for mf in manifest.get("mutual_funds", []):
            slug = str(mf["entity_slug"])
            candidates.append((slug.lower(), "MUTUAL_FUND", slug))
            candidates.append((str(mf["title"]).lower(), "MUTUAL_FUND", slug))
            for alias in mf.get("aliases", []):
                candidates.append((str(alias).lower(), "MUTUAL_FUND", slug))

        for stk in manifest.get("stocks", []):
            slug = str(stk["entity_slug"])
            candidates.append((slug.lower(), "STOCK", slug))
            candidates.append((str(stk["title"]).lower(), "STOCK", slug))
            candidates.append((str(stk["ticker_nse"]).lower(), "STOCK", slug))
            candidates.append((str(stk["isin"]).lower(), "STOCK", slug))
            for alias in stk.get("aliases", []):
                candidates.append((str(alias).lower(), "STOCK", slug))

        self._patterns: list[tuple[re.Pattern[str], str, str]] = []
        seen: set[str] = set()
        for phrase, a_type, slug in sorted(candidates, key=lambda x: len(x[0]), reverse=True):
            p = phrase.strip()
            if len(p) < 2 or p in seen:
                continue
            seen.add(p)
            pat = re.compile(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z0-9])", re.IGNORECASE)
            self._patterns.append((pat, a_type, slug))

    @property
    def supported_categories(self) -> list[dict[str, Any]]:
        return list(self._supported_categories)

    def detect_entity(self, query: str) -> tuple[str | None, str | None]:
        """Returns `(asset_type, entity_slug)` if an official MF or Stock is mentioned."""
        q_low = query.lower()
        # Disambiguate "HDFC Bank" (STOCK) vs "HDFC ... Fund" (MUTUAL_FUND) cleanly via longest-phrase ordering
        for pat, asset_type, slug in self._patterns:
            if pat.search(q_low):
                return asset_type, slug
        return None, None

    def infer_strategy(self, query: str, asset_type: str | None, entity_slug: str | None) -> RetrievalStrategy:
        has_live = bool(_LIVE_PRICE_PATTERN.search(query))
        has_static = bool(_STATIC_FACT_PATTERN.search(query))
        if has_live and entity_slug and asset_type in ("MUTUAL_FUND", "STOCK"):
            if has_static:
                return "HYBRID"
            return "LIVE_SCRAPE"
        return "STATIC_RAG"

    @staticmethod
    def infer_fact_category(query: str) -> str | None:
        q = query.lower()
        if "exit load" in q or "redemption penalty" in q:
            return "exit_load"
        if "expense ratio" in q or re.search(r"\bter\b", q) or "dp charge" in q or "brokerage" in q:
            return "expense_ratio"
        if "minimum sip" in q or "min sip" in q or "lock-in" in q or "locked" in q:
            return "min_sip"
        if "kyc" in q and "video kyc" not in q:
            return "kyc"
        if "video kyc" in q or "account activation" in q or "account opening" in q:
            return "onboarding"
        if "autopay" in q or "upi mandate" in q or "order in progress" in q:
            return "payments"
        if "capital gains" in q or "tax statement" in q or re.search(r"\bcas\b", q):
            return "statements"
        if "cut-off" in q or "afternoon deadline" in q or "stamp duty" in q:
            return "exit_load"
        if "redemption" in q or "t+1" in q or "t+2" in q:
            return "redemption"
        return None


class TwoTierAgenticRetriever:
    """
    Two-Tier Tool-Routed Agentic RAG Retriever (detailed-architecture.md Section 4.3):
      - Path A (`STATIC_RAG`):
          1. Tier-1 Canonical Explainer Fast-Path (`status = ACTIVE`, `semantic_score >= 0.84` + relevance grader;
             short-circuits with `tier2_searches_executed = 0`).
          2. Tier-2 Hybrid Search (`pgvector` cosine + PostgreSQL `tsvector` lexical merged via RRF `k=60`,
             re-ranked to top-4 chunks bounded by `<= 1,500` tokens).
      - Path B (`LIVE_SCRAPE`): Dispatches `fetch_live_mf_nav` or `fetch_live_stock_quote` directly with 0 static search.
      - Path C (`HYBRID`): Executes Live Fetch + Tier-2 Hybrid Search concurrently via `asyncio.gather`.
      - Bounded Self-Correction: Max 2 iterations; expands acronyms & relaxes filters on Iteration 2;
        returns honest `attempted_docs` + 4 supported data categories when `NOT_COVERED`.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        model_router: ModelRouter | None = None,
        live_market_service: LiveMarketDataService | None = None,
        pii_firewall: PIIFirewall | None = None,
        url_validator: OfficialSourceValidator | None = None,
        corpus_manifest: dict[str, Any] | None = None,
        routing_manifest: dict[str, Any] | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._session_factory = session_factory or get_async_session_factory()
        self._firewall = pii_firewall or get_default_pii_firewall()
        self._validator = url_validator or get_default_url_validator()
        self._model_router = model_router or ModelRouter(
            settings=self._settings,
            pii_firewall=self._firewall,
        )
        self._live_market = live_market_service or LiveMarketDataService(
            corpus_manifest=corpus_manifest,
            url_validator=self._validator,
            session_factory=self._session_factory,
        )
        self._resolver = ManifestEntityResolver(corpus_manifest)

        chunk_cfg = (routing_manifest or load_model_routing_manifest()).get("chunking_defaults", {})
        self._top_k_chunks = int(chunk_cfg.get("top_k_reranked_chunks", 4))
        self._max_context_tokens = int(chunk_cfg.get("max_context_tokens", 1500))
        self._rrf_k = int(chunk_cfg.get("rrf_k", 60))
        self._tier1_threshold = float(
            self._settings.tier1_canonical_similarity_threshold
            or chunk_cfg.get("tier1_canonical_cosine_threshold", 0.84)
        )

    # --------------------------------------------------------------------------
    # Primary Tool-Routed Entrypoint
    # --------------------------------------------------------------------------
    async def retrieve(
        self,
        query: str,
        *,
        retrieval_strategy: RetrievalStrategy | None = None,
        asset_type: str | None = None,
        entity_slug: str | None = None,
        fact_category: str | None = None,
        session: AsyncSession | None = None,
        increment_canonical_reuse: bool = True,
    ) -> RetrievalResult:
        start = time.perf_counter()

        # Zero-PII check before any embedding or DB search
        scan = self._firewall.scan(query)
        if scan.contains_pii:
            from app.security.log_sanitizer import PIILeakageException

            raise PIILeakageException(
                boundary="rag_retriever_input",
                field_name="query",
                categories=scan.detected_categories,
            )

        detected_asset, detected_slug = self._resolver.detect_entity(query)
        resolved_asset = asset_type or detected_asset
        resolved_slug = entity_slug or detected_slug
        resolved_fact_cat = fact_category or self._resolver.infer_fact_category(query)
        strategy: RetrievalStrategy = retrieval_strategy or self._resolver.infer_strategy(
            query,
            resolved_asset,
            resolved_slug,
        )

        # ----------------------------------------------------------------------
        # Path B: Live Price / NAV Only (Zero static chunking overhead)
        # ----------------------------------------------------------------------
        if strategy == "LIVE_SCRAPE":
            quote_res = await self._execute_live_lookup(
                query=query,
                asset_type=resolved_asset,
                entity_slug=resolved_slug,
                session=session,
            )
            elapsed = round((time.perf_counter() - start) * 1000.0, 2)
            if quote_res is None:
                return RetrievalResult(
                    query=query,
                    executed_strategy="LIVE_SCRAPE",
                    coverage_status="NOT_COVERED",
                    retrieval_mode="FALLBACK",
                    attempted_docs=[
                        "AMFI Official Daily Mutual Fund NAV Feed (NAVAll.txt)",
                        "NSE India Official Equity Quote Page",
                    ],
                    supported_categories=self._resolver.supported_categories,
                    tier2_searches_executed=0,
                    live_calls_executed=0,
                    retrieval_iterations=1,
                    latency_ms=elapsed,
                )

            citation = self._citation_from_live_quote(quote_res)
            quote_sentence = self._format_live_evidence_quote(quote_res)
            return RetrievalResult(
                query=query,
                executed_strategy="LIVE_SCRAPE",
                coverage_status="COVERED_LIVE_FETCH",
                retrieval_mode="LIVE_FETCH",
                live_quote=quote_res,
                primary_citation=citation,
                evidence_quotes=[quote_sentence],
                attempted_docs=[quote_res.source_title],
                tier2_searches_executed=0,
                live_calls_executed=1,
                retrieval_iterations=1,
                total_context_tokens=estimate_token_count(quote_sentence),
                latency_ms=elapsed,
            )

        # ----------------------------------------------------------------------
        # Path C: Hybrid (Live Fetch + Tier-2 Hybrid Search concurrently)
        # ----------------------------------------------------------------------
        if strategy == "HYBRID":
            if session is not None:
                # Single caller transaction session cannot run concurrent SQL operations
                quote_res = await self._execute_live_lookup(
                    query=query,
                    asset_type=resolved_asset,
                    entity_slug=resolved_slug,
                    session=session,
                )
                static_res = await self._run_bounded_tier2_search(
                    query=query,
                    asset_type=resolved_asset,
                    entity_slug=resolved_slug,
                    fact_category=resolved_fact_cat,
                    session=session,
                )
            else:
                quote_res, static_res = await asyncio.gather(
                    self._execute_live_lookup(
                        query=query,
                        asset_type=resolved_asset,
                        entity_slug=resolved_slug,
                        session=None,
                    ),
                    self._run_bounded_tier2_search(
                        query=query,
                        asset_type=resolved_asset,
                        entity_slug=resolved_slug,
                        fact_category=resolved_fact_cat,
                        session=None,
                    ),
                )

            chunks, attempted_docs, tier2_calls, iterations, reformulated, is_sufficient = static_res
            elapsed = round((time.perf_counter() - start) * 1000.0, 2)

            if quote_res is not None:
                if quote_res.source_title not in attempted_docs:
                    attempted_docs.insert(0, quote_res.source_title)
                live_ev = self._format_live_evidence_quote(quote_res)
                chunk_evs = [c.chunk_text for c in chunks]
                primary_cit = (
                    self._citation_from_chunk(chunks[0])
                    if chunks
                    else self._citation_from_live_quote(quote_res)
                )
                ctx_tokens = estimate_token_count(live_ev) + sum(c.token_count for c in chunks)
                return RetrievalResult(
                    query=query,
                    executed_strategy="HYBRID",
                    coverage_status="COVERED_HYBRID" if is_sufficient else "COVERED_LIVE_FETCH",
                    retrieval_mode="HYBRID" if is_sufficient else "LIVE_FETCH",
                    chunks=chunks if is_sufficient else [],
                    live_quote=quote_res,
                    primary_citation=primary_cit,
                    evidence_quotes=[live_ev, *(chunk_evs if is_sufficient else [])],
                    attempted_docs=attempted_docs,
                    tier2_searches_executed=tier2_calls,
                    live_calls_executed=1,
                    retrieval_iterations=iterations,
                    reformulated_query=reformulated,
                    total_context_tokens=ctx_tokens,
                    latency_ms=elapsed,
                )

            # Fallback if live entity wasn't resolved
            strategy = "STATIC_RAG"

        # ----------------------------------------------------------------------
        # Path A: Static / Troubleshooting / Policy / Fee
        #   Step 1 -> Tier-1 Canonical Explainer Fast-Path
        # ----------------------------------------------------------------------
        tier1_hits = await self.search_canonical_explainers(
            query,
            top_k=3,
            entity_slug=resolved_slug,
            session=session,
        )
        if tier1_hits:
            best_hit = tier1_hits[0]
            if best_hit.semantic_score >= self._tier1_threshold and self._grade_tier1_relevance(
                query=query,
                hit=best_hit,
                entity_slug=resolved_slug,
            ):
                if increment_canonical_reuse:
                    await self._increment_explainer_reuse(best_hit.explainer_id, session=session)
                    best_hit.reuse_count += 1

                elapsed = round((time.perf_counter() - start) * 1000.0, 2)
                bullet_tokens = sum(estimate_token_count(b) for b in best_hit.bullets)
                return RetrievalResult(
                    query=query,
                    executed_strategy="STATIC_RAG",
                    coverage_status="COVERED_CANONICAL",
                    retrieval_mode="CANONICAL_REUSE",
                    canonical_hit=best_hit,
                    primary_citation=best_hit.primary_source,
                    evidence_quotes=list(best_hit.bullets),
                    attempted_docs=[f"Canonical Explainer: {best_hit.topic_title}"],
                    reused_explainer_id=best_hit.explainer_id,
                    tier1_checked=True,
                    tier2_searches_executed=0,
                    live_calls_executed=0,
                    retrieval_iterations=1,
                    total_context_tokens=bullet_tokens,
                    latency_ms=elapsed,
                )

        #   Step 2 -> Tier-2 Hybrid Search (pgvector + tsvector RRF) + Bounded Self-Correction
        chunks, attempted_docs, tier2_calls, iterations, reformulated, is_sufficient = (
            await self._run_bounded_tier2_search(
                query=query,
                asset_type=resolved_asset,
                entity_slug=resolved_slug,
                fact_category=resolved_fact_cat,
                session=session,
            )
        )
        elapsed = round((time.perf_counter() - start) * 1000.0, 2)

        if not is_sufficient or not chunks:
            return RetrievalResult(
                query=query,
                executed_strategy="STATIC_RAG",
                coverage_status="NOT_COVERED",
                retrieval_mode="FALLBACK",
                chunks=[],
                primary_citation=None,
                evidence_quotes=[],
                attempted_docs=attempted_docs,
                supported_categories=self._resolver.supported_categories,
                tier1_checked=True,
                tier2_searches_executed=tier2_calls,
                live_calls_executed=0,
                retrieval_iterations=iterations,
                reformulated_query=reformulated,
                total_context_tokens=0,
                latency_ms=elapsed,
            )

        primary_cit = self._citation_from_chunk(chunks[0])
        return RetrievalResult(
            query=query,
            executed_strategy="STATIC_RAG",
            coverage_status="COVERED_CORPUS",
            retrieval_mode="CORPUS",
            chunks=chunks,
            primary_citation=primary_cit,
            evidence_quotes=[c.chunk_text for c in chunks],
            attempted_docs=attempted_docs,
            tier1_checked=True,
            tier2_searches_executed=tier2_calls,
            live_calls_executed=0,
            retrieval_iterations=iterations,
            reformulated_query=reformulated,
            total_context_tokens=sum(c.token_count for c in chunks),
            latency_ms=elapsed,
        )

    # --------------------------------------------------------------------------
    # Tool 1: Tier-1 Canonical Explainers Search
    # --------------------------------------------------------------------------
    async def search_canonical_explainers(
        self,
        query: str,
        *,
        top_k: int = 3,
        entity_slug: str | None = None,
        session: AsyncSession | None = None,
    ) -> list[CanonicalExplainerHit]:
        """Hybrid search over `canonical_explainers` where `status = 'ACTIVE'`."""
        emb_res = await embed_texts_resilient(
            [query],
            model_router=self._model_router,
            pii_firewall=self._firewall,
        )
        query_vec = emb_res.embeddings[0]
        q_terms = _extract_meaningful_query_terms(query)

        active_session, owns_session = await self._acquire_session(session)
        try:
            stmt = (
                select(CanonicalExplainer)
                .options(
                    selectinload(CanonicalExplainer.source_link_1),
                    selectinload(CanonicalExplainer.source_link_2),
                )
                .where(CanonicalExplainer.status == "ACTIVE")
            )
            rows = (await active_session.execute(stmt)).scalars().all()
        finally:
            if owns_session:
                await active_session.close()

        if not rows:
            return []

        hits: list[CanonicalExplainerHit] = []
        for row in rows:
            if row.embedding is not None:
                vec_list = [float(x) for x in row.embedding]
                raw_cos = cosine_similarity(query_vec, vec_list)
            else:
                fallback_emb = await embed_texts_resilient(
                    [f"{row.topic_title} {' '.join(row.bullets)}"],
                    model_router=self._model_router,
                    pii_firewall=self._firewall,
                )
                raw_cos = cosine_similarity(query_vec, fallback_emb.embeddings[0])

            if emb_res.backend == "deterministic_hash_768":
                from app.rag.embeddings import compute_deterministic_embedding

                title_cos = cosine_similarity(
                    query_vec,
                    compute_deterministic_embedding(f"{row.topic_key or ''} {row.topic_title}"),
                )
                bullet_cos = max(
                    (cosine_similarity(query_vec, compute_deterministic_embedding(b)) for b in row.bullets),
                    default=0.0,
                )
                raw_cos = max(raw_cos, title_cos, bullet_cos)

            explainer_text = f"{row.topic_key or ''} {row.topic_title} {' '.join(row.bullets)}".lower()
            exp_terms = _extract_meaningful_query_terms(explainer_text)
            if q_terms:
                overlap_ratio = len(q_terms & exp_terms) / len(q_terms)
            else:
                overlap_ratio = 0.0

            # Calibrated hybrid semantic score: vector cosine reinforced when high lexical concept match exists
            hybrid_semantic = max(raw_cos, (0.65 * raw_cos) + (0.35 * overlap_ratio))
            if entity_slug and row.topic_key and row.topic_key.startswith(f"{entity_slug}::"):
                hybrid_semantic = min(1.0, hybrid_semantic + 0.12)
            elif overlap_ratio >= 0.70 and raw_cos >= 0.40:
                hybrid_semantic = max(hybrid_semantic, 0.85 + (0.10 * overlap_ratio))

            src1 = row.source_link_1
            src2 = row.source_link_2
            hits.append(
                CanonicalExplainerHit(
                    explainer_id=row.id,
                    topic_key=row.topic_key,
                    topic_title=row.topic_title,
                    bullets=list(row.bullets),
                    semantic_score=round(float(hybrid_semantic), 4),
                    lexical_score=round(float(overlap_ratio), 4),
                    combined_score=round(float(hybrid_semantic), 4),
                    primary_source=CitationMetadata(
                        source_id=str(src1.id),
                        title=src1.title,
                        url=src1.url,
                        last_checked_at=src1.last_checked_at.isoformat(),
                        authority_type=src1.authority_type,
                    ),
                    secondary_source=CitationMetadata(
                        source_id=str(src2.id),
                        title=src2.title,
                        url=src2.url,
                        last_checked_at=src2.last_checked_at.isoformat(),
                        authority_type=src2.authority_type,
                    ),
                    reuse_count=int(row.reuse_count),
                )
            )

        hits.sort(key=lambda h: h.combined_score, reverse=True)
        return hits[:top_k]

    # --------------------------------------------------------------------------
    # Tool 2: Tier-2 Official Corpus Hybrid Search (pgvector + tsvector + RRF)
    # --------------------------------------------------------------------------
    async def search_official_corpus(
        self,
        query: str,
        *,
        asset_type: str | None = None,
        entity_slug: str | None = None,
        fact_category: str | None = None,
        top_k: int | None = None,
        candidate_pool_k: int = 15,
        session: AsyncSession | None = None,
    ) -> tuple[list[RetrievedChunk], list[str]]:
        """
        Executes parallel `pgvector` cosine search + PostgreSQL `tsvector` FTS search,
        merges rankings via Reciprocal Rank Fusion (`k=60`), and returns top-K chunks
        strictly bounded to `<= 1,500` total context tokens alongside `attempted_docs`.
        """
        limit_k = top_k or self._top_k_chunks
        emb_res = await embed_texts_resilient(
            [query],
            model_router=self._model_router,
            pii_firewall=self._firewall,
        )
        query_vec = emb_res.embeddings[0]
        tsq_str = _build_safe_tsquery_string(query)

        if session is not None:
            dense_rows = await self._query_dense_candidates(
                query_vec=query_vec,
                asset_type=asset_type,
                entity_slug=entity_slug,
                fact_category=fact_category,
                limit=candidate_pool_k,
                session=session,
            )
            lexical_rows = await self._query_lexical_candidates(
                tsq_str=tsq_str,
                asset_type=asset_type,
                entity_slug=entity_slug,
                fact_category=fact_category,
                limit=candidate_pool_k,
                session=session,
            )
        else:
            # Parallel execution across independent pooled asyncpg sessions
            dense_rows, lexical_rows = await asyncio.gather(
                self._query_dense_candidates(
                    query_vec=query_vec,
                    asset_type=asset_type,
                    entity_slug=entity_slug,
                    fact_category=fact_category,
                    limit=candidate_pool_k,
                    session=None,
                ),
                self._query_lexical_candidates(
                    tsq_str=tsq_str,
                    asset_type=asset_type,
                    entity_slug=entity_slug,
                    fact_category=fact_category,
                    limit=candidate_pool_k,
                    session=None,
                ),
            )

        chunk_map: dict[uuid.UUID, tuple[DocumentChunk, Source]] = {}
        dense_ids: list[uuid.UUID] = []
        dense_sim_by_id: dict[uuid.UUID, float] = {}
        dense_rank_by_id: dict[uuid.UUID, int] = {}

        for idx, (chunk_row, src_row, cos_dist) in enumerate(dense_rows):
            cid = chunk_row.id
            chunk_map[cid] = (chunk_row, src_row)
            dense_ids.append(cid)
            dense_sim_by_id[cid] = max(0.0, 1.0 - float(cos_dist or 0.0))
            dense_rank_by_id[cid] = idx + 1

        lexical_ids: list[uuid.UUID] = []
        lexical_score_by_id: dict[uuid.UUID, float] = {}
        lexical_rank_by_id: dict[uuid.UUID, int] = {}

        for idx, (chunk_row, src_row, ts_score) in enumerate(lexical_rows):
            cid = chunk_row.id
            chunk_map[cid] = (chunk_row, src_row)
            lexical_ids.append(cid)
            lexical_score_by_id[cid] = float(ts_score or 0.0)
            lexical_rank_by_id[cid] = idx + 1

        rrf_scores = reciprocal_rank_fusion([dense_ids, lexical_ids], rrf_k=self._rrf_k)

        # Record attempted document titles in ranked inspection order
        attempted_docs: list[str] = []
        seen_titles: set[str] = set()

        scored_candidates: list[RetrievedChunk] = []
        for cid, base_rrf in rrf_scores.items():
            chunk_row, src_row = chunk_map[cid]
            boost = 0.0
            if entity_slug and src_row.entity_slug == entity_slug:
                boost += 0.015
            if fact_category and chunk_row.fact_category == fact_category:
                boost += 0.004

            tok_count = int(
                chunk_row.metadata_json.get("token_count")
                or estimate_token_count(chunk_row.chunk_text)
            )
            scored_candidates.append(
                RetrievedChunk(
                    chunk_id=cid,
                    source_id=src_row.id,
                    source_title=src_row.title,
                    source_url=src_row.url,
                    authority_type=src_row.authority_type,
                    asset_type=src_row.asset_type,
                    entity_slug=src_row.entity_slug,
                    fact_category=chunk_row.fact_category,
                    last_checked_at=src_row.last_checked_at,
                    chunk_text=chunk_row.chunk_text,
                    token_count=tok_count,
                    rrf_score=base_rrf + boost,
                    dense_similarity=dense_sim_by_id.get(cid, 0.0),
                    lexical_score=lexical_score_by_id.get(cid, 0.0),
                    dense_rank=dense_rank_by_id.get(cid),
                    lexical_rank=lexical_rank_by_id.get(cid),
                    metadata_json=dict(chunk_row.metadata_json or {}),
                )
            )

        scored_candidates.sort(key=lambda c: (c.rrf_score, c.dense_similarity), reverse=True)

        for cand in scored_candidates[:8]:
            if cand.source_title not in seen_titles:
                seen_titles.add(cand.source_title)
                attempted_docs.append(cand.source_title)

        # Re-rank to top-4 chunks strictly respecting <= 1,500 total context tokens
        selected: list[RetrievedChunk] = []
        running_tokens = 0
        for cand in scored_candidates:
            if len(selected) >= limit_k:
                break
            if selected and (running_tokens + cand.token_count > self._max_context_tokens):
                continue
            selected.append(cand)
            running_tokens += cand.token_count

        return selected, attempted_docs

    # --------------------------------------------------------------------------
    # Tool 3: Source Metadata Lookup
    # --------------------------------------------------------------------------
    async def get_source_metadata(
        self,
        source_id: uuid.UUID | str,
        *,
        session: AsyncSession | None = None,
    ) -> CitationMetadata | None:
        sid = uuid.UUID(str(source_id)) if not isinstance(source_id, uuid.UUID) else source_id
        active_session, owns_session = await self._acquire_session(session)
        try:
            row = (
                await active_session.execute(
                    select(Source).where(Source.id == sid, Source.is_active.is_(True))
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            return CitationMetadata(
                source_id=str(row.id),
                title=row.title,
                url=row.url,
                last_checked_at=row.last_checked_at.isoformat(),
                authority_type=row.authority_type,
            )
        finally:
            if owns_session:
                await active_session.close()

    # --------------------------------------------------------------------------
    # Bounded Self-Correction & Evidence Sufficiency Grading
    # --------------------------------------------------------------------------
    async def _run_bounded_tier2_search(
        self,
        *,
        query: str,
        asset_type: str | None,
        entity_slug: str | None,
        fact_category: str | None,
        session: AsyncSession | None,
    ) -> tuple[list[RetrievedChunk], list[str], int, int, str | None, bool]:
        attempted_docs: list[str] = []
        tier2_calls = 0

        # Iteration 1: Scoped metadata filters
        chunks_1, docs_1 = await self.search_official_corpus(
            query,
            asset_type=asset_type,
            entity_slug=entity_slug,
            fact_category=fact_category,
            session=session,
        )
        tier2_calls += 1
        for d in docs_1:
            if d not in attempted_docs:
                attempted_docs.append(d)

        if self.grade_evidence_sufficiency(
            query=query,
            chunks=chunks_1,
            expected_entity_slug=entity_slug,
        ):
            return chunks_1, attempted_docs, tier2_calls, 1, None, True

        # Iteration 2 (Bounded Self-Correction, max_iterations = 2):
        # Expand financial acronyms + relax strict metadata filters
        expanded_query = expand_financial_acronyms(query)
        relaxed_fact_category = None
        relaxed_entity_slug = entity_slug if chunks_1 else None
        relaxed_asset_type = asset_type if relaxed_entity_slug else None

        chunks_2, docs_2 = await self.search_official_corpus(
            expanded_query,
            asset_type=relaxed_asset_type,
            entity_slug=relaxed_entity_slug,
            fact_category=relaxed_fact_category,
            session=session,
        )
        tier2_calls += 1
        for d in docs_2:
            if d not in attempted_docs:
                attempted_docs.append(d)

        reformulated = expanded_query if expanded_query != query else f"{query} (relaxed filters)"

        if self.grade_evidence_sufficiency(
            query=expanded_query,
            chunks=chunks_2,
            expected_entity_slug=entity_slug,
        ):
            return chunks_2, attempted_docs, tier2_calls, 2, reformulated, True

        # Ensure attempted_docs is always populated truthfully even if DB had strict empty filter
        if not attempted_docs:
            _, fallback_docs = await self.search_official_corpus(
                expanded_query,
                asset_type=None,
                entity_slug=None,
                fact_category=None,
                session=session,
            )
            attempted_docs.extend(fallback_docs[:4])

        return [], attempted_docs[:6], tier2_calls, 2, reformulated, False

    def grade_evidence_sufficiency(
        self,
        *,
        query: str,
        chunks: list[RetrievedChunk],
        expected_entity_slug: str | None = None,
    ) -> bool:
        """
        Deterministic + lexical/vector evidence sufficiency grader:
          - Rejects false-positive top-K nearest neighbors on uncovered / out-of-scope queries
            (e.g., cricket scores, Bitcoin on Binance, flight booking, H1B visas, RBI Retail Direct SGBs,
            LIC Housing Finance home loans, or untracked third-party funds).
          - Verifies entity alignment when a specific scheme/stock slug was detected.
        """
        if not chunks:
            return False

        # Block explicit unsupported out-of-scope domains / instruments immediately
        q_low = query.lower()
        unsupported_markers = (
            "bitcoin",
            "solana",
            "crypto",
            "binance",
            "flight ticket",
            "hotel",
            "h1b",
            "visa renewal",
            "test match",
            "cricket",
            "world cup",
            "sovereign gold bond",
            "rbi retail direct",
            "home loan",
            "mortgage",
            "lic housing",
            "real estate",
            "forex trading",
        )
        if any(marker in q_low for marker in unsupported_markers):
            return False

        # If query explicitly names an untracked AMC / foreign fund while no known entity matched
        if expected_entity_slug is None:
            untracked_fund_brands = (
                "vanguard",
                "blackrock",
                "fidelity",
                "franklin templeton",
                "edelweiss",
                "bandhan",
                "sundaram",
                "canara robeco",
                "hsbc mutual",
                "invesco",
            )
            if any(brand in q_low for brand in untracked_fund_brands):
                return False

        if expected_entity_slug is not None:
            if not any(c.entity_slug == expected_entity_slug for c in chunks):
                return False

        q_terms = _extract_meaningful_query_terms(query)
        if not q_terms:
            return chunks[0].dense_similarity >= 0.25

        combined_corpus_text = " ".join(
            f"{c.source_title} {c.entity_slug or ''} {c.chunk_text}" for c in chunks[:3]
        ).lower()
        chunk_terms = set(_WORD_RE.findall(combined_corpus_text))
        matched_terms = q_terms & chunk_terms
        overlap_ratio = len(matched_terms) / len(q_terms)

        best_lex = max(c.lexical_score for c in chunks)
        best_dense = max(c.dense_similarity for c in chunks)

        # Require meaningful factual concept overlap + minimum hybrid signal
        if expected_entity_slug is not None:
            return len(matched_terms) >= 1 and (overlap_ratio >= 0.25 or best_dense >= 0.22)

        if len(matched_terms) >= 2 and (overlap_ratio >= 0.34 or best_lex > 0.01):
            return True
        if len(q_terms) <= 2 and len(matched_terms) >= 1 and best_dense >= 0.30:
            return True
        return False

    def _grade_tier1_relevance(
        self,
        *,
        query: str,
        hit: CanonicalExplainerHit,
        entity_slug: str | None,
    ) -> bool:
        """Lightweight relevance verifier ensuring Tier-1 canonical hits strictly match entity & topic."""
        # If the user asked about a specific MF/Stock entity, the canonical explainer must either
        # target that exact entity or explicitly mention it in its title/bullets.
        explainer_blob = f"{hit.topic_key or ''} {hit.topic_title} {' '.join(hit.bullets)}".lower()
        if entity_slug:
            slug_words = [w for w in entity_slug.split("-") if len(w) >= 3]
            if hit.topic_key and "::" in hit.topic_key:
                exp_entity = hit.topic_key.split("::", 1)[0].strip().lower()
                if exp_entity and exp_entity != "general" and exp_entity != entity_slug:
                    return False
            elif not all(w in explainer_blob for w in slug_words[:2]):
                return False

        q_terms = _extract_meaningful_query_terms(query)
        exp_terms = _extract_meaningful_query_terms(explainer_blob)
        if not q_terms:
            return False
        overlap = len(q_terms & exp_terms) / len(q_terms)
        return overlap >= 0.35

    # --------------------------------------------------------------------------
    # SQL & Live Dispatch Helpers
    # --------------------------------------------------------------------------
    async def _query_dense_candidates(
        self,
        *,
        query_vec: list[float],
        asset_type: str | None,
        entity_slug: str | None,
        fact_category: str | None,
        limit: int,
        session: AsyncSession | None,
    ) -> list[tuple[DocumentChunk, Source, float]]:
        active_session, owns_session = await self._acquire_session(session)
        try:
            dist_expr = DocumentChunk.embedding.cosine_distance(query_vec).label("cos_dist")
            stmt = (
                select(DocumentChunk, Source, dist_expr)
                .join(Source, DocumentChunk.source_id == Source.id)
                .where(Source.is_active.is_(True), DocumentChunk.embedding.is_not(None))
            )
            if asset_type:
                stmt = stmt.where(Source.asset_type == asset_type)
            if entity_slug:
                stmt = stmt.where(Source.entity_slug == entity_slug)
            if fact_category:
                stmt = stmt.where(DocumentChunk.fact_category == fact_category)

            stmt = stmt.order_by(dist_expr.asc()).limit(limit)
            rows = (await active_session.execute(stmt)).all()
            return [(r[0], r[1], float(r[2] or 0.0)) for r in rows]
        finally:
            if owns_session:
                await active_session.close()

    async def _query_lexical_candidates(
        self,
        *,
        tsq_str: str,
        asset_type: str | None,
        entity_slug: str | None,
        fact_category: str | None,
        limit: int,
        session: AsyncSession | None,
    ) -> list[tuple[DocumentChunk, Source, float]]:
        active_session, owns_session = await self._acquire_session(session)
        try:
            ts_query = func.websearch_to_tsquery(literal_column("'english'"), tsq_str)
            rank_expr = func.ts_rank_cd(DocumentChunk.search_tsv, ts_query).label("ts_score")
            stmt = (
                select(DocumentChunk, Source, rank_expr)
                .join(Source, DocumentChunk.source_id == Source.id)
                .where(
                    Source.is_active.is_(True),
                    DocumentChunk.search_tsv.is_not(None),
                    DocumentChunk.search_tsv.op("@@")(ts_query),
                )
            )
            if asset_type:
                stmt = stmt.where(Source.asset_type == asset_type)
            if entity_slug:
                stmt = stmt.where(Source.entity_slug == entity_slug)
            if fact_category:
                stmt = stmt.where(DocumentChunk.fact_category == fact_category)

            stmt = stmt.order_by(rank_expr.desc()).limit(limit)
            rows = (await active_session.execute(stmt)).all()
            return [(r[0], r[1], float(r[2] or 0.0)) for r in rows]
        finally:
            if owns_session:
                await active_session.close()

    async def _execute_live_lookup(
        self,
        *,
        query: str,
        asset_type: str | None,
        entity_slug: str | None,
        session: AsyncSession | None,
    ) -> LiveQuoteResult | None:
        identifier = entity_slug or query
        try:
            if asset_type == "MUTUAL_FUND":
                return await self._live_market.fetch_live_mf_nav(identifier, session=session)
            if asset_type == "STOCK":
                return await self._live_market.fetch_live_stock_quote(identifier, session=session)
            # Auto-probe MF then Stock if asset_type was unspecified
            try:
                return await self._live_market.fetch_live_mf_nav(identifier, session=session)
            except UnknownMarketEntityError:
                return await self._live_market.fetch_live_stock_quote(identifier, session=session)
        except UnknownMarketEntityError:
            return None

    async def _increment_explainer_reuse(
        self,
        explainer_id: uuid.UUID,
        *,
        session: AsyncSession | None,
    ) -> None:
        active_session, owns_session = await self._acquire_session(session)
        try:
            row = (
                await active_session.execute(
                    select(CanonicalExplainer).where(CanonicalExplainer.id == explainer_id)
                )
            ).scalar_one_or_none()
            if row is not None:
                row.reuse_count = int(row.reuse_count or 0) + 1
                if owns_session:
                    await active_session.commit()
                else:
                    await active_session.flush()
        finally:
            if owns_session:
                await active_session.close()

    async def _acquire_session(
        self,
        explicit_session: AsyncSession | None,
    ) -> tuple[AsyncSession, bool]:
        if explicit_session is not None:
            return explicit_session, False
        return self._session_factory(), True

    @staticmethod
    def _citation_from_chunk(chunk: RetrievedChunk) -> CitationMetadata:
        return CitationMetadata(
            source_id=str(chunk.source_id),
            title=chunk.source_title,
            url=chunk.source_url,
            last_checked_at=chunk.last_checked_at.isoformat(),
            authority_type=chunk.authority_type,
        )

    @staticmethod
    def _citation_from_live_quote(quote_res: LiveQuoteResult) -> CitationMetadata:
        as_of_date = quote_res.as_of_timestamp[:10] if len(quote_res.as_of_timestamp) >= 10 else date.today().isoformat()
        authority = "AMFI" if "amfiindia.com" in quote_res.source_url else (
            "EXCHANGE" if "nseindia.com" in quote_res.source_url or "bseindia.com" in quote_res.source_url else "GROWW_OFFICIAL"
        )
        return CitationMetadata(
            source_id=f"live::{quote_res.entity_slug or 'market'}",
            title=quote_res.source_title,
            url=quote_res.source_url,
            last_checked_at=as_of_date,
            authority_type=authority,
        )

    @staticmethod
    def _format_live_evidence_quote(quote_res: LiveQuoteResult) -> str:
        label = "NAV" if quote_res.asset_type == "MUTUAL_FUND" else "Share Price"
        title = quote_res.entity_title or quote_res.source_title
        return (
            f"Official {label} for {title}: Rs. {quote_res.price_or_nav:.4f} "
            f"(as of {quote_res.as_of_timestamp}, source: {quote_res.source_url})."
        )


_DEFAULT_RETRIEVER: TwoTierAgenticRetriever | None = None


def get_default_retriever() -> TwoTierAgenticRetriever:
    global _DEFAULT_RETRIEVER
    if _DEFAULT_RETRIEVER is None:
        _DEFAULT_RETRIEVER = TwoTierAgenticRetriever()
    return _DEFAULT_RETRIEVER


async def search_canonical_explainers(
    query: str,
    top_k: int = 3,
    *,
    session: AsyncSession | None = None,
    retriever: TwoTierAgenticRetriever | None = None,
) -> list[CanonicalExplainerHit]:
    ret = retriever or get_default_retriever()
    return await ret.search_canonical_explainers(query, top_k=top_k, session=session)


async def search_official_corpus(
    query: str,
    asset_type: str | None = None,
    entity_slug: str | None = None,
    fact_category: str | None = None,
    top_k: int = 4,
    *,
    session: AsyncSession | None = None,
    retriever: TwoTierAgenticRetriever | None = None,
) -> tuple[list[RetrievedChunk], list[str]]:
    ret = retriever or get_default_retriever()
    return await ret.search_official_corpus(
        query,
        asset_type=asset_type,
        entity_slug=entity_slug,
        fact_category=fact_category,
        top_k=top_k,
        session=session,
    )


async def get_source_metadata(
    source_id: uuid.UUID | str,
    *,
    session: AsyncSession | None = None,
    retriever: TwoTierAgenticRetriever | None = None,
) -> CitationMetadata | None:
    ret = retriever or get_default_retriever()
    return await ret.get_source_metadata(source_id, session=session)
