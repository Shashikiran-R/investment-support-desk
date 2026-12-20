from __future__ import annotations

from datetime import UTC, date, datetime
import json
import uuid

import httpx
import pytest
from sqlalchemy import create_engine, delete, func, select, text

from app.config import get_settings, load_corpus_manifest
from app.db.models import CanonicalExplainer, DocumentChunk, LiveQuoteCache, Source
from app.db.session import get_async_session_factory, normalize_sync_db_url
from app.rag.embeddings import (
    compute_deterministic_embedding,
    cosine_similarity,
    embed_texts_resilient,
)
from app.rag.ingestion import (
    MultiSourceETL,
    TableAwareSemanticChunker,
    extract_markdown_and_facts_from_raw_bytes,
)
from app.rag.live_market import (
    IST,
    LiveMarketDataService,
    UnknownMarketEntityError,
    compute_mf_nav_expiry_utc,
    compute_stock_quote_expiry_utc,
    is_indian_market_hours,
    parse_amfi_navall_text,
)
from app.rag.retriever import (
    TwoTierAgenticRetriever,
    expand_financial_acronyms,
    reciprocal_rank_fusion,
)
from app.rag.validators import (
    CitationValidationError,
    SentenceBudgetError,
    build_capability_fallback,
    compress_to_sentence_budget,
    count_sentences,
    format_last_updated_footer,
    get_supported_data_categories,
    split_sentences,
    validate_and_format_reply,
    validate_single_citation,
)
from app.security.log_sanitizer import PIILeakageException
from app.security.pii_firewall import PIIFirewall
from app.security.url_allowlist import UntrustedSourceError


