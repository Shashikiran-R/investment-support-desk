from __future__ import annotations

from datetime import date
import logging
import re
import time
from typing import Any, Literal
import uuid

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings, load_corpus_manifest, load_model_routing_manifest
from app.llm.model_router import ModelRouter, ModelRouterError
from app.loops.response_loop.orchestrator import OrchestratorDecision
from app.mcp.read_clients import MarketDataMCPClient
from app.rag.corpus_reference import MUTUAL_FUND_FACTS, STOCK_EXTRA_FACTS
from app.rag.embeddings import compute_deterministic_embedding, cosine_similarity
from app.rag.ingestion import (
    MultiSourceETL,
    NormalizedDocument,
    TableAwareSemanticChunker,
    estimate_token_count,
)
from app.rag.live_market import (
    LiveMarketDataService,
    LiveQuoteResult,
    UnknownMarketEntityError,
)
from app.rag.retriever import (
    CanonicalExplainerHit,
    CitationMetadata,
    CoverageStatus,
    RetrievalMode,
    RetrievalResult,
    RetrievalStrategy,
    RetrievedChunk,
    TwoTierAgenticRetriever,
    _extract_meaningful_query_terms,
    expand_financial_acronyms,
    reciprocal_rank_fusion,
)
from app.rag.validators import (
    build_capability_fallback,
    compress_to_sentence_budget,
    get_supported_data_categories,
    split_sentences,
)
from app.security.log_sanitizer import PIILeakageException
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall
from app.security.url_allowlist import OfficialSourceValidator, get_default_url_validator

logger = logging.getLogger("isd.loops.response.rag_agent")

_WORD_TOKEN_RE = re.compile(r"[a-z0-9]+(?:\+[0-9]+)?")


class CitationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str
    title: str
    url: str
    last_checked_at: str
    authority_type: str = "GROWW_OFFICIAL"


class ToolCallTrace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: Literal["ok", "miss", "error"] = "ok"
    result_summary: str = ""


class _LLMSynthesisOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    draft_sentences: list[str] = Field(min_length=1, max_length=4)


class RAGDraftResult(BaseModel):
    """
    Canonical structured output of the Agentic RAG Agent (`detailed-architecture.md` Section 5.2.2).
    """

    model_config = ConfigDict(extra="forbid")

    coverage_status: CoverageStatus
    retrieval_mode: RetrievalMode
    reused_explainer_id: str | None = None
    reused_explainer_title: str | None = None
    draft_sentences: list[str]
    primary_citation: CitationPayload
    evidence_quotes: list[str] = Field(default_factory=list)
    attempted_docs: list[str] = Field(default_factory=list)
    supported_categories_hint: list[dict[str, Any]] = Field(default_factory=list)
    retrieval_iterations: int = 1
    tier2_searches_executed: int = 0
    live_calls_executed: int = 0
    tool_calls: list[ToolCallTrace] = Field(default_factory=list)
    fact_card: dict[str, Any] | None = None
    telemetry: dict[str, Any] = Field(default_factory=dict)


_RAG_SYNTHESIZER_SYSTEM_PROMPT = """You are the Grounded Facts-Only RAG Synthesizer for Groww's Investment Support Desk.
Synthesize a concise factual answer in AT MOST 3 sentences strictly using ONLY the provided `evidence_quotes`.
Mandatory SEBI/AMFI & Governance Rules:
1. FACTS-ONLY: Never recommend buying, selling, holding, or choosing any fund or stock.
2. NO COMPARISONS OR PROJECTIONS: Never state one fund/stock is better than another or project future returns/CAGR.
3. STRICT NUMERIC ENTAILMENT: Every number, percentage, Rs. figure, or timeline (e.g., 0.76%, 1.00%, Rs. 100, T+2) MUST appear in `evidence_quotes` verbatim. Never invent or extrapolate figures.
4. BREVITY: Output 1 to 3 clear sentences in JSON: {"draft_sentences": ["Sentence 1.", "Sentence 2."]}. Do NOT append Source or Last updated footers (code appends them programmatically).
"""


