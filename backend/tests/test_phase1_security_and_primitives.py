from __future__ import annotations

import io
import json
import logging
from typing import Any
import uuid

from fastapi.testclient import TestClient
import httpx
from pydantic import BaseModel
import pytest

from app.config import Settings, load_corpus_manifest
from app.db.models import (
    ALL_PHASE1_TABLES,
    Base,
    InvestorQuestion,
    PlayStoreReview,
    ReplyDraft,
)
from app.llm.model_router import ModelRouter
from app.loops.base import (
    BaseLoop,
    CanonicalExplainerPublishedEvent,
    CompiledStateGraph,
    CorpusRefreshedEvent,
    DomainEvent,
    EvalSuiteSpec,
    SharedServices,
    TopicSpikeEvent,
)
from app.loops.registry import EventBus, LoopRegistry
from app.main import create_app
from app.security.log_sanitizer import (
    PIILeakageException,
    ZeroPIILogFilter,
    assert_orm_instance_clean,
    assert_state_checkpoint_clean,
    structlog_zero_pii_processor,
)
from app.security.pii_firewall import (
    PIICategory,
    PIIFirewall,
    PIIMode,
    generate_verhoeff_aadhaar,
    verify_verhoeff,
)
from app.security.url_allowlist import OfficialSourceValidator, UntrustedSourceError


# ==============================================================================
# 1. Zero-PII Firewall Tests (Layer 1 Regex/Checksum + Layer 2 Contextual)
# ==============================================================================
def test_verhoeff_checksum_valid_and_corrupted() -> None:
    valid_aadhaar = generate_verhoeff_aadhaar("23456789012")
    assert len(valid_aadhaar) == 12
    assert verify_verhoeff(valid_aadhaar) is True
    # Spaced and hyphenated valid Aadhaar must also pass Verhoeff
    spaced = f"{valid_aadhaar[:4]} {valid_aadhaar[4:8]} {valid_aadhaar[8:]}"
    hyphenated = f"{valid_aadhaar[:4]}-{valid_aadhaar[4:8]}-{valid_aadhaar[8:]}"
    assert verify_verhoeff(spaced) is True
    assert verify_verhoeff(hyphenated) is True

    # Flipping last digit must fail Verhoeff
    flipped_last = "0" if valid_aadhaar[-1] != "0" else "1"
    corrupted = valid_aadhaar[:-1] + flipped_last
    assert verify_verhoeff(corrupted) is False
    assert verify_verhoeff("123456789012") is False  # Aadhaar cannot start with 0 or 1