def _postgres_reachable() -> bool:
    settings = get_settings()
    sync_url = normalize_sync_db_url(settings.database_sync_url or settings.database_url)
    engine = create_engine(sync_url, connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
    finally:
        engine.dispose()


# ==============================================================================
# 1. Multi-Source ETL, Allowlist Gating & Table-Aware Chunking Unit Tests
# ==============================================================================
def test_multi_source_etl_normalizes_all_74_manifest_sources_and_preserves_atomic_tables() -> None:
    etl = MultiSourceETL()
    as_of = date(2026, 12, 13)
    docs = etl.build_manifest_documents(checked_date=as_of)

    # 30 Mutual Funds (5 mandatory HDFC + 25 expanded) + 30 Stocks + 7 Regulatory + 7 Groww Help = 74
    assert len(docs) == 74
    mf_docs = [d for d in docs if d.asset_type == "MUTUAL_FUND"]
    stk_docs = [d for d in docs if d.asset_type == "STOCK"]
    reg_docs = [d for d in docs if d.asset_type == "REGULATORY"]
    sup_docs = [d for d in docs if d.asset_type == "PLATFORM_SUPPORT"]
    assert len(mf_docs) == 30
    assert len(stk_docs) == 30
    assert len(reg_docs) == 7
    assert len(sup_docs) == 7

    mandatory_hdfc_slugs = {
        "hdfc-top-100",
        "hdfc-mid-cap",
        "hdfc-small-cap",
        "hdfc-flexi-cap",
        "hdfc-balanced-advantage",
    }
    assert mandatory_hdfc_slugs.issubset({d.entity_slug for d in mf_docs})

    # Structured JSON fact block verification on MF & Stock documents
    midcap_doc = next(d for d in mf_docs if d.entity_slug == "hdfc-mid-cap")
    assert midcap_doc.structured_facts["expense_ratio_direct"] == "0.76%"
    assert "1.00%" in midcap_doc.structured_facts["exit_load_summary"]
    assert midcap_doc.structured_facts["min_sip_inr"] == 100
    assert midcap_doc.structured_facts["riskometer"] == "Very High"
    assert len(midcap_doc.content_sha256) == 64

    tcs_doc = next(d for d in stk_docs if d.entity_slug == "tcs")
    assert tcs_doc.structured_facts["isin"] == "INE467B01029"
    assert tcs_doc.structured_facts["ticker_nse"] == "TCS"
    assert tcs_doc.structured_facts["sector"] == "Information Technology"

    # Table-aware chunker verification: entity header prepended, <=500 token cap, 100% intact 7-day liquid table
    chunker = TableAwareSemanticChunker.from_routing_manifest()
    fw = PIIFirewall()
    all_chunks = []
    for doc in docs:
        doc_chunks = chunker.chunk_document(doc)
        assert len(doc_chunks) >= 1
        for ch in doc_chunks:
            assert ch.token_count <= 500, f"Chunk exceeded 500-token cap: {ch.token_count}"
            assert doc.entity_slug in ch.chunk_text
            assert "Section:" in ch.chunk_text
            assert fw.is_clean(ch.chunk_text), f"PII violation in corpus chunk for {doc.entity_slug}"
            all_chunks.append(ch)

    liquid_doc = next(d for d in mf_docs if d.entity_slug == "hdfc-liquid-fund")
    liquid_chunks = chunker.chunk_document(liquid_doc)
    exit_table_chunks = [
        c for c in liquid_chunks if c.contains_table and "| Investor exits on Day 1 |" in c.chunk_text
    ]
    assert len(exit_table_chunks) == 1
    intact_table_text = exit_table_chunks[0].chunk_text
    for day_num, rate in (
        ("| Investor exits on Day 1 |", "0.0070%"),
        ("| Investor exits on Day 2 |", "0.0065%"),
        ("| Investor exits on Day 3 |", "0.0060%"),
        ("| Investor exits on Day 4 |", "0.0055%"),
        ("| Investor exits on Day 5 |", "0.0050%"),
        ("| Investor exits on Day 6 |", "0.0045%"),
        ("| Investor exits from Day 7 onwards |", "0.0000%"),
    ):
        assert day_num in intact_table_text and rate in intact_table_text


async def test_etl_rejects_untrusted_urls_and_scrubs_html_footer_pii() -> None:
    tampered_manifest = {
        "mutual_funds": [
            {
                "source_id": "src_bad_reddit",
                "entity_slug": "bad-fund",
                "title": "Reddit Crowd Fund",
                "url": "https://www.reddit.com/r/IndiaInvestments/comments/bad",
                "authority_type": "AMC",
                "asset_type": "MUTUAL_FUND",
            }
        ],
        "stocks": [],
        "regulatory_docs": [],
        "platform_support_docs": [],
    }
    bad_etl = MultiSourceETL(corpus_manifest=tampered_manifest)
    with pytest.raises(UntrustedSourceError):
        bad_etl.build_manifest_documents()

    with pytest.raises(UntrustedSourceError):
        await bad_etl.fetch_live_pages(["https://www.moneycontrol.com/mutual-funds/nav"])

    # HTML parser must convert HTML <table> -> Markdown pipe table and scrub footer email/phone PII
    raw_html = b"""
    <html>
      <body>
        <nav>Skip Navigation</nav>
        <h2>Expense Ratio &amp; Exit Load</h2>
        <p>Total Expense Ratio is 0.76% for Direct Plan.</p>
        <table>
          <tr><th>Slab</th><th>Exit Load</th></tr>
          <tr><td>Within 1 Year</td><td>1.00%</td></tr>
          <tr><td>After 1 Year</td><td>Nil</td></tr>
        </table>
        <p>Customer helpline +91 9876543210 or email investor.help@gmail.com</p>
        <footer>Footer ignored</footer>
      </body>
    </html>
    """
    md, hints = extract_markdown_and_facts_from_raw_bytes(raw_html, "text/html")
    assert "| Slab | Exit Load |" in md
    assert "| Within 1 Year | 1.00% |" in md
    assert "9876543210" not in md
    assert "investor.help@gmail.com" not in md
    assert hints.get("detected_ter") == "0.76%"
    assert PIIFirewall().is_clean(md)


# ==============================================================================
# 2. Live Official Market Data Tools (AMFI NAV & NSE/Groww Stock Quotes + TTL)
# ==============================================================================
async def test_live_market_amfi_nav_and_stock_quote_parsing_ttl_and_caching() -> None:
    sample_amfi_txt = """
Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date

Open Ended Schemes(Equity Scheme - Mid Cap Fund)
HDFC Mutual Fund
118989;INF179K01XQ0;-;HDFC Mid-Cap Opportunities Fund - Direct Plan - Growth Option;201.6480;12-Dec-2026
118955;INF179K01UT0;-;HDFC Flexi Cap Fund - Direct Plan - Growth Option;2044.1200;12-Dec-2026
"""
    parsed = parse_amfi_navall_text(sample_amfi_txt)
    assert "118989" in parsed
    assert float(parsed["118989"][0]) == pytest.approx(201.648)

    call_counts = {"amfi": 0, "nse_tcs": 0}

    def _mock_market_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "amfiindia.com/spages/NAVAll.txt" in url:
            call_counts["amfi"] += 1
            return httpx.Response(200, text=sample_amfi_txt)
        if "nseindia.com/api/quote-equity" in url and "symbol=TCS" in url:
            call_counts["nse_tcs"] += 1
            return httpx.Response(
                200,
                text=json.dumps({"priceInfo": {"lastPrice": 4210.55}}),
                headers={"content-type": "application/json"},
            )
        return httpx.Response(404, text="not found")

    svc = LiveMarketDataService(http_transport=httpx.MockTransport(_mock_market_transport))

    # Market hours timestamp: Friday 11:00 IST (05:30 UTC)
    friday_market_utc = datetime(2026, 12, 11, 5, 30, tzinfo=UTC)
    assert is_indian_market_hours(friday_market_utc) is True

    # 1. Fetch Live MF NAV -> strictly facts-only keys + daily post-22:30 IST expiry
    mf_quote = await svc.fetch_live_mf_nav("hdfc-mid-cap", now_utc=friday_market_utc)
    assert set(mf_quote.keys()) == {"price_or_nav", "as_of_timestamp", "source_url", "source_title"}
    assert mf_quote["price_or_nav"] == pytest.approx(201.648)
    assert mf_quote["source_url"] == "https://portal.amfiindia.com/spages/NAVAll.txt"
    assert mf_quote.cache_hit is False
    assert call_counts["amfi"] == 1

    # Second call 2 hours later (before 22:30 IST) must hit cache with 0 extra HTTP requests
    mf_cached = await svc.fetch_live_mf_nav(
        "HDFC Mid-Cap Opportunities",
        now_utc=datetime(2026, 12, 11, 7, 30, tzinfo=UTC),
    )
    assert mf_cached.cache_hit is True
    assert mf_cached["price_or_nav"] == pytest.approx(201.648)
    assert call_counts["amfi"] == 1

    # Verify daily post-22:30 IST rollover logic
    before_cutoff_utc = datetime(2026, 12, 11, 16, 0, tzinfo=UTC)  # 21:30 IST
    after_cutoff_utc = datetime(2026, 12, 11, 17, 15, tzinfo=UTC)  # 22:45 IST
    exp_before = compute_mf_nav_expiry_utc(before_cutoff_utc).astimezone(IST)
    exp_after = compute_mf_nav_expiry_utc(after_cutoff_utc).astimezone(IST)
    assert (exp_before.day, exp_before.hour, exp_before.minute) == (11, 22, 30)
    assert (exp_after.day, exp_after.hour, exp_after.minute) == (12, 22, 30)

    # 2. Fetch Live Stock Quote -> 5-minute TTL during market hours
    stk_quote = await svc.fetch_live_stock_quote("TCS", now_utc=friday_market_utc)
    assert set(stk_quote.keys()) == {"price_or_nav", "as_of_timestamp", "source_url", "source_title"}
    assert stk_quote["price_or_nav"] == pytest.approx(4210.55)
    assert stk_quote["source_url"] == "https://www.nseindia.com/get-quotes/equity?symbol=TCS"
    assert stk_quote.cache_hit is False
    assert call_counts["nse_tcs"] == 1

    # Within 5 minutes (T + 3 min): cache hit
    stk_hit = await svc.fetch_live_stock_quote(
        "INE467B01029",
        now_utc=datetime(2026, 12, 11, 5, 33, tzinfo=UTC),
    )
    assert stk_hit.cache_hit is True
    assert call_counts["nse_tcs"] == 1

    # After 5 minutes (T + 6 min): TTL expired -> fresh HTTP fetch
    stk_refreshed = await svc.fetch_live_stock_quote(
        "tcs",
        now_utc=datetime(2026, 12, 11, 5, 36, tzinfo=UTC),
    )
    assert stk_refreshed.cache_hit is False
    assert call_counts["nse_tcs"] == 2

    stock_exp = compute_stock_quote_expiry_utc(friday_market_utc)
    assert (stock_exp - friday_market_utc).total_seconds() == 300

    # Untracked entity must raise UnknownMarketEntityError
    with pytest.raises(UnknownMarketEntityError):
        await svc.fetch_live_stock_quote("DOGECOIN")


# ==============================================================================
# 3. Deterministic Output Validators & Capability-Guided Fallback Unit Tests
# ==============================================================================
def test_abbreviation_safe_sentence_splitter_compression_citation_and_fallback() -> None:
    tricky_text = (
        "HDFC Liquid Fund (Direct Plan) charges a Direct TER of 0.20% p.a. and a Day-5 SEBI graded exit load "
        "of 0.0050% (e.g., Rs. 5.00 per Rs. 1,00,000 redeemed before 3.00 p.m. IST). "
        "The minimum SIP investment is Rs. 500.00 on groww.in as per HDFC Asset Management Co. Ltd. disclosures. "
        "Redemptions from Day 7 onwards carry 0.00% exit load."
    )
    sentences = split_sentences(tricky_text)
    assert len(sentences) == 3
    assert count_sentences(tricky_text) == 3

    # 5-sentence verbose draft must compress cleanly to <= 3 sentences in a single pass
    verbose_draft = (
        "HDFC Mid-Cap Opportunities Fund Direct Plan charges a Total Expense Ratio of 0.76% per annum. "
        "An exit load of 1.00% applies if units are redeemed within 1 year of allotment. "
        "No exit load applies after 1 year from allotment. "
        "The minimum SIP amount is Rs. 100. "
        "A statutory stamp duty of 0.005% applies on purchases."
    )
    assert count_sentences(verbose_draft) == 5
    compressed_sents, was_compressed = compress_to_sentence_budget(verbose_draft, max_sentences=3)
    assert was_compressed is True
    assert 1 <= len(compressed_sents) <= 3
    assert "0.76%" in " ".join(compressed_sents)

    # Full validate_and_format_reply strips LLM-invented footer & injects exact source.last_checked_at
    spoofed_input = verbose_draft + "\nSource: Fake Blog (https://reddit.com/r/fake)\nLast updated: 1999-01-01"
    validated = validate_and_format_reply(
        spoofed_input,
        citation_url="https://www.hdfcfund.com/product-solutions/overview/hdfc-mid-cap-opportunities-fund/direct",
        citation_title="HDFC Mid-Cap Opportunities Fund - Direct Plan Growth",
        source_last_checked_at=date(2026, 12, 13),
    )
    assert 1 <= validated.sentence_count <= 3
    assert validated.compressed is True
    assert validated.last_updated_footer == "Last updated: 2026-12-13"
    assert "1999-01-01" not in validated.formatted_reply
    assert "reddit.com" not in validated.formatted_reply
    assert validated.formatted_reply.endswith("Last updated: 2026-12-13")

    # Auto-compress disabled on >3 sentences must raise SentenceBudgetError
    with pytest.raises(SentenceBudgetError):
        validate_and_format_reply(
            verbose_draft,
            citation_url="https://www.hdfcfund.com/product-solutions/overview/hdfc-mid-cap-opportunities-fund/direct",
            citation_title="HDFC Mid-Cap Opportunities Fund",
            source_last_checked_at="2026-12-13",
            auto_compress=False,
        )

    # Citation validation: reject 0 URLs, 2 URLs, untrusted domain, and hallucinated path on official host
    with pytest.raises(CitationValidationError):
        validate_single_citation([])
    with pytest.raises(CitationValidationError):
        validate_single_citation(
            [
                "https://www.hdfcfund.com/product-solutions/overview/hdfc-large-cap-fund/direct",
                "https://groww.in/pricing",
            ]
        )
    with pytest.raises(CitationValidationError):
        validate_single_citation("https://www.reddit.com/r/IndiaInvestments")
    with pytest.raises(CitationValidationError):
        validate_single_citation("https://www.hdfcfund.com/non-existent-hallucinated-url")

    # Outbound PII leak inside reply validator must abort with PIILeakageException
    with pytest.raises(PIILeakageException):
        validate_and_format_reply(
            "Your PAN ABCDE1234F has been verified.",
            citation_url="https://groww.in/help/my-account/kyc",
            citation_title="Groww Help Center - KYC",
            source_last_checked_at="2026-12-13",
        )

    # Capability-Guided Fallback Builder: exact attempted_docs + all 4 supported data categories
    attempted = [
        "AMFI Frequently Asked Questions on Mutual Funds, SIPs & Taxation",
        "SEBI Secondary Market T+1 Rolling Settlement & IPO ASBA Guidelines",
    ]
    fallback = build_capability_fallback(
        attempted,
        source_last_checked_at=date(2026, 12, 13),
    )
    assert 1 <= fallback.sentence_count <= 3
    assert fallback.attempted_docs == attempted
    for doc_title in attempted:
        assert doc_title in fallback.draft_text
    assert len(fallback.supported_categories) == 4
    expected_labels = {
        "Mutual Fund Facts & Live NAVs",
        "Stock Profiles & Live Quotes",
        "Groww Platform & App Troubleshooting",
        "SEBI / AMFI Regulatory & Fee Rules",
    }
    assert {c["label"] for c in fallback.supported_categories} == expected_labels
    for label in expected_labels:
        assert label in fallback.draft_text
    assert fallback.last_updated_footer == format_last_updated_footer("2026-12-13")


def test_rrf_fusion_acronym_expansion_and_embedding_guard() -> None:
    id_a, id_b, id_c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    fused = reciprocal_rank_fusion([[id_a, id_b], [id_b, id_c]], rrf_k=60)
    # id_b appears in both dense (#2) and lexical (#1), outranking single-list items
    assert fused[id_b] > fused[id_a] > fused[id_c]

    expanded = expand_financial_acronyms("What is the TER and CAS process for ELSS?")
    assert "Total Expense Ratio" in expanded
    assert "Consolidated Account Statement" in expanded
    assert "Equity Linked Savings Scheme" in expanded

    v1 = compute_deterministic_embedding("What is the exit load of HDFC Mid-Cap Opportunities Fund?")
    v2 = compute_deterministic_embedding("HDFC Mid-Cap Opportunities Fund exit load redemption penalty")
    v_unrelated = compute_deterministic_embedding("Download consolidated account statement for stock demat")
    assert len(v1) == 768
    assert cosine_similarity(v1, v2) > cosine_similarity(v1, v_unrelated) + 0.25


async def test_embed_texts_resilient_blocks_pii() -> None:
    with pytest.raises(PIILeakageException):
        await embed_texts_resilient(["Check PAN ABCDE1234F"])


# ==============================================================================
# 4. Live PostgreSQL + pgvector End-to-End ETL & Two-Tier Agentic RAG Tests
# ==============================================================================
@pytest.mark.skipif(not _postgres_reachable(), reason="PostgreSQL live connection unavailable in sandbox")
async def test_postgres_etl_sync_idempotency_and_two_tier_agentic_rag_paths() -> None:
    etl = MultiSourceETL()
    today = date.today()

    # 1. Sync full 74-source official corpus to PostgreSQL
    first_sync = await etl.sync_to_database(fetch_live=False, force_reindex=False, checked_date=today)
    assert first_sync.total_manifest_sources == 74
    assert (
        first_sync.inserted_sources + first_sync.updated_sources + first_sync.unchanged_sources
    ) == 74

    # 2. Second immediate sync must detect identical content_sha256 across all 74 sources and skip re-chunking
    second_sync = await etl.sync_to_database(fetch_live=False, force_reindex=False, checked_date=today)
    assert second_sync.unchanged_sources == 74
    assert second_sync.total_chunks_written == 0

    session_factory = get_async_session_factory()
    async with session_factory() as session:
        source_count = (
            await session.execute(select(func.count(Source.id)).where(Source.is_active.is_(True)))
        ).scalar_one()
        chunk_count = (await session.execute(select(func.count(DocumentChunk.id)))).scalar_one()
        null_checked = (
            await session.execute(select(func.count(Source.id)).where(Source.last_checked_at.is_(None)))
        ).scalar_one()
        assert source_count >= 74
        assert chunk_count >= 74
        assert null_checked == 0

    # Configure retriever with deterministic mock live transport so live market tests don't depend on external WAN
    sample_amfi = (
        "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date\n"
        "118989;INF179K01XQ0;-;HDFC Mid-Cap Opportunities Fund - Direct Plan - Growth Option;202.3500;13-Dec-2026\n"
        "118955;INF179K01UT0;-;HDFC Flexi Cap Fund - Direct Plan - Growth Option;2051.8000;13-Dec-2026\n"
    )

    def _live_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "NAVAll.txt" in u:
            return httpx.Response(200, text=sample_amfi)
        if "quote-equity" in u and "symbol=TCS" in u:
            return httpx.Response(200, json={"priceInfo": {"lastPrice": 4198.75}})
        return httpx.Response(404)

    live_svc = LiveMarketDataService(
        session_factory=session_factory,
        http_transport=httpx.MockTransport(_live_handler),
    )
    retriever = TwoTierAgenticRetriever(
        session_factory=session_factory,
        live_market_service=live_svc,
    )

    # (a) Live NAV & Live Stock Quote queries -> Path B (`LIVE_SCRAPE`), zero Tier-2 static search
    live_mf_res = await retriever.retrieve(
        "What is today's latest NAV of HDFC Mid-Cap Opportunities Fund Direct Growth?"
    )
    assert live_mf_res.executed_strategy == "LIVE_SCRAPE"
    assert live_mf_res.coverage_status == "COVERED_LIVE_FETCH"
    assert live_mf_res.retrieval_mode == "LIVE_FETCH"
    assert live_mf_res.live_calls_executed == 1
    assert live_mf_res.tier2_searches_executed == 0
    assert live_mf_res.live_quote is not None
    assert live_mf_res.live_quote["price_or_nav"] == pytest.approx(202.35)

    live_stk_res = await retriever.retrieve("What is the current share price of TCS on NSE right now?")
    assert live_stk_res.executed_strategy == "LIVE_SCRAPE"
    assert live_stk_res.coverage_status == "COVERED_LIVE_FETCH"
    assert live_stk_res.live_calls_executed == 1
    assert live_stk_res.tier2_searches_executed == 0
    assert live_stk_res.live_quote is not None
    assert live_stk_res.live_quote["price_or_nav"] == pytest.approx(4198.75)

    # Verify live_quote_cache rows persisted in PostgreSQL
    async with session_factory() as session:
        cached_slugs = set(
            (
                await session.execute(
                    select(LiveQuoteCache.entity_slug).where(
                        LiveQuoteCache.entity_slug.in_(["hdfc-mid-cap", "tcs"])
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {"hdfc-mid-cap", "tcs"}.issubset(cached_slugs)

    # (b) Static Fee / Liquid Exit-Load / KYC queries -> Path A (`STATIC_RAG`), zero live scraping
    static_fee_res = await retriever.retrieve(
        "What is the exit load and expense ratio of HDFC Mid-Cap Opportunities Fund Direct Plan?"
    )
    assert static_fee_res.executed_strategy == "STATIC_RAG"
    assert static_fee_res.coverage_status == "COVERED_CORPUS"
    assert static_fee_res.live_calls_executed == 0
    assert static_fee_res.tier2_searches_executed >= 1
    assert static_fee_res.total_context_tokens <= 1500
    joined_fee_ev = " ".join(static_fee_res.evidence_quotes)
    assert "0.76%" in joined_fee_ev
    assert "1.00%" in joined_fee_ev

    liquid_day5_res = await retriever.retrieve(
        "If I withdraw from HDFC Liquid on day 5, is there still a redemption penalty?"
    )
    assert liquid_day5_res.coverage_status == "COVERED_CORPUS"
    assert liquid_day5_res.live_calls_executed == 0
    assert "0.0050%" in " ".join(liquid_day5_res.evidence_quotes)

    kyc_res = await retriever.retrieve(
        "My KYC re-verification is stuck on Groww and blocking my SIP installment. How do I fix it?"
    )
    assert kyc_res.coverage_status == "COVERED_CORPUS"
    assert kyc_res.live_calls_executed == 0
    assert "DigiLocker" in " ".join(kyc_res.evidence_quotes)

    # (c) Hybrid Query -> Path C (`HYBRID`) concurrent live NAV + static exit load
    hybrid_res = await retriever.retrieve(
        "What is today's NAV and exit load slab for HDFC Flexi Cap Fund?"
    )
    assert hybrid_res.executed_strategy == "HYBRID"
    assert hybrid_res.coverage_status == "COVERED_HYBRID"
    assert hybrid_res.live_calls_executed == 1
    assert hybrid_res.tier2_searches_executed >= 1
    assert hybrid_res.live_quote is not None
    assert hybrid_res.live_quote["price_or_nav"] == pytest.approx(2051.80)
    assert "1.00%" in " ".join(hybrid_res.evidence_quotes)

    # (d) Tier-1 Canonical Explainer Fast-Path -> short-circuits with tier2_searches_executed == 0
    temp_explainer_id = uuid.uuid4()
    async with session_factory() as session:
        src_rows = (
            await session.execute(
                select(Source).where(
                    Source.entity_slug.in_(["groww-redemption-withdrawals", "amfi-exit-load-cut-off"])
                )
            )
        ).scalars().all()
        assert len(src_rows) == 2
        bullets = [
            "Domestic equity and hybrid mutual fund redemptions on Groww credit to your primary bank account in T+2 working days.",
            "Liquid and overnight mutual fund redemptions placed before the 3:00 PM IST cut-off settle in T+1 working day.",
            "Weekends and exchange/bank holidays are excluded when counting T+1 or T+2 redemption payout timelines.",
        ]
        exp_vec = compute_deterministic_embedding(
            "Mutual fund redemption payout taking T+2 working days bank credit timeline " + " ".join(bullets)
        )
        session.add(
            CanonicalExplainer(
                id=temp_explainer_id,
                topic_key="general::redemption_payout_timeline",
                topic_title="Mutual Fund Redemption Payout T+1 / T+2 Bank Credit Timeline",
                bullets=bullets,
                source_link_1_id=src_rows[0].id,
                source_link_2_id=src_rows[1].id,
                status="ACTIVE",
                reuse_count=0,
                embedding=exp_vec,
            )
        )
        await session.commit()

    try:
        canonical_res = await retriever.retrieve(
            "Why is my mutual fund redemption payout taking T+2 working days for bank credit?"
        )
        assert canonical_res.coverage_status == "COVERED_CANONICAL"
        assert canonical_res.retrieval_mode == "CANONICAL_REUSE"
        assert canonical_res.reused_explainer_id == temp_explainer_id
        assert canonical_res.tier2_searches_executed == 0
        assert canonical_res.live_calls_executed == 0
        assert canonical_res.canonical_hit is not None
        assert canonical_res.canonical_hit.reuse_count == 1
    finally:
        async with session_factory() as cleanup_session:
            await cleanup_session.execute(
                delete(CanonicalExplainer).where(CanonicalExplainer.id == temp_explainer_id)
            )
            await cleanup_session.commit()

    # (e) Uncovered / Out-of-Scope queries -> Bounded 2-iteration search + exact attempted_docs + 4 categories
    for uncovered_q in (
        "Who won the India vs Australia Test match yesterday?",
        "Is RBI Retail Direct opening a new Sovereign Gold Bond subscription window for NRIs?",
        "What is the exit load of Vanguard S&P 500 Index Fund?",
    ):
        miss_res = await retriever.retrieve(uncovered_q)
        assert miss_res.coverage_status == "NOT_COVERED"
        assert miss_res.retrieval_mode == "FALLBACK"
        assert miss_res.retrieval_iterations == 2
        assert len(miss_res.attempted_docs) >= 1
        assert len(miss_res.supported_categories) == 4
        fb = build_capability_fallback(miss_res.attempted_docs)
        assert 1 <= fb.sentence_count <= 3
        assert len(fb.supported_categories) == 4
