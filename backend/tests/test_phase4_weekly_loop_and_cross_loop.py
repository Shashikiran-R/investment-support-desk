from __future__ import annotations

import csv
from datetime import UTC, date, datetime, timedelta
import io
import json
import logging
from typing import Any
import uuid

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, text

from app.config import Settings, get_allowed_hosts, get_settings
from app.db.session import normalize_sync_db_url
from app.llm.model_router import ModelRouter
from app.loops.base import (
    CanonicalExplainerPublishedEvent,
    SharedServices,
    TopicSpikeEvent,
)
from app.loops.cross_loop import CrossLoopBridge
from app.loops.registry import EventBus, LoopRegistry
from app.loops.response_loop import (
    InMemoryResponseStore,
    ResponseLoop,
    ResponseLoopService,
)
from app.loops.weekly_loop import (
    CSVSchemaValidationError,
    ExplainerGeneratorAgent,
    InMemoryWeeklyStore,
    PulseGeneratorAgent,
    PulseValidationError,
    RecurringConfusionSignal,
    ReviewIngestionService,
    STAGED_ACTION_TYPES,
    ThemeClusteringEngine,
    VerbatimQuote,
    WeeklyLoop,
    WeeklyLoopService,
    compute_payload_sha256,
    count_words,
    verify_verbatim_quotes,
)
from app.main import create_app
from app.rag.embeddings import compute_deterministic_embedding
from app.security.log_sanitizer import ZeroPIILogFilter
from app.security.pii_firewall import PIIFirewall, generate_verhoeff_aadhaar
from app.security.url_allowlist import OfficialSourceValidator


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


def _build_isolated_phase4_app() -> tuple[Any, ResponseLoopService, WeeklyLoopService, EventBus]:
    """Builds an isolated non-networked FastAPI runtime wiring both ResponseLoop and WeeklyLoop."""
    test_settings = Settings(
        DATABASE_URL="postgresql+asyncpg://offline:offline@127.0.0.1:1/offline_db",
        DATABASE_SYNC_URL="postgresql+psycopg://offline:offline@127.0.0.1:1/offline_db",
        MODEL_ROUTING_PROFILE="local_ollama",
        OLLAMA_BASE_URL="http://127.0.0.1:1",
        GROWTH_PULSE_DOC_ID="doc_growth_pulse_w50",
        CANONICAL_EXPLAINERS_DOC_ID="doc_support_explainers_kb",
        GROWTH_TEAM_GMAIL_RECIPIENT="growth-team@example.com",
    )
    app = create_app()
    fw = PIIFirewall(allowed_emails={test_settings.growth_team_gmail_recipient})
    validator = OfficialSourceValidator()
    router = ModelRouter(settings=test_settings, pii_firewall=fw)
    bus = EventBus(pii_firewall=fw)
    deps = SharedServices(
        settings=test_settings,
        pii_firewall=fw,
        url_validator=validator,
        model_router=router,
        event_bus=bus,
        session_factory=None,
    )
    registry = LoopRegistry(deps)
    registry.register(ResponseLoop(), allow_write_mcp=False)
    registry.register(WeeklyLoop(), allow_write_mcp=True)

    resp_store = InMemoryResponseStore()
    weekly_store = InMemoryWeeklyStore()
    resp_service = ResponseLoopService(registry, memory_store=resp_store)
    weekly_service = WeeklyLoopService(
        registry,
        memory_store=weekly_store,
        response_memory_store=resp_store,
    )

    app.state.loop_registry = registry
    app.state.shared_services = deps
    app.state.response_loop_service = resp_service
    app.state.weekly_loop_service = weekly_service
    app.state.cross_loop_bridge = weekly_service.cross_loop_bridge
    return app, resp_service, weekly_service, bus