@pytest.mark.parametrize(
    ("raw_payload", "expected_category", "secret_fragments"),
    [
        ("My PAN card is ABCDE1234F, why is KYC pending?", PIICategory.PAN, ["ABCDE1234F"]),
        ("pan: abcde 1234 f stuck on groww", PIICategory.PAN, ["abcde 1234 f"]),
        ("PAN number ABCDE-1234-F verification issue", PIICategory.PAN, ["ABCDE-1234-F"]),
        ("Obfuscated PAN A B C D E 1 2 3 4 F", PIICategory.PAN, ["A B C D E 1 2 3 4 F"]),
        (
            f"Aadhaar {generate_verhoeff_aadhaar('34567890123')} failed e-sign",
            PIICategory.AADHAAR,
            [generate_verhoeff_aadhaar("34567890123")],
        ),
        ("My Aadhaar is 2345 6789 0123", PIICategory.AADHAAR, ["2345 6789 0123", "2345"]),
        ("UID 2345-6789-0123 rejected", PIICategory.AADHAAR, ["2345-6789-0123"]),
        ("Unlabeled 12-digit ID 234567890123", PIICategory.AADHAAR, ["234567890123"]),
        (
            "My aadhaar is two three four five six seven eight nine zero one two three",
            PIICategory.AADHAAR,
            ["two three four five six seven eight nine"],
        ),
        (
            "Refund not credited to bank account 98765432101234",
            PIICategory.BANK_ACCOUNT,
            ["98765432101234"],
        ),
        (
            "My HDFC folio 12345678901 redemption delayed",
            PIICategory.BANK_ACCOUNT,
            ["12345678901"],
        ),
        ("Bank IFSC HDFC0001234 mandate error", PIICategory.IFSC, ["HDFC0001234"]),
        ("My OTP is 482910 please check", PIICategory.OTP_PIN, ["482910"]),
        ("482910 is my verification code", PIICategory.OTP_PIN, ["482910"]),
        ("Groww MPIN: 7391 not working", PIICategory.OTP_PIN, ["7391"]),
        ("My otp is four eight two nine", PIICategory.OTP_PIN, ["four eight two nine"]),
        ("Call me on +91 9876543210 urgently", PIICategory.PHONE, ["9876543210"]),
        ("Mobile +91-98765-43210 SIP alert missing", PIICategory.PHONE, ["98765-43210"]),
        ("Registered phone 9123456789", PIICategory.PHONE, ["9123456789"]),
        ("Email me at investor.rahul@gmail.com", PIICategory.EMAIL, ["investor.rahul@gmail.com"]),
        (
            "Contact investor [at] outlook [dot] com",
            PIICategory.EMAIL,
            ["investor [at] outlook [dot] com"],
        ),
        ("Autopay failed on UPI rahul.sharma@okhdfcbank", PIICategory.CONTEXTUAL_PII, ["rahul.sharma@okhdfcbank"]),
    ],
)
def test_pii_firewall_blocks_and_redacts_all_indian_identifiers(
    raw_payload: str,
    expected_category: PIICategory,
    secret_fragments: list[str],
) -> None:
    fw = PIIFirewall()

    # Mode 1: REJECT_AND_STUB (Response Loop)
    reject_res = fw.scan(raw_payload, mode=PIIMode.REJECT_AND_STUB)
    assert reject_res.contains_pii is True
    assert reject_res.blocked is True
    assert expected_category in reject_res.detected_categories
    assert reject_res.refusal_message is not None
    for secret in secret_fragments:
        assert secret not in reject_res.sanitized_text
        assert secret not in reject_res.stub_text
        assert secret not in repr(reject_res)

    # Mode 2: SCRUB_INLINE (Weekly Play Store CSV Loop)
    scrub_res = fw.scan(raw_payload, mode=PIIMode.SCRUB_INLINE)
    assert scrub_res.contains_pii is True
    assert scrub_res.blocked is False
    assert expected_category in scrub_res.detected_categories
    assert "[REDACTED_" in scrub_res.sanitized_text
    for secret in secret_fragments:
        assert secret not in scrub_res.sanitized_text


def test_pii_firewall_zero_false_positives_across_entire_corpus_and_financial_queries() -> None:
    fw = PIIFirewall()
    corpus = load_corpus_manifest()

    # Every MF title, slug, AMFI scheme code, alias, stock title, symbol, and ISIN must pass cleanly
    for mf in corpus["mutual_funds"]:
        sample = (
            f"What is the expense ratio and exit load of {mf['title']} "
            f"({mf['entity_slug']}, AMFI code {mf['amfi_scheme_code']})?"
        )
        assert fw.is_clean(sample), f"False positive on MF corpus entry: {sample}"

    for stock in corpus["stocks"]:
        sample = (
            f"What is the live quote and sector for {stock['title']} "
            f"(Ticker: {stock.get('nse_symbol', '')}, ISIN: {stock.get('isin', '')})?"
        )
        assert fw.is_clean(sample), f"False positive on Stock corpus entry: {sample}"

    safe_queries = [
        "What is the exit load of 1.00% if redeemed within 365 days on HDFC Mid-Cap Opportunities Fund?",
        "How do I reset my 4-digit Groww PIN if I forgot it?",
        "Why did my SIP OTP fail in 2026 on Android?",
        "If I invest Rs 50,000 per month in Parag Parikh Flexi Cap Fund, what is the minimum SIP?",
        "What is the SEBI stamp duty of 0.005% on mutual fund purchases?",
        "request_id=f72c8f21-6201-4293-8212-a94dbb76dfc0 trace=12345678-2345-6789-0123-987654321012",
        "sha256=" + ("9" * 64),
    ]
    for q in safe_queries:
        assert fw.is_clean(q), f"False positive on valid investor question: {q}"