class _OfflineManifestCorpusIndex:
    """
    In-memory mirror of the 74 normalized official corpus documents & chunks built via
    `MultiSourceETL` + `TableAwareSemanticChunker`. Activated automatically ONLY when
    PostgreSQL is unreachable (e.g., network-isolated local/CI test sandboxes).
    """

    def __init__(self, corpus_manifest: dict[str, Any] | None = None) -> None:
        etl = MultiSourceETL(corpus_manifest=corpus_manifest)
        chunker = TableAwareSemanticChunker.from_routing_manifest()
        self.documents: list[NormalizedDocument] = etl.build_manifest_documents()
        self.doc_by_id: dict[uuid.UUID, NormalizedDocument] = {d.source_uuid: d for d in self.documents}
        self.chunks: list[tuple[RetrievedChunk, list[float], set[str]]] = []

        for doc in self.documents:
            aliases_str = " ".join(str(a) for a in doc.structured_facts.get("aliases", []))
            for ch in chunker.chunk_document(doc):
                cid = uuid.uuid5(doc.source_uuid, f"chunk::{ch.chunk_index}")
                vec = compute_deterministic_embedding(ch.chunk_text)
                terms = set(_WORD_TOKEN_RE.findall(f"{doc.title} {doc.entity_slug} {aliases_str} {ch.chunk_text}".lower()))
                rc = RetrievedChunk(
                    chunk_id=cid,
                    source_id=doc.source_uuid,
                    source_title=doc.title,
                    source_url=doc.url,
                    authority_type=doc.authority_type,
                    asset_type=doc.asset_type,
                    entity_slug=doc.entity_slug,
                    fact_category=ch.fact_category,
                    last_checked_at=doc.last_checked_at,
                    chunk_text=ch.chunk_text,
                    token_count=ch.token_count,
                    rrf_score=0.0,
                    metadata_json=dict(ch.metadata_json),
                )
                self.chunks.append((rc, vec, terms))

    def search_chunks(
        self,
        query: str,
        *,
        asset_type: str | None = None,
        entity_slug: str | None = None,
        fact_category: str | None = None,
        top_k: int = 4,
        max_context_tokens: int = 1500,
        rrf_k: int = 60,
    ) -> tuple[list[RetrievedChunk], list[str]]:
        q_vec = compute_deterministic_embedding(query)
        q_terms = {t for t in _WORD_TOKEN_RE.findall(query.lower()) if len(t) >= 2}

        filtered: list[tuple[RetrievedChunk, float, float]] = []
        for rc, vec, terms in self.chunks:
            if asset_type and rc.asset_type != asset_type:
                continue
            if entity_slug and rc.entity_slug != entity_slug:
                continue
            if fact_category and rc.fact_category != fact_category:
                continue
            dense_sim = max(0.0, cosine_similarity(q_vec, vec))
            lex_overlap = len(q_terms & terms) / max(1, len(q_terms))
            filtered.append((rc, dense_sim, lex_overlap))

        if not filtered:
            return [], []

        dense_sorted = sorted(filtered, key=lambda x: x[1], reverse=True)[:15]
        lex_sorted = [x for x in sorted(filtered, key=lambda x: x[2], reverse=True) if x[2] > 0][:15]

        dense_ids = [x[0].chunk_id for x in dense_sorted]
        lex_ids = [x[0].chunk_id for x in lex_sorted]
        rrf_map = reciprocal_rank_fusion([dense_ids, lex_ids], rrf_k=rrf_k)

        by_id = {x[0].chunk_id: x for x in filtered}
        dense_rank = {cid: idx + 1 for idx, cid in enumerate(dense_ids)}
        lex_rank = {cid: idx + 1 for idx, cid in enumerate(lex_ids)}

        candidates: list[RetrievedChunk] = []
        for cid, base_rrf in rrf_map.items():
            base_rc, d_sim, l_score = by_id[cid]
            boost = 0.0
            if entity_slug and base_rc.entity_slug == entity_slug:
                boost += 0.015
            if fact_category and base_rc.fact_category == fact_category:
                boost += 0.004
            candidates.append(
                RetrievedChunk(
                    chunk_id=base_rc.chunk_id,
                    source_id=base_rc.source_id,
                    source_title=base_rc.source_title,
                    source_url=base_rc.source_url,
                    authority_type=base_rc.authority_type,
                    asset_type=base_rc.asset_type,
                    entity_slug=base_rc.entity_slug,
                    fact_category=base_rc.fact_category,
                    last_checked_at=base_rc.last_checked_at,
                    chunk_text=base_rc.chunk_text,
                    token_count=base_rc.token_count,
                    rrf_score=base_rrf + boost,
                    dense_similarity=d_sim,
                    lexical_score=l_score,
                    dense_rank=dense_rank.get(cid),
                    lexical_rank=lex_rank.get(cid),
                    metadata_json=dict(base_rc.metadata_json),
                )
            )

        candidates.sort(key=lambda c: (c.rrf_score, c.dense_similarity), reverse=True)
        attempted_docs: list[str] = []
        for cand in candidates[:8]:
            if cand.source_title not in attempted_docs:
                attempted_docs.append(cand.source_title)

        selected: list[RetrievedChunk] = []
        running_tokens = 0
        for cand in candidates:
            if len(selected) >= top_k:
                break
            if selected and running_tokens + cand.token_count > max_context_tokens:
                continue
            selected.append(cand)
            running_tokens += cand.token_count

        return selected, attempted_docs