def _make_adversarial_play_store_csv(anchor_date: date | None = None) -> tuple[str, list[str]]:
    """
    Builds a 22-row Play Store CSV covering all 7 canonical domain buckets while injecting
    synthetic PAN, Verhoeff Aadhaar, Bank Account, IFSC, OTP, Phone, Email, and extra PII columns.
    """
    anchor = anchor_date or date.today()
    valid_aadhaar = generate_verhoeff_aadhaar("34567890123")
    spaced_aadhaar = f"{valid_aadhaar[:4]} {valid_aadhaar[4:8]} {valid_aadhaar[8:]}"

    pii_secrets = [
        "ABCDE1234F",
        valid_aadhaar,
        spaced_aadhaar,
        "98765432101234",
        "HDFC0001234",
        "482910",
        "9876543210",
        "rahul.investor@gmail.com",
        "Rahul Sharma",
        "priya.verma@outlook.com",
    ]

    headers = [
        "review_id",
        "rating",
        "review_date",
        "review_text",
        "app_version",
        "author",
        "username",
        "email",
    ]
    d0 = (anchor - timedelta(days=1)).isoformat()
    d1 = (anchor - timedelta(days=2)).isoformat()
    d2 = (anchor - timedelta(days=3)).isoformat()
    d3 = (anchor - timedelta(days=4)).isoformat()

    rows = [
        # Fees/Charges (6 reviews — highest volume so top confusion targets exit load / TER / stamp duty)
        (
            "rev_fee_1",
            1,
            d0,
            "Exit load deduction of 1% within 365 days on partial mutual fund redemption is unclear; my PAN ABCDE1234F account showed no warning.",
            "18.4.2",
            "Rahul Sharma",
            "rahul_s",
            "rahul.investor@gmail.com",
        ),
        (
            "rev_fee_2",
            2,
            d0,
            "Where are stamp duty of 0.005% and total expense ratio TER deductions shown on direct mutual fund purchase orders?",
            "18.4.2",
            "Priya Verma",
            "priya_v",
            "priya.verma@outlook.com",
        ),
        (
            "rev_fee_3",
            2,
            d1,
            "DP charges on selling delivery equity shares surprised me; show CDSL depository fee breakdown before order placement.",
            "18.4.1",
            "User3",
            "u3",
            "",
        ),
        (
            "rev_fee_4",
            2,
            d1,
            "FIFO exit load free unit counter is missing when redeeming multiple monthly SIP installments.",
            "18.4.1",
            "User4",
            "u4",
            "",
        ),
        (
            "rev_fee_5",
            3,
            d2,
            "Direct plan expense ratio TER update notification and exit load slab schedule should appear on fund overview.",
            "18.4.0",
            "User5",
            "u5",
            "",
        ),
        (
            "rev_fee_6",
            2,
            d2,
            "Brokerage and statutory charges table on stock contract preview needs clearer rupee totals.",
            "18.4.0",
            "User6",
            "u6",
            "",
        ),
        # KYC (4 reviews)
        (
            "rev_kyc_1",
            1,
            d0,
            f"Re-KYC verification with Aadhaar {spaced_aadhaar} stuck at KRA validation for three days blocking my SIP.",
            "18.4.2",
            "User7",
            "u7",
            "",
        ),
        (
            "rev_kyc_2",
            2,
            d1,
            "CKYC modification status keeps showing pending even after KRA verified confirmation.",
            "18.4.1",
            "User8",
            "u8",
            "",
        ),
        (
            "rev_kyc_3",
            2,
            d2,
            "KYC address proof upload failed twice; my OTP is 482910 and verification screen hung.",
            "18.4.0",
            "User9",
            "u9",
            "",
        ),
        (
            "rev_kyc_4",
            3,
            d3,
            "Signature mismatch during KYC update needed clearer cropping instructions.",
            "18.3.9",
            "User10",
            "u10",
            "",
        ),
        # Payments (4 reviews)
        (
            "rev_pay_1",
            1,
            d0,
            "UPI autopay mandate debited bank account 98765432101234 IFSC HDFC0001234 but SIP order says payment pending.",
            "18.4.2",
            "User11",
            "u11",
            "",
        ),
        (
            "rev_pay_2",
            2,
            d1,
            "Netbanking payment completed before 2:30 PM cut-off yet same-day NAV allotment was delayed.",
            "18.4.1",
            "User12",
            "u12",
            "",
        ),
        (
            "rev_pay_3",
            2,
            d2,
            "NACH mandate registration link timed out while setting up monthly SIP autopay.",
            "18.4.0",
            "User13",
            "u13",
            "",
        ),
        (
            "rev_pay_4",
            2,
            d3,
            "IPO UPI mandate block remained active after non-allotment; call +91 9876543210.",
            "18.3.9",
            "User14",
            "u14",
            "",
        ),
        # Withdrawals (3 reviews)
        (
            "rev_wd_1",
            2,
            d1,
            "Mutual fund redemption placed on Monday still awaiting T+2 bank payout without UTR reference.",
            "18.4.2",
            "User15",
            "u15",
            "",
        ),
        (
            "rev_wd_2",
            2,
            d2,
            "Wallet balance withdrawal after T+1 equity settlement took 24 hours to credit via NEFT.",
            "18.4.1",
            "User16",
            "u16",
            "",
        ),
        (
            "rev_wd_3",
            3,
            d3,
            "Liquid fund redemption T+1 payout timeline needs live bank credit stage tracker.",
            "18.4.0",
            "User17",
            "u17",
            "",
        ),
        # Statements (2 reviews)
        (
            "rev_stmt_1",
            3,
            d1,
            "Capital gains tax statement PDF needs clearer STCG and LTCG column totals for FY filing.",
            "18.4.2",
            "User18",
            "u18",
            "",
        ),
        (
            "rev_stmt_2",
            3,
            d2,
            "ELSS Section 80C tax proof and CAS consolidated statement download took two taps.",
            "18.4.1",
            "User19",
            "u19",
            "",
        ),
        # Orders/UI (2 reviews)
        (
            "rev_ui_1",
            2,
            d1,
            "Stock order book froze briefly at 9:15 AM market open while modifying a limit order.",
            "18.4.2",
            "User20",
            "u20",
            "",
        ),
        (
            "rev_ui_2",
            4,
            d3,
            "Watchlist chart refresh lags slightly during afternoon peak trading.",
            "18.4.0",
            "User21",
            "u21",
            "",
        ),
        # Onboarding (1 review -> forces 7 buckets to merge strictly down to <= 5 themes!)
        (
            "rev_onb_1",
            3,
            d2,
            "New demat account opening and video onboarding e-sign nominee step timed out once.",
            "18.4.0",
            "User22",
            "u22",
            "",
        ),
        # Duplicate review_id row to verify deterministic SHA-256 deduplication
        (
            "rev_fee_2",
            2,
            d0,
            "Where are stamp duty of 0.005% and total expense ratio TER deductions shown on direct mutual fund purchase orders?",
            "18.4.2",
            "Priya Verma",
            "priya_v",
            "priya.verma@outlook.com",
        ),
    ]

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for r in rows:
        writer.writerow(list(r))
    return buf.getvalue(), pii_secrets