# ==============================================================================
# 2. Log Hygiene, State Checkpoint Scrubber & SQLAlchemy Pre-Flush Guard
# ==============================================================================
def test_zero_pii_log_filter_and_structlog_processor() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s | %(message)s"))
    handler.addFilter(ZeroPIILogFilter())

    test_logger = logging.getLogger("isd.test.pii_log_capture")
    test_logger.handlers = [handler]
    test_logger.setLevel(logging.INFO)
    test_logger.propagate = False

    valid_aadhaar = generate_verhoeff_aadhaar("45678901234")
    test_logger.info(
        "Incoming debug payload pan=%s aadhaar=%s phone=%s otp=%s acct=%s",
        "ABCDE1234F",
        valid_aadhaar,
        "+91 9876543210",
        "My OTP is 654321",
        "Account 987654321098",
    )

    captured = stream.getvalue()
    assert "ABCDE1234F" not in captured
    assert valid_aadhaar not in captured
    assert "9876543210" not in captured
    assert "654321" not in captured
    assert "987654321098" not in captured
    assert "[REDACTED_PAN]" in captured
    assert "[REDACTED_AADHAAR]" in captured
    assert "[REDACTED_PHONE]" in captured
    assert "[REDACTED_OTP]" in captured
    assert "[REDACTED_ACCOUNT]" in captured

    # Structlog processor verification
    event_dict = {
        "event": "csv_row_processed",
        "nested": {"comment": "PAN ABCDE1234F and IFSC HDFC0001234"},
    }
    sanitized_event = structlog_zero_pii_processor(None, "info", event_dict)
    serialized = json.dumps(sanitized_event)
    assert "ABCDE1234F" not in serialized
    assert "HDFC0001234" not in serialized
    assert "[REDACTED_PAN]" in serialized
    assert "[REDACTED_IFSC]" in serialized


def test_state_checkpoint_and_orm_pii_guards_raise_without_leaking_secret() -> None:
    dirty_state = {
        "question_id": str(uuid.uuid4()),
        "messages": [{"role": "user", "content": "Here is my PAN ABCDE1234F"}],
    }
    with pytest.raises(PIILeakageException) as exc_info:
        assert_state_checkpoint_clean(dirty_state, checkpoint_name="response_loop")
    # Exception text must identify category & field, NEVER the raw PAN
    assert "PAN" in str(exc_info.value)
    assert "ABCDE1234F" not in str(exc_info.value)

    # ORM instance guard check across InvestorQuestion, PlayStoreReview, ReplyDraft
    dirty_question = InvestorQuestion(
        sanitized_text="Unredacted Aadhaar 2345 6789 0123",
        pii_blocked=False,
    )
    with pytest.raises(PIILeakageException) as orm_exc:
        assert_orm_instance_clean(dirty_question)
    assert "AADHAAR" in str(orm_exc.value)
    assert "2345" not in str(orm_exc.value)

    clean_review = PlayStoreReview(
        external_review_hash="sha256_abc123",
        rating=2,
        text_scrubbed="KYC failed for [REDACTED_PAN], app stuck on upload screen.",
        pii_was_redacted=True,
    )
    assert_orm_instance_clean(clean_review)

    clean_draft = ReplyDraft(
        question_id=uuid.uuid4(),
        draft_text="HDFC Mid-Cap Opportunities Fund charges 1% exit load within 1 year.",
        sentence_count=1,
        status="PENDING_REVIEW",
    )
    assert_orm_instance_clean(clean_draft)