class AgenticRAGAgent:
    """
    Response Loop Agent 2 — Dynamic Tool-Routed Agentic RAG & Grounded Draft Synthesizer (`rag_agent.py`).
      Exposes the 5 official read-only tools:
        1. `search_canonical_explainers`
        2. `search_official_corpus`
        3. `fetch_live_mf_nav`
        4. `fetch_live_stock_quote`
        5. `get_source_metadata`
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        retriever: TwoTierAgenticRetriever | None = None,
        live_market_service: LiveMarketDataService | None = None,
        market_mcp_client: MarketDataMCPClient | None = None,
        model_router: ModelRouter | None = None,
        pii_firewall: PIIFirewall | None = None,
        url_validator: OfficialSourceValidator | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        corpus_manifest: dict[str, Any] | None = None,
        enable_llm_synthesis: bool = True,
    ) -> None:
        self._settings = settings or get_settings()
        self._firewall = pii_firewall or get_default_pii_firewall()
        self._validator = url_validator or get_default_url_validator()
        self._manifest = corpus_manifest if corpus_manifest is not None else load_corpus_manifest()
        self._model_router = model_router
        self._session_factory = session_factory
        self._enable_llm_synthesis = enable_llm_synthesis

        base_live_svc = live_market_service or LiveMarketDataService(
            corpus_manifest=self._manifest,
            url_validator=self._validator,
            session_factory=session_factory,
        )
        self._market_mcp = market_mcp_client or MarketDataMCPClient(
            live_market_service=base_live_svc,
            corpus_manifest=self._manifest,
            pii_firewall=self._firewall,
            url_validator=self._validator,
            session_factory=session_factory,
        )
        self._live_market = self._market_mcp.live_market_service
        self._offline_market_mcp: MarketDataMCPClient | None = None
        self._retriever = retriever or TwoTierAgenticRetriever(
            settings=self._settings,
            session_factory=session_factory,
            model_router=model_router,
            live_market_service=self._market_mcp,
            pii_firewall=self._firewall,
            url_validator=self._validator,
            corpus_manifest=self._manifest,
        )
        self._offline_index: _OfflineManifestCorpusIndex | None = None

        chunk_cfg = load_model_routing_manifest().get("chunking_defaults", {})
        self._top_k_chunks = int(chunk_cfg.get("top_k_reranked_chunks", 4))
        self._max_context_tokens = int(chunk_cfg.get("max_context_tokens", 1500))
        self._tier1_threshold = float(
            self._settings.tier1_canonical_similarity_threshold
            or chunk_cfg.get("tier1_canonical_cosine_threshold", 0.84)
        )

        # Manifest fast-lookup maps for Fact Card assembly
        self._mf_manifest_by_slug: dict[str, dict[str, Any]] = {
            str(m["entity_slug"]): m for m in self._manifest.get("mutual_funds", [])
        }
        self._stock_manifest_by_slug: dict[str, dict[str, Any]] = {
            str(s["entity_slug"]): s for s in self._manifest.get("stocks", [])
        }

    # --------------------------------------------------------------------------
    # 5 Wired Read-Only Tools
    # --------------------------------------------------------------------------
    async def search_canonical_explainers(
        self,
        query: str,
        top_k: int = 3,
        *,
        entity_slug: str | None = None,
        session: AsyncSession | None = None,
        explainer_store: Any = None,
    ) -> list[CanonicalExplainerHit]:
        if explainer_store is not None and hasattr(explainer_store, "search_active_explainers"):
            return await explainer_store.search_active_explainers(
                query=query,
                top_k=top_k,
                entity_slug=entity_slug,
            )
        return await self._retriever.search_canonical_explainers(
            query,
            top_k=top_k,
            entity_slug=entity_slug,
            session=session,
        )

    async def search_official_corpus(
        self,
        query: str,
        asset_type: str | None = None,
        entity_slug: str | None = None,
        fact_category: str | None = None,
        top_k: int = 4,
        *,
        session: AsyncSession | None = None,
    ) -> tuple[list[RetrievedChunk], list[str]]:
        try:
            return await self._retriever.search_official_corpus(
                query,
                asset_type=asset_type,
                entity_slug=entity_slug,
                fact_category=fact_category,
                top_k=top_k,
                session=session,
            )
        except PIILeakageException:
            raise
        except Exception:
            return self._get_offline_index().search_chunks(
                query,
                asset_type=asset_type,
                entity_slug=entity_slug,
                fact_category=fact_category,
                top_k=top_k,
                max_context_tokens=self._max_context_tokens,
            )

    @property
    def market_mcp_client(self) -> MarketDataMCPClient:
        """Read-only `market-data-mcp` adapter backing live MF NAV and stock quote tools."""
        return self._market_mcp

    def _get_offline_market_mcp(self) -> MarketDataMCPClient:
        if self._offline_market_mcp is None:
            offline_svc = LiveMarketDataService(
                corpus_manifest=self._manifest,
                url_validator=self._validator,
                session_factory=None,
            )
            self._offline_market_mcp = MarketDataMCPClient(
                live_market_service=offline_svc,
                corpus_manifest=self._manifest,
                pii_firewall=self._firewall,
                url_validator=self._validator,
                session_factory=None,
            )
        return self._offline_market_mcp

    async def fetch_live_mf_nav(
        self,
        scheme_slug: str,
        *,
        session: AsyncSession | None = None,
    ) -> LiveQuoteResult:
        try:
            return await self._market_mcp.fetch_live_mf_nav(scheme_slug, session=session)
        except PIILeakageException:
            raise
        except UnknownMarketEntityError:
            raise
        except Exception:
            # Retry via offline `market-data-mcp` server if PostgreSQL session was unreachable
            return await self._get_offline_market_mcp().fetch_live_mf_nav(scheme_slug, session=None)

    async def fetch_live_stock_quote(
        self,
        ticker: str,
        *,
        session: AsyncSession | None = None,
    ) -> LiveQuoteResult:
        try:
            return await self._market_mcp.fetch_live_stock_quote(ticker, session=session)
        except PIILeakageException:
            raise
        except UnknownMarketEntityError:
            raise
        except Exception:
            return await self._get_offline_market_mcp().fetch_live_stock_quote(ticker, session=None)

    async def get_source_metadata(
        self,
        source_id: uuid.UUID | str,
        *,
        session: AsyncSession | None = None,
    ) -> CitationMetadata | None:
        try:
            meta = await self._retriever.get_source_metadata(source_id, session=session)
            if meta is not None:
                return meta
        except Exception:
            pass
        try:
            sid = uuid.UUID(str(source_id))
        except ValueError:
            return None
        doc = self._get_offline_index().doc_by_id.get(sid)
        if doc is None:
            return None
        return CitationMetadata(
            source_id=str(doc.source_uuid),
            title=doc.title,
            url=doc.url,
            last_checked_at=doc.last_checked_at.isoformat(),
            authority_type=doc.authority_type,
        )

    @property
    def toolset(self) -> dict[str, Any]:
        """Exposes the 5 bound tools by canonical name for inspection and trajectory audits."""
        return {
            "search_canonical_explainers": self.search_canonical_explainers,
            "search_official_corpus": self.search_official_corpus,
            "fetch_live_mf_nav": self.fetch_live_mf_nav,
            "fetch_live_stock_quote": self.fetch_live_stock_quote,
            "get_source_metadata": self.get_source_metadata,
        }

    # --------------------------------------------------------------------------
    # Primary Execution & Targeted Revision Entrypoints
    # --------------------------------------------------------------------------
    async def run(
        self,
        query: str,
        decision: OrchestratorDecision,
        *,
        revision_instruction: str | None = None,
        prior_retrieval: RetrievalResult | None = None,
        session: AsyncSession | None = None,
        explainer_store: Any = None,
    ) -> tuple[RAGDraftResult, RetrievalResult]:
        start = time.perf_counter()

        scan = self._firewall.scan(query)
        if scan.contains_pii:
            raise PIILeakageException(
                boundary="rag_agent_input",
                field_name="query",
                categories=scan.detected_categories,
            )

        primary_entity = decision.detected_entities[0] if decision.detected_entities else None
        asset_type = primary_entity.asset_type if primary_entity else None
        entity_slug = primary_entity.slug if primary_entity else None

        # Normalize filter fact_category to indexed corpus categories; avoid over-filtering
        # to a single category when the user asks a multi-fact question (e.g., "exit load and expense ratio")
        corpus_fact_cat = decision.fact_category
        q_low = query.lower()
        distinct_fact_signals = sum(
            [
                bool("exit load" in q_low or "penalty" in q_low),
                bool("expense ratio" in q_low or re.search(r"\bter\b", q_low)),
                bool("minimum sip" in q_low or "min sip" in q_low or "lock-in" in q_low),
                bool("benchmark" in q_low or "riskometer" in q_low),
            ]
        )
        if (
            distinct_fact_signals >= 2
            or corpus_fact_cat
            in (
                "general_facts",
                "live_nav",
                "live_price",
                "live_and_facts",
                "benchmark_riskometer",
                "out_of_scope",
            )
        ):
            corpus_fact_cat = None

        strategy: RetrievalStrategy = (
            decision.retrieval_strategy
            if decision.retrieval_strategy in ("STATIC_RAG", "LIVE_SCRAPE", "HYBRID")
            else "STATIC_RAG"
        )

        tool_traces: list[ToolCallTrace] = []
        if prior_retrieval is not None:
            retrieval_res = prior_retrieval
        else:
            retrieval_res = await self._execute_retrieval_with_traces(
                query=query,
                strategy=strategy,
                asset_type=asset_type,
                entity_slug=entity_slug,
                fact_category=corpus_fact_cat,
                tool_traces=tool_traces,
                session=session,
                explainer_store=explainer_store,
            )

        # Synthesize grounded <=3-sentence draft from retrieval result
        draft_sentences, primary_cit, categories_hint, synth_tel = await self._synthesize_grounded_draft(
            query=query,
            decision=decision,
            retrieval=retrieval_res,
            revision_instruction=revision_instruction,
        )

        fact_card = self._build_fact_card(
            entity_slug=entity_slug,
            asset_type=asset_type,
            retrieval=retrieval_res,
            citation=primary_cit,
        )

        total_latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        telemetry = {
            "latency_ms": total_latency_ms,
            "retrieval_latency_ms": retrieval_res.latency_ms,
            "prompt_tokens": synth_tel.get("prompt_tokens", 0),
            "completion_tokens": synth_tel.get("completion_tokens", 0),
            "synthesis_backend": synth_tel.get("backend", "deterministic"),
            "cache_hit": synth_tel.get("cache_hit", False),
            "total_context_tokens": retrieval_res.total_context_tokens,
        }

        draft_result = RAGDraftResult(
            coverage_status=retrieval_res.coverage_status,
            retrieval_mode=retrieval_res.retrieval_mode,
            reused_explainer_id=(
                str(retrieval_res.reused_explainer_id)
                if retrieval_res.reused_explainer_id is not None
                else None
            ),
            reused_explainer_title=(
                retrieval_res.canonical_hit.topic_title
                if retrieval_res.canonical_hit is not None
                else None
            ),
            draft_sentences=draft_sentences,
            primary_citation=primary_cit,
            evidence_quotes=list(retrieval_res.evidence_quotes),
            attempted_docs=list(retrieval_res.attempted_docs),
            supported_categories_hint=categories_hint,
            retrieval_iterations=retrieval_res.retrieval_iterations,
            tier2_searches_executed=retrieval_res.tier2_searches_executed,
            live_calls_executed=retrieval_res.live_calls_executed,
            tool_calls=tool_traces,
            fact_card=fact_card,
            telemetry=telemetry,
        )
        return draft_result, retrieval_res

    # --------------------------------------------------------------------------
    # Retrieval Execution & Trajectory Recording
    # --------------------------------------------------------------------------
    async def _execute_retrieval_with_traces(
        self,
        *,
        query: str,
        strategy: RetrievalStrategy,
        asset_type: str | None,
        entity_slug: str | None,
        fact_category: str | None,
        tool_traces: list[ToolCallTrace],
        session: AsyncSession | None,
        explainer_store: Any,
    ) -> RetrievalResult:
        # Check custom in-memory explainer_store first when injected in unit tests
        if strategy == "STATIC_RAG" and explainer_store is not None:
            t1_hits = await self.search_canonical_explainers(
                query,
                top_k=3,
                entity_slug=entity_slug,
                explainer_store=explainer_store,
            )
            tool_traces.append(
                ToolCallTrace(
                    tool_name="search_canonical_explainers",
                    arguments={"query": query, "top_k": 3},
                    status="ok" if t1_hits else "miss",
                    result_summary=f"hits={len(t1_hits)}",
                )
            )
            if t1_hits:
                best = t1_hits[0]
                if best.semantic_score >= self._tier1_threshold and self._retriever._grade_tier1_relevance(
                    query=query,
                    hit=best,
                    entity_slug=entity_slug,
                ):
                    if hasattr(explainer_store, "increment_explainer_reuse"):
                        await explainer_store.increment_explainer_reuse(best.explainer_id)
                        best.reuse_count += 1
                    return RetrievalResult(
                        query=query,
                        executed_strategy="STATIC_RAG",
                        coverage_status="COVERED_CANONICAL",
                        retrieval_mode="CANONICAL_REUSE",
                        canonical_hit=best,
                        primary_citation=best.primary_source,
                        evidence_quotes=list(best.bullets),
                        attempted_docs=[f"Canonical Explainer: {best.topic_title}"],
                        reused_explainer_id=best.explainer_id,
                        tier1_checked=True,
                        tier2_searches_executed=0,
                        live_calls_executed=0,
                        retrieval_iterations=1,
                        total_context_tokens=sum(estimate_token_count(b) for b in best.bullets),
                    )

        try:
            res = await self._retriever.retrieve(
                query,
                retrieval_strategy=strategy,
                asset_type=asset_type,
                entity_slug=entity_slug,
                fact_category=fact_category,
                session=session,
            )
            self._append_traces_from_result(
                res=res,
                asset_type=asset_type,
                entity_slug=entity_slug,
                fact_category=fact_category,
                tool_traces=tool_traces,
            )
            return res
        except PIILeakageException:
            raise
        except Exception as exc:
            logger.info(
                "Primary PostgreSQL retriever unavailable (%s); falling back to offline official manifest corpus index.",
                exc.__class__.__name__,
            )
            return await self._retrieve_offline(
                query=query,
                strategy=strategy,
                asset_type=asset_type,
                entity_slug=entity_slug,
                fact_category=fact_category,
                tool_traces=tool_traces,
            )

    def _append_traces_from_result(
        self,
        *,
        res: RetrievalResult,
        asset_type: str | None,
        entity_slug: str | None,
        fact_category: str | None,
        tool_traces: list[ToolCallTrace],
    ) -> None:
        if res.tier1_checked and not any(t.tool_name == "search_canonical_explainers" for t in tool_traces):
            tool_traces.append(
                ToolCallTrace(
                    tool_name="search_canonical_explainers",
                    arguments={"query": res.query, "top_k": 3},
                    status="ok" if res.coverage_status == "COVERED_CANONICAL" else "miss",
                    result_summary=(
                        f"reused={res.reused_explainer_id}"
                        if res.reused_explainer_id
                        else "no_active_match"
                    ),
                )
            )
        if res.live_calls_executed > 0:
            live_tool = (
                "fetch_live_mf_nav"
                if (res.live_quote and res.live_quote.asset_type == "MUTUAL_FUND") or asset_type == "MUTUAL_FUND"
                else "fetch_live_stock_quote"
            )
            arg_key = "scheme_slug" if live_tool == "fetch_live_mf_nav" else "ticker"
            tool_traces.append(
                ToolCallTrace(
                    tool_name=live_tool,
                    arguments={arg_key: entity_slug or res.query},
                    status="ok" if res.live_quote is not None else "miss",
                    result_summary=(
                        f"price_or_nav={res.live_quote.price_or_nav}"
                        if res.live_quote is not None
                        else "miss"
                    ),
                )
            )
        if res.tier2_searches_executed > 0:
            tool_traces.append(
                ToolCallTrace(
                    tool_name="search_official_corpus",
                    arguments={
                        "query": res.query,
                        "asset_type": asset_type,
                        "entity_slug": entity_slug,
                        "fact_category": fact_category,
                    },
                    status="ok" if res.chunks else "miss",
                    result_summary=f"chunks={len(res.chunks)} iterations={res.retrieval_iterations}",
                )
            )

    async def _retrieve_offline(
        self,
        *,
        query: str,
        strategy: RetrievalStrategy,
        asset_type: str | None,
        entity_slug: str | None,
        fact_category: str | None,
        tool_traces: list[ToolCallTrace],
    ) -> RetrievalResult:
        start = time.perf_counter()
        idx = self._get_offline_index()

        # Path B: LIVE_SCRAPE
        if strategy == "LIVE_SCRAPE":
            quote_res = await self._execute_offline_live_quote(query, asset_type, entity_slug, tool_traces)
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
                    supported_categories=get_supported_data_categories(self._manifest),
                    latency_ms=elapsed,
                )
            cit = TwoTierAgenticRetriever._citation_from_live_quote(quote_res)
            ev = TwoTierAgenticRetriever._format_live_evidence_quote(quote_res)
            return RetrievalResult(
                query=query,
                executed_strategy="LIVE_SCRAPE",
                coverage_status="COVERED_LIVE_FETCH",
                retrieval_mode="LIVE_FETCH",
                live_quote=quote_res,
                primary_citation=cit,
                evidence_quotes=[ev],
                attempted_docs=[quote_res.source_title],
                tier2_searches_executed=0,
                live_calls_executed=1,
                retrieval_iterations=1,
                total_context_tokens=estimate_token_count(ev),
                latency_ms=elapsed,
            )

        # Path C: HYBRID
        if strategy == "HYBRID":
            quote_res = await self._execute_offline_live_quote(query, asset_type, entity_slug, tool_traces)
            chunks, attempted, t2_calls, iters, reformulated, sufficient = self._run_offline_tier2(
                idx=idx,
                query=query,
                asset_type=asset_type,
                entity_slug=entity_slug,
                fact_category=fact_category,
                tool_traces=tool_traces,
            )
            elapsed = round((time.perf_counter() - start) * 1000.0, 2)
            if quote_res is not None:
                if quote_res.source_title not in attempted:
                    attempted.insert(0, quote_res.source_title)
                live_ev = TwoTierAgenticRetriever._format_live_evidence_quote(quote_res)
                primary_cit = (
                    TwoTierAgenticRetriever._citation_from_chunk(chunks[0])
                    if (sufficient and chunks)
                    else TwoTierAgenticRetriever._citation_from_live_quote(quote_res)
                )
                evs = [live_ev, *([c.chunk_text for c in chunks] if sufficient else [])]
                return RetrievalResult(
                    query=query,
                    executed_strategy="HYBRID",
                    coverage_status="COVERED_HYBRID" if sufficient else "COVERED_LIVE_FETCH",
                    retrieval_mode="HYBRID" if sufficient else "LIVE_FETCH",
                    chunks=chunks if sufficient else [],
                    live_quote=quote_res,
                    primary_citation=primary_cit,
                    evidence_quotes=evs,
                    attempted_docs=attempted,
                    tier2_searches_executed=t2_calls,
                    live_calls_executed=1,
                    retrieval_iterations=iters,
                    reformulated_query=reformulated,
                    total_context_tokens=sum(estimate_token_count(e) for e in evs),
                    latency_ms=elapsed,
                )

        # Path A: STATIC_RAG
        chunks, attempted, t2_calls, iters, reformulated, sufficient = self._run_offline_tier2(
            idx=idx,
            query=query,
            asset_type=asset_type,
            entity_slug=entity_slug,
            fact_category=fact_category,
            tool_traces=tool_traces,
        )
        elapsed = round((time.perf_counter() - start) * 1000.0, 2)
        if not sufficient or not chunks:
            return RetrievalResult(
                query=query,
                executed_strategy="STATIC_RAG",
                coverage_status="NOT_COVERED",
                retrieval_mode="FALLBACK",
                attempted_docs=attempted,
                supported_categories=get_supported_data_categories(self._manifest),
                tier1_checked=True,
                tier2_searches_executed=t2_calls,
                live_calls_executed=0,
                retrieval_iterations=iters,
                reformulated_query=reformulated,
                latency_ms=elapsed,
            )

        primary_cit = TwoTierAgenticRetriever._citation_from_chunk(chunks[0])
        return RetrievalResult(
            query=query,
            executed_strategy="STATIC_RAG",
            coverage_status="COVERED_CORPUS",
            retrieval_mode="CORPUS",
            chunks=chunks,
            primary_citation=primary_cit,
            evidence_quotes=[c.chunk_text for c in chunks],
            attempted_docs=attempted,
            tier1_checked=True,
            tier2_searches_executed=t2_calls,
            live_calls_executed=0,
            retrieval_iterations=iters,
            reformulated_query=reformulated,
            total_context_tokens=sum(c.token_count for c in chunks),
            latency_ms=elapsed,
        )

    async def _execute_offline_live_quote(
        self,
        query: str,
        asset_type: str | None,
        entity_slug: str | None,
        tool_traces: list[ToolCallTrace],
    ) -> LiveQuoteResult | None:
        identifier = entity_slug or query
        try:
            if asset_type == "MUTUAL_FUND":
                res = await self.fetch_live_mf_nav(identifier, session=None)
                tool_traces.append(
                    ToolCallTrace(
                        tool_name="fetch_live_mf_nav",
                        arguments={"scheme_slug": identifier},
                        status="ok",
                        result_summary=f"nav={res.price_or_nav}",
                    )
                )
                return res
            if asset_type == "STOCK":
                res = await self.fetch_live_stock_quote(identifier, session=None)
                tool_traces.append(
                    ToolCallTrace(
                        tool_name="fetch_live_stock_quote",
                        arguments={"ticker": identifier},
                        status="ok",
                        result_summary=f"price={res.price_or_nav}",
                    )
                )
                return res
            try:
                res = await self.fetch_live_mf_nav(identifier, session=None)
                tool_traces.append(
                    ToolCallTrace(
                        tool_name="fetch_live_mf_nav",
                        arguments={"scheme_slug": identifier},
                        status="ok",
                        result_summary=f"nav={res.price_or_nav}",
                    )
                )
                return res
            except UnknownMarketEntityError:
                res = await self.fetch_live_stock_quote(identifier, session=None)
                tool_traces.append(
                    ToolCallTrace(
                        tool_name="fetch_live_stock_quote",
                        arguments={"ticker": identifier},
                        status="ok",
                        result_summary=f"price={res.price_or_nav}",
                    )
                )
                return res
        except UnknownMarketEntityError:
            return None

    def _run_offline_tier2(
        self,
        *,
        idx: _OfflineManifestCorpusIndex,
        query: str,
        asset_type: str | None,
        entity_slug: str | None,
        fact_category: str | None,
        tool_traces: list[ToolCallTrace],
    ) -> tuple[list[RetrievedChunk], list[str], int, int, str | None, bool]:
        attempted: list[str] = []
        chunks_1, docs_1 = idx.search_chunks(
            query,
            asset_type=asset_type,
            entity_slug=entity_slug,
            fact_category=fact_category,
            top_k=self._top_k_chunks,
            max_context_tokens=self._max_context_tokens,
        )
        # When an exact entity is targeted and top_k slots remain, include sibling chunks of the same
        # entity so multi-attribute questions (e.g. "lock-in period and Direct Plan TER") have full entity context.
        if entity_slug and fact_category and 0 < len(chunks_1) < self._top_k_chunks:
            extra_chunks, extra_docs = idx.search_chunks(
                query,
                asset_type=asset_type,
                entity_slug=entity_slug,
                fact_category=None,
                top_k=self._top_k_chunks,
                max_context_tokens=self._max_context_tokens,
            )
            seen_cids = {c.chunk_id for c in chunks_1}
            used_tokens = sum(c.token_count for c in chunks_1)
            for ec in extra_chunks:
                if len(chunks_1) >= self._top_k_chunks:
                    break
                if ec.chunk_id not in seen_cids and (used_tokens + ec.token_count) <= self._max_context_tokens:
                    chunks_1.append(ec)
                    seen_cids.add(ec.chunk_id)
                    used_tokens += ec.token_count
            for ed in extra_docs:
                if ed not in docs_1:
                    docs_1.append(ed)
        for d in docs_1:
            if d not in attempted:
                attempted.append(d)

        if self._retriever.grade_evidence_sufficiency(
            query=query,
            chunks=chunks_1,
            expected_entity_slug=entity_slug,
        ):
            tool_traces.append(
                ToolCallTrace(
                    tool_name="search_official_corpus",
                    arguments={
                        "query": query,
                        "asset_type": asset_type,
                        "entity_slug": entity_slug,
                        "fact_category": fact_category,
                    },
                    status="ok",
                    result_summary=f"chunks={len(chunks_1)} iterations=1",
                )
            )
            return chunks_1, attempted, 1, 1, None, True

        # Iteration 2: expand acronyms + relax filters
        expanded = expand_financial_acronyms(query)
        relaxed_slug = entity_slug if chunks_1 else None
        relaxed_asset = asset_type if relaxed_slug else None
        chunks_2, docs_2 = idx.search_chunks(
            expanded,
            asset_type=relaxed_asset,
            entity_slug=relaxed_slug,
            fact_category=None,
            top_k=self._top_k_chunks,
            max_context_tokens=self._max_context_tokens,
        )
        for d in docs_2:
            if d not in attempted:
                attempted.append(d)

        reformulated = expanded if expanded != query else f"{query} (relaxed filters)"
        if self._retriever.grade_evidence_sufficiency(
            query=expanded,
            chunks=chunks_2,
            expected_entity_slug=entity_slug,
        ):
            tool_traces.append(
                ToolCallTrace(
                    tool_name="search_official_corpus",
                    arguments={"query": expanded, "entity_slug": relaxed_slug},
                    status="ok",
                    result_summary=f"chunks={len(chunks_2)} iterations=2",
                )
            )
            return chunks_2, attempted, 2, 2, reformulated, True

        if not attempted:
            _, fallback_docs = idx.search_chunks(expanded, top_k=4)
            attempted.extend(fallback_docs[:4])

        tool_traces.append(
            ToolCallTrace(
                tool_name="search_official_corpus",
                arguments={"query": expanded},
                status="miss",
                result_summary="insufficient_evidence_after_2_iterations",
            )
        )
        return [], attempted[:6], 2, 2, reformulated, False

    def _get_offline_index(self) -> _OfflineManifestCorpusIndex:
        if self._offline_index is None:
            self._offline_index = _OfflineManifestCorpusIndex(self._manifest)
        return self._offline_index

    # --------------------------------------------------------------------------
    # Grounded Synthesis (LLM + Deterministic Zero-Hallucination Fallback)
    # --------------------------------------------------------------------------
    async def _synthesize_grounded_draft(
        self,
        *,
        query: str,
        decision: OrchestratorDecision,
        retrieval: RetrievalResult,
        revision_instruction: str | None,
    ) -> tuple[list[str], CitationPayload, list[dict[str, Any]], dict[str, Any]]:
        # 1. NOT_COVERED -> Capability-Guided Fallback Builder
        if retrieval.coverage_status == "NOT_COVERED" or retrieval.primary_citation is None:
            fb = build_capability_fallback(
                retrieval.attempted_docs,
                corpus_manifest=self._manifest,
                url_validator=self._validator,
                pii_firewall=self._firewall,
            )
            cit = CitationPayload(
                source_id="src_reg_amfi_faqs",
                title=fb.citation_title,
                url=fb.citation_url,
                last_checked_at=fb.last_updated_date,
                authority_type="AMFI",
            )
            return (
                fb.sentences,
                cit,
                fb.supported_categories,
                {"backend": "capability_fallback", "prompt_tokens": 0, "completion_tokens": 0, "cache_hit": False},
            )

        raw_cit = retrieval.primary_citation
        cit_payload = CitationPayload(
            source_id=raw_cit.source_id,
            title=raw_cit.title,
            url=raw_cit.url,
            last_checked_at=raw_cit.last_checked_at,
            authority_type=raw_cit.authority_type,
        )

        # 2. Tier-1 Canonical Explainer Reuse -> synthesize directly from verified canonical bullets
        if retrieval.coverage_status == "COVERED_CANONICAL" and retrieval.canonical_hit is not None:
            bullets = [b.strip() for b in retrieval.canonical_hit.bullets if b.strip()]
            sentences, _ = compress_to_sentence_budget(
                bullets[:3],
                max_sentences=self._settings.max_reply_sentences,
            )
            return (
                sentences,
                cit_payload,
                [],
                {"backend": "canonical_reuse", "prompt_tokens": 0, "completion_tokens": 0, "cache_hit": True},
            )

        # 3. Live-only quote -> deterministic crisp facts-only quote sentence (0 synthesis tokens)
        if (
            retrieval.coverage_status == "COVERED_LIVE_FETCH"
            and retrieval.live_quote is not None
            and not revision_instruction
        ):
            live_sentences = self._synthesize_live_quote_sentences(retrieval.live_quote)
            return (
                live_sentences,
                cit_payload,
                [],
                {"backend": "live_quote_template", "prompt_tokens": 0, "completion_tokens": 0, "cache_hit": False},
            )

        # 4. LLM Grounded Synthesis when configured & reachable
        if self._enable_llm_synthesis and self._model_router is not None:
            try:
                evidence_block = "\n---\n".join(
                    f"[Evidence {idx + 1}]: {eq}" for idx, eq in enumerate(retrieval.evidence_quotes[:5])
                )
                user_prompt_parts = [
                    f"Sanitized Investor Question: {query}",
                    f"Grounded Evidence Quotes:\n{evidence_block}",
                ]
                if revision_instruction:
                    user_prompt_parts.append(
                        f"MANDATORY COMPLIANCE REVISION INSTRUCTION: {revision_instruction}"
                    )
                llm_out, tel = await self._model_router.complete_structured(
                    "rag_synthesizer",
                    [{"role": "user", "content": "\n\n".join(user_prompt_parts)}],
                    _LLMSynthesisOutput,
                    system_prompt=_RAG_SYNTHESIZER_SYSTEM_PROMPT,
                )
                candidate_sentences, _ = compress_to_sentence_budget(
                    llm_out.draft_sentences,
                    max_sentences=self._settings.max_reply_sentences,
                )
                if candidate_sentences:
                    return (
                        candidate_sentences,
                        cit_payload,
                        [],
                        {
                            "backend": "model_router",
                            "model": tel.model,
                            "prompt_tokens": tel.prompt_tokens,
                            "completion_tokens": tel.completion_tokens,
                            "cache_hit": tel.cache_hit,
                        },
                    )
            except PIILeakageException:
                raise
            except (ModelRouterError, httpx.HTTPError, ValueError, KeyError, OSError) as exc:
                logger.info(
                    "RAG LLM synthesizer unavailable (%s); using deterministic grounded evidence synthesizer.",
                    exc.__class__.__name__,
                )

        # 5. Deterministic Grounded Evidence Synthesizer (100% numeric entailment against evidence_quotes)
        det_sentences = self._synthesize_deterministic_from_evidence(
            query=query,
            decision=decision,
            retrieval=retrieval,
        )
        return (
            det_sentences,
            cit_payload,
            [],
            {"backend": "deterministic_evidence", "prompt_tokens": 0, "completion_tokens": 0, "cache_hit": False},
        )

    @staticmethod
    def _synthesize_live_quote_sentences(live_quote: LiveQuoteResult) -> list[str]:
        as_of_date = live_quote.as_of_timestamp[:10] if len(live_quote.as_of_timestamp) >= 10 else date.today().isoformat()
        title = live_quote.entity_title or live_quote.source_title
        if live_quote.asset_type == "MUTUAL_FUND":
            return [
                f"The latest official AMFI Net Asset Value (NAV) for {title} is Rs. {live_quote.price_or_nav:.4f} as of {as_of_date}."
            ]
        return [
            f"The latest official share price for {title} is Rs. {live_quote.price_or_nav:.2f} as of {live_quote.as_of_timestamp}."
        ]

    def _synthesize_deterministic_from_evidence(
        self,
        *,
        query: str,
        decision: OrchestratorDecision,
        retrieval: RetrievalResult,
    ) -> list[str]:
        max_s = self._settings.max_reply_sentences
        assembled: list[str] = []

        # Include live quote sentence first on HYBRID queries
        if retrieval.live_quote is not None:
            assembled.extend(self._synthesize_live_quote_sentences(retrieval.live_quote))

        q_terms = _extract_meaningful_query_terms(query)
        entity_title_words: set[str] = set()
        if decision.detected_entities:
            primary_ent = decision.detected_entities[0]
            entity_title_words = set(
                _WORD_TOKEN_RE.findall(
                    f"{primary_ent.slug} {primary_ent.title or ''}".lower()
                )
            )
        # Focus scoring on non-entity factual intent terms (e.g. "exit", "load", "expense", "ratio", "isin")
        concept_terms = set(q_terms - entity_title_words)
        if "ter" in concept_terms:
            concept_terms.update({"expense", "ratio"})
        if not concept_terms:
            concept_terms = set(q_terms)

        # Extract clean prose lines from retrieved chunks (skipping prepended metadata header lines & raw pipe-table dividers)
        candidate_sentences: list[tuple[float, int, str]] = []
        seq_idx = 0
        scoped_chunks = list(retrieval.chunks[:4])
        if decision.detected_entities:
            primary_slug = decision.detected_entities[0].slug
            matching_chunks = [c for c in scoped_chunks if c.entity_slug == primary_slug]
            if matching_chunks:
                scoped_chunks = matching_chunks

        for chunk in scoped_chunks:
            prose_lines: list[str] = []
            pipe_rows: list[str] = []
            for raw_line in chunk.chunk_text.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith(
                    (
                        "Scheme:",
                        "Mutual Fund Scheme:",
                        "Stock:",
                        "Company:",
                        "Document:",
                        "Regulatory Guide:",
                        "Groww Official Help:",
                        "Entity:",
                        "Section:",
                        "#",
                    )
                ):
                    continue
                if line.startswith("|"):
                    if "---" not in line:
                        cells = [c.strip() for c in line.strip("|").split("|") if c.strip()]
                        if len(cells) >= 2 and cells[0].lower() not in (
                            "holding period",
                            "slab",
                            "attribute",
                            "metric",
                            "transaction type",
                            "kra status",
                            "segment / charge head",
                            "mutual fund scheme category",
                            "identifier / attribute",
                            "official exchange value",
                        ):
                            pipe_rows.append(f"{cells[0]}: {' — '.join(cells[1:])}.")
                    continue
                clean_md = re.sub(r"\*\*([^*]+)\*\*", r"\1", line)
                clean_md = re.sub(r"`([^`]+)`", r"\1", clean_md)
                clean_md = re.sub(r"^-\s+", "", clean_md)
                if clean_md.startswith(("Scheme Name:", "Company Name:", "Asset Management Company:")):
                    continue
                prose_lines.append(clean_md)

            for s in split_sentences(" ".join(prose_lines)):
                s_terms = set(_WORD_TOKEN_RE.findall(s.lower()))
                concept_hits = len(concept_terms & s_terms)
                general_hits = len(q_terms & s_terms)
                num_bonus = 0.8 if re.search(r"\d", s) else 0.0
                score = (concept_hits * 4.5) + (general_hits * 0.5) + num_bonus - (0.03 * seq_idx)
                candidate_sentences.append((score, seq_idx, s))
                seq_idx += 1

            # Also score table-row facts when user asks about specific attributes (e.g., "sector", "TER", "day 5")
            for row_s in pipe_rows:
                r_terms = set(_WORD_TOKEN_RE.findall(row_s.lower()))
                concept_hits = len(concept_terms & r_terms)
                if concept_hits >= 1:
                    candidate_sentences.append(((concept_hits * 4.3) + 0.7, seq_idx, row_s))
                    seq_idx += 1

        remaining_budget = max(1, max_s - len(assembled))
        if candidate_sentences:
            # Greedy marginal-coverage selection so multi-attribute questions cover every requested fact
            pool = list(candidate_sentences)
            chosen: list[tuple[int, str]] = []
            seen_norm: set[str] = set()
            covered_concepts: set[str] = set()
            while pool and len(chosen) < remaining_budget:
                best_idx = 0
                best_marginal_score = -1e9
                for p_idx, (base_score, order_idx, sent) in enumerate(pool):
                    s_terms = set(_WORD_TOKEN_RE.findall(sent.lower()))
                    novel_concepts = len((concept_terms - covered_concepts) & s_terms)
                    marginal_score = base_score + (novel_concepts * 6.0)
                    if marginal_score > best_marginal_score:
                        best_marginal_score = marginal_score
                        best_idx = p_idx
                _score, order_idx, sent = pool.pop(best_idx)
                norm_key = sent.lower().strip()
                if norm_key in seen_norm:
                    continue
                seen_norm.add(norm_key)
                covered_concepts.update(set(_WORD_TOKEN_RE.findall(sent.lower())) & concept_terms)
                chosen.append((order_idx, sent))
            chosen.sort(key=lambda pair: pair[0])
            assembled.extend(s for _, s in chosen)

        if not assembled and retrieval.evidence_quotes:
            fallback_sents = split_sentences(re.sub(r"\*\*([^*]+)\*\*", r"\1", retrieval.evidence_quotes[0]))
            assembled.extend(fallback_sents[:max_s])

        compressed, _ = compress_to_sentence_budget(assembled, max_sentences=max_s)
        return compressed or ["Verified official scheme details are available at the linked source."]

    # --------------------------------------------------------------------------
    # Structured Fact Card Builder (Customer Chat UX)
    # --------------------------------------------------------------------------
    def _build_fact_card(
        self,
        *,
        entity_slug: str | None,
        asset_type: str | None,
        retrieval: RetrievalResult,
        citation: CitationPayload,
    ) -> dict[str, Any] | None:
        if retrieval.coverage_status == "NOT_COVERED" or not entity_slug:
            return None

        if asset_type == "MUTUAL_FUND" and entity_slug in self._mf_manifest_by_slug:
            mf_meta = self._mf_manifest_by_slug[entity_slug]
            mf_facts = MUTUAL_FUND_FACTS.get(entity_slug, {})
            live_q = retrieval.live_quote
            return {
                "asset_type": "MUTUAL_FUND",
                "entity_slug": entity_slug,
                "title": mf_meta.get("title"),
                "amc_name": mf_meta.get("amc_name"),
                "category": mf_meta.get("category"),
                "amfi_scheme_code": mf_meta.get("amfi_scheme_code"),
                "latest_nav": live_q.price_or_nav if live_q is not None else None,
                "as_of": live_q.as_of_timestamp if live_q is not None else None,
                "expense_ratio_direct": mf_facts.get("expense_ratio_direct"),
                "exit_load": mf_facts.get("exit_load_summary"),
                "min_sip_inr": mf_facts.get("min_sip_inr"),
                "lock_in_period": mf_facts.get("lock_in_period"),
                "benchmark_index": mf_facts.get("benchmark_index"),
                "riskometer": mf_facts.get("riskometer"),
                "citation_url": citation.url,
                "citation_title": citation.title,
                "last_updated": citation.last_checked_at,
            }

        if asset_type == "STOCK" and entity_slug in self._stock_manifest_by_slug:
            stk_meta = self._stock_manifest_by_slug[entity_slug]
            stk_facts = STOCK_EXTRA_FACTS.get(entity_slug, {})
            live_q = retrieval.live_quote
            return {
                "asset_type": "STOCK",
                "entity_slug": entity_slug,
                "title": stk_meta.get("title"),
                "ticker_nse": stk_meta.get("ticker_nse"),
                "bse_code": stk_meta.get("bse_code"),
                "isin": stk_meta.get("isin"),
                "sector": stk_meta.get("sector"),
                "market_cap_category": stk_meta.get("market_cap_category"),
                "latest_price": live_q.price_or_nav if live_q is not None else None,
                "as_of": live_q.as_of_timestamp if live_q is not None else None,
                "settlement_cycle": stk_facts.get("settlement_cycle", "T+1 Rolling Settlement"),
                "citation_url": citation.url,
                "citation_title": citation.title,
                "last_updated": citation.last_checked_at,
            }

        return None