# ==============================================================================
# 1. Play Store CSV Ingestion, Schema Validation, PII Scrubbing & Deduplication
# ==============================================================================
async def test_csv_ingestion_schema_validation_pii_scrubbing_and_dedup() -> None:
    ingestor = ReviewIngestionService(pii_firewall=PIIFirewall())

    # Missing required columns must fail with CSVSchemaValidationError
    with pytest.raises(CSVSchemaValidationError, match="missing required column"):
        ingestor.parse_and_scrub_csv("review_id,rating,review_text\nr1,4,Good app\n")

    # Invalid rating outside 1..5 must fail
    with pytest.raises(CSVSchemaValidationError, match="between 1 and 5"):
        ingestor.parse_and_scrub_csv(
            "review_id,rating,review_date,review_text,app_version\nr1,6,2026-12-10,Nice UI,18.4\n"
        )

    csv_text, pii_secrets = _make_adversarial_play_store_csv()
    mem_reviews: dict[uuid.UUID, Any] = {}

    log_capture = io.StringIO()
    handler = logging.StreamHandler(log_capture)
    handler.addFilter(ZeroPIILogFilter())
    logger = logging.getLogger("isd.loops.weekly")
    logger.addHandler(handler)
    try:
        persisted, summary = await ingestor.ingest_csv(csv_text, memory_reviews=mem_reviews)
        assert summary.total_rows_read == 23
        assert summary.inserted_count == 22
        assert summary.duplicate_skipped_count == 1
        assert summary.pii_redacted_rows == 5
        assert set(summary.dropped_columns) == {"author", "username", "email"}

        # Re-ingesting the exact same CSV skips all 22 already-stored external_review_hashes
        _, repeat_summary = await ingestor.ingest_csv(csv_text, memory_reviews=mem_reviews)
        assert repeat_summary.inserted_count == 0
        assert repeat_summary.duplicate_skipped_count == 23
        assert len(mem_reviews) == 22

        # Zero-PII sweep across every persisted record, summary JSON, and captured logs
        serialized_dump = json.dumps(
            {
                "reviews": [r.to_dict() for r in persisted],
                "summary": summary.to_dict(),
                "logs": log_capture.getvalue(),
            }
        )
        for secret in pii_secrets:
            assert secret not in serialized_dump, f"Raw PII leaked into scrubbed artifacts: {secret}"
    finally:
        logger.removeHandler(handler)