def test_fastapi_zero_pii_ingress_middleware_blocks_query_and_body_pii() -> None:
    test_app = create_app()
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(ZeroPIILogFilter())
    app_logger = logging.getLogger("isd.app")
    app_logger.addHandler(handler)

    try:
        with TestClient(test_app) as client:
            # 1. Query string PII injection must be rejected with 422
            q_resp = client.get("/health?debug_pan=ABCDE1234F")
            assert q_resp.status_code == 422
            q_json = q_resp.json()
            assert q_json["pii_blocked"] is True
            assert "PAN" in q_json["detected_categories"]
            assert "ABCDE1234F" not in q_resp.text

            # 2. Non-loop JSON body with PII (e.g., operator edit payload) must be rejected with 422
            b_resp = client.patch(
                "/api/drafts/00000000-0000-0000-0000-000000000001",
                json={"draft_text": "Call +91 9876543210 for refund"},
            )
            assert b_resp.status_code == 422
            assert b_resp.json()["pii_blocked"] is True
            assert "9876543210" not in b_resp.text

        logs = stream.getvalue()
        assert "ABCDE1234F" not in logs
        assert "9876543210" not in logs
    finally:
        app_logger.removeHandler(handler)


# ==============================================================================
# 3. Official Domain Allowlist Validator Tests
# ==============================================================================
def test_official_source_validator_accepts_official_and_rejects_forums_blogs_and_spoofs() -> None:
    # Valid official ingestion URLs (works both statically and via instance)
    valid_hdfc = OfficialSourceValidator.validate_url(
        "https://www.hdfcfund.com/product-solutions/overview/hdfc-large-cap-fund/direct"
    )
    assert valid_hdfc.authority_type == "AMC"
    assert valid_hdfc.verified_in_corpus is True

    valid_groww = OfficialSourceValidator.validate_url(
        "https://groww.in/mutual-funds/hdfc-mid-cap-opportunities-fund-direct-growth",
        gate="output",
    )
    assert valid_groww.authority_type == "GROWW_OFFICIAL"
    assert valid_groww.verified_in_corpus is True

    # Untrusted / excluded URLs that MUST raise UntrustedSourceError
    rejected_urls = [
        ("https://www.reddit.com/r/IndiaInvestments/comments/groww_kyc", "excluded_community_forum"),
        ("https://old.reddit.com/r/mutualfunds/hdfc", "excluded_community_forum"),
        ("https://stackoverflow.com/questions/12345/groww-api", "excluded_community_forum"),
        ("https://money.stackexchange.com/questions/999/exit-load", "excluded_community_forum"),
        ("https://www.quora.com/Is-HDFC-Mid-Cap-good", "excluded_community_forum"),
        ("https://www.moneycontrol.com/mutual-funds/nav/hdfc", "excluded_third_party_blog_or_aggregator"),
        ("https://www.valueresearchonline.com/funds/1234", "excluded_third_party_blog_or_aggregator"),
        ("https://medium.com/@finblogger/best-sip-2026", "excluded_third_party_blog_or_aggregator"),
        ("https://substack.com/home/post/p-123", "excluded_third_party_blog_or_aggregator"),
        ("http://groww.in/mutual-funds/hdfc-small-cap-fund-direct-growth", "non_https_scheme"),
        ("https://unregistered-subdomain.groww.in/docs", "unregistered_subdomain"),
        ("https://groww.in@evil-attacker.example.com/phish", "userinfo_prohibited"),
        ("https://192.168.1.1/mutual-funds", "ip_literal_prohibited"),
        ("https://random-finance-blog.io/hdfc-review", "domain_not_allowlisted"),
    ]
    for bad_url, expected_reason in rejected_urls:
        with pytest.raises(UntrustedSourceError) as exc_info:
            OfficialSourceValidator.validate_url(bad_url)
        assert exc_info.value.reason == expected_reason, f"Mismatch for {bad_url}"

    # Output gate must block hallucinated URL paths even on an allowlisted official domain
    with pytest.raises(UntrustedSourceError) as out_exc:
        OfficialSourceValidator.validate_url(
            "https://www.hdfcfund.com/hallucinated-non-existent-scheme-2099",
            gate="output",
        )
    assert out_exc.value.reason == "url_not_in_active_corpus"


