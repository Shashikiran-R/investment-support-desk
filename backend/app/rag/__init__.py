from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    # embeddings
    "BatchEmbeddingResult": ("app.rag.embeddings", "BatchEmbeddingResult"),
    "compute_deterministic_embedding": ("app.rag.embeddings", "compute_deterministic_embedding"),
    "cosine_similarity": ("app.rag.embeddings", "cosine_similarity"),
    "embed_texts_resilient": ("app.rag.embeddings", "embed_texts_resilient"),
    # ingestion
    "ChunkPayload": ("app.rag.ingestion", "ChunkPayload"),
    "CorpusSyncSummary": ("app.rag.ingestion", "CorpusSyncSummary"),
    "MultiSourceETL": ("app.rag.ingestion", "MultiSourceETL"),
    "NormalizedDocument": ("app.rag.ingestion", "NormalizedDocument"),
    "TableAwareSemanticChunker": ("app.rag.ingestion", "TableAwareSemanticChunker"),
    "deterministic_source_uuid": ("app.rag.ingestion", "deterministic_source_uuid"),
    "estimate_token_count": ("app.rag.ingestion", "estimate_token_count"),
    # live_market
    "LiveMarketDataService": ("app.rag.live_market", "LiveMarketDataService"),
    "LiveQuoteResult": ("app.rag.live_market", "LiveQuoteResult"),
    "UnknownMarketEntityError": ("app.rag.live_market", "UnknownMarketEntityError"),
    "compute_mf_nav_expiry_utc": ("app.rag.live_market", "compute_mf_nav_expiry_utc"),
    "compute_stock_quote_expiry_utc": ("app.rag.live_market", "compute_stock_quote_expiry_utc"),
    "fetch_live_mf_nav": ("app.rag.live_market", "fetch_live_mf_nav"),
    "fetch_live_stock_quote": ("app.rag.live_market", "fetch_live_stock_quote"),
    "is_indian_market_hours": ("app.rag.live_market", "is_indian_market_hours"),
    "parse_amfi_navall_text": ("app.rag.live_market", "parse_amfi_navall_text"),
    # retriever
    "CanonicalExplainerHit": ("app.rag.retriever", "CanonicalExplainerHit"),
    "CitationMetadata": ("app.rag.retriever", "CitationMetadata"),
    "ManifestEntityResolver": ("app.rag.retriever", "ManifestEntityResolver"),
    "RetrievalResult": ("app.rag.retriever", "RetrievalResult"),
    "RetrievedChunk": ("app.rag.retriever", "RetrievedChunk"),
    "TwoTierAgenticRetriever": ("app.rag.retriever", "TwoTierAgenticRetriever"),
    "expand_financial_acronyms": ("app.rag.retriever", "expand_financial_acronyms"),
    "get_source_metadata": ("app.rag.retriever", "get_source_metadata"),
    "reciprocal_rank_fusion": ("app.rag.retriever", "reciprocal_rank_fusion"),
    "search_canonical_explainers": ("app.rag.retriever", "search_canonical_explainers"),
    "search_official_corpus": ("app.rag.retriever", "search_official_corpus"),
    # validators
    "CitationValidationError": ("app.rag.validators", "CitationValidationError"),
    "FallbackReplyPayload": ("app.rag.validators", "FallbackReplyPayload"),
    "OutputValidationError": ("app.rag.validators", "OutputValidationError"),
    "SentenceBudgetError": ("app.rag.validators", "SentenceBudgetError"),
    "ValidatedReplyPayload": ("app.rag.validators", "ValidatedReplyPayload"),
    "build_capability_fallback": ("app.rag.validators", "build_capability_fallback"),
    "compress_to_sentence_budget": ("app.rag.validators", "compress_to_sentence_budget"),
    "compress_to_sentence_budget_async": ("app.rag.validators", "compress_to_sentence_budget_async"),
    "count_sentences": ("app.rag.validators", "count_sentences"),
    "format_last_updated_footer": ("app.rag.validators", "format_last_updated_footer"),
    "get_supported_data_categories": ("app.rag.validators", "get_supported_data_categories"),
    "split_sentences": ("app.rag.validators", "split_sentences"),
    "strip_footer_lines": ("app.rag.validators", "strip_footer_lines"),
    "validate_and_format_reply": ("app.rag.validators", "validate_and_format_reply"),
    "validate_single_citation": ("app.rag.validators", "validate_single_citation"),
}

__all__ = sorted(_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        module_name, attr_name = _EXPORTS[name]
        mod = import_module(module_name)
        return getattr(mod, attr_name)
    raise AttributeError(f"module 'app.rag' has no attribute {name!r}")