# ==============================================================================
# 2. Constrained Theme Clustering (`<= 5` Themes, Top 3, 100% Traceability)
# ==============================================================================
async def test_theme_clustering_merges_7_buckets_to_max_5_with_100pct_traceability() -> None:
    ingestor = ReviewIngestionService(pii_firewall=PIIFirewall())
    csv_text, _ = _make_adversarial_play_store_csv()
    reviews, _ = ingestor.parse_and_scrub_csv(csv_text)
    assert len(reviews) == 22

    clusterer = ThemeClusteringEngine(enable_llm_refinement=False)
    result = await clusterer.cluster_reviews(reviews, max_themes=5, top_themes_count=3)

    assert 1 <= len(result.themes) <= 5
    assert len(result.themes) == 5
    assert [t.rank_order for t in result.themes] == [1, 2, 3, 4, 5]
    assert [t.is_top_three for t in result.themes] == [True, True, True, False, False]

    # Verify descending review_count (with lower avg_rating tie-breaker)
    for i in range(len(result.themes) - 1):
        curr_t = result.themes[i]
        next_t = result.themes[i + 1]
        assert (curr_t.review_count, -float(curr_t.avg_rating)) >= (
            next_t.review_count,
            -float(next_t.avg_rating),
        )

    # Verify 100% review traceability: every single review links to exactly 1 theme
    traced_ids: list[uuid.UUID] = []
    for theme in result.themes:
        assert theme.review_count == len(theme.reviews) > 0
        traced_ids.extend(theme.review_ids)

    assert len(traced_ids) == len(reviews)
    assert set(traced_ids) == {r.id for r in reviews}
    assert result.top_confusion.topic_key.startswith("general::")


# ==============================================================================
# 3. Weekly Pulse Generator (`<= 250` Words, Auto-Tightening, Verbatim Quotes)
# ==============================================================================
async def test_pulse_generator_word_cap_auto_tightening_and_verbatim_quotes() -> None:
    ingestor = ReviewIngestionService(pii_firewall=PIIFirewall())
    csv_text, _ = _make_adversarial_play_store_csv()
    reviews, _ = ingestor.parse_and_scrub_csv(csv_text)
    review_map = {r.id: r for r in reviews}

    clusterer = ThemeClusteringEngine(enable_llm_refinement=False)
    clustered = await clusterer.cluster_reviews(reviews)

    pulse_gen = PulseGeneratorAgent(enable_llm_generation=False)
    pulse = await pulse_gen.generate_pulse(
        week_start=date(2026, 12, 10),
        week_end=date(2026, 12, 16),
        themes=clustered.themes,
        review_map=review_map,
        max_words=250,
    )

    assert pulse.word_count == count_words(pulse.pulse_markdown)
    assert 1 <= pulse.word_count <= 250
    assert len(pulse.verbatim_quotes) == 3
    assert len(pulse.action_ideas) == 3

    for q in pulse.verbatim_quotes:
        src = review_map[uuid.UUID(q.review_id)]
        assert q.text in src.text_scrubbed

    # Tampering a quote by 1 word must deterministically trigger PulseValidationError
    tampered = [
        VerbatimQuote(
            review_id=pulse.verbatim_quotes[0].review_id,
            text=pulse.verbatim_quotes[0].text + " fabricated_suffix",
            theme_name=pulse.verbatim_quotes[0].theme_name,
            rating=pulse.verbatim_quotes[0].rating,
            review_date=pulse.verbatim_quotes[0].review_date,
        ),
        pulse.verbatim_quotes[1],
        pulse.verbatim_quotes[2],
    ]
    with pytest.raises(PulseValidationError, match="verbatim substring verification"):
        verify_verbatim_quotes(tampered, review_map)

    # Tight budget test (`max_words=115`) forces deterministic auto-tightening loop
    tight_pulse = await pulse_gen.generate_pulse(
        week_start=date(2026, 12, 10),
        week_end=date(2026, 12, 16),
        themes=clustered.themes,
        review_map=review_map,
        max_words=115,
    )
    assert tight_pulse.tightening_applied is True
    assert tight_pulse.word_count <= 115
    verify_verbatim_quotes(tight_pulse.verbatim_quotes, review_map)