# ==============================================================================
# 4. Database Schema Metadata & Zero-PII Column Hygiene Audit
# ==============================================================================
def test_database_schema_has_all_16_tables_indexes_constraints_and_zero_pii_columns() -> None:
    registered_tables = set(Base.metadata.tables.keys())
    assert registered_tables == set(ALL_PHASE1_TABLES)
    assert len(registered_tables) == 16

    prohibited_pii_columns = {
        "reviewer_name",
        "author",
        "author_name",
        "username",
        "user_name",
        "user_email",
        "email",
        "phone",
        "phone_number",
        "mobile",
        "pan",
        "aadhaar",
        "account_number",
        "raw_text",
        "raw_unredacted_text",
        "unredacted_text",
    }

    all_index_names: set[str] = set()
    all_constraint_names: set[str] = set()

    for table_name, table in Base.metadata.tables.items():
        col_names = {col.name.lower() for col in table.columns}
        leaked_cols = col_names & prohibited_pii_columns
        assert not leaked_cols, f"Table '{table_name}' contains prohibited PII column(s): {leaked_cols}"

        for idx in table.indexes:
            if idx.name:
                all_index_names.add(idx.name)
        for constraint in table.constraints:
            if constraint.name:
                all_constraint_names.add(constraint.name)

    # Required pgvector HNSW & FTS GIN indexes
    assert "ix_document_chunks_embedding_hnsw" in all_index_names
    assert "ix_canonical_explainers_embedding_hnsw" in all_index_names
    assert "ix_document_chunks_search_tsv_gin" in all_index_names

    # Required CHECK constraints from Section 9.2 of detailed-architecture.md
    required_checks = {
        "ck_weekly_pulses_word_count",
        "ck_weekly_themes_rank_order",
        "ck_canonical_explainers_bullets_count",
        "ck_canonical_explainers_distinct_sources",
        "ck_reply_drafts_status",
        "ck_reply_drafts_sentence_count",
        "ck_pending_mcp_actions_status",
    }
    assert required_checks.issubset(all_constraint_names)


# ==============================================================================
# 5. Provider-Agnostic Model Router Tests (Ollama, Claude Caching, Gemini, PII Guard)
# ==============================================================================
class _SampleDecision(BaseModel):
    intent: str
    retrieval_strategy: str