# ==============================================================================
# 4. Canonical Explainer Generator & Reviewer Agent SEBI/AMFI Gate
# ==============================================================================
async def test_explainer_generator_two_distinct_official_links_and_reviewer_compliance_gate() -> None:
    # Mock an LLM that tries to sneak prescriptive advice ("you should invest") on attempt 0;
    # ReviewerAgent must block it and ExplainerGeneratorAgent must recover to a compliant STAGED explainer.
    calls = 0

    def _mock_llm(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "topic_title": "Exit Load & Stamp Duty Rules",
                            "bullets": [
                                "You should invest in direct mutual funds because they are a great investment.",
                                "Stamp duty of 0.005% applies on mutual fund purchases.",
                            ],
                        }
                    )
                },
                "prompt_eval_count": 210,
                "eval_count": 55,
            },
        )

    settings = Settings(MODEL_ROUTING_PROFILE="local_ollama")
    router = ModelRouter(settings=settings, http_transport=httpx.MockTransport(_mock_llm))
    explainer_gen = ExplainerGeneratorAgent(
        settings=settings,
        model_router=router,
        enable_llm_synthesis=True,
    )

    confusion = RecurringConfusionSignal(
        topic_key="general::exit_load_ter_stamp_duty",
        topic_title="Mutual Fund Exit Load Window, Total Expense Ratio (TER) & Stamp Duty Rules",
        rag_query="Mutual fund exit load 1 year 365 days Total Expense Ratio TER 0.005% stamp duty",
        source_theme_name="Fees/Charges",
        supporting_review_count=6,
    )
    res = await explainer_gen.generate_explainer(confusion=confusion)
    rec = res.explainer_record

    assert calls >= 2  # Attempt 0 advice was caught by ReviewerAgent and retried/sanitized
    assert res.review_verdict.verdict == "APPROVED_FOR_QUEUE"
    assert rec.status == "STAGED"
    assert rec.activated_at is None
    assert 1 <= len(rec.bullets) <= 6
    assert "you should invest" not in " ".join(rec.bullets).lower()

    allowed_hosts = get_allowed_hosts()
    assert rec.source_link_1.url != rec.source_link_2.url
    assert rec.source_link_1.source_id != rec.source_link_2.source_id
    for link in (rec.source_link_1, rec.source_link_2):
        assert any(host in link.url for host in allowed_hosts)


# ==============================================================================
# 5. Weekly & Explainer REST APIs + Autonomous Termination at AWAITING_APPROVAL
# ==============================================================================
def test_weekly_and_explainers_apis_end_to_end_and_gate_termination() -> None:
    app, _, weekly_svc, _ = _build_isolated_phase4_app()
    csv_text, pii_secrets = _make_adversarial_play_store_csv()

    with TestClient(app) as client:
        # Before running Weekly Loop, /api/weekly/pulses/latest returns 404
        assert client.get("/api/weekly/pulses/latest").status_code == 404

        # 1. Upload CSV via multipart/form-data
        upload_resp = client.post(
            "/api/weekly/upload-csv",
            files={"file": ("groww_play_store.csv", csv_text.encode("utf-8"), "text/csv")},
        )
        assert upload_resp.status_code == 201
        up_json = upload_resp.json()
        assert up_json["inserted_count"] == 22
        assert up_json["pii_redacted_rows"] == 5
        assert set(up_json["dropped_columns"]) == {"author", "username", "email"}

        # 2. Trigger autonomous Weekly Loop
        run_resp = client.post("/api/weekly/run", json={"trigger_type": "MANUAL"})
        assert run_resp.status_code == 200
        run_json = run_resp.json()

        assert run_json["status"] == "AWAITING_APPROVAL"
        assert 1 <= len(run_json["themes"]) <= 5
        assert len(run_json["top_themes"]) == 3
        assert run_json["pulse"]["word_count"] <= 250
        assert len(run_json["pulse"]["verbatim_quotes"]) == 3
        assert len(run_json["pulse"]["action_ideas"]) == 3

        # Verify 4 staged actions with valid SHA-256 digests and zero premature execution
        staged_actions = run_json["staged_actions"]
        assert len(staged_actions) == 4
        assert tuple(a["action_type"] for a in staged_actions) == STAGED_ACTION_TYPES
        for action in staged_actions:
            assert action["status"] == "STAGED"
            assert action["version"] == 1
            assert action["approved_payload_sha256"] is None
            assert action["consumed_at"] is None
            assert action["external_resource_id"] is None
            assert action["payload_sha256"] == compute_payload_sha256(action["payload_json"])

        # Verify staged explainer is strictly STAGED (not ACTIVE)
        explainers_resp = client.get("/api/explainers")
        assert explainers_resp.status_code == 200
        exp_payload = explainers_resp.json()
        assert exp_payload["counts"]["staged"] == 1
        assert exp_payload["counts"]["active"] == 0
        assert exp_payload["items"][0]["status"] == "STAGED"
        assert len(exp_payload["items"][0]["source_links"]) == 2

        # 3. Verify GET /api/weekly/pulses/latest & GET /api/weekly/themes/{theme_id}/reviews
        latest_resp = client.get("/api/weekly/pulses/latest")
        assert latest_resp.status_code == 200
        latest_json = latest_resp.json()
        assert latest_json["weekly_run_id"] == run_json["weekly_run_id"]

        traced_review_map: dict[str, str] = {}
        total_traced_across_themes = 0
        for theme in latest_json["themes"]:
            tr_resp = client.get(f"/api/weekly/themes/{theme['theme_id']}/reviews")
            assert tr_resp.status_code == 200
            tr_json = tr_resp.json()
            assert tr_json["total_reviews"] == theme["review_count"]
            total_traced_across_themes += tr_json["total_reviews"]
            for rev in tr_json["reviews"]:
                traced_review_map[rev["review_id"]] = rev["text_scrubbed"]

        assert total_traced_across_themes == 22
        for quote in latest_json["pulse"]["verbatim_quotes"]:
            assert quote["text"] in traced_review_map[quote["review_id"]]

        # Sweep entire API output & in-memory state for zero PII leakage
        full_dump = json.dumps(
            {
                "upload": up_json,
                "latest": latest_json,
                "reviews": traced_review_map,
                "explainers": exp_payload,
                "audit_logs": weekly_svc.memory_store.audit_logs,
            }
        )
        for secret in pii_secrets:
            assert secret not in full_dump