async def test_model_router_providers_prompt_caching_fallback_and_outbound_pii_block() -> None:
    captured_requests: list[httpx.Request] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        url = str(request.url)

        # Anthropic Claude with prompt caching hit
        if "api.anthropic.com/v1/messages" in url:
            body = json.loads(request.content.decode("utf-8"))
            assert request.headers.get("anthropic-beta") == "prompt-caching-2024-07-31"
            assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
            return httpx.Response(
                200,
                json={
                    "content": [{"type": "text", "text": '{"intent": "FUND_FACT", "retrieval_strategy": "STATIC_RAG"}'}],
                    "usage": {
                        "input_tokens": 45,
                        "cache_read_input_tokens": 180,
                        "cache_creation_input_tokens": 0,
                        "output_tokens": 22,
                    },
                },
            )

        # Google Gemini generateContent
        if "generativelanguage.googleapis.com" in url and ":generateContent" in url:
            assert request.headers.get("x-goog-api-key") == "test-gemini-key"
            assert "key=" not in url  # API key never placed in URL query string
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"text": '{"intent": "LIVE_PRICE", "retrieval_strategy": "LIVE_SCRAPE"}'}
                                ]
                            }
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 210,
                        "candidatesTokenCount": 19,
                        "cachedContentTokenCount": 120,
                    },
                },
            )

        # Google Gemini 768-d batchEmbedContents
        if "generativelanguage.googleapis.com" in url and ":batchEmbedContents" in url:
            body = json.loads(request.content.decode("utf-8"))
            count = len(body["requests"])
            assert body["requests"][0]["outputDimensionality"] == 768
            return httpx.Response(
                200,
                json={"embeddings": [{"values": [0.01] * 768} for _ in range(count)]},
            )

        # Local Ollama fallback chat & embeddings
        if url.endswith("/api/chat"):
            return httpx.Response(
                200,
                json={
                    "message": {"content": '{"intent": "APP_CONFUSION", "retrieval_strategy": "STATIC_RAG"}'},
                    "prompt_eval_count": 150,
                    "eval_count": 20,
                },
            )

        if url.endswith("/api/embed"):
            body = json.loads(request.content.decode("utf-8"))
            count = len(body["input"])
            return httpx.Response(
                200,
                json={
                    "embeddings": [[0.02] * 768 for _ in range(count)],
                    "prompt_eval_count": 16,
                },
            )

        return httpx.Response(500, json={"error": "unexpected endpoint"})

    transport = httpx.MockTransport(_mock_handler)
    settings = Settings(
        MODEL_ROUTING_PROFILE="cloud_claude",
        ANTHROPIC_API_KEY="test-anthropic-key",
        GEMINI_API_KEY="test-gemini-key",
    )
    router = ModelRouter(settings=settings, http_transport=transport)

    # 1. Claude structured completion with prompt cache hit telemetry
    parsed, claude_tel = await router.complete_structured(
        "orchestrator",
        [{"role": "user", "content": "What is the exit load of HDFC Mid-Cap Opportunities Fund?"}],
        _SampleDecision,
        system_prompt="Classify retail investor mutual fund intent.",
    )
    assert parsed.intent == "FUND_FACT"
    assert claude_tel.provider == "anthropic"
    assert claude_tel.cache_hit is True
    assert claude_tel.cached_tokens == 180
    assert claude_tel.prompt_tokens == 225
    assert claude_tel.completion_tokens == 22

    # 2. Gemini completion + 768-d embeddings
    gemini_resp = await router.complete(
        "orchestrator",
        [{"role": "user", "content": "What is TCS share price right now?"}],
        profile_override="cloud_gemini",
    )
    assert gemini_resp.parsed_json == {"intent": "LIVE_PRICE", "retrieval_strategy": "LIVE_SCRAPE"}
    assert gemini_resp.telemetry.cache_hit is True

    emb_resp = await router.embed(
        ["HDFC Mid-Cap exit load 1% within 1 year", "SEBI stamp duty 0.005%"],
        profile_override="cloud_gemini",
    )
    assert len(emb_resp.embeddings) == 2
    assert emb_resp.dimensions == 768
    assert len(emb_resp.embeddings[0]) == 768

    # 3. Automatic fallback from cloud_gemini (without key) -> local_ollama
    keyless_router = ModelRouter(
        settings=Settings(MODEL_ROUTING_PROFILE="cloud_gemini", GEMINI_API_KEY=""),
        http_transport=transport,
    )
    fallback_resp = await keyless_router.complete(
        "orchestrator",
        [{"role": "user", "content": "Why is my SIP autopay mandate pending?"}],
    )
    assert fallback_resp.telemetry.profile == "local_ollama"
    assert fallback_resp.telemetry.fallback_used is True

    # 4. Outbound Zero-PII firewall must abort before firing any HTTP request
    prior_req_count = len(captured_requests)
    with pytest.raises(PIILeakageException):
        await router.complete(
            "orchestrator",
            [{"role": "user", "content": "Check my PAN ABCDE1234F"}],
        )
    with pytest.raises(PIILeakageException):
        await router.embed(["Aadhaar 2345 6789 0123"])
    assert len(captured_requests) == prior_req_count

    summary = router.get_telemetry_summary()
    assert summary["total_calls"] == 3
    assert summary["cache_hits"] == 2