# ==============================================================================
# 6. Bidirectional Cross-Loop Verification (`>=5x/wk` Spike + Tier-1 Reuse)
# ==============================================================================
async def test_bidirectional_cross_loop_5x_spike_and_tier1_canonical_reuse() -> None:
    app, resp_svc, weekly_svc, bus = _build_isolated_phase4_app()
    csv_text, _ = _make_adversarial_play_store_csv()

    # Also unit-verify novel semantic topic clustering (`cosine >= 0.88`) in CrossLoopBridge
    base_vec = compute_deterministic_embedding("general::stamp_duty_mutual_fund_order_deduction")
    now_utc = datetime.now(UTC)
    for i in range(3):
        await resp_svc.memory_store.record_topic_event(
            question_id=uuid.uuid4(),
            canonical_topic_key="general::stamp_duty_mf_deduction",
            canonical_topic_label="Mutual Fund Stamp Duty 0.005% Deduction",
            topic_embedding=base_vec,
            created_at=now_utc,
        )
    for i in range(2):
        await resp_svc.memory_store.record_topic_event(
            question_id=uuid.uuid4(),
            canonical_topic_key="general::mf_purchase_stamp_duty_fee",
            canonical_topic_label="Stamp Duty Fee on Mutual Fund Purchase",
            topic_embedding=base_vec,  # cosine == 1.0 >= 0.88 -> clusters to 5 distinct questions!
            created_at=now_utc,
        )

    with TestClient(app) as client:
        # Direction A: Submit 5 semantically equivalent HDFC Mid-Cap expense ratio questions
        rephrased_hdfc_questions = [
            "What is the expense ratio of HDFC Mid-Cap Opportunities Fund?",
            "How much TER does HDFC Mid-Cap Opportunities Direct Plan charge?",
            "Tell me the total expense ratio for HDFC Mid Cap Fund.",
            "What is HDFC Mid-Cap Opportunities Fund annual TER percentage?",
            "Expense ratio of HDFC Midcap Direct Growth fund?",
        ]
        for q_text in rephrased_hdfc_questions:
            q_resp = client.post("/api/questions", json={"question": q_text})
            assert q_resp.status_code == 201

        # Upload CSV & run Weekly Loop
        assert client.post("/api/weekly/upload-csv", json={"csv_content": csv_text}).status_code == 201
        run_resp = client.post("/api/weekly/run", json={"trigger_type": "MANUAL"})
        assert run_resp.status_code == 200
        run_data = run_resp.json()

        # Verify both the 5x HDFC Mid-Cap TER spike AND the 5x clustered novel stamp-duty spike surface!
        spike_keys = {s["canonical_topic_key"] for s in run_data["pulse"]["surfaced_faq_spikes"]}
        assert "hdfc-mid-cap::expense_ratio" in spike_keys
        assert "general::stamp_duty_mf_deduction" in spike_keys
        assert "hdfc-mid-cap::expense_ratio" in run_data["pulse"]["pulse_markdown"]
        assert run_data["pulse"]["word_count"] <= 250

        # Confirm WeeklyLoop plugin received TopicSpikeEvent via EventBus subscription
        weekly_plugin = app.state.loop_registry.get("weekly_loop")
        assert any(
            isinstance(ev, TopicSpikeEvent) and ev.canonical_topic_key == "hdfc-mid-cap::expense_ratio"
            for ev in weekly_plugin.received_spikes
        )

        # Direction B: Before human approval, staged explainer is STAGED and NOT used by Tier-1 RAG
        staged_exp = run_data["staged_explainer"]
        exp_id = uuid.UUID(staged_exp["explainer_id"])
        assert staged_exp["status"] == "STAGED"

        matching_confusion_q = (
            "How does mutual fund exit load FIFO deduction and stamp duty work on Groww?"
        )
        pre_approval_chat = client.post("/api/chat", json={"question": matching_confusion_q})
        assert pre_approval_chat.status_code == 200
        assert pre_approval_chat.json()["retrieval_provenance"]["retrieval_mode"] != "CANONICAL_REUSE"

        # Simulate human approval of PUBLISH_CANONICAL_EXPLAINER via CanonicalExplainerPublishedEvent
        await bus.publish(
            CanonicalExplainerPublishedEvent(
                source_loop_id="approval_gate",
                explainer_id=exp_id,
                topic_title=staged_exp["topic_title"],
                topic_key=staged_exp["topic_key"],
                weekly_run_id=uuid.UUID(run_data["weekly_run_id"]),
                activated_by="lead_reviewer",
            )
        )

        # Verify explainer is now ACTIVE in GET /api/explainers
        active_list = client.get("/api/explainers?status=ACTIVE").json()
        assert active_list["counts"]["active"] == 1
        assert active_list["items"][0]["explainer_id"] == str(exp_id)
        assert active_list["items"][0]["activated_at"] is not None

        # Next matching investor question executes via Tier-1 CANONICAL_REUSE (`tier2_searches_executed == 0`)
        post_approval_chat = client.post("/api/chat", json={"question": matching_confusion_q})
        assert post_approval_chat.status_code == 200
        post_json = post_approval_chat.json()
        prov = post_json["retrieval_provenance"]
        assert prov["retrieval_mode"] == "CANONICAL_REUSE"
        assert prov["coverage_status"] == "COVERED_CANONICAL"
        assert prov["reused_explainer_id"] == str(exp_id)
        assert prov["tier2_searches_executed"] == 0

        # Verify reuse_count incremented and answered question_id is linked in GET /api/explainers
        updated_explainers = client.get("/api/explainers?status=ACTIVE").json()
        exp_item = updated_explainers["items"][0]
        assert exp_item["reuse_count"] >= 1
        assert post_json["question_id"] in exp_item["linked_question_ids"]


# ==============================================================================
# 7. Live PostgreSQL Persistence Test (Auto-Skipped When DB Is Offline)
# ==============================================================================
@pytest.mark.skipif(
    not _postgres_reachable(),
    reason="PostgreSQL instance not reachable in current environment.",
)
async def test_phase4_postgresql_persistence_when_reachable() -> None:
    app = create_app()
    csv_text, pii_secrets = _make_adversarial_play_store_csv()
    with TestClient(app) as client:
        up = client.post("/api/weekly/upload-csv", json={"csv_content": csv_text})
        assert up.status_code == 201
        run = client.post("/api/weekly/run", json={"trigger_type": "MANUAL"})
        assert run.status_code == 200
        body = run.json()
        assert body["storage_mode"] == "postgresql"
        assert body["status"] == "AWAITING_APPROVAL"
        assert len(body["staged_actions"]) == 4
        dumped = json.dumps(body)
        for secret in pii_secrets:
            assert secret not in dumped