# ==============================================================================
# 6. Pluggable Modular Loop Runtime & Typed EventBus Tests
# ==============================================================================
class _DummyCompiledGraph:
    def __init__(self, loop_id: str, leak_pii_on_output: bool = False) -> None:
        self.loop_id = loop_id
        self.leak_pii_on_output = leak_pii_on_output

    async def ainvoke(
        self,
        input: dict[str, Any],  # noqa: A002
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.leak_pii_on_output:
            return {"draft": "Leaked PAN ABCDE1234F"}
        return {"loop_id": self.loop_id, "processed_query": input.get("query", "")}


class _SampleLoopPlugin:
    def __init__(
        self,
        loop_id: str,
        subscriptions: list[type[DomainEvent]],
        *,
        leak_on_output: bool = False,
    ) -> None:
        self.loop_id = loop_id
        self.subscriptions = subscriptions
        self.received_events: list[DomainEvent] = []
        self._leak_on_output = leak_on_output

    def build_graph(self, deps: SharedServices) -> CompiledStateGraph:
        return _DummyCompiledGraph(self.loop_id, leak_pii_on_output=self._leak_on_output)

    def evaluate_suite(self) -> EvalSuiteSpec:
        return EvalSuiteSpec(
            loop_id=self.loop_id,
            suite_name=f"{self.loop_id}_eval_suite",
            module_path=f"evals/agents/test_{self.loop_id}_eval.py",
            target_gates={"accuracy": 0.95},
        )

    async def on_event(self, event: DomainEvent, deps: SharedServices) -> None:
        self.received_events.append(event)


async def test_loop_registry_event_bus_and_checkpoint_pii_isolation() -> None:
    fw = PIIFirewall()
    bus = EventBus(pii_firewall=fw)
    settings = Settings()
    deps = SharedServices(
        settings=settings,
        pii_firewall=fw,
        url_validator=OfficialSourceValidator(),
        model_router=ModelRouter(settings=settings, pii_firewall=fw),
        event_bus=bus,
    )
    registry = LoopRegistry(deps)

    response_loop = _SampleLoopPlugin(
        "response_loop",
        [CanonicalExplainerPublishedEvent, CorpusRefreshedEvent],
    )
    weekly_loop = _SampleLoopPlugin("weekly_loop", [TopicSpikeEvent])
    future_ipo_loop = _SampleLoopPlugin("ipo_digest_loop", [CorpusRefreshedEvent])

    assert isinstance(response_loop, BaseLoop)
    registry.register(response_loop, allow_write_mcp=False)
    registry.register(weekly_loop, allow_write_mcp=True)
    registry.register(future_ipo_loop, allow_write_mcp=False)

    assert registry.can_stage_write_mcp("response_loop") is False
    assert registry.can_stage_write_mcp("weekly_loop") is True
    assert len(registry.describe_loops()) == 3

    # Duplicate loop_id registration must fail deterministically
    with pytest.raises(ValueError, match="Duplicate loop_id"):
        registry.register(response_loop)

    # Publish cross-loop events and confirm isolated subscription routing
    spike = TopicSpikeEvent(
        source_loop_id="response_loop",
        canonical_topic_key="hdfc-mid-cap::exit_load",
        canonical_topic_label="HDFC Mid-Cap Opportunities Fund - Exit Load",
        question_count_7d=6,
    )
    delivered = await bus.publish(spike)
    assert delivered == 1
    assert weekly_loop.received_events == [spike]
    assert response_loop.received_events == []

    published_exp = CanonicalExplainerPublishedEvent(
        source_loop_id="weekly_loop",
        explainer_id=uuid.uuid4(),
        topic_title="Exit Load Window on Partial Redemptions",
        activated_by="reviewer_ops_1",
    )
    await bus.publish(published_exp)
    assert response_loop.received_events == [published_exp]

    # EventBus must block publishing events carrying raw PII
    dirty_event = TopicSpikeEvent(
        source_loop_id="response_loop",
        canonical_topic_key="pan::ABCDE1234F",
        canonical_topic_label="User PAN ABCDE1234F",
        question_count_7d=5,
    )
    with pytest.raises(PIILeakageException):
        await bus.publish(dirty_event)

    # Zero-PII graph wrapper must validate both input and output state checkpoints
    graph = registry.build_graph("response_loop")
    clean_out = await graph.ainvoke({"query": "What is HDFC Flexi Cap TER?"})
    assert clean_out["loop_id"] == "response_loop"

    with pytest.raises(PIILeakageException):
        await graph.ainvoke({"query": "My PAN is ABCDE1234F"})

    leaky_loop = _SampleLoopPlugin("leaky_loop", [], leak_on_output=True)
    registry.register(leaky_loop)
    leaky_graph = registry.build_graph("leaky_loop")
    with pytest.raises(PIILeakageException):
        await leaky_graph.ainvoke({"query": "Safe input"})
